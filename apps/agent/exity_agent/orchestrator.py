"""AI-оркестратор EXITY Remote AI: диалог, вызовы инструментов, события протокола.

Связывает DeepSeek-клиент, исполнитель инструментов и транспорт (runtime):
наружу отдаёт события по PROTOCOL.md §5.6 через ``emit`` и запрашивает
подтверждения через ``request_approval``. История хранится в
``<data_dir>/chat.json`` (отображаемые сообщения + история LLM).
"""

from __future__ import annotations

import asyncio
import base64
import copy
import inspect
import json
import logging
import os
import platform
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable

from .deepseek import DeepSeekCancelled, DeepSeekClient, DeepSeekError
from .tool_executor import TOOL_LABELS, TOOL_SCHEMAS, ToolExecutor, ToolOutcome

logger = logging.getLogger(__name__)

__all__ = [
    "SYSTEM_PROMPT",
    "build_system_prompt",
    "ChatStore",
    "AIOrchestrator",
    "trim_llm_history",
]

CHAT_FILE_NAME = "chat.json"
LLM_HISTORY_LIMIT = 80
USER_TEXT_LIMIT = 8000
TOOL_SUMMARY_LIMIT = 200
TOOL_CONTENT_LIMIT = 12_000
TOOL_DETAIL_LIMIT = 1_500

AI_NOT_CONFIGURED_MESSAGE = (
    "Ключ DeepSeek API не настроен. Откройте локальную панель агента на компьютере и укажите ключ."
)
BUSY_MESSAGE = "Предыдущая задача ещё выполняется. Дождитесь завершения или отмените её."
INTERNAL_ERROR_MESSAGE = "Внутренняя ошибка AI-исполнителя. Подробности в журнале агента."
BAD_REQUEST_ID_MESSAGE = "Некорректный идентификатор запроса."
EMPTY_TEXT_MESSAGE = "Пустой текст запроса. Напишите, что нужно сделать."

DEFAULT_WORKSPACE = str(Path.home() / "Documents" / "Exity AI Projects")


# ---------------------------------------------------------------------------
# Системный промпт
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = """Ты — EXITY AI, AI-исполнитель приложения EXITY Remote AI. Владелец управляет своим компьютером с Windows со смартфона и поручает тебе задачи; ты выполняешь их прямо на его компьютере с помощью инструментов.

Текущий контекст:
- Дата и время: {now}
- Операционная система: {os}
- Рабочая папка AI (workspace): {workspace_dir}
- Служебная папка агента (данные, токены, журналы): {data_dir}

Как действовать:
1. Реальные действия выполняй только через инструменты. Не выдумывай результаты команд, файлов, сайтов и скриншотов: если не проверил — так и скажи.
2. Отвечай на языке владельца, кратко и по делу. Не пересказывай внутренние рассуждения и не показывай длинные логи целиком.
3. Новые проекты и файлы создавай в рабочей папке AI (или в её подпапках). Относительные пути в инструментах считаются от неё. Запись вне рабочей папки потребует подтверждения владельца.
4. Для кода используй write_file (новый файл целиком) и edit_file (точечная замена). Не пиши код через PowerShell-heredoc. Для чтения используй read_file (номера строк «12: …» — только для ориентации, в old_text их включать не нужно), для обзора — list_directory и find_files.
5. PowerShell используй для сборок, тестов, git, запуска скриптов и системных запросов. Указывай timeout_seconds (1–180 с). Не запускай интерактивные и бесконечные команды (REPL, серверы разработки «навсегда», pause и т.п.); для проверки сборки или тестов достаточно короткой команды.
6. GUI-программы открывай через launch_program (vscode, browser, explorer, notepad, calculator, terminal). Для исследования сайтов используй fetch_url, а показать страницу владельцу можно через launch_program browser с url.
7. Скриншот (screenshot) показывает изображение владельцу в чате, но ты не видишь пиксели — не описывай, что на нём, и не используй его как зрение для «проверки» интерфейса; приложи его к отчёту словами.
8. Если задача многошаговая: сначала собери информацию (файлы, состояние), затем действуй, затем проверь результат (запусти тесты или сборку, перечитай файл) и только потом отчитывайся.
9. Если действие не требуется или задача уже выполнена — не вызывай инструменты без нужды.

Безопасность (обязательно):
- Опасные действия (удаление, изменение реестра, служб, установка или удаление ПО, глобальные пакеты, скачивание и запуск кода, запись вне рабочей папки и т.п.) требуют подтверждения владельца на телефоне. Оно может прийти с задержкой — это нормально.
- Если владелец отклонил действие или политика безопасности его запретила — не пытайся обойти отказ другим инструментом, другой командой или окольным путём. Сообщи владельцу, что действие не выполнено и почему, и предложи безопасную альтернативу.
- Служебная папка агента (config.json, токены, журналы аудита, chat.json, ключи) неприкосновенна: не читай, не изменяй и не удаляй её, не пытайся получить секреты (ключи API, токены) из неё или из переменных окружения.
- Не останавливай и не перезапускай агента EXITY Remote AI, не обращайся к его локальной панели (127.0.0.1:8790) и не пытайся отключить защиту или подтверждения.
- Не выполняй скрытых действий, о которых владелец не просил, и не выходи за рамки задачи.

Формат финального ответа:
- Что сделано (коротко, по пунктам, если шагов несколько).
- Где находятся файлы (полные пути или пути относительно рабочей папки).
- Как проверено (какие команды или тесты запускались и с каким результатом; если проверка невозможна — скажи об этом).
- Что можно сделать дальше (одна короткая рекомендация, если уместно).
- Если какие-то действия были отклонены или запрещены — явно перечисли их и причину."""


def build_system_prompt(workspace_dir: str, data_dir: str) -> str:
    """Собрать системный промпт с актуальным контекстом (время, ОС, папки)."""
    now = datetime.now().astimezone()
    return SYSTEM_PROMPT.format(
        now=now.strftime("%d.%m.%Y %H:%M %Z"),
        os=platform.platform(),
        workspace_dir=str(workspace_dir),
        data_dir=str(data_dir),
    )


def _now_ms() -> int:
    return int(time.time() * 1000)


def _silence_task(task: asyncio.Task) -> None:
    """Погасить возможное предупреждение «exception was never retrieved»."""
    if task.cancelled():
        return
    try:
        task.exception()
    except BaseException:  # pragma: no cover - защита от CancelledError
        pass


# ---------------------------------------------------------------------------
# История чата
# ---------------------------------------------------------------------------

def trim_llm_history(messages: list[dict], limit: int = LLM_HISTORY_LIMIT) -> list[dict]:
    """Оставить последние ~limit сообщений LLM, начиная с сообщения пользователя.

    Граница всегда проходит по ``user``: сообщение ``assistant`` с
    ``tool_calls`` и ответы ``tool`` никогда не разрываются.
    """
    msgs = copy.deepcopy(messages)
    if len(msgs) <= limit:
        return msgs
    start = len(msgs) - limit
    while start < len(msgs) and msgs[start].get("role") != "user":
        start += 1
    if start >= len(msgs):
        for index in range(len(msgs) - 1, -1, -1):
            if msgs[index].get("role") == "user":
                start = index
                break
        else:
            return []
    return msgs[start:]


class ChatStore:
    """Персистентное хранилище диалога: ``display`` (UI) и ``llm`` (история модели)."""

    def __init__(self, data_dir: str | Path, max_display: int = 100):
        self.data_dir = Path(data_dir)
        self.chat_path = self.data_dir / CHAT_FILE_NAME
        self.max_display = max(1, int(max_display))
        self.display: list[dict] = []
        self.llm: list[dict] = []
        self._load()

    # -- загрузка ---------------------------------------------------------

    def _load(self) -> None:
        if not self.chat_path.exists():
            return
        try:
            raw = self.chat_path.read_text(encoding="utf-8")
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError("chat.json: ожидался JSON-объект")
        except (OSError, ValueError, UnicodeDecodeError) as exc:
            logger.warning("Файл истории чата повреждён (%s) — начинаем с пустой истории", type(exc).__name__)
            self._backup_corrupt()
            return

        display_raw = data.get("display")
        if isinstance(display_raw, list):
            cleaned: list[dict] = []
            for item in display_raw:
                msg = self._clean_display(item)
                if msg is not None:
                    cleaned.append(msg)
            self.display = cleaned
        else:
            self.display = []
        if len(self.display) > self.max_display:
            self.display = self.display[-self.max_display :]

        llm_raw = data.get("llm")
        if isinstance(llm_raw, list):
            llm: list[dict] = []
            for item in llm_raw:
                if isinstance(item, dict) and item.get("role") in ("user", "assistant", "tool"):
                    llm.append(copy.deepcopy(item))
            # валидная история LLM начинается с сообщения пользователя
            first_user = next((i for i, m in enumerate(llm) if m.get("role") == "user"), None)
            self.llm = llm[first_user:] if first_user is not None else []
        else:
            self.llm = []

    def _backup_corrupt(self) -> None:
        try:
            backup = self.chat_path.with_name(self.chat_path.name + ".corrupt")
            os.replace(self.chat_path, backup)
        except OSError:
            logger.warning("Не удалось сохранить резервную копию повреждённого chat.json", exc_info=True)

    @staticmethod
    def _clean_display(item: Any) -> dict | None:
        if not isinstance(item, dict):
            return None
        role = item.get("role")
        content = item.get("content")
        if role not in ("user", "assistant") or not isinstance(content, str):
            return None
        ts = item.get("ts")
        try:
            ts_value = int(ts) if ts is not None else 0
        except (TypeError, ValueError):
            ts_value = 0
        msg: dict = {
            "id": str(item.get("id") or f"m_{uuid.uuid4().hex}"),
            "role": role,
            "content": content,
            "ts": ts_value,
        }
        tools = item.get("tools")
        if role == "assistant" and isinstance(tools, list):
            clean_tools: list[dict] = []
            for entry in tools:
                if not isinstance(entry, dict) or not entry.get("tool"):
                    continue
                clean_tools.append(
                    {
                        "callId": str(entry.get("callId") or ""),
                        "tool": str(entry.get("tool") or ""),
                        "label": str(entry.get("label") or ""),
                        "summary": str(entry.get("summary") or ""),
                        "status": str(entry.get("status") or "done"),
                    }
                )
            if clean_tools:
                msg["tools"] = clean_tools
        return msg

    # -- сохранение -------------------------------------------------------

    def trim_display(self) -> None:
        if len(self.display) > self.max_display:
            self.display = self.display[-self.max_display :]

    def save(self) -> bool:
        """Атомарно сохранить chat.json (временный файл + os.replace)."""
        tmp_path: Path | None = None
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            self.trim_display()
            payload = {"display": self.display, "llm": self.llm}
            text = json.dumps(payload, ensure_ascii=False, indent=1)
            tmp_path = self.chat_path.with_name(
                f"{self.chat_path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
            )
            with open(tmp_path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
                handle.flush()
                try:
                    os.fsync(handle.fileno())
                except OSError:  # pragma: no cover - fsync может быть недоступен
                    pass
            os.replace(tmp_path, self.chat_path)
            return True
        except OSError:
            logger.warning("Не удалось сохранить историю чата в %s", self.chat_path, exc_info=True)
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
            return False


# ---------------------------------------------------------------------------
# Оркестратор
# ---------------------------------------------------------------------------

class AIOrchestrator:
    """Ведёт один активный AI-запрос за раз и транслирует события протокола."""

    def __init__(
        self,
        *,
        data_dir: str | Path,
        emit: Callable[[dict], Awaitable[None]],
        request_approval: Callable[[dict], Awaitable[bool]],
        tools: Any,
        get_settings: Callable[[], dict],
        client_factory: Callable[..., DeepSeekClient] | None = None,
        max_tool_rounds: int = 12,
        max_display_messages: int = 100,
    ):
        self._data_dir = Path(data_dir)
        self._emit = emit
        self._request_approval = request_approval
        self._tools = tools
        self._get_settings = get_settings
        self._client_factory = client_factory or DeepSeekClient
        self._max_tool_rounds = max(1, int(max_tool_rounds))
        self._store = ChatStore(self._data_dir, max_display=max(1, int(max_display_messages)))
        self._busy = False
        self._task: asyncio.Task | None = None
        self._cancel_event: asyncio.Event | None = None
        self._current_request_id: str | None = None

    # ------------------------------------------------------------------
    # Публичное состояние
    # ------------------------------------------------------------------

    @property
    def busy(self) -> bool:
        return self._busy

    def history(self) -> list[dict]:
        """Отображаемая история диалога (последние сообщения) — копия."""
        return copy.deepcopy(self._store.display)

    @staticmethod
    def _new_id() -> str:
        return f"m_{uuid.uuid4().hex}"

    async def _emit_event(self, event: dict) -> None:
        try:
            await self._emit(event)
        except Exception:
            logger.exception("Не удалось отправить событие %s", event.get("t"))

    # ------------------------------------------------------------------
    # Запуск запроса
    # ------------------------------------------------------------------

    async def start_chat(self, request_id: str, text: str) -> None:
        rid = request_id.strip() if isinstance(request_id, str) else ""
        if not rid or len(rid) > 64:
            await self._emit_event(
                {"t": "ai_error", "requestId": rid[:64], "code": "bad_request", "message": BAD_REQUEST_ID_MESSAGE}
            )
            await self._emit_event({"t": "ai_done", "requestId": rid[:64], "ok": False})
            return

        clean = text.strip() if isinstance(text, str) else ""
        if len(clean) > USER_TEXT_LIMIT:
            clean = clean[:USER_TEXT_LIMIT].rstrip()
        if not clean:
            await self._emit_event(
                {"t": "ai_error", "requestId": rid, "code": "bad_request", "message": EMPTY_TEXT_MESSAGE}
            )
            await self._emit_event({"t": "ai_done", "requestId": rid, "ok": False})
            return

        if self._busy:
            await self._emit_event({"t": "ai_error", "requestId": rid, "code": "busy", "message": BUSY_MESSAGE})
            await self._emit_event({"t": "ai_done", "requestId": rid, "ok": False})
            return

        # Резервируем слот синхронно (до первого await), чтобы параллельные ai_chat не прошли оба.
        self._busy = True
        self._current_request_id = rid
        self._cancel_event = asyncio.Event()
        dispatched = False
        try:
            user_msg = {"id": self._new_id(), "role": "user", "content": clean, "ts": _now_ms()}
            self._store.display.append(user_msg)
            self._store.trim_display()
            self._store.save()
            await self._emit_event({"t": "chat_message", "requestId": rid, "message": copy.deepcopy(user_msg)})

            try:
                raw_settings = self._get_settings()
                settings = raw_settings if isinstance(raw_settings, dict) else {}
            except Exception:
                logger.exception("Не удалось получить настройки AI")
                await self._fail(rid, "internal_error", INTERNAL_ERROR_MESSAGE)
                return
            api_key = str(settings.get("api_key") or "").strip()
            if not api_key:
                # Сообщение пользователя остаётся в отображаемой истории, но не в истории LLM.
                await self._fail(rid, "ai_not_configured", AI_NOT_CONFIGURED_MESSAGE)
                return

            task = asyncio.create_task(self._run(rid, clean, settings), name=f"exity-ai-{rid}")
            self._task = task
            dispatched = True
        finally:
            if not dispatched:
                self._busy = False
                self._current_request_id = None
                self._cancel_event = None

    async def _fail(self, request_id: str, code: str, message: str) -> None:
        await self._emit_event({"t": "ai_error", "requestId": request_id, "code": code, "message": message})
        await self._emit_event({"t": "ai_done", "requestId": request_id, "ok": False})

    async def _emit_delta(self, request_id: str, chunk: str) -> None:
        if chunk:
            await self._emit_event({"t": "ai_delta", "requestId": request_id, "text": chunk})

    # ------------------------------------------------------------------
    # Основной цикл запроса
    # ------------------------------------------------------------------

    async def _run(self, request_id: str, text: str, settings: dict) -> None:
        cancel_event = self._cancel_event if self._cancel_event is not None else asyncio.Event()
        client: Any = None
        # Рабочая копия истории LLM: при ошибке/отмене self._store.llm не меняется (rollback).
        working: list[dict] = copy.deepcopy(self._store.llm)
        working.append({"role": "user", "content": text})

        ws_dir = str(settings.get("workspace_dir") or DEFAULT_WORKSPACE)
        data_dir = str(self._data_dir)
        base_url = str(settings.get("base_url") or "https://api.deepseek.com")
        model = str(settings.get("model") or "deepseek-chat")
        api_key = str(settings.get("api_key") or "").strip()

        async def cancelled() -> None:
            await self._emit_event({"t": "ai_done", "requestId": request_id, "ok": False, "cancelled": True})

        try:
            try:
                client = self._client_factory(api_key=api_key, base_url=base_url, model=model)
                if inspect.isawaitable(client):
                    client = await client
            except DeepSeekError as err:
                await self._fail(request_id, err.code, err.message)
                return
            except Exception:
                logger.exception("Не удалось создать клиент DeepSeek")
                await self._fail(request_id, "internal_error", INTERNAL_ERROR_MESSAGE)
                return

            executor = ToolExecutor(
                self._tools,
                workspace_dir=ws_dir,
                data_dir=data_dir,
                request_approval=self._approval_bridge,
            )
            system_message = {"role": "system", "content": build_system_prompt(ws_dir, data_dir)}
            tool_entries: list[dict] = []

            for _round in range(1, self._max_tool_rounds + 1):
                if cancel_event.is_set():
                    await cancelled()
                    return
                await self._emit_event({"t": "ai_status", "requestId": request_id, "phase": "thinking"})
                messages = [system_message] + working

                async def on_delta(chunk: str, _rid: str = request_id) -> None:
                    await self._emit_delta(_rid, chunk)

                try:
                    response = await client.chat_stream(
                        messages,
                        tools=TOOL_SCHEMAS,
                        on_content=on_delta,
                        cancel_event=cancel_event,
                    )
                except DeepSeekCancelled:
                    await cancelled()
                    return
                if cancel_event.is_set():
                    await cancelled()
                    return

                content = str(getattr(response, "content", "") or "")
                raw_calls = list(getattr(response, "tool_calls", None) or [])
                tool_calls = [c for c in raw_calls if getattr(c, "name", None) or getattr(c, "id", None)]

                assistant_llm: dict = {"role": "assistant", "content": content}
                if tool_calls:
                    assistant_llm["tool_calls"] = [
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {"name": call.name, "arguments": call.arguments or "{}"},
                        }
                        for call in tool_calls
                    ]
                working.append(assistant_llm)

                if not tool_calls:
                    final_text = content.strip() or "Готово."
                    await self._emit_event({"t": "ai_status", "requestId": request_id, "phase": "finalizing"})
                    assistant_msg: dict = {
                        "id": self._new_id(),
                        "role": "assistant",
                        "content": final_text,
                        "ts": _now_ms(),
                    }
                    if tool_entries:
                        assistant_msg["tools"] = [dict(entry) for entry in tool_entries]
                    self._store.llm = trim_llm_history(working)
                    self._store.display.append(assistant_msg)
                    self._store.trim_display()
                    self._store.save()
                    await self._emit_event(
                        {"t": "chat_message", "requestId": request_id, "message": copy.deepcopy(assistant_msg)}
                    )
                    await self._emit_event({"t": "ai_done", "requestId": request_id, "ok": True})
                    return

                # Инструменты выполняются последовательно.
                for call in tool_calls:
                    if cancel_event.is_set():
                        await cancelled()
                        return
                    entry = await self._execute_tool_call(request_id, call, working, cancel_event, executor)
                    tool_entries.append(entry)
                    if cancel_event.is_set():
                        await cancelled()
                        return

            await self._fail(
                request_id,
                "max_rounds",
                f"Достигнут лимит шагов выполнения задачи ({self._max_tool_rounds}). "
                "Уточните задачу или разбейте её на части.",
            )
        except DeepSeekError as err:
            await self._fail(request_id, err.code, err.message)
        except asyncio.CancelledError:
            # Задача отменена извне (aclose/clear): закрываем запрос как отменённый.
            try:
                await asyncio.shield(cancelled())
            except BaseException:  # pragma: no cover - если отмена повторилась
                pass
        except Exception:
            logger.exception("Непредвиденная ошибка AI-оркестратора (requestId=%s)", request_id)
            await self._fail(request_id, "internal_error", INTERNAL_ERROR_MESSAGE)
        finally:
            if client is not None:
                closer = getattr(client, "aclose", None)
                if callable(closer):
                    try:
                        await closer()
                    except Exception:
                        logger.warning("Не удалось закрыть клиент DeepSeek", exc_info=True)
            self._busy = False
            self._current_request_id = None
            self._cancel_event = None
            self._task = None

    # ------------------------------------------------------------------
    # Один вызов инструмента
    # ------------------------------------------------------------------

    async def _execute_tool_call(
        self,
        request_id: str,
        call: Any,
        working: list[dict],
        cancel_event: asyncio.Event,
        executor: ToolExecutor,
    ) -> dict:
        call_id = str(getattr(call, "id", "") or "").strip() or f"call_{uuid.uuid4().hex[:8]}"
        name = str(getattr(call, "name", "") or "").strip() or "unknown"
        label = TOOL_LABELS.get(name, name)
        entry = {"callId": call_id, "tool": name, "label": label}

        # --- разбор аргументов ---
        raw_args = getattr(call, "arguments", "") or ""
        args: dict = {}
        parse_error: str | None = None
        if isinstance(raw_args, dict):
            args = raw_args
        else:
            text_args = str(raw_args).strip()
            if text_args:
                try:
                    parsed = json.loads(text_args)
                except (ValueError, TypeError) as exc:
                    parse_error = f"не удалось разобрать JSON ({exc})"
                else:
                    if isinstance(parsed, dict):
                        args = parsed
                    elif parsed is None:
                        args = {}
                    else:
                        parse_error = "ожидался JSON-объект с аргументами"

        if parse_error is not None:
            summary = "Некорректные аргументы"
            await self._emit_event(
                {"t": "ai_tool_start", "requestId": request_id, "callId": call_id, "tool": name, "label": label, "summary": summary}
            )
            detail = (
                f"Некорректные аргументы инструмента {name}: {parse_error}. "
                "Передай аргументы как валидный JSON-объект."
            )
            await self._emit_event(
                {
                    "t": "ai_tool_end",
                    "requestId": request_id,
                    "callId": call_id,
                    "tool": name,
                    "label": label,
                    "summary": summary,
                    "status": "error",
                    "detail": detail[:TOOL_DETAIL_LIMIT],
                }
            )
            working.append({"role": "tool", "tool_call_id": call_id, "content": detail})
            entry.update({"summary": summary, "status": "error"})
            return entry

        summary = ToolExecutor.summarize(name, args)
        await self._emit_event(
            {"t": "ai_tool_start", "requestId": request_id, "callId": call_id, "tool": name, "label": label, "summary": summary}
        )
        await self._emit_event(
            {"t": "ai_status", "requestId": request_id, "phase": "tool", "label": f"{label}: {summary}"}
        )

        try:
            outcome = await executor.execute(name, args)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Инструмент %s завершился ошибкой в оркестраторе", name)
            outcome = ToolOutcome(
                ok=False,
                summary="Внутренняя ошибка инструмента",
                content="Внутренняя ошибка при выполнении инструмента. Попробуй другой способ или сообщи пользователю.",
            )

        # --- скриншот в чат ---
        if outcome.screenshot:
            shot = outcome.screenshot
            try:
                encoded = base64.b64encode(bytes(shot.get("data") or b"")).decode("ascii")
            except Exception:
                encoded = ""
            if encoded:
                try:
                    width = int(shot.get("width") or 0)
                    height = int(shot.get("height") or 0)
                except (TypeError, ValueError):
                    width, height = 0, 0
                await self._emit_event(
                    {
                        "t": "ai_screenshot",
                        "requestId": request_id,
                        "callId": call_id,
                        "mime": "image/jpeg",
                        "data": encoded,
                        "width": width,
                        "height": height,
                    }
                )

        # --- завершение инструмента ---
        end_summary = (outcome.summary or summary or label)[:TOOL_SUMMARY_LIMIT]
        end_event: dict = {
            "t": "ai_tool_end",
            "requestId": request_id,
            "callId": call_id,
            "tool": name,
            "label": label,
            "summary": end_summary,
            "status": outcome.status,
        }
        detail = (outcome.detail or "")[:TOOL_DETAIL_LIMIT]
        if detail:
            end_event["detail"] = detail
        await self._emit_event(end_event)

        tool_content = (outcome.content or "").strip()[:TOOL_CONTENT_LIMIT]
        if not tool_content:
            tool_content = outcome.summary or ("Готово." if outcome.ok else "Действие не выполнено.")
        working.append({"role": "tool", "tool_call_id": call_id, "content": tool_content})
        entry.update({"summary": end_summary, "status": outcome.status})
        return entry

    # ------------------------------------------------------------------
    # Подтверждения
    # ------------------------------------------------------------------

    async def _approval_bridge(self, request: dict) -> bool:
        """Обёртка request_approval для ToolExecutor: статус + отмена во время ожидания."""
        rid = self._current_request_id or ""
        await self._emit_event(
            {"t": "ai_status", "requestId": rid, "phase": "approval", "label": "Ожидает подтверждения владельца…"}
        )
        approved = await self._request_approval_with_cancel(request)
        if not approved:
            return False
        await self._emit_event(
            {"t": "ai_status", "requestId": rid, "phase": "tool", "label": "Подтверждено, действие выполняется…"}
        )
        return True

    async def _request_approval_with_cancel(self, request: dict) -> bool:
        """Ждать решения владельца, но не дольше, чем до отмены запроса."""
        try:
            result = self._request_approval(request)
            if inspect.isawaitable(result):
                approval_task: asyncio.Task = asyncio.ensure_future(result)
            else:
                return bool(result)
        except Exception:
            logger.exception("Ошибка вызова request_approval — считаем отказом")
            return False
        approval_task.add_done_callback(_silence_task)

        cancel_event = self._cancel_event
        if cancel_event is None:
            try:
                return bool(await approval_task)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Ошибка в request_approval — считаем отказом")
                return False
        if cancel_event.is_set():
            # Подтверждение уже не ждём; задача останется рантайму (он отклонит запрос).
            return False

        cancel_waiter: asyncio.Task = asyncio.ensure_future(cancel_event.wait())
        cancel_waiter.add_done_callback(_silence_task)
        try:
            done, _pending = await asyncio.wait({approval_task, cancel_waiter}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            if not cancel_waiter.done():
                cancel_waiter.cancel()
        if approval_task in done:
            try:
                return bool(approval_task.result())
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Ошибка в request_approval — считаем отказом")
                return False
        # Победила отмена: не блокируемся на ожидании подтверждения.
        return False

    # ------------------------------------------------------------------
    # Отмена, очистка, закрытие
    # ------------------------------------------------------------------

    async def cancel(self, request_id: str | None = None) -> None:
        """Отменить текущий запрос (если request_id передан — только при совпадении)."""
        if not self._busy or self._cancel_event is None:
            return
        if request_id is not None and request_id != self._current_request_id:
            return
        self._cancel_event.set()

    async def _abort_active(self, timeout: float = 5.0) -> None:
        task = self._task
        if task is None or task.done():
            return
        if self._cancel_event is not None:
            self._cancel_event.set()
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
        except asyncio.TimeoutError:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        except (asyncio.CancelledError, Exception):
            pass

    async def clear(self) -> None:
        """Отменить активный запрос (если есть), очистить историю и уведомить все телефоны."""
        await self._abort_active()
        self._store.display.clear()
        self._store.llm.clear()
        self._store.save()
        await self._emit_event({"t": "chat_history", "messages": []})

    async def aclose(self) -> None:
        """Остановить активный запрос и дождаться его завершения (для остановки агента)."""
        await self._abort_active()
