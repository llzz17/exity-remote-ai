"""Системные инструменты AI-агента EXITY REMOTE AI.

- PowerShell (асинхронно, UTF-8, таймаут с убийством дерева процессов)
- запуск программ (vscode/browser/explorer/notepad/calculator/terminal)
- безопасный GET-запрос к сайту (SSRF-защита, ручные редиректы, лимит тела)
- список/фокус окон (Win32)
- скриншот основного экрана в JPEG
"""

from __future__ import annotations

import asyncio
import base64
import ctypes
import io
import ipaddress
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.parse
import webbrowser
import xml.etree.ElementTree as ET
from ctypes import wintypes
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path

import httpx
import mss
from PIL import Image

_IS_WINDOWS = os.name == "nt"
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if _IS_WINDOWS else 0
_CREATE_NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0) if _IS_WINDOWS else 0

try:
    _LANCZOS = Image.Resampling.LANCZOS
except AttributeError:  # pragma: no cover
    _LANCZOS = Image.LANCZOS

_PS_MAX_COMMAND = 20000
_PS_TIMEOUT_MIN, _PS_TIMEOUT_MAX = 1.0, 300.0
_PS_PREFIX = (
    # Прогресс-записи PowerShell при перенаправленном stderr идут CLIXML-мусором — отключаем.
    "$ProgressPreference = 'SilentlyContinue'; "
    "try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }; "
    "try { $OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }; "
)

_SUPPORTED_PROGRAMS = ("vscode", "browser", "explorer", "notepad", "calculator", "terminal")

_SCREENSHOT_MAX_WIDTH = 1280
_SCREENSHOT_QUALITY = 70

_FETCH_MAX_BYTES = 600 * 1024
_FETCH_MAX_TEXT_CHARS = 12000
_FETCH_MAX_REDIRECTS = 3
_FETCH_TIMEOUT_MIN, _FETCH_TIMEOUT_MAX = 1.0, 60.0
_FETCH_TIMEOUT_DEFAULT = 20.0
_HTML_MIME_TYPES = frozenset({"text/html", "application/xhtml+xml"})
_TEXT_MIME_HINTS = (
    "text/", "application/json", "application/xml", "application/xhtml+xml",
    "application/javascript", "application/x-javascript", "application/rss+xml",
    "application/atom+xml", "application/ld+json",
)
_ALWAYS_BLOCKED_V4 = tuple(
    ipaddress.ip_network(net)
    for net in ("100.64.0.0/10", "0.0.0.0/8", "192.0.0.0/24", "198.18.0.0/15", "240.0.0.0/4")
)
_BLOCKED_V6 = tuple(ipaddress.ip_network(net) for net in ("::/128", "fc00::/7", "fe80::/10", "ff00::/8"))


# ---------------------------------------------------------------------------
# Результаты
# ---------------------------------------------------------------------------
@dataclass
class CommandResult:
    ok: bool
    exit_code: int | None
    stdout: str
    stderr: str
    duration_ms: int
    timed_out: bool = False

    def combined(self, limit: int = 12000) -> str:
        """stdout + stderr, обрезанные до limit символов с сохранением начала и конца."""
        try:
            max_len = int(limit)
        except (TypeError, ValueError):
            max_len = 12000
        max_len = max(200, max_len)
        stdout = (self.stdout or "").rstrip()
        stderr = (self.stderr or "").rstrip()
        text = stdout
        if stderr:
            text = f"{text}\n{stderr}" if text else stderr
        if len(text) <= max_len:
            return text
        marker = "\n…[сокращено]…\n"
        keep = max(0, max_len - len(marker))
        head_len = int(keep * 0.6)
        tail_len = keep - head_len
        tail = text[-tail_len:] if tail_len > 0 else ""
        return text[:head_len] + marker + tail


@dataclass
class ScreenshotResult:
    ok: bool
    path: str = ""
    data: bytes = b""
    width: int = 0
    height: int = 0
    error: str = ""


def _fail(stderr: str, *, exit_code: int | None = None, duration_ms: int = 0, stdout: str = "", timed_out: bool = False) -> CommandResult:
    return CommandResult(ok=False, exit_code=exit_code, stdout=stdout, stderr=stderr, duration_ms=duration_ms, timed_out=timed_out)


def _elapsed_ms(start: float) -> int:
    return int(round((time.perf_counter() - start) * 1000))


def _clamp_float(value: object, low: float, high: float, default: float) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        number = default
    if number != number or number in (float("inf"), float("-inf")):
        number = default
    return min(high, max(low, number))


# ---------------------------------------------------------------------------
# PowerShell
# ---------------------------------------------------------------------------
def _find_powershell() -> str:
    if _IS_WINDOWS:
        for name in ("powershell.exe", "powershell"):
            found = shutil.which(name)
            if found:
                return found
        system_root = os.environ.get("SystemRoot") or r"C:\Windows"
        classic = Path(system_root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        if classic.is_file():
            return str(classic)
    for name in ("pwsh", "pwsh.exe"):
        found = shutil.which(name)
        if found:
            return found
    return "powershell.exe" if _IS_WINDOWS else "pwsh"


def _decode_output(data: bytes) -> str:
    """UTF-8 (основной) → cp1251/cp866/mbcs → utf-8 с заменой."""
    if not data:
        return ""
    try:
        text = data.decode("utf-8")
        return text[1:] if text.startswith("\ufeff") else text
    except UnicodeDecodeError:
        pass
    encodings = ["utf-8-sig"]
    if _IS_WINDOWS:
        encodings.extend(["cp1251", "cp866", "mbcs"])
    for encoding in encodings:
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


_CLIXML_ESCAPE_RE = re.compile(r"_x([0-9A-Fa-f]{4})_")


def _unescape_clixml(text: str) -> str:
    """Раскодировать _xHHHH_-экранирование CR/LF и прочих символов в CLIXML."""
    if not text or "_x" not in text:
        return text or ""
    return _CLIXML_ESCAPE_RE.sub(lambda match: chr(int(match.group(1), 16)), text)


def clean_clixml(text: str) -> str:
    """Превратить CLIXML-блоки stderr Windows PowerShell в читаемый текст.

    При перенаправленном stderr PowerShell 5.1 пишет потоки ошибок/предупреждений/
    прогресса/информации в виде CLIXML. Прогресс и information (Write-Host и так
    попадает в stdout) отбрасываем, ошибки и предупреждения оставляем обычными строками.
    """
    if not text:
        return ""
    if "CLIXML" not in text:
        return text
    parts = re.split(r"#<\s*CLIXML\s*", text)
    pieces: list[str] = [parts[0]]
    for part in parts[1:]:
        end = part.find("</Objs>")
        if end == -1:
            # обрезанный блок (например, процесс убит по таймауту) — отбрасываем
            continue
        payload = part[: end + len("</Objs>")]
        remainder = part[end + len("</Objs>"):].lstrip("\r\n")
        messages: list[str] = []
        try:
            root = ET.fromstring(payload)
        except ET.ParseError:
            root = None
        if root is not None:
            for node in list(root):
                tag = node.tag.rsplit("}", 1)[-1]
                kind = (node.attrib.get("S") or "").strip().lower()
                if tag == "S" and kind in ("error", "warning", "verbose", "debug"):
                    value = _unescape_clixml(node.text or "").strip()
                    if value:
                        messages.append(value)
                # Obj (progress, information и пр.) не показываем
        if messages:
            pieces.append("\n".join(messages) + "\n")
        if remainder:
            pieces.append(remainder)
    cleaned = "".join(pieces)
    lines = [line for line in cleaned.splitlines() if not line.lstrip().startswith("#< CLIXML")]
    return "\n".join(lines).strip("\n")


def _build_powershell_args(executable: str, command: str) -> list[str]:
    script = _PS_PREFIX + command
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return [executable, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded]


# ---------------------------------------------------------------------------
# URL / сеть
# ---------------------------------------------------------------------------
def validate_http_url(raw: str) -> tuple[str | None, str | None]:
    """Проверить http(s)-URL без учётных данных. Вернуть (очищенный URL, None) либо (None, ошибка)."""
    if not isinstance(raw, str):
        return None, "Некорректная ссылка."
    value = raw.strip()
    if not value:
        return None, "Пустая ссылка."
    if len(value) > 4096:
        return None, "Слишком длинная ссылка."
    if any(ord(ch) < 32 for ch in value):
        return None, "Ссылка содержит недопустимые символы."
    try:
        parsed = urllib.parse.urlsplit(value)
    except ValueError:
        return None, "Некорректная ссылка."
    if parsed.scheme.lower() not in ("http", "https"):
        return None, "Разрешены только ссылки http:// или https://."
    if not parsed.netloc or not parsed.hostname:
        return None, "В ссылке не указан адрес сайта."
    if parsed.username is not None or parsed.password is not None:
        return None, "Ссылки с именем пользователя или паролем запрещены."
    try:
        port = parsed.port
    except ValueError:
        return None, "Некорректный порт в ссылке."
    if port is not None and not (0 < port < 65536):
        return None, "Некорректный порт в ссылке."
    return value, None


def _ip_is_blocked(ip_text: str) -> bool:
    """True, если IP локальный/служебный/зарезервированный (SSRF-защита)."""
    try:
        text = str(ip_text).split("%", 1)[0]
        ip = ipaddress.ip_address(text)
    except ValueError:
        return True
    candidates: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [ip]
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        candidates.append(ip.ipv4_mapped)
    for candidate in candidates:
        if (
            candidate.is_private
            or candidate.is_loopback
            or candidate.is_link_local
            or candidate.is_multicast
            or candidate.is_unspecified
            or candidate.is_reserved
            or not candidate.is_global
        ):
            return True
        if isinstance(candidate, ipaddress.IPv4Address):
            if any(candidate in network for network in _ALWAYS_BLOCKED_V4):
                return True
        elif any(candidate in network for network in _BLOCKED_V6):
            return True
    return False


def _sort_ip_key(ip_text: str) -> str:
    return ip_text


def html_to_text(markup: str) -> str:
    """HTML → читаемый текст: без script/style, с декодированием сущностей и схлопыванием пробелов."""

    class _Extractor(HTMLParser):
        _SKIP = frozenset({"script", "style", "noscript", "template", "svg", "canvas", "iframe", "object"})
        _BLOCK = frozenset({
            "p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section",
            "article", "header", "footer", "main", "aside", "nav", "ul", "ol", "table",
            "blockquote", "pre", "hr", "title", "form", "fieldset", "figure", "figcaption",
            "details", "summary", "dt", "dd",
        })

        def __init__(self) -> None:
            super().__init__(convert_charrefs=True)
            self.parts: list[str] = []
            self._skip_depth = 0

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            name = tag.lower()
            if name in self._SKIP:
                self._skip_depth += 1
                return
            if name in self._BLOCK:
                self.parts.append("\n")
            elif name in ("td", "th"):
                self.parts.append(" ")

        def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            name = tag.lower()
            if name in self._BLOCK:
                self.parts.append("\n")

        def handle_endtag(self, tag: str) -> None:
            name = tag.lower()
            if name in self._SKIP:
                if self._skip_depth > 0:
                    self._skip_depth -= 1
                return
            if name in self._BLOCK:
                self.parts.append("\n")

        def handle_data(self, data: str) -> None:
            if self._skip_depth == 0:
                self.parts.append(data)

    parser = _Extractor()
    try:
        parser.feed(markup or "")
        parser.close()
    except Exception:
        pass
    text = "".join(parser.parts)
    text = re.sub(r"[^\S\n]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{2,}", "\n\n", text)
    return text.strip()


def detect_charset(content_type: str, body: bytes) -> str | None:
    """Кодировка из Content-Type или <meta charset> в первых 4 КиБ."""
    match = re.search(r"charset\s*=\s*[\"']?([A-Za-z0-9_\-:.]+)", content_type or "", re.IGNORECASE)
    if match:
        return match.group(1)
    head = (body or b"")[:4096].decode("latin-1", errors="ignore")
    match = re.search(r"<meta[^>]+charset\s*=\s*[\"']?\s*([A-Za-z0-9_\-:.]+)", head, re.IGNORECASE)
    if match:
        return match.group(1)
    return None


def decode_body(body: bytes, charset: str | None) -> str:
    if charset:
        try:
            return body.decode(charset, errors="replace")
        except LookupError:
            pass
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        return body.decode("utf-8", errors="replace")


def _looks_like_html(body: bytes) -> bool:
    head = (body or b"")[:1024].lower()
    return any(token in head for token in (b"<html", b"<!doctype html", b"<body", b"<head"))


def truncate_text(text: str, limit: int = _FETCH_MAX_TEXT_CHARS) -> str:
    """Обрезать текст страницы до limit символов."""
    if not isinstance(text, str):
        return ""
    try:
        max_len = int(limit)
    except (TypeError, ValueError):
        max_len = _FETCH_MAX_TEXT_CHARS
    max_len = max(0, max_len)
    return text if len(text) <= max_len else text[:max_len]


# ---------------------------------------------------------------------------
# Окна (Win32)
# ---------------------------------------------------------------------------
_USER32 = None


def _get_user32():
    global _USER32
    if not _IS_WINDOWS:
        return None
    if _USER32 is None:
        try:
            lib = ctypes.WinDLL("user32", use_last_error=True)
            lib.IsWindowVisible.argtypes = [wintypes.HWND]
            lib.IsWindowVisible.restype = wintypes.BOOL
            lib.GetWindowTextLengthW.argtypes = [wintypes.HWND]
            lib.GetWindowTextLengthW.restype = ctypes.c_int
            lib.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
            lib.GetWindowTextW.restype = ctypes.c_int
            lib.IsIconic.argtypes = [wintypes.HWND]
            lib.IsIconic.restype = wintypes.BOOL
            lib.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
            lib.ShowWindow.restype = wintypes.BOOL
            lib.SetForegroundWindow.argtypes = [wintypes.HWND]
            lib.SetForegroundWindow.restype = wintypes.BOOL
            lib.BringWindowToTop.argtypes = [wintypes.HWND]
            lib.BringWindowToTop.restype = wintypes.BOOL
            enum_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
            lib.EnumWindows.argtypes = [enum_type, wintypes.LPARAM]
            lib.EnumWindows.restype = wintypes.BOOL
            _USER32 = lib
        except Exception:
            _USER32 = None
    return _USER32


def _enum_windows(limit: int = 300) -> list[tuple[int, str]]:
    """Видимые окна верхнего уровня с непустым заголовком: [(hwnd, title), ...] в z-порядке."""
    user32 = _get_user32()
    if user32 is None:
        return []
    results: list[tuple[int, str]] = []
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def callback(hwnd, _lparam):
        try:
            if user32.IsWindowVisible(hwnd):
                length = int(user32.GetWindowTextLengthW(hwnd))
                if length > 0:
                    buffer = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, buffer, length + 1)
                    title = buffer.value.strip()
                    if title:
                        results.append((int(hwnd), title))
                        if len(results) >= limit:
                            return False
        except Exception:
            pass
        return True

    user32.EnumWindows(enum_proc(callback), 0)
    return results


# ---------------------------------------------------------------------------
# Запуск программ
# ---------------------------------------------------------------------------
def _find_vscode() -> str | None:
    for name in ("code.cmd", "code.exe", "code"):
        found = shutil.which(name)
        if found:
            return found
    candidates: list[Path] = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidates.append(Path(local) / "Programs" / "Microsoft VS Code" / "Code.exe")
    for env_name in ("ProgramFiles", "ProgramFiles(x86)"):
        base = os.environ.get(env_name)
        if base:
            candidates.append(Path(base) / "Microsoft VS Code" / "Code.exe")
    for candidate in candidates:
        try:
            if candidate.is_file():
                return str(candidate)
        except OSError:
            continue
    return None


def _sanitize_prefix(prefix: str) -> str:
    raw = prefix if isinstance(prefix, str) else ""
    cleaned = re.sub(r"[^0-9A-Za-z_\-\u0400-\u04FF]+", "_", raw).strip("_.-")
    cleaned = cleaned[:40]
    return cleaned or "screen"


class SystemTools:
    """Системные действия AI-агента (без подтверждений — политика в policy/orchestrator)."""

    def __init__(self, screenshots_dir: str | Path, home_dir: str | Path | None = None) -> None:
        self._screenshots_dir = Path(screenshots_dir).expanduser()
        self._home_dir = Path(home_dir).expanduser() if home_dir is not None else Path.home()

    # ------------------------------------------------------------- PowerShell
    async def powershell(self, command: str, cwd: str, timeout_seconds: float = 60.0) -> CommandResult:
        start = time.perf_counter()
        if not isinstance(command, str) or not command.strip():
            return _fail("Пустая команда PowerShell.")
        if len(command) > _PS_MAX_COMMAND:
            return _fail(f"Команда слишком длинная (максимум {_PS_MAX_COMMAND} символов).")
        raw_cwd = ""
        if cwd is not None and isinstance(cwd, (str, os.PathLike)):
            raw_cwd = str(cwd).strip()
        if not raw_cwd:
            return _fail("Не указана рабочая папка.")
        try:
            cwd_path = Path(os.path.expanduser(raw_cwd))
        except (OSError, ValueError):
            return _fail("Некорректная рабочая папка.")
        try:
            if not cwd_path.exists():
                return _fail(f"Рабочая папка не найдена: {raw_cwd}")
            if not cwd_path.is_dir():
                return _fail(f"Рабочая папка не является папкой: {raw_cwd}")
        except OSError as exc:
            return _fail(f"Не удалось проверить рабочую папку: {exc}")

        timeout = _clamp_float(timeout_seconds, _PS_TIMEOUT_MIN, _PS_TIMEOUT_MAX, 60.0)
        args = _build_powershell_args(_find_powershell(), command)
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"

        try:
            proc = await asyncio.create_subprocess_exec(
                *args,
                cwd=str(cwd_path),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                creationflags=_CREATE_NO_WINDOW,
            )
        except (OSError, ValueError) as exc:
            return _fail(f"Не удалось запустить PowerShell: {exc}", duration_ms=_elapsed_ms(start))

        # Читаем stdout/stderr собственными задачами в общие буферы: так при таймауте
        # уже полученный частичный вывод не теряется (communicate() при отмене его выбрасывает).
        out_buffer = bytearray()
        err_buffer = bytearray()

        async def _pump(stream, buffer: bytearray) -> None:
            try:
                while True:
                    chunk = await stream.read(65536)
                    if not chunk:
                        break
                    buffer.extend(chunk)
            except (asyncio.CancelledError, Exception):
                return

        readers = [
            asyncio.create_task(_pump(proc.stdout, out_buffer)),
            asyncio.create_task(_pump(proc.stderr, err_buffer)),
        ]
        timed_out = False
        try:
            await asyncio.wait_for(proc.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            timed_out = True
            await self._terminate_process_tree(proc)
        except Exception as exc:
            await self._terminate_process_tree(proc)
            for task in readers:
                task.cancel()
            return _fail(f"Ошибка выполнения команды PowerShell: {exc}", duration_ms=_elapsed_ms(start))

        # Дождаться, пока читатели выберут данные до EOF (после убийства дерева процессов
        # трубы закрываются; если потомок держит дескриптор — не ждём дольше 5 с).
        try:
            await asyncio.wait_for(asyncio.gather(*readers, return_exceptions=True), timeout=5.0)
        except (asyncio.TimeoutError, Exception):
            for task in readers:
                task.cancel()
        if proc.returncode is None:
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except (asyncio.TimeoutError, Exception):
                pass

        text_out = _decode_output(bytes(out_buffer))
        text_err = clean_clixml(_decode_output(bytes(err_buffer)))
        code = proc.returncode
        duration = _elapsed_ms(start)
        if timed_out:
            if not text_err:
                text_err = f"Превышено время выполнения команды ({timeout:g} с)."
            return CommandResult(ok=False, exit_code=code, stdout=text_out, stderr=text_err, duration_ms=duration, timed_out=True)
        return CommandResult(ok=(code == 0), exit_code=code, stdout=text_out, stderr=text_err, duration_ms=duration)

    async def _terminate_process_tree(self, proc) -> None:
        """Убить процесс PowerShell и всех его потомков."""
        if _IS_WINDOWS:
            try:
                killer = await asyncio.create_subprocess_exec(
                    "taskkill", "/PID", str(proc.pid), "/T", "/F",
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                    creationflags=_CREATE_NO_WINDOW,
                )
                try:
                    await asyncio.wait_for(killer.wait(), timeout=5.0)
                except asyncio.TimeoutError:
                    try:
                        killer.kill()
                    except Exception:
                        pass
            except (OSError, ValueError):
                pass
        else:
            try:
                proc.terminate()
            except ProcessLookupError:
                pass
        try:
            if proc.returncode is None:
                proc.kill()
        except Exception:
            pass

    # ------------------------------------------------------------- запуск программ
    async def launch_program(self, program: str, path: str | None = None, url: str | None = None) -> CommandResult:
        start = time.perf_counter()
        supported = ", ".join(_SUPPORTED_PROGRAMS)
        if not isinstance(program, str) or not program.strip():
            return _fail(f"Не указана программа. Доступно: {supported}.")
        name = program.strip().lower()
        if name not in _SUPPORTED_PROGRAMS:
            return _fail(f"Неподдерживаемая программа «{program}». Доступно: {supported}.")

        path_arg: str | None = None
        if path is not None and str(path).strip() != "":
            if not isinstance(path, str):
                return _fail("Некорректный путь.")
            try:
                resolved = Path(os.path.expanduser(path.strip()))
                if not resolved.is_absolute():
                    resolved = Path.cwd() / resolved
                resolved = resolved.resolve(strict=False)
            except (OSError, RuntimeError, ValueError):
                return _fail(f"Некорректный путь: {path}")
            if not resolved.exists():
                return _fail(f"Путь не найден: {path}")
            path_arg = str(resolved)

        url_arg: str | None = None
        if url is not None and str(url).strip() != "":
            if not isinstance(url, str):
                return _fail("Некорректный URL.")
            url_arg = url.strip()

        if name == "vscode":
            executable = _find_vscode()
            if not executable:
                return _fail("Visual Studio Code не найден. Установите VS Code или добавьте команду «code» в PATH.")
            command = [executable] + ([path_arg] if path_arg else [])
            label = "Visual Studio Code" + (f" ({path_arg})" if path_arg else "")
            return self._spawn(command, label, start)

        if name == "browser":
            if url_arg is not None:
                cleaned, error = validate_http_url(url_arg)
                if error:
                    return _fail(error)
                try:
                    opened = bool(webbrowser.open(cleaned))
                except Exception as exc:
                    return _fail(f"Не удалось открыть браузер: {exc}", duration_ms=_elapsed_ms(start))
                if not opened:
                    return _fail("Не удалось открыть браузер.", duration_ms=_elapsed_ms(start))
                return CommandResult(ok=True, exit_code=0, stdout=f"Запущено: браузер — {cleaned}", stderr="", duration_ms=_elapsed_ms(start))
            if path_arg is not None:
                try:
                    if _IS_WINDOWS:
                        os.startfile(path_arg)  # type: ignore[attr-defined]
                    else:
                        webbrowser.open(Path(path_arg).as_uri())
                except OSError as exc:
                    return _fail(f"Не удалось открыть файл: {exc}", duration_ms=_elapsed_ms(start))
                return CommandResult(ok=True, exit_code=0, stdout=f"Запущено: {path_arg}", stderr="", duration_ms=_elapsed_ms(start))
            return _fail("Укажите URL (http/https) или путь к файлу.")

        if name == "explorer":
            target = path_arg or str(self._home_dir)
            if path_arg is None and not self._home_dir.exists():
                return _fail("Домашняя папка не найдена.")
            return self._spawn(["explorer.exe" if _IS_WINDOWS else "xdg-open", target], f"Проводник — {target}", start)

        if name == "notepad":
            command = ["notepad.exe"] + ([path_arg] if path_arg else [])
            label = "Блокнот" + (f" ({path_arg})" if path_arg else "")
            return self._spawn(command, label, start)

        if name == "calculator":
            return self._spawn(["calc.exe"], "Калькулятор", start)

        # terminal
        wt = shutil.which("wt.exe")
        if wt:
            return self._spawn([wt], "Терминал Windows", start)
        if _IS_WINDOWS:
            return self._spawn(["powershell.exe", "-NoLogo"], "PowerShell", start, creationflags=_CREATE_NEW_CONSOLE)
        return self._spawn([os.environ.get("SHELL", "xterm")], "Терминал", start)

    def _spawn(self, args: list[str], label: str, start: float, *, creationflags: int = 0) -> CommandResult:
        try:
            subprocess.Popen(
                args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                creationflags=creationflags,
            )
        except (OSError, ValueError) as exc:
            return _fail(f"Не удалось запустить {label}: {exc}", duration_ms=_elapsed_ms(start))
        return CommandResult(ok=True, exit_code=0, stdout=f"Запущено: {label}", stderr="", duration_ms=_elapsed_ms(start))

    # ------------------------------------------------------------- GET-запрос
    async def _check_fetch_target(self, raw_url: str) -> tuple[str | None, str | None]:
        cleaned, error = validate_http_url(raw_url)
        if error:
            return None, error
        assert cleaned is not None
        parsed = urllib.parse.urlsplit(cleaned)
        host = parsed.hostname or ""
        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
        loop = asyncio.get_running_loop()
        try:
            infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except (socket.gaierror, OSError, UnicodeError):
            return None, "Не удалось разрешить адрес сайта."
        addresses: list[str] = []
        for info in infos:
            try:
                address = str(info[4][0])
            except (IndexError, TypeError):
                continue
            if address not in addresses:
                addresses.append(address)
        if not addresses:
            return None, "Не удалось разрешить адрес сайта."
        for address in addresses:
            if _ip_is_blocked(address):
                return None, "Доступ к локальным и служебным адресам запрещён."
        return cleaned, None

    async def fetch_url(self, url: str, timeout_seconds: float = _FETCH_TIMEOUT_DEFAULT) -> CommandResult:
        start = time.perf_counter()
        timeout = _clamp_float(timeout_seconds, _FETCH_TIMEOUT_MIN, _FETCH_TIMEOUT_MAX, _FETCH_TIMEOUT_DEFAULT)
        if not isinstance(url, str) or not url.strip():
            return _fail("Пустая ссылка.")
        checked_url, error = await self._check_fetch_target(url.strip())
        if error:
            return _fail(error, duration_ms=_elapsed_ms(start))
        assert checked_url is not None

        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) ExityRemoteAI/1.0",
            "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.5",
            "Accept-Language": "ru,en;q=0.8",
        }
        body = b""
        content_type = ""
        status_code = 0

        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(timeout),
                follow_redirects=False,
                trust_env=False,
            ) as client:
                completed = False
                for hop in range(_FETCH_MAX_REDIRECTS + 1):
                    try:
                        async with client.stream("GET", checked_url, headers=headers) as response:
                            location = response.headers.get("location")
                            if response.status_code in (301, 302, 303, 307, 308) and location:
                                if hop >= _FETCH_MAX_REDIRECTS:
                                    return _fail("Слишком много перенаправлений.", duration_ms=_elapsed_ms(start))
                                next_url = urllib.parse.urljoin(checked_url, location)
                                checked_next, error = await self._check_fetch_target(next_url)
                                if error:
                                    return _fail(error, duration_ms=_elapsed_ms(start))
                                assert checked_next is not None
                                checked_url = checked_next
                                continue
                            status_code = response.status_code
                            content_type = response.headers.get("content-type", "")
                            chunks: list[bytes] = []
                            total = 0
                            async for chunk in response.aiter_bytes():
                                if not chunk:
                                    continue
                                remaining = _FETCH_MAX_BYTES - total
                                if len(chunk) > remaining:
                                    chunks.append(chunk[:remaining])
                                    total += remaining
                                    break
                                chunks.append(chunk)
                                total += len(chunk)
                            body = b"".join(chunks)
                            completed = True
                            break
                    except httpx.TimeoutException:
                        return _fail("Превышено время ожидания ответа сайта.", duration_ms=_elapsed_ms(start))
                    except httpx.HTTPError as exc:
                        return _fail(f"Не удалось загрузить страницу: {type(exc).__name__}", duration_ms=_elapsed_ms(start))
                if not completed:
                    return _fail("Слишком много перенаправлений.", duration_ms=_elapsed_ms(start))
        except httpx.HTTPError as exc:
            return _fail(f"Не удалось загрузить страницу: {type(exc).__name__}", duration_ms=_elapsed_ms(start))
        except (OSError, ValueError) as exc:
            return _fail(f"Не удалось загрузить страницу: {type(exc).__name__}", duration_ms=_elapsed_ms(start))

        mime = content_type.split(";", 1)[0].strip().lower()
        is_text_mime = (
            not mime
            or any(mime.startswith(hint) if hint.endswith("/") else mime == hint for hint in _TEXT_MIME_HINTS)
            or mime.endswith("+xml")
            or mime.endswith("+json")
        )
        if not is_text_mime:
            return _fail(f"Содержимое по ссылке не является текстом (тип: {mime}).", duration_ms=_elapsed_ms(start))

        charset = detect_charset(content_type, body)
        decoded = decode_body(body, charset)
        if mime in _HTML_MIME_TYPES or (not mime and _looks_like_html(body)):
            text = html_to_text(decoded)
        else:
            text = decoded
        text = truncate_text(text)
        duration = _elapsed_ms(start)
        if not text.strip():
            if status_code >= 400:
                return _fail(f"Сервер вернул ошибку {status_code}.", exit_code=status_code, duration_ms=duration)
            return CommandResult(ok=True, exit_code=0, stdout="", stderr="", duration_ms=duration)
        return CommandResult(ok=True, exit_code=0, stdout=text, stderr="", duration_ms=duration)

    # ------------------------------------------------------------- окна
    async def list_windows(self) -> CommandResult:
        start = time.perf_counter()
        if not _IS_WINDOWS:
            return _fail("Список окон доступен только в Windows.", duration_ms=_elapsed_ms(start))
        try:
            windows = _enum_windows(limit=500)
        except Exception as exc:
            return _fail(f"Не удалось получить список окон: {exc}", duration_ms=_elapsed_ms(start))
        lines: list[str] = []
        seen: set[str] = set()
        for _hwnd, title in windows:
            key = title.lower()
            if not title or key in seen:
                continue
            seen.add(key)
            lines.append(title)
            if len(lines) >= 60:
                break
        return CommandResult(ok=True, exit_code=0, stdout="\n".join(lines), stderr="", duration_ms=_elapsed_ms(start))

    async def focus_window(self, title: str) -> CommandResult:
        start = time.perf_counter()
        if not isinstance(title, str) or not title.strip():
            return _fail("Укажите название окна.", duration_ms=_elapsed_ms(start))
        if not _IS_WINDOWS:
            return _fail("Управление окнами доступно только в Windows.", duration_ms=_elapsed_ms(start))
        needle = title.strip().lower()
        try:
            windows = _enum_windows(limit=500)
        except Exception as exc:
            return _fail(f"Не удалось получить список окон: {exc}", duration_ms=_elapsed_ms(start))
        user32 = _get_user32()
        if user32 is None:
            return _fail("Не удалось получить доступ к Win32 API.", duration_ms=_elapsed_ms(start))
        matches = [(hwnd, window_title) for hwnd, window_title in windows if needle in window_title.lower()]
        if not matches:
            return _fail("Окно не найдено.", duration_ms=_elapsed_ms(start))
        chosen = None
        for hwnd, window_title in matches:
            try:
                if not user32.IsIconic(hwnd):
                    chosen = (hwnd, window_title)
                    break
            except Exception:
                continue
        if chosen is None:
            chosen = matches[0]
        hwnd, window_title = chosen
        try:
            try:
                minimized = bool(user32.IsIconic(hwnd))
            except Exception:
                minimized = False
            # SW_RESTORE (9) для свёрнутого окна; SW_SHOW (5) для остальных, чтобы не разворачивать максимизированное.
            user32.ShowWindow(hwnd, 9 if minimized else 5)
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
        except Exception as exc:
            return _fail(f"Не удалось активировать окно: {exc}", duration_ms=_elapsed_ms(start))
        return CommandResult(ok=True, exit_code=0, stdout=f"Окно активировано: {window_title}", stderr="", duration_ms=_elapsed_ms(start))

    # ------------------------------------------------------------- скриншот
    def screenshot(self, prefix: str = "screen") -> ScreenshotResult:
        directory = self._screenshots_dir
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return ScreenshotResult(ok=False, error=f"Не удалось создать папку для скриншотов: {exc}")
        safe_prefix = _sanitize_prefix(prefix)
        try:
            with mss.mss() as sct:
                monitor = sct.monitors[1]
                shot = sct.grab(monitor)
                image = Image.frombytes("RGB", (shot.width, shot.height), shot.raw, "raw", "BGRX")
                if image.width > _SCREENSHOT_MAX_WIDTH:
                    new_height = max(1, int(round(image.height * _SCREENSHOT_MAX_WIDTH / float(image.width))))
                    image = image.resize((_SCREENSHOT_MAX_WIDTH, new_height), _LANCZOS)
                buffer = io.BytesIO()
                image.save(buffer, format="JPEG", quality=_SCREENSHOT_QUALITY, optimize=False)
                data = buffer.getvalue()
                filename = f"{int(time.time() * 1000)}_{safe_prefix}.jpg"
                target = directory / filename
                target.write_bytes(data)
                return ScreenshotResult(
                    ok=True,
                    path=str(target),
                    data=data,
                    width=int(image.width),
                    height=int(image.height),
                    error="",
                )
        except Exception as exc:
            return ScreenshotResult(ok=False, error=f"Не удалось сделать скриншот: {exc}")
