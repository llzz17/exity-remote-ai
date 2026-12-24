"""Клиент DeepSeek API (OpenAI-совместимый, streaming + function calling).

Ключ API никогда не логируется и не попадает в тексты ошибок. Сообщения
диалога также не логируются.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

import httpx

logger = logging.getLogger(__name__)

__all__ = [
    "DeepSeekError",
    "DeepSeekCancelled",
    "ToolCall",
    "LLMResponse",
    "DeepSeekClient",
]

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"
MAX_ERROR_DETAIL = 500

_SECRET_RE = re.compile(r"\bsk-[A-Za-z0-9_\-]{6,}")


class DeepSeekError(Exception):
    """Ошибка обращения к DeepSeek API с машинным кодом и текстом для пользователя."""

    def __init__(self, code: str, message: str, status_code: int | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class DeepSeekCancelled(Exception):
    """Запрос отменён владельцем (cancel_event)."""


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str


@dataclass
class LLMResponse:
    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str | None = None
    usage: dict | None = None


_STATUS_MESSAGES: dict[int, tuple[str, str]] = {
    401: (
        "invalid_api_key",
        "Неверный ключ DeepSeek API. Проверьте ключ в локальной панели агента.",
    ),
    402: (
        "insufficient_balance",
        "Недостаточно средств на балансе DeepSeek API. Пополните баланс и повторите запрос.",
    ),
    429: (
        "rate_limited",
        "Слишком много запросов к DeepSeek API. Подождите немного и повторите.",
    ),
}
_UPSTREAM_MESSAGE = "Сервис DeepSeek API временно недоступен. Повторите попытку позже."
_NETWORK_MESSAGE = (
    "Не удалось подключиться к DeepSeek API. Проверьте интернет-соединение на компьютере."
)
_TIMEOUT_MESSAGE = "DeepSeek API не ответил вовремя. Попробуйте повторить запрос."
_BAD_RESPONSE_MESSAGE = "Некорректный ответ DeepSeek API: не удалось разобрать поток данных."
_NOT_CONFIGURED_MESSAGE = (
    "Ключ DeepSeek API не настроен. Откройте локальную панель агента на компьютере и укажите ключ."
)


class DeepSeekClient:
    """Асинхронный клиент DeepSeek Chat Completions со стримингом."""

    def __init__(
        self,
        api_key: str,
        base_url: str = DEFAULT_BASE_URL,
        model: str = DEFAULT_MODEL,
        *,
        timeout: float = 120.0,
        http_client: httpx.AsyncClient | None = None,
    ):
        self._api_key = (api_key or "").strip() if isinstance(api_key, str) else ""
        self._base_url = (str(base_url).strip() if base_url else DEFAULT_BASE_URL).rstrip("/") or DEFAULT_BASE_URL
        self._model = (str(model).strip() if model else DEFAULT_MODEL) or DEFAULT_MODEL
        self._timeout = float(timeout) if timeout else 120.0
        self._owns_client = http_client is None
        self._client = http_client if http_client is not None else httpx.AsyncClient(timeout=self._timeout)
        self._closed = False

    # ------------------------------------------------------------------
    # Публичный API
    # ------------------------------------------------------------------

    async def chat_stream(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        on_content: Callable[[str], Awaitable[None]] | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> LLMResponse:
        """Отправить диалог в DeepSeek и вернуть собранный ответ.

        Текст по мере поступления передаётся в ``on_content`` (приращения).
        При отмене через ``cancel_event`` поднимается :class:`DeepSeekCancelled`.
        """
        self._require_key()
        self._check_cancel(cancel_event)

        payload: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "stream": True,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        url = f"{self._base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        }

        content_parts: list[str] = []
        # index -> {"id", "name", "arguments"}
        tool_acc: dict[int, dict[str, str]] = {}
        finish_reason: str | None = None
        usage: dict | None = None
        data_lines = 0

        try:
            async with self._client.stream(
                "POST", url, headers=headers, json=payload, timeout=self._timeout
            ) as response:
                status = response.status_code
                if status < 200 or status >= 300:
                    body = await response.aread()
                    raise self._error_from_response(status, body)

                async for raw_line in response.aiter_lines():
                    self._check_cancel(cancel_event)
                    line = raw_line.strip()
                    if not line or line.startswith(":"):
                        continue
                    if not line.startswith("data:"):
                        # event:, id:, retry: и прочие служебные строки SSE
                        continue
                    data = line[5:].strip()
                    if not data:
                        continue
                    data_lines += 1
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except (ValueError, TypeError) as exc:
                        raise DeepSeekError("bad_response", _BAD_RESPONSE_MESSAGE) from exc
                    if not isinstance(chunk, dict):
                        raise DeepSeekError("bad_response", _BAD_RESPONSE_MESSAGE)

                    err = chunk.get("error")
                    if err:
                        raise self._error_from_payload(err, status)

                    chunk_usage = chunk.get("usage")
                    if isinstance(chunk_usage, dict):
                        usage = chunk_usage

                    choices = chunk.get("choices")
                    if not isinstance(choices, list) or not choices:
                        continue
                    choice = choices[0]
                    if not isinstance(choice, dict):
                        continue
                    if choice.get("finish_reason"):
                        finish_reason = str(choice["finish_reason"])
                    delta = choice.get("delta")
                    if not isinstance(delta, dict):
                        continue

                    text = delta.get("content")
                    if isinstance(text, str) and text:
                        content_parts.append(text)
                        if on_content is not None:
                            await on_content(text)
                            self._check_cancel(cancel_event)

                    delta_tool_calls = delta.get("tool_calls")
                    if isinstance(delta_tool_calls, list):
                        for item in delta_tool_calls:
                            if not isinstance(item, dict):
                                continue
                            index = item.get("index", 0)
                            try:
                                index = int(index)
                            except (TypeError, ValueError):
                                index = 0
                            slot = tool_acc.setdefault(index, {"id": "", "name": "", "arguments": ""})
                            call_id = item.get("id")
                            if isinstance(call_id, str) and call_id and not slot["id"]:
                                slot["id"] = call_id
                            function = item.get("function")
                            if isinstance(function, dict):
                                name_part = function.get("name")
                                if isinstance(name_part, str) and name_part:
                                    slot["name"] += name_part
                                args_part = function.get("arguments")
                                if isinstance(args_part, str) and args_part:
                                    slot["arguments"] += args_part
        except (DeepSeekError, DeepSeekCancelled):
            raise
        except httpx.TimeoutException as exc:
            self._check_cancel(cancel_event)
            raise DeepSeekError("timeout", _TIMEOUT_MESSAGE) from exc
        except httpx.HTTPError as exc:
            self._check_cancel(cancel_event)
            # Текст исключения httpx может содержать URL, но не ключ (он в заголовке).
            logger.warning("Сетевая ошибка DeepSeek API: %s", type(exc).__name__)
            raise DeepSeekError("network_error", _NETWORK_MESSAGE) from exc

        self._check_cancel(cancel_event)

        if data_lines == 0 and not content_parts and not tool_acc and finish_reason is None:
            # 200 OK, но это не SSE-поток DeepSeek (например, HTML-страница прокси).
            raise DeepSeekError("bad_response", _BAD_RESPONSE_MESSAGE)

        tool_calls: list[ToolCall] = []
        for index in sorted(tool_acc):
            slot = tool_acc[index]
            name = slot["name"].strip()
            arguments = slot["arguments"] or "{}"
            if not name and not arguments.strip():
                continue
            tool_calls.append(
                ToolCall(
                    id=slot["id"] or f"call_{index}",
                    name=name,
                    arguments=arguments,
                )
            )

        return LLMResponse(
            content="".join(content_parts),
            tool_calls=tool_calls,
            finish_reason=finish_reason,
            usage=usage,
        )

    async def aclose(self) -> None:
        """Закрыть HTTP-клиент, если он был создан внутри DeepSeekClient."""
        if not self._owns_client or self._closed:
            return
        self._closed = True
        try:
            await self._client.aclose()
        except Exception:  # pragma: no cover - защита от неожиданных ошибок закрытия
            logger.warning("Не удалось корректно закрыть HTTP-клиент DeepSeek")

    # ------------------------------------------------------------------
    # Внутреннее
    # ------------------------------------------------------------------

    def _require_key(self) -> None:
        if not self._api_key:
            raise DeepSeekError("ai_not_configured", _NOT_CONFIGURED_MESSAGE)

    @staticmethod
    def _check_cancel(cancel_event: asyncio.Event | None) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise DeepSeekCancelled()

    def _redact(self, text: str) -> str:
        """Убрать из текста ключ API и похожие на ключи строки."""
        clean = text
        if self._api_key:
            clean = clean.replace(self._api_key, "***")
        clean = _SECRET_RE.sub("sk-***", clean)
        return clean

    def _error_from_response(self, status: int, body: bytes) -> DeepSeekError:
        detail = ""
        try:
            raw = body.decode("utf-8", "replace") if body else ""
        except Exception:  # pragma: no cover
            raw = ""
        try:
            data = json.loads(raw) if raw.strip() else None
        except (ValueError, TypeError):
            data = None
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict):
                detail = str(err.get("message") or "")
            elif isinstance(err, str):
                detail = err
            elif data.get("message"):
                detail = str(data["message"])
        if not detail:
            detail = raw
        return self._build_error(status, detail)

    def _error_from_payload(self, err: Any, status: int | None) -> DeepSeekError:
        detail = ""
        kind = ""
        if isinstance(err, dict):
            detail = str(err.get("message") or err.get("detail") or "")
            kind = str(err.get("type") or err.get("code") or "")
        else:
            detail = str(err)
        text = f"{kind} {detail}".lower()
        code, message = "api_error", "Ошибка DeepSeek API."
        if "rate" in text or "too many" in text or "429" in text:
            code, message = "rate_limited", _STATUS_MESSAGES[429][1]
        elif "insufficient" in text or "balance" in text or "402" in text:
            code, message = "insufficient_balance", _STATUS_MESSAGES[402][1]
        elif "auth" in text or "api key" in text or "invalid_api_key" in text or "401" in text:
            code, message = "invalid_api_key", _STATUS_MESSAGES[401][1]
        elif any(word in text for word in ("server", "overload", "unavailable", "timeout", "500", "503")):
            code, message = "upstream_unavailable", _UPSTREAM_MESSAGE
        detail = self._clean_detail(detail)
        if detail:
            message = f"{message} ({detail})"
        return DeepSeekError(code, message, status_code=status)

    def _build_error(self, status: int, detail: str) -> DeepSeekError:
        if status in _STATUS_MESSAGES:
            code, message = _STATUS_MESSAGES[status]
        elif status >= 500:
            code, message = "upstream_unavailable", _UPSTREAM_MESSAGE
        else:
            code, message = "api_error", f"Ошибка DeepSeek API (HTTP {status})."
        detail = self._clean_detail(detail)
        if detail:
            message = f"{message} ({detail})"
        return DeepSeekError(code, message, status_code=status)

    def _clean_detail(self, detail: str) -> str:
        clean = " ".join(str(detail or "").split())
        clean = self._redact(clean)
        if len(clean) > MAX_ERROR_DETAIL:
            clean = clean[: MAX_ERROR_DETAIL - 1] + "…"
        return clean
