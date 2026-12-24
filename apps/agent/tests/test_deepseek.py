"""Тесты клиента DeepSeek API (deepseek.py). Сеть не используется: httpx.MockTransport."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from exity_agent.deepseek import (
    DeepSeekCancelled,
    DeepSeekClient,
    DeepSeekError,
    LLMResponse,
    ToolCall,
)

API_KEY = "sk-test-secret-key-123456"


# ---------------------------------------------------------------------------
# Вспомогательные функции
# ---------------------------------------------------------------------------

def sse_body(*events, done: bool = True) -> bytes:
    """Собрать SSE-тело из словарей (JSON-чанков) и/или готовых строк."""
    parts: list[str] = []
    for event in events:
        if isinstance(event, (bytes, bytearray)):
            parts.append(bytes(event).decode("utf-8"))
        elif isinstance(event, str):
            parts.append(event)
        else:
            parts.append("data: " + json.dumps(event, ensure_ascii=False))
    if done:
        parts.append("data: [DONE]")
    return ("\n\n".join(parts) + "\n\n").encode("utf-8")


def chunk(delta: dict | None = None, finish_reason: str | None = None, **extra) -> dict:
    body = {"choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish_reason}]}
    body.update(extra)
    return body


def make_client(handler, api_key: str | None = API_KEY, **kwargs):
    transport = httpx.MockTransport(handler)
    http = httpx.AsyncClient(transport=transport)
    client = DeepSeekClient(api_key=api_key, http_client=http, **kwargs)
    return client, http


def sse_response(body: bytes) -> httpx.Response:
    return httpx.Response(200, headers={"content-type": "text/event-stream; charset=utf-8"}, content=body)


# ---------------------------------------------------------------------------
# Стриминг текста
# ---------------------------------------------------------------------------

def test_stream_text_deltas_and_request_shape():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return sse_response(
            sse_body(
                chunk({"role": "assistant", "content": "Привет"}),
                chunk({"content": ", "}),
                chunk({"content": "мир!"}, finish_reason="stop"),
                {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13}},
            )
        )

    async def run():
        client, http = make_client(handler)
        try:
            deltas: list[str] = []

            async def on_content(text: str) -> None:
                deltas.append(text)

            messages = [{"role": "user", "content": "Привет!"}]
            response = await client.chat_stream(messages, on_content=on_content)

            assert isinstance(response, LLMResponse)
            assert response.content == "Привет, мир!"
            assert response.tool_calls == []
            assert response.finish_reason == "stop"
            assert response.usage == {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13}
            assert deltas == ["Привет", ", ", "мир!"]

            # Запрос: POST {base_url}/chat/completions, Bearer-ключ, минимальный payload.
            assert captured["method"] == "POST"
            assert captured["url"] == "https://api.deepseek.com/chat/completions"
            assert captured["headers"]["authorization"] == f"Bearer {API_KEY}"
            assert "application/json" in captured["headers"]["content-type"]
            body = captured["body"]
            assert body == {"model": "deepseek-chat", "messages": messages, "stream": True}
            assert "tools" not in body
            assert "tool_choice" not in body
            assert "temperature" not in body
        finally:
            await client.aclose()
            await http.aclose()

    asyncio.run(run())


def test_custom_base_url_and_model_normalized():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = json.loads(request.content)
        return sse_response(sse_body(chunk({"content": "ok"}, finish_reason="stop")))

    async def run():
        client, http = make_client(handler, base_url="https://proxy.example.com/v1/", model="deepseek-reasoner")
        try:
            response = await client.chat_stream([{"role": "user", "content": "hi"}])
            assert response.content == "ok"
            assert captured["url"] == "https://proxy.example.com/v1/chat/completions"
            assert captured["body"]["model"] == "deepseek-reasoner"
        finally:
            await client.aclose()
            await http.aclose()

    asyncio.run(run())


def test_tools_sent_with_auto_choice():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return sse_response(sse_body(chunk({"content": "ok"}, finish_reason="stop")))

    tools = [
        {
            "type": "function",
            "function": {
                "name": "get_weather",
                "description": "Погода",
                "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]},
            },
        }
    ]

    async def run():
        client, http = make_client(handler)
        try:
            await client.chat_stream([{"role": "user", "content": "погода?"}], tools=tools)
            assert captured["body"]["tools"] == tools
            assert captured["body"]["tool_choice"] == "auto"
            assert captured["body"]["stream"] is True
        finally:
            await client.aclose()
            await http.aclose()

    asyncio.run(run())


def test_on_content_optional_and_stream_without_done_marker():
    def handler(request: httpx.Request) -> httpx.Response:
        return sse_response(
            sse_body(
                chunk({"content": "без "}),
                chunk({"content": "DONE-маркера"}, finish_reason="stop"),
                done=False,
            )
        )

    async def run():
        client, http = make_client(handler)
        try:
            response = await client.chat_stream([{"role": "user", "content": "x"}])
            assert response.content == "без DONE-маркера"
            assert response.finish_reason == "stop"
        finally:
            await client.aclose()
            await http.aclose()

    asyncio.run(run())


def test_sse_comments_event_lines_and_empty_data_ignored():
    body = (
        ": keep-alive\n\n"
        "event: message\n"
        "id: 1\n"
        "data:\n\n"
        "data: " + json.dumps(chunk({"content": "привет"})) + "\n\n"
        "data: " + json.dumps(chunk({"content": "!"}, finish_reason="stop")) + "\n\n"
        "data: [DONE]\n\n"
    ).encode("utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        return sse_response(body)

    async def run():
        client, http = make_client(handler)
        try:
            response = await client.chat_stream([{"role": "user", "content": "x"}])
            assert response.content == "привет!"
            assert response.finish_reason == "stop"
        finally:
            await client.aclose()
            await http.aclose()

    asyncio.run(run())


def test_usage_chunk_and_role_only_chunk():
    def handler(request: httpx.Request) -> httpx.Response:
        return sse_response(
            sse_body(
                {"choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}]},
                chunk({"content": "ответ"}, finish_reason="stop"),
                {"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}},
            )
        )

    async def run():
        client, http = make_client(handler)
        try:
            response = await client.chat_stream([{"role": "user", "content": "x"}])
            assert response.content == "ответ"
            assert response.usage == {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}
        finally:
            await client.aclose()
            await http.aclose()

    asyncio.run(run())


# ---------------------------------------------------------------------------
# Tool calls
# ---------------------------------------------------------------------------

def test_tool_calls_accumulated_from_fragments():
    def handler(request: httpx.Request) -> httpx.Response:
        return sse_response(
            sse_body(
                chunk({"role": "assistant", "content": None, "tool_calls": [
                    {"index": 0, "id": "call_abc", "type": "function", "function": {"name": "get_", "arguments": ""}}
                ]}),
                chunk({"tool_calls": [{"index": 0, "function": {"name": "weather", "arguments": '{"ci'}}]}),
                chunk({"tool_calls": [{"index": 0, "function": {"arguments": 'ty":"Moscow"}'}}]}),
                chunk({"tool_calls": [
                    {"index": 1, "id": "call_def", "type": "function", "function": {"name": "powershell", "arguments": '{"command":"node --version"}'}}
                ]}),
                chunk({}, finish_reason="tool_calls"),
            )
        )

    async def run():
        client, http = make_client(handler)
        try:
            response = await client.chat_stream([{"role": "user", "content": "x"}])
            assert response.content == ""
            assert response.finish_reason == "tool_calls"
            assert response.tool_calls == [
                ToolCall(id="call_abc", name="get_weather", arguments='{"city":"Moscow"}'),
                ToolCall(id="call_def", name="powershell", arguments='{"command":"node --version"}'),
            ]
        finally:
            await client.aclose()
            await http.aclose()

    asyncio.run(run())


def test_tool_call_missing_id_gets_fallback_and_empty_arguments_become_braces():
    def handler(request: httpx.Request) -> httpx.Response:
        return sse_response(
            sse_body(
                chunk({"tool_calls": [{"index": 0, "type": "function", "function": {"name": "list_windows"}}]}),
                chunk({"tool_calls": [{"index": 1, "function": {"name": "screenshot", "arguments": ""}}]}),
                chunk({}, finish_reason="tool_calls"),
            )
        )

    async def run():
        client, http = make_client(handler)
        try:
            response = await client.chat_stream([{"role": "user", "content": "x"}])
            assert response.tool_calls == [
                ToolCall(id="call_0", name="list_windows", arguments="{}"),
                ToolCall(id="call_1", name="screenshot", arguments="{}"),
            ]
        finally:
            await client.aclose()
            await http.aclose()

    asyncio.run(run())


def test_content_and_tool_calls_together_and_out_of_order_indexes():
    def handler(request: httpx.Request) -> httpx.Response:
        return sse_response(
            sse_body(
                chunk({"content": "Сейчас проверю. "}),
                chunk({"tool_calls": [{"index": 1, "id": "call_b", "function": {"name": "screenshot", "arguments": "{}"}}]}),
                chunk({"tool_calls": [{"index": 0, "id": "call_a", "function": {"name": "list_windows", "arguments": "{}"}}]}),
                chunk({"content": "Готово."}, finish_reason="tool_calls"),
            )
        )

    async def run():
        client, http = make_client(handler)
        try:
            deltas: list[str] = []

            async def on_content(text: str) -> None:
                deltas.append(text)

            response = await client.chat_stream([{"role": "user", "content": "x"}], on_content=on_content)
            assert response.content == "Сейчас проверю. Готово."
            assert deltas == ["Сейчас проверю. ", "Готово."]
            # порядок — по index, а не по приходу
            assert [c.id for c in response.tool_calls] == ["call_a", "call_b"]
        finally:
            await client.aclose()
            await http.aclose()

    asyncio.run(run())


def test_tool_call_id_only_first_chunk_wins():
    def handler(request: httpx.Request) -> httpx.Response:
        return sse_response(
            sse_body(
                chunk({"tool_calls": [{"index": 0, "id": "call_first", "function": {"name": "powershell", "arguments": "{"}}]}),
                chunk({"tool_calls": [{"index": 0, "id": "ignored_id", "function": {"arguments": '"command":"dir"}'}}]}),
                chunk({}, finish_reason="tool_calls"),
            )
        )

    async def run():
        client, http = make_client(handler)
        try:
            response = await client.chat_stream([{"role": "user", "content": "x"}])
            assert len(response.tool_calls) == 1
            call = response.tool_calls[0]
            assert call.id == "call_first"
            assert call.name == "powershell"
            assert call.arguments == '{"command":"dir"}'
        finally:
            await client.aclose()
            await http.aclose()

    asyncio.run(run())


# ---------------------------------------------------------------------------
# Ключ API и ошибки HTTP
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bad_key", ["", "   ", None])
def test_missing_api_key_raises_not_configured_without_network(bad_key):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return sse_response(sse_body(chunk({"content": "x"}, finish_reason="stop")))

    async def run():
        client, http = make_client(handler, api_key=bad_key)
        try:
            with pytest.raises(DeepSeekError) as excinfo:
                await client.chat_stream([{"role": "user", "content": "x"}])
            err = excinfo.value
            assert err.code == "ai_not_configured"
            assert "Ключ DeepSeek API не настроен" in err.message
            assert err.status_code is None
            assert calls == []
        finally:
            await client.aclose()
            await http.aclose()

    asyncio.run(run())


def test_http_401_invalid_api_key_and_key_redacted():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            json={"error": {"message": f"Authentication Fails, Your api key: {API_KEY} is invalid", "type": "authentication_error"}},
        )

    async def run():
        client, http = make_client(handler)
        try:
            with pytest.raises(DeepSeekError) as excinfo:
                await client.chat_stream([{"role": "user", "content": "x"}])
            err = excinfo.value
            assert err.code == "invalid_api_key"
            assert err.status_code == 401
            assert "Неверный ключ DeepSeek API" in err.message
            assert "Authentication Fails" in err.message
            assert API_KEY not in err.message
            assert API_KEY not in str(err)
            assert "***" in err.message
            assert "sk-test" not in err.message
        finally:
            await client.aclose()
            await http.aclose()

    asyncio.run(run())


def test_http_402_insufficient_balance():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(402, json={"error": {"message": "Insufficient Balance", "type": "unknown_error"}})

    async def run():
        client, http = make_client(handler)
        try:
            with pytest.raises(DeepSeekError) as excinfo:
                await client.chat_stream([{"role": "user", "content": "x"}])
            err = excinfo.value
            assert err.code == "insufficient_balance"
            assert err.status_code == 402
            assert "баланс" in err.message.lower()
        finally:
            await client.aclose()
            await http.aclose()

    asyncio.run(run())


def test_http_429_rate_limited():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": {"message": "Rate limit reached for requests"}})

    async def run():
        client, http = make_client(handler)
        try:
            with pytest.raises(DeepSeekError) as excinfo:
                await client.chat_stream([{"role": "user", "content": "x"}])
            err = excinfo.value
            assert err.code == "rate_limited"
            assert err.status_code == 429
            assert "Слишком много запросов" in err.message
        finally:
            await client.aclose()
            await http.aclose()

    asyncio.run(run())


@pytest.mark.parametrize("status", [500, 502, 503])
def test_http_5xx_upstream_unavailable(status):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text="<html>Bad gateway</html>", headers={"content-type": "text/html"})

    async def run():
        client, http = make_client(handler)
        try:
            with pytest.raises(DeepSeekError) as excinfo:
                await client.chat_stream([{"role": "user", "content": "x"}])
            err = excinfo.value
            assert err.code == "upstream_unavailable"
            assert err.status_code == status
            assert "временно недоступен" in err.message
        finally:
            await client.aclose()
            await http.aclose()

    asyncio.run(run())


def test_http_400_plain_text_api_error_with_short_detail():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, text="invalid request: model not found\nsecond line")

    async def run():
        client, http = make_client(handler)
        try:
            with pytest.raises(DeepSeekError) as excinfo:
                await client.chat_stream([{"role": "user", "content": "x"}])
            err = excinfo.value
            assert err.code == "api_error"
            assert err.status_code == 400
            assert "HTTP 400" in err.message
            assert "invalid request: model not found second line" in err.message
        finally:
            await client.aclose()
            await http.aclose()

    asyncio.run(run())


def test_long_upstream_detail_is_truncated():
    detail = "x" * 5000

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"message": detail}})

    async def run():
        client, http = make_client(handler)
        try:
            with pytest.raises(DeepSeekError) as excinfo:
                await client.chat_stream([{"role": "user", "content": "x"}])
            err = excinfo.value
            assert "…" in err.message
            assert len(err.message) < 700
            assert detail not in err.message
        finally:
            await client.aclose()
            await http.aclose()

    asyncio.run(run())


# ---------------------------------------------------------------------------
# Ошибки содержимого потока
# ---------------------------------------------------------------------------

def test_malformed_sse_json_raises_bad_response():
    def handler(request: httpx.Request) -> httpx.Response:
        return sse_response(b"data: {not-json}\n\ndata: [DONE]\n\n")

    async def run():
        client, http = make_client(handler)
        try:
            with pytest.raises(DeepSeekError) as excinfo:
                await client.chat_stream([{"role": "user", "content": "x"}])
            err = excinfo.value
            assert err.code == "bad_response"
            assert err.status_code is None
            assert "Некорректный ответ DeepSeek API" in err.message
        finally:
            await client.aclose()
            await http.aclose()

    asyncio.run(run())


def test_non_sse_200_body_raises_bad_response():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>proxy error page</html>", headers={"content-type": "text/html"})

    async def run():
        client, http = make_client(handler)
        try:
            with pytest.raises(DeepSeekError) as excinfo:
                await client.chat_stream([{"role": "user", "content": "x"}])
            assert excinfo.value.code == "bad_response"
        finally:
            await client.aclose()
            await http.aclose()

    asyncio.run(run())


def test_sse_error_chunk_maps_rate_limit():
    def handler(request: httpx.Request) -> httpx.Response:
        return sse_response(
            b'data: {"error": {"message": "Rate limit reached", "type": "rate_limit_error"}}\n\n'
        )

    async def run():
        client, http = make_client(handler)
        try:
            with pytest.raises(DeepSeekError) as excinfo:
                await client.chat_stream([{"role": "user", "content": "x"}])
            err = excinfo.value
            assert err.code == "rate_limited"
            assert "Rate limit reached" in err.message
        finally:
            await client.aclose()
            await http.aclose()

    asyncio.run(run())


def test_sse_error_chunk_unknown_maps_api_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return sse_response(b'data: {"error": {"message": "something odd happened", "type": "weird"}}\n\n')

    async def run():
        client, http = make_client(handler)
        try:
            with pytest.raises(DeepSeekError) as excinfo:
                await client.chat_stream([{"role": "user", "content": "x"}])
            err = excinfo.value
            assert err.code == "api_error"
            assert "something odd happened" in err.message
        finally:
            await client.aclose()
            await http.aclose()

    asyncio.run(run())


def test_sse_error_chunk_redacts_key():
    def handler(request: httpx.Request) -> httpx.Response:
        payload = {"error": {"message": f"bad key {API_KEY} rejected"}}
        return sse_response(("data: " + json.dumps(payload) + "\n\n").encode("utf-8"))

    async def run():
        client, http = make_client(handler)
        try:
            with pytest.raises(DeepSeekError) as excinfo:
                await client.chat_stream([{"role": "user", "content": "x"}])
            err = excinfo.value
            assert API_KEY not in err.message
            assert "***" in err.message
        finally:
            await client.aclose()
            await http.aclose()

    asyncio.run(run())


# ---------------------------------------------------------------------------
# Сетевые ошибки
# ---------------------------------------------------------------------------

def test_network_error_maps_to_network_error_code():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    async def run():
        client, http = make_client(handler)
        try:
            with pytest.raises(DeepSeekError) as excinfo:
                await client.chat_stream([{"role": "user", "content": "x"}])
            err = excinfo.value
            assert err.code == "network_error"
            assert "Не удалось подключиться к DeepSeek API" in err.message
            assert API_KEY not in err.message
        finally:
            await client.aclose()
            await http.aclose()

    asyncio.run(run())


def test_timeout_maps_to_timeout_code():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    async def run():
        client, http = make_client(handler)
        try:
            with pytest.raises(DeepSeekError) as excinfo:
                await client.chat_stream([{"role": "user", "content": "x"}])
            err = excinfo.value
            assert err.code == "timeout"
            assert "не ответил вовремя" in err.message
        finally:
            await client.aclose()
            await http.aclose()

    asyncio.run(run())


# ---------------------------------------------------------------------------
# Отмена
# ---------------------------------------------------------------------------

def test_cancel_preset_raises_without_network_call():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return sse_response(sse_body(chunk({"content": "x"}, finish_reason="stop")))

    async def run():
        client, http = make_client(handler)
        try:
            cancel = asyncio.Event()
            cancel.set()
            with pytest.raises(DeepSeekCancelled):
                await client.chat_stream([{"role": "user", "content": "x"}], cancel_event=cancel)
            assert calls == []
        finally:
            await client.aclose()
            await http.aclose()

    asyncio.run(run())


def test_cancel_set_by_on_content_stops_stream():
    def handler(request: httpx.Request) -> httpx.Response:
        return sse_response(
            sse_body(
                chunk({"content": "раз"}),
                chunk({"content": "два"}),
                chunk({"content": "три"}, finish_reason="stop"),
            )
        )

    async def run():
        client, http = make_client(handler)
        try:
            cancel = asyncio.Event()
            deltas: list[str] = []

            async def on_content(text: str) -> None:
                deltas.append(text)
                cancel.set()

            with pytest.raises(DeepSeekCancelled):
                await client.chat_stream([{"role": "user", "content": "x"}], on_content=on_content, cancel_event=cancel)
            assert deltas == ["раз"]
        finally:
            await client.aclose()
            await http.aclose()

    asyncio.run(run())


def test_cancel_set_on_last_content_chunk_still_raises():
    def handler(request: httpx.Request) -> httpx.Response:
        return sse_response(sse_body(chunk({"content": "ответ"}, finish_reason="stop")))

    async def run():
        client, http = make_client(handler)
        try:
            cancel = asyncio.Event()

            async def on_content(text: str) -> None:
                cancel.set()

            with pytest.raises(DeepSeekCancelled):
                await client.chat_stream([{"role": "user", "content": "x"}], on_content=on_content, cancel_event=cancel)
        finally:
            await client.aclose()
            await http.aclose()

    asyncio.run(run())


# ---------------------------------------------------------------------------
# aclose
# ---------------------------------------------------------------------------

def test_aclose_does_not_close_injected_http_client():
    def handler(request: httpx.Request) -> httpx.Response:
        return sse_response(sse_body(chunk({"content": "ok"}, finish_reason="stop")))

    async def run():
        client, http = make_client(handler)
        await client.aclose()
        await client.aclose()  # идемпотентно
        assert http.is_closed is False
        await http.aclose()

    asyncio.run(run())


def test_aclose_closes_internally_owned_client():
    async def run():
        client = DeepSeekClient(API_KEY)
        inner = client._client
        await client.aclose()
        assert inner.is_closed is True
        await client.aclose()  # повторный вызов безопасен

    asyncio.run(run())


def test_stream_does_not_log_messages_or_key(caplog):
    def handler(request: httpx.Request) -> httpx.Response:
        return sse_response(
            sse_body(
                chunk({"content": "секретный ответ"}, finish_reason="stop"),
            )
        )

    async def run():
        client, http = make_client(handler)
        try:
            await client.chat_stream([{"role": "user", "content": "секретный вопрос"}])
        finally:
            await client.aclose()
            await http.aclose()

    with caplog.at_level("DEBUG"):
        asyncio.run(run())
    joined = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "секретный" not in joined
    assert API_KEY not in joined
