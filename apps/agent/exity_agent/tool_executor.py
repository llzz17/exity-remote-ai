"""Исполнитель инструментов AI-ассистента EXITY Remote AI.

Каждый вызов инструмента проходит через политику безопасности (policy.py):
опасные действия требуют подтверждения владельца (request_approval), доступ к
служебной папке агента запрещён безусловно. Исполнитель не импортирует
системные модули (system_tools, files и т.п.) — он работает с переданным
объектом ``tools`` по утиной типизации.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import urlparse

from .policy import (
    Decision,
    classify_delete,
    classify_powershell,
    classify_write,
    is_agent_data_path,
    is_path_within,
    normalize_path,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Лимиты
# ---------------------------------------------------------------------------

TOOL_CONTENT_LIMIT = 12_000      # текст, который получает модель
TOOL_DETAIL_LIMIT = 1_500        # подробности для UI (ai_tool_end.detail)
TOOL_SUMMARY_LIMIT = 200         # однострочная сводка (<= 200 символов)
POWERSHELL_SUMMARY_LIMIT = 160

# Бюджет чтения подобран так, чтобы текст с примечанием умещался в
# TOOL_CONTENT_LIMIT (12 000 символов) и примечание «показаны строки …»
# не отрезалось финальным ограничителем.
READ_MAX_CHARS = 11_500
READ_MAX_LINES = 2_000
READ_MAX_BYTES = 20 * 1024 * 1024
WRITE_MAX_CHARS = 300_000
LIST_MAX_ENTRIES = 300
FIND_MAX_DEPTH = 6
FIND_SKIP_DIRS = frozenset(
    {"node_modules", ".git", ".venv", "venv", "__pycache__", "AppData", "Windows", "ProgramData", "$Recycle.Bin"}
)
LAUNCH_PROGRAMS = ("vscode", "browser", "explorer", "notepad", "calculator", "terminal")

_LOCAL_PANEL_RE = re.compile(
    r"(?:127\.0\.0\.1|localhost|\[::1\]|0\.0\.0\.0)\s*:\s*8790\b", re.IGNORECASE
)

# ---------------------------------------------------------------------------
# Схемы инструментов для DeepSeek (OpenAI function calling) и подписи
# ---------------------------------------------------------------------------

TOOL_LABELS: dict[str, str] = {
    "powershell": "Команда PowerShell",
    "read_file": "Чтение файла",
    "write_file": "Запись файла",
    "edit_file": "Редактирование файла",
    "delete_path": "Удаление",
    "list_directory": "Просмотр папки",
    "find_files": "Поиск файлов",
    "launch_program": "Запуск программы",
    "screenshot": "Скриншот",
    "fetch_url": "Запрос к сайту",
    "list_windows": "Список окон",
    "focus_window": "Фокус на окно",
}

_EMPTY_PARAMS = {"type": "object", "properties": {}, "additionalProperties": False}

TOOL_SCHEMAS: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "powershell",
            "description": (
                "Выполнить команду PowerShell на компьютере владельца в рабочей папке AI. "
                "Используй для сборок, тестов, git, запуска скриптов и системных запросов. "
                "Опасные команды (удаление, реестр, службы, установка ПО, загрузка из сети, запуск кода и т.п.) "
                "отправляются на подтверждение владельцу. Не запускай интерактивные и бесконечные команды."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Команда PowerShell (можно несколько через ; или &&)."},
                    "timeout_seconds": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 180,
                        "description": "Таймаут в секундах, 1–180 (по умолчанию 60).",
                    },
                },
                "required": ["command"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": (
                "Прочитать текстовый файл (UTF-8). Возвращает строки с номерами вида «12: текст»; "
                "номера строк — только для ориентации, не включай их в old_text для edit_file. "
                "Служебная папка агента недоступна."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Абсолютный путь или путь относительно рабочей папки AI."},
                    "start_line": {"type": "integer", "minimum": 1, "description": "Первая строка (с 1, по умолчанию 1)."},
                    "end_line": {"type": "integer", "minimum": 1, "description": "Последняя строка включительно (по умолчанию до конца, не более 2000 строк)."},
                },
                "required": ["path"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": (
                "Создать или перезаписать текстовый файл (UTF-8). Относительный путь считается от рабочей папки AI. "
                "Запись вне рабочей папки требует подтверждения владельца; служебная папка агента запрещена."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Путь к файлу (абсолютный или относительно рабочей папки)."},
                    "content": {"type": "string", "description": "Полное содержимое файла (до 300 000 символов)."},
                    "overwrite": {"type": "boolean", "description": "Перезаписать существующий файл (по умолчанию true)."},
                },
                "required": ["path", "content"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_file",
            "description": (
                "Заменить фрагмент текста в существующем файле. old_text должен встречаться в файле ровно один раз, "
                "если replace_all не true. Для нескольких вхождений укажи больше контекста."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Путь к существующему файлу."},
                    "old_text": {"type": "string", "description": "Точный текст, который нужно заменить (без номеров строк)."},
                    "new_text": {"type": "string", "description": "Новый текст."},
                    "replace_all": {"type": "boolean", "description": "Заменить все вхождения (по умолчанию false)."},
                },
                "required": ["path", "old_text", "new_text"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_path",
            "description": (
                "Удалить файл или папку. Всегда требует подтверждения владельца; критические и системные папки "
                "удалить нельзя. Для непустой папки укажи recursive=true."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Путь к файлу или папке."},
                    "recursive": {"type": "boolean", "description": "Удалить папку со всем содержимым (по умолчанию false)."},
                },
                "required": ["path"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_directory",
            "description": "Показать содержимое папки (по умолчанию рабочей папки AI): папки, файлы и их размеры. Служебная папка агента скрыта.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Путь к папке (по умолчанию рабочая папка AI)."},
                    "depth": {"type": "integer", "minimum": 1, "maximum": 3, "description": "Глубина просмотра 1–3 (по умолчанию 1)."},
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_files",
            "description": "Рекурсивно найти файлы и папки по части имени (без учёта регистра) внутри указанной папки (до 6 уровней вложенности).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Где искать (по умолчанию рабочая папка AI)."},
                    "query": {"type": "string", "description": "Часть имени файла или папки."},
                    "max_results": {"type": "integer", "minimum": 1, "maximum": 100, "description": "Максимум результатов, 1–100 (по умолчанию 50)."},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "launch_program",
            "description": "Открыть программу на компьютере владельца: vscode, browser (можно с url), explorer (папка в path), notepad, calculator, terminal. Подтверждение не требуется.",
            "parameters": {
                "type": "object",
                "properties": {
                    "program": {"type": "string", "enum": list(LAUNCH_PROGRAMS), "description": "Какая программа."},
                    "path": {"type": "string", "description": "Файл или папка для открытия (абсолютный путь или относительно рабочей папки)."},
                    "url": {"type": "string", "description": "Адрес http:// или https:// для browser."},
                },
                "required": ["program"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "screenshot",
            "description": (
                "Сделать скриншот экрана. Пользователь видит изображение в чате, но ты не можешь анализировать пиксели: "
                "используй скриншот только как приложение к отчёту."
            ),
            "parameters": _EMPTY_PARAMS,
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_url",
            "description": "Выполнить GET-запрос к http/https-странице и получить текст ответа (для исследования, чтения документации).",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "Адрес http:// или https://."},
                },
                "required": ["url"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_windows",
            "description": "Получить список открытых окон на компьютере владельца.",
            "parameters": _EMPTY_PARAMS,
        },
    },
    {
        "type": "function",
        "function": {
            "name": "focus_window",
            "description": "Переключить фокус на окно с указанным заголовком.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Заголовок окна (или его часть), до 200 символов."},
                },
                "required": ["title"],
                "additionalProperties": False,
            },
        },
    },
]


# ---------------------------------------------------------------------------
# Результат инструмента
# ---------------------------------------------------------------------------

@dataclass
class ToolOutcome:
    ok: bool
    summary: str = ""
    content: str = ""          # текст, который отправляется модели (лимит применяется здесь)
    detail: str = ""           # подробности для UI (<= 1500 символов)
    denied: bool = False
    screenshot: dict | None = None  # {"data": bytes, "width": int, "height": int, "path": str}

    @property
    def status(self) -> str:
        if self.denied:
            return "denied"
        return "done" if self.ok else "error"


# ---------------------------------------------------------------------------
# Мелкие утилиты
# ---------------------------------------------------------------------------

def _clip_one_line(text: str, limit: int) -> str:
    clean = " ".join(str(text).split())
    if len(clean) <= limit:
        return clean
    return clean[: max(0, limit - 1)] + "…"


def _clamp_int(value: Any, default: int, minimum: int, maximum: int) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        number = int(float(value))
    except (TypeError, ValueError, OverflowError):
        return default
    return max(minimum, min(maximum, number))


def _fmt_size(size: int) -> str:
    try:
        size = int(size)
    except (TypeError, ValueError):
        return "?"
    if size < 1024:
        return f"{size} Б"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} КБ"
    if size < 1024 * 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} МБ"
    return f"{size / (1024 * 1024 * 1024):.2f} ГБ"


def _valid_http_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    return parsed.scheme.lower() in ("http", "https") and bool(parsed.netloc)


def _require_str(args: dict, key: str, *, allow_empty: bool = False) -> tuple[str | None, str | None]:
    value = args.get(key)
    if value is None:
        return None, f"не передан обязательный параметр «{key}»"
    if not isinstance(value, str):
        return None, f"параметр «{key}» должен быть строкой"
    if not allow_empty and not value.strip():
        return None, f"параметр «{key}» не должен быть пустым"
    return value, None


def _result_combined(result: Any, limit: int = TOOL_CONTENT_LIMIT) -> str:
    combiner = getattr(result, "combined", None)
    if callable(combiner):
        try:
            text = combiner(limit)
        except TypeError:
            text = combiner()
        if isinstance(text, str):
            return text
    out = getattr(result, "stdout", "") or ""
    err = getattr(result, "stderr", "") or ""
    parts = [str(part).strip() for part in (out, err) if str(part).strip()]
    return "\n".join(parts)[:limit]


# ---------------------------------------------------------------------------
# Файловые операции (синхронные, выполняются через asyncio.to_thread)
# ---------------------------------------------------------------------------

class _BinaryFileError(Exception):
    pass


class _FileTooLargeError(Exception):
    def __init__(self, size: int):
        super().__init__(size)
        self.size = size


class _FileExistsError(Exception):
    pass


class _DirNotEmptyError(Exception):
    pass


class _TextNotFoundError(Exception):
    pass


class _TextAmbiguousError(Exception):
    def __init__(self, count: int):
        super().__init__(count)
        self.count = count


def _decode_text(data: bytes) -> str:
    """UTF-8 (с BOM или без), при неудаче — cp1251 (старые русские файлы), иначе UTF-8 с заменами."""
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            pass
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    try:
        return data.decode("cp1251")
    except UnicodeDecodeError:
        return data.decode("utf-8", errors="replace")


def _read_text_file(path: Path, start_line: int, end_line: int | None) -> dict:
    """Прочитать диапазон строк. Возвращает словарь с текстом и метаданными."""
    if path.is_dir():
        # На Windows open() каталога даёт PermissionError, поэтому проверяем явно.
        raise IsADirectoryError(str(path))
    size = path.stat().st_size
    if size > READ_MAX_BYTES:
        raise _FileTooLargeError(size)
    with path.open("rb") as handle:
        sample = handle.read(8192)
        if b"\x00" in sample:
            raise _BinaryFileError()
        rest = handle.read()
    text = _decode_text(sample + rest)
    lines = text.splitlines()
    total = len(lines)
    if total == 0:
        return {"text": "", "first": 0, "last": 0, "total": 0, "shown": 0, "empty": True, "out_of_range": False}
    first = max(1, int(start_line or 1))
    if first > total:
        return {"text": "", "first": first, "last": 0, "total": total, "shown": 0, "empty": False, "out_of_range": True}
    last = total if end_line is None else min(total, max(first, int(end_line)))
    last = min(last, first + READ_MAX_LINES - 1)

    numbered: list[str] = []
    used = 0
    shown = 0
    for index in range(first, last + 1):
        piece = f"{index}: {lines[index - 1]}"
        addition = len(piece) + (1 if numbered else 0)
        if used + addition > READ_MAX_CHARS:
            if shown == 0:
                # Одна очень длинная строка: обрезаем её саму.
                piece = piece[: max(0, READ_MAX_CHARS - 30)] + " … (строка обрезана)"
                numbered.append(piece)
                shown = 1
            break
        numbered.append(piece)
        used += addition
        shown += 1
    actual_last = first + shown - 1 if shown else first - 1
    return {
        "text": "\n".join(numbered),
        "first": first,
        "last": actual_last,
        "total": total,
        "shown": shown,
        "empty": False,
        "out_of_range": False,
    }


def _write_text_file(path: Path, content: str, overwrite: bool) -> None:
    if path.exists() and path.is_dir():
        raise IsADirectoryError(str(path))
    if path.exists() and not overwrite:
        raise _FileExistsError(str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8"))


def _edit_text_file(path: Path, old_text: str, new_text: str, replace_all: bool) -> int:
    if path.is_dir():
        raise IsADirectoryError(str(path))
    if not path.exists():
        raise FileNotFoundError(str(path))
    data = path.read_bytes()
    if len(data) > READ_MAX_BYTES:
        raise _FileTooLargeError(len(data))
    if b"\x00" in data[:8192]:
        raise _BinaryFileError()
    text = _decode_text(data)
    count = text.count(old_text)
    if count == 0:
        raise _TextNotFoundError()
    if count > 1 and not replace_all:
        raise _TextAmbiguousError(count)
    updated = text.replace(old_text, new_text) if replace_all else text.replace(old_text, new_text, 1)
    path.write_bytes(updated.encode("utf-8"))
    return count if replace_all else 1


def _delete_target(path: Path, recursive: bool) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
        return
    if path.is_dir():
        if recursive:
            shutil.rmtree(path)
            return
        try:
            path.rmdir()
        except OSError as exc:
            raise _DirNotEmptyError() from exc
        return
    raise FileNotFoundError(str(path))


def _entry_kind(entry: os.DirEntry) -> str:
    try:
        if entry.is_symlink():
            return "link"
        if entry.is_dir(follow_symlinks=False):
            return "dir"
    except OSError:
        return "file"
    return "file"


def _list_directory_tree(root: Path, depth: int, data_dir: Path | None) -> tuple[list[str], int, bool]:
    lines: list[str] = [str(root)]
    count = 0
    truncated = False

    def visit(directory: Path, level: int, indent: str) -> None:
        nonlocal count, truncated
        if level > depth or truncated:
            return
        try:
            entries = list(os.scandir(directory))
        except OSError:
            return
        entries.sort(key=lambda e: (0 if _entry_kind(e) == "dir" else 1, e.name.lower()))
        for entry in entries:
            if count >= LIST_MAX_ENTRIES:
                truncated = True
                return
            try:
                if is_agent_data_path(entry.path, data_dir):
                    continue
            except (OSError, ValueError):
                pass
            kind = _entry_kind(entry)
            if kind == "dir":
                lines.append(f"{indent}[dir] {entry.name}/")
                count += 1
                if level < depth:
                    visit(Path(entry.path), level + 1, indent + "  ")
                    if truncated:
                        return
            elif kind == "link":
                lines.append(f"{indent}[link] {entry.name}")
                count += 1
            else:
                try:
                    size = entry.stat(follow_symlinks=False).st_size
                except OSError:
                    size = 0
                lines.append(f"{indent}[file] {entry.name} ({_fmt_size(size)})")
                count += 1

    visit(root, 1, "  ")
    return lines, count, truncated


def _find_files(root: Path, query: str, max_results: int, data_dir: Path | None) -> tuple[list[str], bool]:
    needle = query.lower()
    results: list[str] = []
    truncated = False
    root_depth = len(root.parts)

    def on_error(_exc: OSError) -> None:  # недоступные папки пропускаем
        return None

    for dirpath, dirnames, filenames in os.walk(root, topdown=True, onerror=on_error, followlinks=False):
        current = Path(dirpath)
        depth = len(current.parts) - root_depth
        kept: list[str] = []
        for name in sorted(dirnames):
            if name.lower() in FIND_SKIP_DIRS:
                continue
            full = current / name
            try:
                if is_agent_data_path(full, data_dir):
                    continue
            except (OSError, ValueError):
                pass
            if depth + 1 > FIND_MAX_DEPTH:
                continue
            if needle in name.lower():
                if len(results) >= max_results:
                    truncated = True
                    continue
                results.append(str(full))
            kept.append(name)
        dirnames[:] = kept
        for name in sorted(filenames):
            if needle in name.lower():
                if len(results) >= max_results:
                    truncated = True
                    break
                results.append(str(current / name))
        if truncated:
            break
    return results, truncated


# ---------------------------------------------------------------------------
# Исполнитель
# ---------------------------------------------------------------------------

class ToolExecutor:
    """Выполняет вызовы инструментов DeepSeek с проверкой политики и подтверждениями."""

    def __init__(
        self,
        tools: Any,
        workspace_dir: str,
        data_dir: str,
        request_approval: Callable[[dict], Awaitable[bool]],
        workspace_provider: Callable[[], str] | None = None,
        data_dir_provider: Callable[[], str] | None = None,
    ):
        self._tools = tools
        self._workspace_dir = str(workspace_dir)
        self._data_dir = str(data_dir)
        self._request_approval = request_approval
        self._workspace_provider = workspace_provider
        self._data_dir_provider = data_dir_provider

    # ------------------------------------------------------------------
    # Контекст (рабочая папка и папка данных могут меняться во время работы)
    # ------------------------------------------------------------------

    def _workspace(self) -> Path:
        value = self._workspace_dir
        if self._workspace_provider is not None:
            try:
                provided = self._workspace_provider()
                if provided and str(provided).strip():
                    value = str(provided)
            except Exception:
                logger.warning("Не удалось получить рабочую папку от workspace_provider", exc_info=True)
        try:
            return normalize_path(value)
        except (OSError, ValueError, RuntimeError):
            return Path(os.path.abspath(value))

    def _data(self) -> Path:
        value = self._data_dir
        if self._data_dir_provider is not None:
            try:
                provided = self._data_dir_provider()
                if provided and str(provided).strip():
                    value = str(provided)
            except Exception:
                logger.warning("Не удалось получить папку данных от data_dir_provider", exc_info=True)
        try:
            return normalize_path(value)
        except (OSError, ValueError, RuntimeError):
            return Path(os.path.abspath(value))

    @staticmethod
    def _display(path: Path, workspace: Path) -> str:
        try:
            if is_path_within(path, workspace):
                return path.relative_to(workspace).as_posix() or "."
        except (ValueError, OSError):
            pass
        return str(path)

    # ------------------------------------------------------------------
    # Сводки для UI
    # ------------------------------------------------------------------

    @staticmethod
    def summarize(tool: str, args: dict) -> str:
        """Короткая однострочная сводка вызова (<= 200 символов) для событий UI."""
        data = args if isinstance(args, dict) else {}

        def s(key: str) -> str:
            value = data.get(key)
            return "" if value is None else str(value).strip()

        if tool == "powershell":
            text = s("command") or "Команда PowerShell"
        elif tool in ("read_file", "write_file", "edit_file"):
            text = s("path") or "—"
        elif tool == "delete_path":
            text = s("path") or "—"
            if data.get("recursive") is True:
                text = f"{text} (рекурсивно)"
        elif tool == "list_directory":
            text = s("path") or "рабочая папка"
        elif tool == "find_files":
            query = s("query") or "—"
            where = s("path") or "рабочая папка"
            text = f"{query} в {where}"
        elif tool == "launch_program":
            program = s("program") or "—"
            target = s("url") or s("path")
            text = f"{program}: {target}" if target else program
        elif tool == "fetch_url":
            text = s("url") or "—"
        elif tool == "focus_window":
            text = s("title") or "—"
        elif tool == "screenshot":
            text = "Снимок экрана"
        elif tool == "list_windows":
            text = "Список окон"
        else:
            text = tool or "неизвестный инструмент"
        return _clip_one_line(text, TOOL_SUMMARY_LIMIT)

    # ------------------------------------------------------------------
    # Публичный вход
    # ------------------------------------------------------------------

    async def execute(self, name: str, args: dict) -> ToolOutcome:
        if not isinstance(args, dict):
            args = {}
        if name not in TOOL_LABELS:
            return self._finalize(
                ToolOutcome(
                    ok=False,
                    summary=f"Неизвестный инструмент: {_clip_one_line(str(name), 60)}",
                    content=(
                        f"Неизвестный инструмент: {name}. "
                        f"Доступные инструменты: {', '.join(TOOL_LABELS)}."
                    ),
                )
            )
        handler = getattr(self, f"_tool_{name}", None)
        if handler is None:  # pragma: no cover - защита от рассинхронизации списка
            return self._finalize(
                ToolOutcome(ok=False, summary="Инструмент недоступен", content=f"Инструмент {name} недоступен.")
            )
        try:
            outcome = await handler(args)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Инструмент %s завершился необработанной ошибкой", name)
            outcome = ToolOutcome(
                ok=False,
                summary="Внутренняя ошибка инструмента",
                content=(
                    f"Внутренняя ошибка при выполнении инструмента {name}. "
                    "Попробуй другой способ или сообщи пользователю."
                ),
            )
        if not isinstance(outcome, ToolOutcome):  # pragma: no cover
            outcome = ToolOutcome(ok=False, summary="Внутренняя ошибка инструмента", content="Инструмент вернул некорректный результат.")
        return self._finalize(outcome)

    # ------------------------------------------------------------------
    # Лимиты и оформление результата
    # ------------------------------------------------------------------

    @staticmethod
    def _finalize(outcome: ToolOutcome) -> ToolOutcome:
        summary = _clip_one_line(outcome.summary or "", TOOL_SUMMARY_LIMIT)
        if not summary:
            if outcome.denied:
                summary = "Отклонено"
            else:
                summary = "Готово" if outcome.ok else "Ошибка"
        content = (outcome.content or "").strip()
        if not content:
            content = summary
        if len(content) > TOOL_CONTENT_LIMIT:
            content = content[: TOOL_CONTENT_LIMIT - 20].rstrip() + "\n… (вывод обрезан)"
        detail = (outcome.detail or "")[:TOOL_DETAIL_LIMIT]
        return ToolOutcome(
            ok=outcome.ok,
            summary=summary,
            content=content,
            detail=detail,
            denied=outcome.denied,
            screenshot=outcome.screenshot,
        )

    @staticmethod
    def _arg_error(message: str) -> ToolOutcome:
        return ToolOutcome(
            ok=False,
            summary="Ошибка аргументов",
            content=f"Ошибка аргументов инструмента: {message}",
            detail=message,
        )

    @staticmethod
    def _owner_denied(summary: str = "Отклонено владельцем", detail: str = "") -> ToolOutcome:
        return ToolOutcome(
            ok=False,
            denied=True,
            summary=summary,
            content="Действие отклонено владельцем. Не пытайся обойти отказ.",
            detail=detail[:TOOL_DETAIL_LIMIT],
        )

    @staticmethod
    def _policy_denied(reason: str, detail: str = "") -> ToolOutcome:
        return ToolOutcome(
            ok=False,
            denied=True,
            summary="Запрещено политикой безопасности",
            content=f"Действие запрещено политикой безопасности: {reason}",
            detail=(detail or reason)[:TOOL_DETAIL_LIMIT],
        )

    def _policy_denied_decision(self, decision: Decision, detail: str = "") -> ToolOutcome:
        return self._policy_denied(decision.reason, detail=detail)

    # ------------------------------------------------------------------
    # Подтверждения
    # ------------------------------------------------------------------

    def _approval_request(self, *, title: str, detail: str, risk: str, tool: str, args: dict) -> dict:
        return {
            "kind": "tool",
            "title": title,
            "detail": detail[:4000],
            "risk": risk if risk in ("medium", "high") else "medium",
            "tool": tool,
            "argsPreview": self.summarize(tool, args),
        }

    async def _ask(self, request: dict) -> bool:
        try:
            return bool(await self._request_approval(request))
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Не удалось запросить подтверждение владельца — считаем отказом")
            return False

    # ------------------------------------------------------------------
    # powershell
    # ------------------------------------------------------------------

    async def _tool_powershell(self, args: dict) -> ToolOutcome:
        command, error = _require_str(args, "command", allow_empty=False)
        if error is not None or command is None:
            return self._arg_error(error or "некорректная команда")
        command = command.strip()
        timeout = _clamp_int(args.get("timeout_seconds"), 60, 1, 180)
        ws = self._workspace()
        data = self._data()

        decision = classify_powershell(command, str(ws), str(data))
        if decision.action == "block":
            return self._policy_denied_decision(decision, detail=command)
        if decision.action == "confirm":
            request = self._approval_request(
                title="AI просит выполнить команду PowerShell",
                detail=f"{command}\n\nПричина: {decision.reason}",
                risk=decision.risk,
                tool="powershell",
                args=args,
            )
            if not await self._ask(request):
                return self._owner_denied(detail=command)

        fn = getattr(self._tools, "powershell", None)
        if not callable(fn):
            return ToolOutcome(ok=False, summary="Инструмент недоступен", content="Системный инструмент PowerShell недоступен на этом компьютере.")
        try:
            ws.mkdir(parents=True, exist_ok=True)
        except OSError:
            logger.warning("Не удалось создать рабочую папку %s", ws, exc_info=True)

        result = await fn(command, str(ws), float(timeout))
        combined = _result_combined(result, TOOL_CONTENT_LIMIT)
        exit_code = getattr(result, "exit_code", None)
        timed_out = bool(getattr(result, "timed_out", False))
        ok = bool(getattr(result, "ok", exit_code == 0 and not timed_out))

        header = f"exit_code: {exit_code}"
        if timed_out:
            header += f" · таймаут {timeout} с (команда прервана)"
        body = combined.strip() if combined.strip() else "(пустой вывод)"
        content = f"{header}\n{body}"
        if timed_out:
            content += (
                f"\n\nВнимание: команда не завершилась за {timeout} с и была прервана. "
                "Не запускай бесконечные или интерактивные команды."
            )
        detail_budget = 1200
        detail = combined.strip()
        if len(detail) > detail_budget:
            detail = detail[:detail_budget].rstrip() + f"\n… (ещё {len(combined.strip()) - detail_budget} симв.)"
        return ToolOutcome(
            ok=ok,
            summary=_clip_one_line(command, POWERSHELL_SUMMARY_LIMIT),
            content=content,
            detail=detail,
        )

    # ------------------------------------------------------------------
    # read_file
    # ------------------------------------------------------------------

    async def _tool_read_file(self, args: dict) -> ToolOutcome:
        raw_path, error = _require_str(args, "path", allow_empty=False)
        if error is not None or raw_path is None:
            return self._arg_error(error or "некорректный путь")
        ws = self._workspace()
        data = self._data()
        path = normalize_path(raw_path.strip(), ws)
        display = self._display(path, ws)

        if is_agent_data_path(path, data):
            return self._policy_denied("Доступ к служебным данным агента запрещён", detail=str(path))

        start_line = _clamp_int(args.get("start_line"), 1, 1, 10**9)
        raw_end = args.get("end_line")
        end_line: int | None
        if raw_end is None or isinstance(raw_end, bool):
            end_line = None
        else:
            end_line = _clamp_int(raw_end, 0, 1, 10**9) or None
        if end_line is not None and end_line < start_line:
            return self._arg_error("end_line не может быть меньше start_line.")

        try:
            info = await asyncio.to_thread(_read_text_file, path, start_line, end_line)
        except FileNotFoundError:
            return ToolOutcome(
                ok=False,
                summary=f"{display} · файл не найден",
                content=f"Файл не найден: {path}. Проверь путь с помощью list_directory или find_files и не угадывай пути.",
            )
        except IsADirectoryError:
            return ToolOutcome(
                ok=False,
                summary=f"{display} · это папка",
                content=f"Это папка, а не файл: {path}. Используй list_directory, чтобы посмотреть её содержимое.",
            )
        except PermissionError:
            return ToolOutcome(ok=False, summary=f"{display} · нет доступа", content=f"Нет доступа к файлу: {path} (отказано в разрешении).")
        except _BinaryFileError:
            return ToolOutcome(
                ok=False,
                summary=f"{display} · двоичный файл",
                content=f"Файл двоичный (бинарный) и не может быть прочитан как текст: {path}.",
            )
        except _FileTooLargeError as exc:
            size_mb = exc.size / (1024 * 1024)
            return ToolOutcome(
                ok=False,
                summary=f"{display} · файл слишком большой",
                content=f"Файл слишком большой для чтения ({size_mb:.1f} МБ): {path}. Укажи диапазон строк start_line/end_line или работай с файлом через команды.",
            )
        except OSError as exc:
            return ToolOutcome(ok=False, summary=f"{display} · ошибка чтения", content=f"Не удалось прочитать файл {path}: {exc.strerror or exc}.")

        total = info["total"]
        if info.get("empty"):
            return ToolOutcome(ok=True, summary=f"{display} · файл пуст", content=f"Файл пуст: {path} (0 строк).")
        if info.get("out_of_range"):
            return ToolOutcome(
                ok=True,
                summary=f"{display} · строк: 0 (в файле {total})",
                content=f"В файле {path} всего {total} строк — запрошенная строка {info['first']} вне диапазона.",
            )

        first, last, shown = info["first"], info["last"], info["shown"]
        text = info["text"]
        if last < total:
            text += f"\n… (показаны строки {first}–{last} из {total})"
        return ToolOutcome(
            ok=True,
            summary=f"{display} · строки {first}–{last} из {total}",
            content=text,
            detail=f"{path}\nстроки {first}–{last} из {total}, символов: {len(text)}",
        )

    # ------------------------------------------------------------------
    # write_file
    # ------------------------------------------------------------------

    async def _tool_write_file(self, args: dict) -> ToolOutcome:
        raw_path, error = _require_str(args, "path", allow_empty=False)
        if error is not None or raw_path is None:
            return self._arg_error(error or "некорректный путь")
        content, error = _require_str(args, "content", allow_empty=True)
        if error is not None or content is None:
            return self._arg_error(error or "некорректное содержимое")
        if len(content) > WRITE_MAX_CHARS:
            return self._arg_error(
                f"слишком большой файл: {len(content)} символов (максимум {WRITE_MAX_CHARS}). Разбей запись на несколько частей."
            )
        overwrite = args.get("overwrite") is not False

        ws = self._workspace()
        data = self._data()
        path = normalize_path(raw_path.strip(), ws)
        display = self._display(path, ws)

        decision = classify_write(path, ws, data)
        if decision.action == "block":
            return self._policy_denied_decision(decision, detail=str(path))
        if decision.action == "confirm":
            request = self._approval_request(
                title="AI просит записать файл вне рабочей папки",
                detail=f"{path}\nРазмер: {len(content)} символов.\nПричина: {decision.reason}",
                risk=decision.risk,
                tool="write_file",
                args=args,
            )
            if not await self._ask(request):
                return self._owner_denied(detail=str(path))

        try:
            await asyncio.to_thread(_write_text_file, path, content, overwrite)
        except _FileExistsError:
            return ToolOutcome(
                ok=False,
                summary=f"{display} · файл уже существует",
                content=f"Файл уже существует: {path}. Укажи overwrite=true, если его нужно перезаписать, или используй edit_file.",
            )
        except IsADirectoryError:
            return ToolOutcome(ok=False, summary=f"{display} · это папка", content=f"По пути находится папка, а не файл: {path}. Запись невозможна.")
        except PermissionError:
            return ToolOutcome(ok=False, summary=f"{display} · нет доступа", content=f"Нет прав на запись файла: {path} (отказано в разрешении).")
        except OSError as exc:
            return ToolOutcome(ok=False, summary=f"{display} · ошибка записи", content=f"Не удалось записать файл {path}: {exc.strerror or exc}.")

        return ToolOutcome(
            ok=True,
            summary=f"{display} · {len(content)} символов",
            content=f"Файл записан: {path} ({len(content)} символов, {len(content.encode('utf-8'))} байт).",
            detail=str(path),
        )

    # ------------------------------------------------------------------
    # edit_file
    # ------------------------------------------------------------------

    async def _tool_edit_file(self, args: dict) -> ToolOutcome:
        raw_path, error = _require_str(args, "path", allow_empty=False)
        if error is not None or raw_path is None:
            return self._arg_error(error or "некорректный путь")
        old_text, error = _require_str(args, "old_text", allow_empty=False)
        if error is not None or old_text is None:
            return self._arg_error(error or "некорректный old_text")
        new_text, error = _require_str(args, "new_text", allow_empty=True)
        if error is not None or new_text is None:
            return self._arg_error(error or "некорректный new_text")
        replace_all = args.get("replace_all") is True

        ws = self._workspace()
        data = self._data()
        path = normalize_path(raw_path.strip(), ws)
        display = self._display(path, ws)

        decision = classify_write(path, ws, data)
        if decision.action == "block":
            return self._policy_denied_decision(decision, detail=str(path))
        if decision.action == "confirm":
            request = self._approval_request(
                title="AI просит изменить файл вне рабочей папки",
                detail=f"{path}\nПричина: {decision.reason}",
                risk=decision.risk,
                tool="edit_file",
                args=args,
            )
            if not await self._ask(request):
                return self._owner_denied(detail=str(path))

        try:
            replaced = await asyncio.to_thread(_edit_text_file, path, old_text, new_text, replace_all)
        except FileNotFoundError:
            return ToolOutcome(
                ok=False,
                summary=f"{display} · файл не найден",
                content=f"Файл не найден: {path}. Сначала создай его через write_file или проверь путь.",
            )
        except IsADirectoryError:
            return ToolOutcome(ok=False, summary=f"{display} · это папка", content=f"Это папка, а не файл: {path}. Редактировать папку нельзя.")
        except _BinaryFileError:
            return ToolOutcome(ok=False, summary=f"{display} · двоичный файл", content=f"Файл двоичный (бинарный) — редактирование текста невозможно: {path}.")
        except _FileTooLargeError:
            return ToolOutcome(ok=False, summary=f"{display} · файл слишком большой", content=f"Файл слишком большой для редактирования: {path}.")
        except _TextNotFoundError:
            return ToolOutcome(
                ok=False,
                summary=f"{display} · фрагмент не найден",
                content=(
                    f"Фрагмент old_text не найден в файле {path}. "
                    "Прочитай файл через read_file и используй точный текст без номеров строк."
                ),
            )
        except _TextAmbiguousError as exc:
            return ToolOutcome(
                ok=False,
                summary=f"{display} · фрагмент встречается {exc.count} раз",
                content=(
                    f"Фрагмент old_text встречается в файле {path} {exc.count} раз(а). "
                    "Укажи более длинный уникальный фрагмент (с окружающими строками) или replace_all=true."
                ),
            )
        except PermissionError:
            return ToolOutcome(ok=False, summary=f"{display} · нет доступа", content=f"Нет прав на изменение файла: {path} (отказано в разрешении).")
        except OSError as exc:
            return ToolOutcome(ok=False, summary=f"{display} · ошибка записи", content=f"Не удалось изменить файл {path}: {exc.strerror or exc}.")

        return ToolOutcome(
            ok=True,
            summary=f"{display} · заменено {replaced}",
            content=f"Файл изменён: {path}. Заменено вхождений: {replaced}.",
            detail=str(path),
        )

    # ------------------------------------------------------------------
    # delete_path
    # ------------------------------------------------------------------

    async def _tool_delete_path(self, args: dict) -> ToolOutcome:
        raw_path, error = _require_str(args, "path", allow_empty=False)
        if error is not None or raw_path is None:
            return self._arg_error(error or "некорректный путь")
        recursive = args.get("recursive") is True

        ws = self._workspace()
        data = self._data()
        path = normalize_path(raw_path.strip(), ws)
        display = self._display(path, ws)

        decision = classify_delete(path, ws, data)
        if decision.action == "block":
            return self._policy_denied_decision(decision, detail=str(path))
        # classify_delete для обычных путей всегда возвращает confirm (риск high)
        detail_lines = [str(path)]
        if recursive:
            detail_lines.append("Удаление папки со всем содержимым (рекурсивно).")
        detail_lines.append(f"Причина: {decision.reason}")
        request = self._approval_request(
            title="AI просит удалить файл/папку",
            detail="\n".join(detail_lines),
            risk="high",
            tool="delete_path",
            args=args,
        )
        if not await self._ask(request):
            return self._owner_denied(detail=str(path))

        try:
            await asyncio.to_thread(_delete_target, path, recursive)
        except FileNotFoundError:
            return ToolOutcome(ok=False, summary=f"{display} · путь не найден", content=f"Путь не найден: {path}. Возможно, он уже удалён.")
        except _DirNotEmptyError:
            return ToolOutcome(
                ok=False,
                summary=f"{display} · папка не пуста",
                content=f"Папка не пуста: {path}. Укажи recursive=true, чтобы удалить её со всем содержимым.",
            )
        except PermissionError:
            return ToolOutcome(ok=False, summary=f"{display} · нет доступа", content=f"Нет прав на удаление: {path} (отказано в разрешении).")
        except OSError as exc:
            return ToolOutcome(ok=False, summary=f"{display} · ошибка удаления", content=f"Не удалось удалить {path}: {exc.strerror or exc}.")

        return ToolOutcome(
            ok=True,
            summary=f"Удалено: {display}",
            content=f"Удалено: {path}" + (" (рекурсивно)" if recursive else ""),
            detail=str(path),
        )

    # ------------------------------------------------------------------
    # list_directory
    # ------------------------------------------------------------------

    async def _tool_list_directory(self, args: dict) -> ToolOutcome:
        raw_path = args.get("path")
        if raw_path is not None and not isinstance(raw_path, str):
            return self._arg_error("параметр «path» должен быть строкой")
        depth = _clamp_int(args.get("depth"), 1, 1, 3)
        ws = self._workspace()
        data = self._data()
        if raw_path and raw_path.strip():
            root = normalize_path(raw_path.strip(), ws)
            display = str(root)
        else:
            root = ws
            display = "."
        if is_agent_data_path(root, data):
            return self._policy_denied("Доступ к служебным данным агента запрещён", detail=str(root))

        def _is_dir(p: Path) -> bool:
            try:
                return p.is_dir()
            except OSError:
                return False

        try:
            exists = await asyncio.to_thread(root.exists)
        except OSError:
            exists = False
        if not exists:
            return ToolOutcome(
                ok=False,
                summary=f"{str(root)} · папка не найдена",
                content=f"Папка не найдена: {root}. Проверь путь; без path показывается рабочая папка AI.",
            )
        if not await asyncio.to_thread(_is_dir, root):
            return ToolOutcome(ok=False, summary=f"{str(root)} · это не папка", content=f"Это не папка: {root}. Для чтения файла используй read_file.")

        lines, count, truncated = await asyncio.to_thread(_list_directory_tree, root, depth, data)
        content = "\n".join(lines)
        if count == 0:
            content += "\n(папка пуста)"
        if truncated:
            content += f"\n… (показаны первые {LIST_MAX_ENTRIES} объектов — список обрезан)"
        summary = f"{display} · объектов: {count}" + (" (список обрезан)" if truncated else "")
        return ToolOutcome(ok=True, summary=summary, content=content, detail=f"{root}\nобъектов: {count}")

    # ------------------------------------------------------------------
    # find_files
    # ------------------------------------------------------------------

    async def _tool_find_files(self, args: dict) -> ToolOutcome:
        query, error = _require_str(args, "query", allow_empty=False)
        if error is not None or query is None:
            return self._arg_error(error or "некорректный query")
        query = query.strip()
        raw_path = args.get("path")
        if raw_path is not None and not isinstance(raw_path, str):
            return self._arg_error("параметр «path» должен быть строкой")
        max_results = _clamp_int(args.get("max_results"), 50, 1, 100)
        ws = self._workspace()
        data = self._data()
        if raw_path and raw_path.strip():
            root = normalize_path(raw_path.strip(), ws)
            display = str(root)
        else:
            root = ws
            display = "рабочая папка"
        if is_agent_data_path(root, data):
            return self._policy_denied("Доступ к служебным данным агента запрещён", detail=str(root))

        try:
            exists = await asyncio.to_thread(root.is_dir)
        except OSError:
            exists = False
        if not exists:
            return ToolOutcome(ok=False, summary=f"{str(root)} · папка не найдена", content=f"Папка для поиска не найдена: {root}.")

        results, truncated = await asyncio.to_thread(_find_files, root, query, max_results, data)
        if not results:
            content = "Ничего не найдено."
        else:
            content = "\n".join(results)
            if truncated:
                content += f"\n… (показаны первые {len(results)} результатов; совпадений больше — уточни запрос)"
        summary = f"«{_clip_one_line(query, 60)}» в {display} · найдено {len(results)}"
        return ToolOutcome(ok=True, summary=summary, content=content, detail=f"{root}\nнайдено: {len(results)}")

    # ------------------------------------------------------------------
    # launch_program
    # ------------------------------------------------------------------

    async def _tool_launch_program(self, args: dict) -> ToolOutcome:
        program, error = _require_str(args, "program", allow_empty=False)
        if error is not None or program is None:
            return self._arg_error(error or "некорректная программа")
        program = program.strip().lower()
        if program not in LAUNCH_PROGRAMS:
            return self._arg_error(f"неизвестная программа «{_clip_one_line(program, 40)}». Допустимо: {', '.join(LAUNCH_PROGRAMS)}.")
        raw_path = args.get("path")
        raw_url = args.get("url")
        if raw_path is not None and not isinstance(raw_path, str):
            return self._arg_error("параметр «path» должен быть строкой")
        if raw_url is not None and not isinstance(raw_url, str):
            return self._arg_error("параметр «url» должен быть строкой")
        raw_path = (raw_path or "").strip()
        raw_url = (raw_url or "").strip()

        ws = self._workspace()
        data = self._data()
        path_text: str | None = None
        url_text: str | None = None

        if raw_url:
            if not _valid_http_url(raw_url):
                return self._arg_error("url должен начинаться с http:// или https:// и содержать адрес сайта")
            if _LOCAL_PANEL_RE.search(raw_url):
                return self._policy_denied("Доступ к локальной панели агента запрещён", detail=raw_url)
            url_text = raw_url
        if raw_path:
            resolved = normalize_path(raw_path, ws)
            if is_agent_data_path(resolved, data):
                return self._policy_denied("Доступ к служебным данным агента запрещён", detail=str(resolved))
            path_text = str(resolved)

        fn = getattr(self._tools, "launch_program", None)
        if not callable(fn):
            return ToolOutcome(ok=False, summary="Инструмент недоступен", content="Запуск программ недоступен на этом компьютере.")
        result = await fn(program, path=path_text, url=url_text)
        ok = bool(getattr(result, "ok", False))
        text = _result_combined(result).strip()
        target = url_text or path_text or ""
        summary = f"{program}: {target}" if target else program
        if ok:
            content = text or f"Программа {program} запущена."
            return ToolOutcome(ok=True, summary=summary, content=content, detail=text[:1200])
        content = f"Не удалось запустить {program}." + (f"\n{text}" if text else "")
        return ToolOutcome(ok=False, summary=summary, content=content, detail=text[:1200])

    # ------------------------------------------------------------------
    # screenshot
    # ------------------------------------------------------------------

    async def _tool_screenshot(self, args: dict) -> ToolOutcome:
        fn = getattr(self._tools, "screenshot", None)
        if not callable(fn):
            return ToolOutcome(ok=False, summary="Инструмент недоступен", content="Скриншот недоступен на этом компьютере.")
        result = await asyncio.to_thread(fn, "ai")
        ok = bool(getattr(result, "ok", False))
        if not ok:
            err = getattr(result, "error", None) or "неизвестная ошибка"
            return ToolOutcome(ok=False, summary="Скриншот не удался", content=f"Не удалось сделать скриншот: {err}.")
        data = getattr(result, "data", None)
        if not data:
            return ToolOutcome(ok=False, summary="Скриншот не удался", content="Не удалось сделать скриншот: пустые данные изображения.")
        width = _clamp_int(getattr(result, "width", 0), 0, 0, 100000)
        height = _clamp_int(getattr(result, "height", 0), 0, 0, 100000)
        shot_path = str(getattr(result, "path", "") or "")
        raw_bytes = data if isinstance(data, (bytes, bytearray)) else bytes(data)
        shot = {"data": bytes(raw_bytes), "width": width, "height": height, "path": shot_path}
        return ToolOutcome(
            ok=True,
            summary=f"Снимок экрана {width}x{height}",
            content=(
                f"Скриншот сохранён: {shot_path} ({width}x{height}). "
                "Пользователь видит изображение в чате; ты не можешь анализировать пиксели — "
                "используй его как приложение к отчёту."
            ),
            detail=shot_path,
            screenshot=shot,
        )

    # ------------------------------------------------------------------
    # fetch_url
    # ------------------------------------------------------------------

    async def _tool_fetch_url(self, args: dict) -> ToolOutcome:
        url, error = _require_str(args, "url", allow_empty=False)
        if error is not None or url is None:
            return self._arg_error(error or "некорректный url")
        url = url.strip()
        if not _valid_http_url(url):
            return self._arg_error("url должен начинаться с http:// или https:// и содержать адрес сайта")
        if _LOCAL_PANEL_RE.search(url):
            return self._policy_denied("Доступ к локальной панели агента запрещён", detail=url)

        fn = getattr(self._tools, "fetch_url", None)
        if not callable(fn):
            return ToolOutcome(ok=False, summary="Инструмент недоступен", content="Запрос к сайтам недоступен на этом компьютере.")
        result = await fn(url)
        ok = bool(getattr(result, "ok", False))
        text = _result_combined(result).strip()
        exit_code = getattr(result, "exit_code", None)
        summary = _clip_one_line(url, 160)
        if ok:
            content = text or "(пустой ответ)"
        else:
            content = f"Не удалось получить страницу (exit_code: {exit_code})." + (f"\n{text}" if text else "")
        return ToolOutcome(ok=ok, summary=summary, content=content, detail=text[:1200])

    # ------------------------------------------------------------------
    # list_windows
    # ------------------------------------------------------------------

    async def _tool_list_windows(self, args: dict) -> ToolOutcome:
        fn = getattr(self._tools, "list_windows", None)
        if not callable(fn):
            return ToolOutcome(ok=False, summary="Инструмент недоступен", content="Список окон недоступен на этом компьютере.")
        result = await fn()
        ok = bool(getattr(result, "ok", False))
        text = _result_combined(result).strip()
        exit_code = getattr(result, "exit_code", None)
        if ok:
            content = text or "(открытых окон не найдено)"
        else:
            content = f"Не удалось получить список окон (exit_code: {exit_code})." + (f"\n{text}" if text else "")
        return ToolOutcome(ok=ok, summary="Список окон", content=content, detail=text[:1200])

    # ------------------------------------------------------------------
    # focus_window
    # ------------------------------------------------------------------

    async def _tool_focus_window(self, args: dict) -> ToolOutcome:
        title, error = _require_str(args, "title", allow_empty=False)
        if error is not None or title is None:
            return self._arg_error(error or "некорректный заголовок окна")
        title = " ".join(title.split())
        if len(title) > 200:
            return self._arg_error("слишком длинный заголовок окна (максимум 200 символов)")
        fn = getattr(self._tools, "focus_window", None)
        if not callable(fn):
            return ToolOutcome(ok=False, summary="Инструмент недоступен", content="Управление окнами недоступно на этом компьютере.")
        result = await fn(title)
        ok = bool(getattr(result, "ok", False))
        text = _result_combined(result).strip()
        exit_code = getattr(result, "exit_code", None)
        summary = f"Фокус на окно: {title}"
        if ok:
            content = text or f"Фокус переведён на окно «{title}»."
        else:
            content = f"Не удалось переключиться на окно «{title}» (exit_code: {exit_code})." + (f"\n{text}" if text else "")
        return ToolOutcome(ok=ok, summary=summary, content=content, detail=text[:1200])
