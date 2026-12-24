"""Тесты AI-оркестратора (orchestrator.py): события протокола §5.6, подтверждения,
отмена, персистентность. DeepSeek и SystemTools подменены фейками, сети нет."""

from __future__ import annotations

import asyncio
import base64
import copy
import json
import platform
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from exity_agent.deepseek import DeepSeekCancelled, DeepSeekError, LLMResponse, ToolCall
from exity_agent.orchestrator import (
    SYSTEM_PROMPT,
    AIOrchestrator,
    ChatStore,
    build_system_prompt,
    trim_llm_history,
)
from exity_agent.tool_executor import TOOL_SCHEMAS


# ---------------------------------------------------------------------------
# Заглушки
# ---------------------------------------------------------------------------


class FakeResult:
    def __init__(self, ok=True, exit_code=0, stdout="", stderr="", timed_out=False):
        self.ok = ok
        self.exit_code = exit_code
        self.stdout = stdout
        self.stderr = stderr
        self.timed_out = timed_out

    def combined(self, limit=12000):
        text = self.stdout.rstrip() if self.stdout else ""
        err = self.stderr.rstrip() if self.stderr else ""
        if err:
            text = f"{text}\n{err}" if text else err
        return text[:limit]


class FakeTools:
    def __init__(self, log=None):
        self.calls = []
        self.log = log if log is not None else []
        self.powershell_result = FakeResult(stdout="removed")
        self.powershell_gate: asyncio.Event | None = None
        self.windows_result = FakeResult(stdout="Блокнот\nChrome")
        self.screenshot_result = SimpleNamespace(
            ok=True, path=r"C:\shots\ai.jpg", data=b"\xff\xd8\xff\xe0", width=640, height=480, error=""
        )

    async def powershell(self, command, cwd, timeout_seconds=60.0):
        self.calls.append(("powershell", command, cwd, timeout_seconds))
        self.log.append(("tools.powershell", command))
        if self.powershell_gate is not None:
            await self.powershell_gate.wait()
        return self.powershell_result

    async def list_windows(self):
        self.calls.append(("list_windows",))
        self.log.append(("tools.list_windows",))
        return self.windows_result

    def screenshot(self, prefix="screen"):
        self.calls.append(("screenshot", prefix))
        self.log.append(("tools.screenshot", prefix))
        return self.screenshot_result


class FakeClient:
    """Сценарный DeepSeek-клиент: script[i] — LLMResponse | Exception | async callable."""

    def __init__(self, script=None, chunks=None, log=None):
        self.script = list(script) if script is not None else [LLMResponse(content="ok")]
        self.chunks = list(chunks) if chunks is not None else []
        self.calls: list[dict] = []
        self.aclosed = 0
        self.log = log if log is not None else []

    async def chat_stream(self, messages, tools=None, on_content=None, cancel_event=None):
        index = len(self.calls)
        self.calls.append({"messages": copy.deepcopy(messages), "tools": tools, "cancel_event": cancel_event})
        self.log.append(("llm_call", index))
        item = self.script[index] if index < len(self.script) else self.script[-1]
        if isinstance(item, BaseException):
            raise item
        if callable(item) and not isinstance(item, LLMResponse):
            return await item(self, messages, on_content, cancel_event)
        response: LLMResponse = item
        chunks = self.chunks[index] if index < len(self.chunks) else ([response.content] if response.content else [])
        for chunk in chunks:
            if on_content is not None:
                await on_content(chunk)
            if cancel_event is not None and cancel_event.is_set():
                raise DeepSeekCancelled()
        return response

    async def aclose(self):
        self.aclosed += 1


class Harness:
    def __init__(
        self,
        tmp_path: Path,
        *,
        script=None,
        chunks=None,
        settings=None,
        approval=True,
        tools=None,
        client=None,
        max_tool_rounds=12,
        max_display_messages=100,
        data_dir=None,
        workspace=None,
        workspace_provider=None,
    ):
        self.tmp_path = tmp_path
        self.data_dir = Path(data_dir) if data_dir else tmp_path / "data"
        self.workspace = Path(workspace) if workspace else tmp_path / "ws"
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.events: list[dict] = []
        self.log: list = []
        self.approval_requests: list[dict] = []
        self.approval = approval
        self.tools = tools if tools is not None else FakeTools(self.log)
        self.settings = {
            "api_key": "sk-test-key",
            "model": "deepseek-chat",
            "base_url": "https://api.deepseek.com",
            "workspace_dir": str(self.workspace),
        }
        if settings:
            self.settings.update(settings)
        self.client = client if client is not None else FakeClient(script=script, chunks=chunks, log=self.log)
        self.factory_calls: list[dict] = []
        self.max_tool_rounds = max_tool_rounds
        self.max_display_messages = max_display_messages
        self.orch = self.make_orchestrator()

    def make_orchestrator(self, **overrides) -> AIOrchestrator:
        params = dict(
            data_dir=self.data_dir,
            emit=self._emit,
            request_approval=self._approval,
            tools=self.tools,
            get_settings=lambda: dict(self.settings),
            client_factory=self._factory,
            max_tool_rounds=self.max_tool_rounds,
            max_display_messages=self.max_display_messages,
        )
        params.update(overrides)
        return AIOrchestrator(**params)

    async def _emit(self, event: dict) -> None:
        self.events.append(copy.deepcopy(event))

    async def _approval(self, request: dict) -> bool:
        self.approval_requests.append(request)
        self.log.append(("approval", request.get("tool")))
        result = self.approval(request) if callable(self.approval) else self.approval
        if asyncio.iscoroutine(result):
            result = await result
        return bool(result)

    def _factory(self, **kwargs):
        self.factory_calls.append(dict(kwargs))
        return self.client

    # -- удобные выборки ---------------------------------------------------

    def types(self) -> list[str]:
        return [e["t"] for e in self.events]

    def of(self, event_type: str) -> list[dict]:
        return [e for e in self.events if e["t"] == event_type]

    def chat_json(self) -> dict:
        return json.loads((self.data_dir / "chat.json").read_text(encoding="utf-8"))


async def wait_idle(orch: AIOrchestrator, timeout: float = 5.0) -> None:
    async def _loop():
        while orch.busy:
            await asyncio.sleep(0.005)

    await asyncio.wait_for(_loop(), timeout=timeout)


async def wait_for(predicate, timeout: float = 2.0) -> None:
    async def _loop():
        while not predicate():
            await asyncio.sleep(0.005)

    await asyncio.wait_for(_loop(), timeout=timeout)


def statuses(events: list[dict]) -> list[tuple]:
    return [(e["phase"], e.get("label")) for e in events]


# ---------------------------------------------------------------------------
# Системный промпт
# ---------------------------------------------------------------------------

def test_system_prompt_is_russian_template_with_rules():
    text = SYSTEM_PROMPT
    for placeholder in ("now", "os", "workspace_dir", "data_dir"):
        assert "{" + placeholder + "}" in text, placeholder
    assert "EXITY AI" in text
    for rule in (
        "инструмент",
        "подтверждени",
        "Служебная папка агента",
        "не пытайся обойти отказ",
        "127.0.0.1:8790",
        "fetch_url",
        "write_file",
        "edit_file",
        "screenshot",
        "Формат финального ответа",
    ):
        assert rule in text, rule


def test_build_system_prompt_injects_runtime_context(tmp_path: Path):
    ws = str(tmp_path / "ws")
    dd = str(tmp_path / "data")
    prompt = build_system_prompt(ws, dd)
    assert ws in prompt and dd in prompt
    assert platform.platform() in prompt
    assert str(datetime.now().astimezone().year) in prompt
    assert "{now}" not in prompt and "{os}" not in prompt
    assert "{workspace_dir}" not in prompt and "{data_dir}" not in prompt
    assert "EXITY AI" in prompt


# ---------------------------------------------------------------------------
# Ненастроенный DeepSeek и валидация запроса
# ---------------------------------------------------------------------------

def test_not_configured_flow(tmp_path: Path):
    async def run():
        h = Harness(tmp_path, settings={"api_key": ""})
        await h.orch.start_chat("req-1", "  Привет, EXITY!  ")
        # запрос не запускается: busy сбрасывается сразу
        assert h.orch.busy is False
        await wait_idle(h.orch)

        assert h.types() == ["chat_message", "ai_error", "ai_done"]
        user_event = h.of("chat_message")[0]
        assert user_event["requestId"] == "req-1"
        msg = user_event["message"]
        assert msg["role"] == "user" and msg["content"] == "Привет, EXITY!"
        assert msg["id"].startswith("m_") and len(msg["id"]) > 10
        assert isinstance(msg["ts"], int) and msg["ts"] > 1_600_000_000_000

        err = h.of("ai_error")[0]
        assert err["requestId"] == "req-1"
        assert err["code"] == "ai_not_configured"
        assert "Ключ DeepSeek API не настроен" in err["message"]
        done = h.of("ai_done")[0]
        assert done["requestId"] == "req-1" and done["ok"] is False
        assert "cancelled" not in done

        # Отображаемая история сохраняет сообщение пользователя, история LLM — нет.
        hist = h.orch.history()
        assert [m["role"] for m in hist] == ["user"]
        assert hist[0]["content"] == "Привет, EXITY!"
        data = h.chat_json()
        assert [m["role"] for m in data["display"]] == ["user"]
        assert data["llm"] == []
        # клиент DeepSeek даже не создавался
        assert h.factory_calls == []
        assert h.client.calls == []
        assert h.client.aclosed == 0

        # персистентность: новый экземпляр видит сообщение пользователя
        h2 = Harness(tmp_path, data_dir=h.data_dir, workspace=h.workspace)
        assert [m["content"] for m in h2.orch.history()] == ["Привет, EXITY!"]

    asyncio.run(run())


def test_not_configured_for_whitespace_api_key(tmp_path: Path):
    async def run():
        h = Harness(tmp_path, settings={"api_key": "   "})
        await h.orch.start_chat("r1", "текст")
        assert h.of("ai_error")[0]["code"] == "ai_not_configured"
        assert h.of("ai_done")[0]["ok"] is False
        assert h.client.calls == []

    asyncio.run(run())


def test_empty_text_and_bad_request_id_rejected(tmp_path: Path):
    async def run():
        h = Harness(tmp_path)
        await h.orch.start_chat("r-empty", "   ")
        assert h.types() == ["ai_error", "ai_done"]
        assert h.of("ai_error")[0]["code"] == "bad_request"
        assert h.of("ai_done")[0]["ok"] is False and h.of("ai_done")[0]["requestId"] == "r-empty"

        await h.orch.start_chat("", "привет")
        await h.orch.start_chat("x" * 65, "привет")
        assert h.orch.history() == []
        assert not (h.data_dir / "chat.json").exists()
        assert h.client.calls == []
        assert h.orch.busy is False

        await h.orch.start_chat("r-ok", "нормальный текст")
        await wait_idle(h.orch)
        assert len(h.orch.history()) == 2

    asyncio.run(run())


def test_long_text_is_trimmed_to_8000_and_stripped(tmp_path: Path):
    async def run():
        h = Harness(tmp_path, script=[LLMResponse(content="ok")])
        await h.orch.start_chat("r1", "  hello  ")
        await wait_idle(h.orch)
        await h.orch.start_chat("r2", "x" * 8500)
        await wait_idle(h.orch)
        users = [m for m in h.orch.history() if m["role"] == "user"]
        assert users[0]["content"] == "hello"
        assert len(users[1]["content"]) == 8000

    asyncio.run(run())


# ---------------------------------------------------------------------------
# Простой ответ со стримингом
# ---------------------------------------------------------------------------

def test_simple_streaming_answer_and_persistence(tmp_path: Path):
    async def run():
        h = Harness(
            tmp_path,
            script=[LLMResponse(content="Привет, мир!", finish_reason="stop")],
            chunks=[["Привет", ", ", "мир!"]],
        )
        await h.orch.start_chat("req-1", "  Привет!  ")
        assert h.orch.busy is True  # запрос выполняется в фоне
        await wait_idle(h.orch)
        assert h.orch.busy is False

        assert h.types() == [
            "chat_message",       # эхо пользователя
            "ai_status",          # thinking
            "ai_delta", "ai_delta", "ai_delta",
            "ai_status",          # finalizing
            "chat_message",       # финальный ответ
            "ai_done",
        ]
        status_events = h.of("ai_status")
        assert status_events[0]["phase"] == "thinking"
        assert status_events[-1]["phase"] == "finalizing"
        assert all(e["requestId"] == "req-1" for e in h.events)
        assert [e["text"] for e in h.of("ai_delta")] == ["Привет", ", ", "мир!"]

        user_event, assistant_event = h.of("chat_message")
        assert user_event["message"]["role"] == "user"
        assert user_event["message"]["content"] == "Привет!"
        assistant_msg = assistant_event["message"]
        assert assistant_msg["role"] == "assistant"
        assert assistant_msg["content"] == "Привет, мир!"
        assert assistant_msg["id"].startswith("m_") and assistant_msg["id"] != user_event["message"]["id"]
        assert not assistant_msg.get("tools")
        assert isinstance(assistant_msg["ts"], int)

        done = h.of("ai_done")[0]
        assert done == {"t": "ai_done", "requestId": "req-1", "ok": True}

        # фабрика получила настройки
        assert h.factory_calls == [
            {"api_key": "sk-test-key", "base_url": "https://api.deepseek.com", "model": "deepseek-chat"}
        ]
        assert h.client.aclosed == 1

        # запрос к LLM: system + user, инструменты и cancel_event переданы
        call = h.client.calls[0]
        assert call["tools"] is TOOL_SCHEMAS
        assert isinstance(call["cancel_event"], asyncio.Event)
        msgs = call["messages"]
        assert msgs[0]["role"] == "system"
        system_text = msgs[0]["content"]
        assert str(h.workspace.resolve()) in system_text
        assert str(h.data_dir.resolve()) in system_text
        assert "EXITY AI" in system_text
        assert msgs[1:] == [{"role": "user", "content": "Привет!"}]
        assert h.approval_requests == []
        assert h.tools.calls == []

        # персистентность
        assert [m["role"] for m in h.orch.history()] == ["user", "assistant"]
        data = h.chat_json()
        assert [m["content"] for m in data["display"]] == ["Привет!", "Привет, мир!"]
        assert data["llm"] == [
            {"role": "user", "content": "Привет!"},
            {"role": "assistant", "content": "Привет, мир!"},
        ]
        # временных файлов не осталось
        assert [p.name for p in h.data_dir.iterdir()] == ["chat.json"]

    asyncio.run(run())


def test_empty_assistant_content_falls_back_to_gotovo(tmp_path: Path):
    async def run():
        h = Harness(tmp_path, script=[LLMResponse(content="   ")])
        await h.orch.start_chat("r1", "сделай что-нибудь")
        await wait_idle(h.orch)
        assistant = h.of("chat_message")[1]["message"]
        assert assistant["content"] == "Готово."
        data = h.chat_json()
        assert data["llm"][-1] == {"role": "assistant", "content": "   "}

    asyncio.run(run())


def test_second_request_uses_persisted_llm_history(tmp_path: Path):
    async def run():
        h1 = Harness(tmp_path, script=[LLMResponse(content="первый ответ")])
        await h1.orch.start_chat("r1", "первый вопрос")
        await wait_idle(h1.orch)

        h2 = Harness(tmp_path, data_dir=h1.data_dir, workspace=h1.workspace, script=[LLMResponse(content="второй ответ")])
        assert [m["content"] for m in h2.orch.history()] == ["первый вопрос", "первый ответ"]
        await h2.orch.start_chat("r2", "второй вопрос")
        await wait_idle(h2.orch)
        msgs = h2.client.calls[0]["messages"]
        assert msgs[0]["role"] == "system"
        assert msgs[1:] == [
            {"role": "user", "content": "первый вопрос"},
            {"role": "assistant", "content": "первый ответ"},
            {"role": "user", "content": "второй вопрос"},
        ]
        data = h2.chat_json()
        assert len(data["llm"]) == 4
        assert [m["content"] for m in data["display"]] == ["первый вопрос", "первый ответ", "второй вопрос", "второй ответ"]

    asyncio.run(run())


# ---------------------------------------------------------------------------
# Инструменты: подтверждение, отказ, блокировка
# ---------------------------------------------------------------------------

def test_tool_call_with_approval_then_final_answer(tmp_path: Path):
    command = "Remove-Item C:\\temp\\x.txt -Force"

    async def run():
        h = Harness(
            tmp_path,
            script=[
                LLMResponse(content="", tool_calls=[ToolCall(id="call_1", name="powershell", arguments=json.dumps({"command": command}))]),
                LLMResponse(content="Файл удалён."),
            ],
            chunks=[[], ["Файл ", "удалён."]],
            approval=True,
        )
        h.tools.powershell_result = FakeResult(stdout="removed")
        await h.orch.start_chat("req-7", "удали x.txt")
        await wait_idle(h.orch)

        assert h.types() == [
            "chat_message",     # пользователь
            "ai_status",        # thinking
            "ai_tool_start",
            "ai_status",        # tool: <label>: <summary>
            "ai_status",        # approval
            "ai_status",        # tool: подтверждено
            "ai_tool_end",
            "ai_status",        # thinking (раунд 2)
            "ai_delta", "ai_delta",
            "ai_status",        # finalizing
            "chat_message",     # ответ ассистента
            "ai_done",
        ]
        assert all(e.get("requestId") == "req-7" for e in h.events)

        start = h.of("ai_tool_start")[0]
        assert start == {
            "t": "ai_tool_start",
            "requestId": "req-7",
            "callId": "call_1",
            "tool": "powershell",
            "label": "Команда PowerShell",
            "summary": command,
        }
        status = statuses(h.of("ai_status"))
        assert status == [
            ("thinking", None),
            ("tool", f"Команда PowerShell: {command}"),
            ("approval", "Ожидает подтверждения владельца…"),
            ("tool", "Подтверждено, действие выполняется…"),
            ("thinking", None),
            ("finalizing", None),
        ]
        end = h.of("ai_tool_end")[0]
        assert end["t"] == "ai_tool_end"
        assert end["requestId"] == "req-7" and end["callId"] == "call_1"
        assert end["tool"] == "powershell" and end["label"] == "Команда PowerShell"
        assert end["summary"] == command
        assert end["status"] == "done"
        assert end["detail"] == "removed"

        # подтверждение запрашивалось один раз и с правильными полями
        assert len(h.approval_requests) == 1
        req = h.approval_requests[0]
        assert req["kind"] == "tool" and req["tool"] == "powershell" and req["risk"] == "high"
        assert command in req["detail"]
        assert h.tools.calls == [("powershell", command, str(h.workspace.resolve()), 60.0)]

        # второй запрос к LLM: system, user, assistant(tool_calls), tool-результат
        msgs2 = h.client.calls[1]["messages"]
        assert [m["role"] for m in msgs2] == ["system", "user", "assistant", "tool"]
        assert msgs2[1] == {"role": "user", "content": "удали x.txt"}
        assert msgs2[2] == {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "call_1", "type": "function", "function": {"name": "powershell", "arguments": json.dumps({"command": command})}}
            ],
        }
        assert msgs2[3]["role"] == "tool" and msgs2[3]["tool_call_id"] == "call_1"
        assert msgs2[3]["content"].startswith("exit_code: 0")
        assert "removed" in msgs2[3]["content"]

        # финальное сообщение с tools-сводкой
        assistant = h.of("chat_message")[1]["message"]
        assert assistant["content"] == "Файл удалён."
        assert assistant["tools"] == [
            {"callId": "call_1", "tool": "powershell", "label": "Команда PowerShell", "summary": command, "status": "done"}
        ]
        assert h.of("ai_done") == [{"t": "ai_done", "requestId": "req-7", "ok": True}]

        # история LLM: user → assistant(tool_calls) → tool → assistant
        llm = h.chat_json()["llm"]
        assert [m["role"] for m in llm] == ["user", "assistant", "tool", "assistant"]
        assert llm[1]["tool_calls"][0]["id"] == "call_1"
        assert llm[2]["tool_call_id"] == "call_1"
        assert llm[3]["content"] == "Файл удалён."
        assert [m["role"] for m in h.orch.history()] == ["user", "assistant"]
        assert h.client.aclosed == 1

    asyncio.run(run())


def test_screenshot_tool_emits_ai_screenshot_and_no_approval(tmp_path: Path):
    async def run():
        h = Harness(
            tmp_path,
            script=[
                LLMResponse(content="", tool_calls=[ToolCall(id="call_shot", name="screenshot", arguments="")]),
                LLMResponse(content="Скриншот приложен."),
            ],
            approval=False,  # если бы спросили — получили бы отказ
        )
        await h.orch.start_chat("r1", "покажи экран")
        await wait_idle(h.orch)

        assert h.approval_requests == []
        assert h.tools.calls == [("screenshot", "ai")]
        shots = h.of("ai_screenshot")
        assert len(shots) == 1
        shot = shots[0]
        assert shot["t"] == "ai_screenshot"
        assert shot["requestId"] == "r1" and shot["callId"] == "call_shot"
        assert shot["mime"] == "image/jpeg"
        assert shot["width"] == 640 and shot["height"] == 480
        assert base64.b64decode(shot["data"]) == b"\xff\xd8\xff\xe0"
        # порядок: tool_start → screenshot → tool_end
        assert h.types().index("ai_tool_start") < h.types().index("ai_screenshot") < h.types().index("ai_tool_end")
        assert not any(e["phase"] == "approval" for e in h.of("ai_status"))

        start = h.of("ai_tool_start")[0]
        assert start["tool"] == "screenshot" and start["label"] == "Скриншот" and start["summary"] == "Снимок экрана"
        end = h.of("ai_tool_end")[0]
        assert end["status"] == "done"
        assert end["summary"] == "Снимок экрана 640x480"
        assert end["detail"] == r"C:\shots\ai.jpg"

        assistant = h.of("chat_message")[1]["message"]
        assert assistant["tools"] == [
            {"callId": "call_shot", "tool": "screenshot", "label": "Скриншот", "summary": "Снимок экрана 640x480", "status": "done"}
        ]
        # модель получила описание скриншота как tool-сообщение (последнее в запросе)
        tool_msg = h.client.calls[1]["messages"][-1]
        assert tool_msg["role"] == "tool" and tool_msg["tool_call_id"] == "call_shot"
        assert "Скриншот сохранён" in tool_msg["content"]

    asyncio.run(run())


def test_denied_approval_flow(tmp_path: Path):
    command = "Remove-Item C:\\temp\\x.txt"

    async def run():
        h = Harness(
            tmp_path,
            script=[
                LLMResponse(content="", tool_calls=[ToolCall(id="call_deny", name="powershell", arguments=json.dumps({"command": command}))]),
                LLMResponse(content="Не удалось: владелец отклонил удаление."),
            ],
            approval=False,
        )
        await h.orch.start_chat("r1", "удали файл")
        await wait_idle(h.orch)

        assert len(h.approval_requests) == 1
        assert h.tools.calls == []
        end = h.of("ai_tool_end")[0]
        assert end["status"] == "denied"
        assert end["summary"] == "Отклонено владельцем"
        assert end["detail"] == command

        # модель получила инструкцию не обходить отказ
        tool_msgs = [m for m in h.client.calls[1]["messages"] if m["role"] == "tool"]
        assert tool_msgs[-1]["tool_call_id"] == "call_deny"
        assert tool_msgs[-1]["content"] == "Действие отклонено владельцем. Не пытайся обойти отказ."

        assistant = h.of("chat_message")[1]["message"]
        assert assistant["content"] == "Не удалось: владелец отклонил удаление."
        assert assistant["tools"] == [
            {"callId": "call_deny", "tool": "powershell", "label": "Команда PowerShell", "summary": "Отклонено владельцем", "status": "denied"}
        ]
        assert h.of("ai_done")[0]["ok"] is True
        # отображаемая история: вопрос и финальный ответ
        assert [m["role"] for m in h.orch.history()] == ["user", "assistant"]
        # llm-история запоминает отказ, чтобы модель не повторяла попытку
        llm = h.chat_json()["llm"]
        assert [m["role"] for m in llm] == ["user", "assistant", "tool", "assistant"]
        assert llm[2]["tool_call_id"] == "call_deny"
        assert llm[2]["content"] == "Действие отклонено владельцем. Не пытайся обойти отказ."
        assert llm[3]["content"] == "Не удалось: владелец отклонил удаление."

    asyncio.run(run())


def test_policy_blocked_tool_flow(tmp_path: Path):
    async def run():
        h = Harness(tmp_path, script=[LLMResponse(content="ok")])
        secret = h.data_dir / "config.json"
        secret.write_text("{}", encoding="utf-8")
        h.client.script = [
            LLMResponse(content="", tool_calls=[ToolCall(id="c1", name="powershell", arguments=json.dumps({"command": f"Get-Content '{secret}'"}))]),
            LLMResponse(content="Доступ запрещён политикой."),
        ]
        await h.orch.start_chat("r1", "прочитай config.json")
        await wait_idle(h.orch)
        # подтверждение не запрашивалось, инструмент не вызывался
        assert h.approval_requests == []
        assert h.tools.calls == []
        end = h.of("ai_tool_end")[0]
        assert end["status"] == "denied"
        assert end["summary"] == "Запрещено политикой безопасности"
        tool_msg = [m for m in h.client.calls[1]["messages"] if m["role"] == "tool"][-1]
        assert tool_msg["content"].startswith("Действие запрещено политикой безопасности: ")
        assistant = h.of("chat_message")[1]["message"]
        assert assistant["tools"][0]["status"] == "denied"
        assert assistant["tools"][0]["summary"] == "Запрещено политикой безопасности"

    asyncio.run(run())


# ---------------------------------------------------------------------------
# Некорректные аргументы и неизвестный инструмент
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bad_arguments", ["{not json", "[1, 2, 3]", '"just a string"', "42"])
def test_malformed_tool_arguments_are_reported_without_execution(tmp_path: Path, bad_arguments: str):
    async def run():
        h = Harness(
            tmp_path,
            script=[
                LLMResponse(content="", tool_calls=[ToolCall(id="call_bad", name="powershell", arguments=bad_arguments)]),
                LLMResponse(content="Исправил аргументы."),
            ],
        )
        await h.orch.start_chat("r1", "сделай")
        await wait_idle(h.orch)

        assert h.tools.calls == []
        assert h.approval_requests == []
        start = h.of("ai_tool_start")[0]
        assert start["callId"] == "call_bad" and start["tool"] == "powershell"
        assert start["label"] == "Команда PowerShell"
        assert start["summary"] == "Некорректные аргументы"
        end = h.of("ai_tool_end")[0]
        assert end["status"] == "error"
        assert end["summary"] == "Некорректные аргументы"
        assert "JSON" in end["detail"]
        assert not any(s["phase"] == "approval" for s in h.of("ai_status"))
        tool_msg = [m for m in h.client.calls[1]["messages"] if m["role"] == "tool"][-1]
        assert tool_msg["tool_call_id"] == "call_bad"
        assert "Некорректные аргументы" in tool_msg["content"]
        assistant = h.of("chat_message")[1]["message"]
        assert assistant["content"] == "Исправил аргументы."
        assert assistant["tools"][0]["status"] == "error"
        assert h.of("ai_done")[0]["ok"] is True

    asyncio.run(run())


def test_unknown_tool_reports_error_and_model_can_continue(tmp_path: Path):
    async def run():
        h = Harness(
            tmp_path,
            script=[
                LLMResponse(content="", tool_calls=[ToolCall(id="call_x", name="format_disk", arguments='{"drive": "C:"}')]),
                LLMResponse(content="Такого инструмента нет, использую доступные."),
            ],
        )
        await h.orch.start_chat("r1", "отформатируй диск")
        await wait_idle(h.orch)

        assert h.approval_requests == []
        assert h.tools.calls == []
        start = h.of("ai_tool_start")[0]
        assert start["tool"] == "format_disk" and start["label"] == "format_disk"
        end = h.of("ai_tool_end")[0]
        assert end["status"] == "error"
        assert end["summary"].startswith("Неизвестный инструмент: format_disk")
        tool_msg = [m for m in h.client.calls[1]["messages"] if m["role"] == "tool"][-1]
        assert "Неизвестный инструмент: format_disk" in tool_msg["content"]
        assistant = h.of("chat_message")[1]["message"]
        assert assistant["tools"][0]["status"] == "error"
        assert h.of("ai_done")[0]["ok"] is True

    asyncio.run(run())


# ---------------------------------------------------------------------------
# Лимит раундов, ошибки DeepSeek, внутренние ошибки
# ---------------------------------------------------------------------------

def test_max_tool_rounds_limit_rolls_back(tmp_path: Path):
    async def run():
        h = Harness(
            tmp_path,
            script=[LLMResponse(content="", tool_calls=[ToolCall(id="c1", name="list_windows", arguments="{}")])],
            max_tool_rounds=2,
        )
        await h.orch.start_chat("r1", "крутись")
        await wait_idle(h.orch)

        assert len(h.client.calls) == 2
        assert len(h.of("ai_tool_start")) == 2 and len(h.of("ai_tool_end")) == 2
        assert len(h.of("chat_message")) == 1  # только сообщение пользователя
        err = h.of("ai_error")[0]
        assert err["code"] == "max_rounds"
        assert "2" in err["message"] and "лимит" in err["message"].lower()
        assert h.of("ai_done") == [{"t": "ai_done", "requestId": "r1", "ok": False}]
        assert [m["role"] for m in h.orch.history()] == ["user"]
        assert h.chat_json()["llm"] == []
        assert h.chat_json()["display"][0]["content"] == "крутись"
        assert h.orch.busy is False
        assert h.client.aclosed == 1

    asyncio.run(run())


def test_deepseek_error_flow_and_recovery(tmp_path: Path):
    async def run():
        h = Harness(
            tmp_path,
            script=[
                DeepSeekError("rate_limited", "Слишком много запросов к DeepSeek API. Подождите немного и повторите.", 429),
                LLMResponse(content="Второй ответ"),
            ],
        )
        await h.orch.start_chat("r1", "первый")
        await wait_idle(h.orch)
        assert h.types() == ["chat_message", "ai_status", "ai_error", "ai_done"]
        err = h.of("ai_error")[0]
        assert err["code"] == "rate_limited" and err["requestId"] == "r1"
        assert err["message"].startswith("Слишком много запросов")
        assert h.of("ai_done")[0] == {"t": "ai_done", "requestId": "r1", "ok": False}
        assert [m["role"] for m in h.orch.history()] == ["user"]
        assert h.chat_json()["llm"] == []
        assert h.orch.busy is False and h.client.aclosed == 1

        # после ошибки оркестратор снова готов принимать запросы
        await h.orch.start_chat("r2", "второй")
        await wait_idle(h.orch)
        assert h.of("ai_done")[-1] == {"t": "ai_done", "requestId": "r2", "ok": True}
        # неудачный ход остался только в отображаемой истории; LLM видит лишь успешный ход
        assert [(m["role"], m["content"]) for m in h.orch.history()] == [
            ("user", "первый"),
            ("user", "второй"),
            ("assistant", "Второй ответ"),
        ]
        assert [m["role"] for m in h.chat_json()["llm"]] == ["user", "assistant"]
        assert h.of("chat_message")[-1]["message"]["content"] == "Второй ответ"
        assert h.client.aclosed == 2

    asyncio.run(run())


def test_partial_stream_then_error_does_not_persist_assistant(tmp_path: Path):
    async def run():
        async def stream_then_fail(client, messages, on_content, cancel_event):
            await on_content("Начинаю…")
            raise DeepSeekError("network_error", "Не удалось подключиться к DeepSeek API. Проверьте интернет-соединение на компьютере.")

        h = Harness(tmp_path, script=[stream_then_fail])
        await h.orch.start_chat("r1", "запрос")
        await wait_idle(h.orch)

        assert h.types() == ["chat_message", "ai_status", "ai_delta", "ai_error", "ai_done"]
        assert h.of("ai_delta")[0]["text"] == "Начинаю…"
        assert h.of("ai_error")[0]["code"] == "network_error"
        assert h.of("ai_done")[0]["ok"] is False
        assert [m["role"] for m in h.orch.history()] == ["user"]
        assert h.chat_json()["llm"] == []
        assert h.client.aclosed == 1

    asyncio.run(run())


def test_unexpected_client_exception_maps_to_internal_error(tmp_path: Path):
    async def run():
        h = Harness(tmp_path, script=[RuntimeError("boom with secret details")])
        await h.orch.start_chat("r1", "запрос")
        await wait_idle(h.orch)
        err = h.of("ai_error")[0]
        assert err["code"] == "internal_error"
        assert err["message"] == "Внутренняя ошибка AI-исполнителя. Подробности в журнале агента."
        assert "boom" not in err["message"]
        assert h.of("ai_done")[0]["ok"] is False
        assert [m["role"] for m in h.orch.history()] == ["user"]
        assert h.chat_json()["llm"] == []
        assert h.orch.busy is False
        assert h.client.aclosed == 1

    asyncio.run(run())


def test_client_factory_failure_maps_to_internal_error(tmp_path: Path):
    async def run():
        h = Harness(tmp_path)

        def broken_factory(**kwargs):
            raise RuntimeError("cannot create client")

        orch = h.make_orchestrator(client_factory=broken_factory)
        await orch.start_chat("r1", "запрос")
        await wait_idle(orch)
        err = h.of("ai_error")[0]
        assert err["code"] == "internal_error"
        assert err["message"] == "Внутренняя ошибка AI-исполнителя. Подробности в журнале агента."
        assert h.of("ai_done")[0]["ok"] is False
        assert [m["role"] for m in orch.history()] == ["user"]
        assert h.chat_json()["llm"] == []
        assert orch.busy is False

    asyncio.run(run())


# ---------------------------------------------------------------------------
# Занятость
# ---------------------------------------------------------------------------

def test_busy_rejects_second_chat_without_persisting(tmp_path: Path):
    async def run():
        entered = asyncio.Event()
        release = asyncio.Event()

        async def slow_stream(client, messages, on_content, cancel_event):
            entered.set()
            await release.wait()
            return LLMResponse(content="Первый ответ")

        client = FakeClient(script=[slow_stream])
        h = Harness(tmp_path, client=client)
        await h.orch.start_chat("r1", "первый")
        await asyncio.wait_for(entered.wait(), 2.0)
        assert h.orch.busy is True

        await h.orch.start_chat("r2", "второй")
        # второй запрос отклонён без персистентности
        errs = h.of("ai_error")
        assert len(errs) == 1
        assert errs[0]["requestId"] == "r2" and errs[0]["code"] == "busy"
        assert errs[0]["message"] == "Предыдущая задача ещё выполняется. Дождитесь завершения или отмените её."
        assert h.of("ai_done") == [{"t": "ai_done", "requestId": "r2", "ok": False}]
        assert [m["content"] for m in h.orch.history()] == ["первый"]
        assert len(client.calls) == 1

        release.set()
        await wait_idle(h.orch)
        assert [m["content"] for m in h.orch.history()] == ["первый", "Первый ответ"]
        assert [m["role"] for m in h.chat_json()["llm"]] == ["user", "assistant"]
        assert [m["content"] for m in h.chat_json()["display"]] == ["первый", "Первый ответ"]

    asyncio.run(run())


# ---------------------------------------------------------------------------
# Отмена
# ---------------------------------------------------------------------------

def test_cancel_via_client_raising_cancelled(tmp_path: Path):
    async def run():
        async def streaming_cancel(client, messages, on_content, cancel_event):
            await on_content("Часть ответа")
            cancel_event.set()
            raise DeepSeekCancelled()

        h = Harness(tmp_path, script=[streaming_cancel])
        await h.orch.start_chat("r1", "расскажи")
        await wait_idle(h.orch)

        assert h.types() == ["chat_message", "ai_status", "ai_delta", "ai_done"]
        assert h.of("ai_delta")[0]["text"] == "Часть ответа"
        assert h.of("ai_done") == [{"t": "ai_done", "requestId": "r1", "ok": False, "cancelled": True}]
        assert len(h.of("chat_message")) == 1  # финального ответа нет
        assert h.of("ai_error") == []
        assert [m["role"] for m in h.orch.history()] == ["user"]
        assert h.chat_json()["llm"] == []
        assert h.orch.busy is False
        assert h.client.aclosed == 1

    asyncio.run(run())


def test_cancel_event_set_after_stream_without_client_exception(tmp_path: Path):
    async def run():
        async def ignores_cancel_then_returns(client, messages, on_content, cancel_event):
            await on_content("Почти ответ")
            cancel_event.set()
            return LLMResponse(content="Почти ответ и продолжение")

        h = Harness(tmp_path, script=[ignores_cancel_then_returns])
        await h.orch.start_chat("r1", "запрос")
        await wait_idle(h.orch)

        assert h.of("ai_done")[-1] == {"t": "ai_done", "requestId": "r1", "ok": False, "cancelled": True}
        assert len(h.of("chat_message")) == 1
        assert [m["role"] for m in h.orch.history()] == ["user"]
        assert h.chat_json()["llm"] == []

    asyncio.run(run())


def test_cancel_during_approval_wait(tmp_path: Path):
    async def run():
        gate_started = asyncio.Event()
        gate = asyncio.Event()

        async def approval_cb(request):
            gate_started.set()
            await gate.wait()
            return True

        h = Harness(
            tmp_path,
            script=[
                LLMResponse(content="", tool_calls=[ToolCall(id="c1", name="powershell", arguments=json.dumps({"command": "Remove-Item C:\\temp\\x.txt"}))]),
                LLMResponse(content="не должно дойти"),
            ],
            approval=approval_cb,
        )
        await h.orch.start_chat("r1", "удали файл")
        await asyncio.wait_for(gate_started.wait(), 2.0)

        # отмена с чужим requestId игнорируется
        await h.orch.cancel("другой-запрос")
        await asyncio.sleep(0.03)
        assert h.orch.busy is True
        assert h.of("ai_done") == []

        # отмена со своим requestId снимает ожидание подтверждения
        await h.orch.cancel("r1")
        await wait_idle(h.orch)

        end = h.of("ai_tool_end")[0]
        assert end["status"] == "denied"
        assert h.of("ai_done") == [{"t": "ai_done", "requestId": "r1", "ok": False, "cancelled": True}]
        assert h.tools.calls == []  # инструмент не выполнялся
        assert len(h.client.calls) == 1
        assert len(h.of("chat_message")) == 1
        assert h.of("ai_error") == []
        assert [m["role"] for m in h.orch.history()] == ["user"]
        assert h.chat_json()["llm"] == []
        assert h.chat_json()["display"][0]["content"] == "удали файл"
        assert len(h.approval_requests) == 1
        assert h.orch.busy is False

        # «зависшее» подтверждение отпускаем, чтобы не осталось незавершённых задач
        gate.set()
        await asyncio.sleep(0.02)

    asyncio.run(run())


def test_cancel_during_tool_execution_finishes_tool_then_cancels(tmp_path: Path):
    async def run():
        gate = asyncio.Event()
        h = Harness(
            tmp_path,
            script=[
                LLMResponse(content="", tool_calls=[ToolCall(id="c1", name="powershell", arguments=json.dumps({"command": "Get-ChildItem"}))]),
                LLMResponse(content="не должно дойти"),
            ],
        )
        h.tools.powershell_gate = gate
        await h.orch.start_chat("r1", "посмотри файлы")
        await wait_for(lambda: len(h.tools.calls) == 1)
        await h.orch.cancel("r1")
        gate.set()
        await wait_idle(h.orch)

        # инструмент завершился (его результат не потерян), но новый раунд не запускался
        end = h.of("ai_tool_end")[0]
        assert end["status"] == "done"
        assert len(h.client.calls) == 1
        assert h.of("ai_done") == [{"t": "ai_done", "requestId": "r1", "ok": False, "cancelled": True}]
        assert len(h.of("chat_message")) == 1
        assert [m["role"] for m in h.orch.history()] == ["user"]
        assert h.chat_json()["llm"] == []

    asyncio.run(run())


def test_cancel_when_idle_is_noop_and_next_request_gets_fresh_event(tmp_path: Path):
    async def run():
        entered = asyncio.Event()

        async def first_call(client, messages, on_content, cancel_event):
            entered.set()
            await cancel_event.wait()
            raise DeepSeekCancelled()

        client = FakeClient(script=[first_call, LLMResponse(content="Второй ответ")])
        h = Harness(tmp_path, client=client)
        await h.orch.cancel()  # простой — ничего не делает
        await h.orch.cancel("r1")

        await h.orch.start_chat("r1", "отменяемый")
        await asyncio.wait_for(entered.wait(), 2.0)
        await h.orch.cancel()
        await wait_idle(h.orch)
        assert h.of("ai_done")[-1]["cancelled"] is True

        await h.orch.start_chat("r2", "обычный")
        await wait_idle(h.orch)
        assert h.of("ai_done")[-1] == {"t": "ai_done", "requestId": "r2", "ok": True}
        assert client.calls[1]["cancel_event"] is not client.calls[0]["cancel_event"]
        assert client.calls[1]["cancel_event"].is_set() is False
        # отменённый ход не попал в llm-историю, но остался в отображаемой
        assert [(m["role"], m["content"]) for m in h.orch.history()] == [
            ("user", "отменяемый"),
            ("user", "обычный"),
            ("assistant", "Второй ответ"),
        ]
        assert [m["role"] for m in h.chat_json()["llm"]] == ["user", "assistant"]

    asyncio.run(run())


# ---------------------------------------------------------------------------
# Персистентность, очистка, повреждённый chat.json
# ---------------------------------------------------------------------------

def test_corrupt_chat_json_backed_up_and_starts_empty(tmp_path: Path):
    async def run():
        data_dir = tmp_path / "data"
        data_dir.mkdir()
        chat = data_dir / "chat.json"
        chat.write_text('{"display": [{"role": "user", "content": "обрыв', encoding="utf-8")

        h = Harness(tmp_path, data_dir=data_dir, script=[LLMResponse(content="Ответ")])
        assert h.orch.history() == []
        backup = data_dir / "chat.json.corrupt"
        assert backup.exists()
        assert backup.read_text(encoding="utf-8").startswith('{"display"')
        assert not chat.exists()

        # после повреждения чат работает и сохраняет новую историю
        await h.orch.start_chat("r1", "новый вопрос")
        await wait_idle(h.orch)
        assert [m["content"] for m in h.orch.history()] == ["новый вопрос", "Ответ"]
        assert [m["role"] for m in h.chat_json()["llm"]] == ["user", "assistant"]

    asyncio.run(run())


def test_non_object_chat_json_is_treated_as_corrupt(tmp_path: Path):
    async def run():
        data_dir = tmp_path / "data"
        data_dir.mkdir()
        (data_dir / "chat.json").write_text("[1, 2, 3]", encoding="utf-8")
        h = Harness(tmp_path, data_dir=data_dir)
        assert h.orch.history() == []
        assert (data_dir / "chat.json.corrupt").exists()

    asyncio.run(run())


def test_chat_store_tolerates_wrong_field_types(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "chat.json").write_text(
        json.dumps(
            {
                "display": [
                    {"id": "m_1", "role": "user", "content": "привет", "ts": 5},
                    {"role": "system", "content": "не показывать"},
                    {"id": "m_2", "role": "assistant", "content": "ответ", "tools": [{"tool": "powershell", "label": "К", "summary": "s", "status": "done", "callId": "c"}]},
                    "мусор",
                ],
                "llm": [
                    {"role": "tool", "tool_call_id": "x", "content": "сирота"},
                    {"role": "assistant", "content": "a"},
                    {"role": "user", "content": "u"},
                    {"role": "assistant", "content": "a2"},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    store = ChatStore(data_dir, max_display=100)
    assert [m["role"] for m in store.display] == ["user", "assistant"]
    assert store.display[1]["tools"] == [{"callId": "c", "tool": "powershell", "label": "К", "summary": "s", "status": "done"}]
    # история LLM обрезана до первого user
    assert store.llm == [{"role": "user", "content": "u"}, {"role": "assistant", "content": "a2"}]


def test_clear_clears_history_and_broadcasts(tmp_path: Path):
    async def run():
        h = Harness(tmp_path, script=[LLMResponse(content="ответ")])
        await h.orch.start_chat("r1", "вопрос")
        await wait_idle(h.orch)
        assert len(h.orch.history()) == 2

        await h.orch.clear()
        assert h.orch.history() == []
        assert h.events[-1] == {"t": "chat_history", "messages": []}
        data = h.chat_json()
        assert data == {"display": [], "llm": []}
        # новый экземпляр тоже пуст
        h2 = Harness(tmp_path, data_dir=h.data_dir, workspace=h.workspace)
        assert h2.orch.history() == []

    asyncio.run(run())


def test_clear_during_active_request_cancels_and_clears(tmp_path: Path):
    async def run():
        entered = asyncio.Event()

        async def waiting_stream(client, messages, on_content, cancel_event):
            entered.set()
            await cancel_event.wait()
            raise DeepSeekCancelled()

        h = Harness(tmp_path, script=[waiting_stream])
        await h.orch.start_chat("r1", "долгий запрос")
        await asyncio.wait_for(entered.wait(), 2.0)
        assert h.orch.busy is True

        await h.orch.clear()
        assert h.orch.busy is False
        assert h.orch.history() == []
        assert h.of("ai_done") == [{"t": "ai_done", "requestId": "r1", "ok": False, "cancelled": True}]
        assert h.events[-1] == {"t": "chat_history", "messages": []}
        assert h.chat_json() == {"display": [], "llm": []}

    asyncio.run(run())


def test_aclose_cancels_active_request_and_keeps_history(tmp_path: Path):
    async def run():
        entered = asyncio.Event()

        async def waiting_stream(client, messages, on_content, cancel_event):
            entered.set()
            await cancel_event.wait()
            raise DeepSeekCancelled()

        h = Harness(tmp_path, script=[waiting_stream])
        await h.orch.start_chat("r1", "долгий запрос")
        await asyncio.wait_for(entered.wait(), 2.0)

        await h.orch.aclose()
        assert h.orch.busy is False
        assert h.of("ai_done")[-1] == {"t": "ai_done", "requestId": "r1", "ok": False, "cancelled": True}
        # aclose не очищает историю: сообщение пользователя осталось
        assert [m["content"] for m in h.orch.history()] == ["долгий запрос"]
        await h.orch.aclose()  # повторный вызов безопасен
        assert h.orch.busy is False

    asyncio.run(run())


def test_display_history_capped_at_max_display_messages(tmp_path: Path):
    async def run():
        h = Harness(tmp_path, script=[LLMResponse(content="ответ")], max_display_messages=4)
        for i in range(3):
            await h.orch.start_chat(f"r{i}", f"вопрос {i}")
            await wait_idle(h.orch)

        hist = h.orch.history()
        assert len(hist) == 4
        assert [(m["role"], m["content"]) for m in hist] == [
            ("user", "вопрос 1"),
            ("assistant", "ответ"),
            ("user", "вопрос 2"),
            ("assistant", "ответ"),
        ]
        data = h.chat_json()
        assert len(data["display"]) == 4
        # история LLM не обрезается по лимиту отображения
        assert len(data["llm"]) == 6
        h2 = Harness(tmp_path, data_dir=h.data_dir, workspace=h.workspace, max_display_messages=4)
        assert len(h2.orch.history()) == 4

    asyncio.run(run())


# ---------------------------------------------------------------------------
# Обрезка истории LLM
# ---------------------------------------------------------------------------

def _history_with_tools_and_turns() -> list[dict]:
    return [
        {"role": "user", "content": "u0"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "powershell", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "r1"},
        {"role": "assistant", "content": "a0"},
        {"role": "user", "content": "u1"},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "u2"},
        {"role": "assistant", "content": "a2"},
    ]


def test_trim_llm_history_keeps_safe_user_boundary():
    msgs = _history_with_tools_and_turns()
    # граница попадает на начало хода пользователя
    assert trim_llm_history(msgs, limit=4) == msgs[4:]
    # граница попадает на assistant/tool — сдвигается вперёд к следующему user
    out = trim_llm_history(msgs, limit=5)
    assert out == msgs[4:]
    out2 = trim_llm_history(msgs, limit=6)
    assert out2 == msgs[4:]
    out3 = trim_llm_history(msgs, limit=7)
    assert out3 == msgs[4:]
    assert out3[0]["role"] == "user"
    # не начинается с tool или assistant
    for limit in range(1, len(msgs)):
        trimmed = trim_llm_history(msgs, limit=limit)
        assert trimmed[0]["role"] == "user", (limit, trimmed[0])
        assert trimmed[-1] == msgs[-1]
        # хвост сохраняется полностью
        assert len(trimmed) >= 2
    # короткая история не трогается
    assert trim_llm_history(msgs[:3], limit=10) == msgs[:3]
    assert trim_llm_history([], limit=5) == []


def test_trim_llm_history_never_breaks_tool_exchange():
    msgs = _history_with_tools_and_turns()
    trimmed = trim_llm_history(msgs, limit=4)
    # если в результате есть assistant с tool_calls, рядом должен быть его tool-ответ
    for i, m in enumerate(trimmed):
        if m.get("tool_calls"):
            ids = {c["id"] for c in m["tool_calls"]}
            following = trimmed[i + 1 : i + 1 + len(ids)]
            assert {f.get("tool_call_id") for f in following} == ids


def test_trim_llm_history_without_user_returns_empty():
    assert trim_llm_history([{"role": "assistant", "content": "a"}, {"role": "assistant", "content": "b"}], limit=1) == []


def test_long_seeded_llm_history_is_trimmed_on_save(tmp_path: Path):
    async def run():
        data_dir = tmp_path / "data"
        data_dir.mkdir()
        seeded = []
        for i in range(42):
            seeded.append({"role": "user", "content": f"старый вопрос {i}"})
            seeded.append({"role": "assistant", "content": f"старый ответ {i}"})
        (data_dir / "chat.json").write_text(
            json.dumps({"display": [{"id": "m_0", "role": "user", "content": "старое", "ts": 1}], "llm": seeded}, ensure_ascii=False),
            encoding="utf-8",
        )
        h = Harness(tmp_path, data_dir=data_dir, script=[LLMResponse(content="новый ответ")])
        await h.orch.start_chat("r1", "новый вопрос")
        await wait_idle(h.orch)

        llm = h.chat_json()["llm"]
        assert llm[0]["role"] == "user"
        assert llm[-1] == {"role": "assistant", "content": "новый ответ"}
        assert llm[-2] == {"role": "user", "content": "новый вопрос"}
        # ~80 сообщений, граница — начало хода пользователя
        assert 78 <= len(llm) <= 82
        assert all("старый" in str(m.get("content", "")) or "новый" in str(m.get("content", "")) for m in llm)
        # первый запрос к LLM содержал всю старую историю + новый вопрос (обрезка только при сохранении)
        assert len(h.client.calls[0]["messages"]) == 1 + 84 + 1

    asyncio.run(run())


# ---------------------------------------------------------------------------
# Настройки и устойчивость
# ---------------------------------------------------------------------------

def test_settings_are_read_at_request_time(tmp_path: Path):
    async def run():
        ws2 = tmp_path / "ws2"
        ws2.mkdir()
        h = Harness(
            tmp_path,
            script=[
                LLMResponse(content="первый"),
                LLMResponse(content="", tool_calls=[ToolCall(id="c1", name="powershell", arguments=json.dumps({"command": "Get-ChildItem"}))]),
                LLMResponse(content="второй"),
            ],
        )
        await h.orch.start_chat("r1", "раз")
        await wait_idle(h.orch)
        assert len(h.factory_calls) == 1

        # ключ убрали — следующий запрос получает ai_not_configured без создания клиента
        h.settings["api_key"] = ""
        await h.orch.start_chat("r2", "два")
        assert h.of("ai_error")[-1]["code"] == "ai_not_configured"
        assert len(h.factory_calls) == 1

        # ключ вернули и сменили рабочую папку — новый запрос использует новые настройки
        h.settings["api_key"] = "sk-new-key"
        h.settings["model"] = "deepseek-reasoner"
        h.settings["workspace_dir"] = str(ws2)
        await h.orch.start_chat("r3", "три")
        await wait_idle(h.orch)
        assert h.factory_calls[-1] == {"api_key": "sk-new-key", "base_url": "https://api.deepseek.com", "model": "deepseek-reasoner"}
        assert h.tools.calls[-1] == ("powershell", "Get-ChildItem", str(ws2.resolve()), 60.0)
        # system-промпт третьего запроса содержит новую рабочую папку
        system_text = h.client.calls[2]["messages"][0]["content"]
        assert str(ws2.resolve()) in system_text
        assert str(h.data_dir.resolve()) in system_text
        assert h.of("ai_done")[-1] == {"t": "ai_done", "requestId": "r3", "ok": True}

    asyncio.run(run())


def test_emit_failure_does_not_break_request(tmp_path: Path):
    async def run():
        events = []

        async def broken_emit(event):
            events.append(event)
            raise RuntimeError("transport is down")

        h = Harness(tmp_path, script=[LLMResponse(content="ответ")])
        orch = h.make_orchestrator(emit=broken_emit)
        await orch.start_chat("r1", "вопрос")
        await wait_idle(orch)
        assert orch.busy is False
        assert [(m["role"], m["content"]) for m in orch.history()] == [("user", "вопрос"), ("assistant", "ответ")]
        assert [m["role"] for m in h.chat_json()["llm"]] == ["user", "assistant"]
        assert any(e["t"] == "ai_done" and e["ok"] is True for e in events)
        assert h.client.aclosed == 1

    asyncio.run(run())


def test_multi_tool_calls_in_one_round_execute_sequentially(tmp_path: Path):
    async def run():
        h = Harness(
            tmp_path,
            script=[
                LLMResponse(
                    content="Сейчас посмотрю окна и экран.",
                    tool_calls=[
                        ToolCall(id="c_win", name="list_windows", arguments="{}"),
                        ToolCall(id="c_shot", name="screenshot", arguments="{}"),
                    ],
                ),
                LLMResponse(content="Готово: окна и скриншот."),
            ],
        )
        await h.orch.start_chat("r1", "покажи окна и экран")
        await wait_idle(h.orch)

        assert [c[0] for c in h.tools.calls] == ["list_windows", "screenshot"]
        starts = h.of("ai_tool_start")
        ends = h.of("ai_tool_end")
        assert [e["callId"] for e in starts] == ["c_win", "c_shot"]
        assert [e["callId"] for e in ends] == ["c_win", "c_shot"]
        assert [e["status"] for e in ends] == ["done", "done"]
        assert len(h.of("ai_screenshot")) == 1
        # между инструментами одного раунда нет повторного thinking
        assert [s["phase"] for s in h.of("ai_status")].count("thinking") == 2
        # tool-сообщения идут в порядке вызовов
        tool_msgs = [m for m in h.client.calls[1]["messages"] if m["role"] == "tool"]
        assert [m["tool_call_id"] for m in tool_msgs] == ["c_win", "c_shot"]
        assistant = h.of("chat_message")[1]["message"]
        assert assistant["content"] == "Готово: окна и скриншот."
        assert [t["callId"] for t in assistant["tools"]] == ["c_win", "c_shot"]

    asyncio.run(run())


def test_history_returns_copy_and_has_stable_shape(tmp_path: Path):
    async def run():
        h = Harness(tmp_path, script=[LLMResponse(content="ответ")])
        await h.orch.start_chat("r1", "вопрос")
        await wait_idle(h.orch)
        hist = h.orch.history()
        hist[0]["content"] = "испорчено"
        hist.append({"role": "user", "content": "лишнее"})
        assert [m["content"] for m in h.orch.history()] == ["вопрос", "ответ"]
        for msg in h.orch.history():
            assert set(msg) >= {"id", "role", "content", "ts"}
            assert isinstance(msg["ts"], int)

    asyncio.run(run())
