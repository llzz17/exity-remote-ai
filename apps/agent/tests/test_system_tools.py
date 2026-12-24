"""Тесты SystemTools. GUI-программы не запускаются: валидация + подмена Popen/webbrowser/startfile."""

from __future__ import annotations

import asyncio
import io
import os
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Coroutine, TypeVar

import pytest
from PIL import Image

import exity_agent.system_tools as st
from exity_agent.system_tools import CommandResult, ScreenshotResult, SystemTools

T = TypeVar("T")
IS_WINDOWS = os.name == "nt"


def run(coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


@pytest.fixture()
def tools(tmp_path: Path) -> SimpleNamespace:
    tmp = tmp_path.resolve()
    home = tmp / "home"
    home.mkdir()
    shots = tmp / "shots"
    return SimpleNamespace(t=SystemTools(screenshots_dir=shots, home_dir=home), home=home, shots=shots, tmp=tmp)


@pytest.fixture()
def fake_popen(monkeypatch: pytest.MonkeyPatch) -> list[tuple[list[str], dict[str, Any]]]:
    calls: list[tuple[list[str], dict[str, Any]]] = []

    class _FakeProc:
        def __init__(self, args: Any, kwargs: dict[str, Any]) -> None:
            self.args = args
            self.kwargs = kwargs
            self.pid = 424242

        def wait(self, timeout: float | None = None) -> int:
            return 0

    def fake(args: Any, *extra: Any, **kwargs: Any) -> _FakeProc:
        calls.append((list(args), dict(kwargs)))
        return _FakeProc(args, kwargs)

    monkeypatch.setattr(st.subprocess, "Popen", fake)
    return calls


# ---------------------------------------------------------------------------
# CommandResult.combined
# ---------------------------------------------------------------------------
def test_combined_short_and_stderr() -> None:
    result = CommandResult(ok=True, exit_code=0, stdout="строка 1\nстрока 2", stderr="", duration_ms=5)
    assert result.combined() == "строка 1\nстрока 2"
    assert result.timed_out is False

    result = CommandResult(ok=False, exit_code=1, stdout="вывод", stderr="ошибка", duration_ms=5)
    combined = result.combined()
    assert "вывод" in combined and "ошибка" in combined
    assert combined.index("вывод") < combined.index("ошибка")

    assert CommandResult(ok=True, exit_code=0, stdout="", stderr="", duration_ms=0).combined() == ""
    assert CommandResult(ok=True, exit_code=0, stdout="", stderr="только ошибка", duration_ms=0).combined() == "только ошибка"
    assert CommandResult(ok=True, exit_code=0, stdout="вывод\n", stderr="ошибка\n", duration_ms=0).combined() == "вывод\nошибка"


def test_combined_truncates_keeps_head_and_tail() -> None:
    head = "НАЧАЛО-" + "A" * 30000
    tail = "B" * 30000 + "-КОНЕЦ"
    result = CommandResult(ok=True, exit_code=0, stdout=head + "\n" + tail, stderr="", duration_ms=1)
    combined = result.combined(1000)
    assert len(combined) <= 1000
    assert combined.startswith("НАЧАЛО-")
    assert combined.endswith("-КОНЕЦ")
    assert "сокращено" in combined
    # минимальный предел — 200 символов; некорректный limit не роняет
    assert len(result.combined(50)) <= 200
    assert len(result.combined(100)) <= 200
    assert len(result.combined("не число")) <= 12000  # type: ignore[arg-type]
    assert len(result.combined(0)) <= 200


# ---------------------------------------------------------------------------
# PowerShell
# ---------------------------------------------------------------------------
def test_powershell_echo(tools: SimpleNamespace) -> None:
    result = run(tools.t.powershell("Write-Output 'hello-exity'", str(tools.tmp)))
    assert result.ok is True
    assert result.exit_code == 0
    assert result.stdout.strip() == "hello-exity"
    assert result.stderr == ""
    assert result.timed_out is False
    assert isinstance(result.duration_ms, int) and result.duration_ms >= 0
    assert "hello-exity" in result.combined()


def test_powershell_cyrillic_output(tools: SimpleNamespace) -> None:
    text = "Привет, мир! Ёжик — проверка UTF-8."
    result = run(tools.t.powershell(f"Write-Output '{text}'", str(tools.tmp)))
    assert result.ok is True, result.stderr
    assert result.stdout.strip() == text
    assert "Ёжик" in result.stdout


def test_powershell_cyrillic_from_native_program(tools: SimpleNamespace) -> None:
    # cmd.exe /c echo с кириллицей: проверяем устойчивое декодирование
    result = run(tools.t.powershell("cmd /c echo привет-из-cmd", str(tools.tmp)))
    assert result.ok is True
    assert result.exit_code == 0
    assert result.stdout.strip()  # непустой вывод (декодирование не обязано быть идеальным для legacy-программ)


def test_powershell_exit_codes(tools: SimpleNamespace) -> None:
    result = run(tools.t.powershell("Write-Output 'before-exit'; exit 3", str(tools.tmp)))
    assert result.ok is False
    assert result.exit_code == 3
    assert result.stdout.strip() == "before-exit"
    assert result.timed_out is False

    result = run(tools.t.powershell("exit 0", str(tools.tmp)))
    assert result.ok is True
    assert result.exit_code == 0


def test_powershell_stderr_is_captured(tools: SimpleNamespace) -> None:
    result = run(tools.t.powershell("Write-Output 'out-line'; [Console]::Error.WriteLine('err-line'); exit 2", str(tools.tmp)))
    assert result.ok is False
    assert result.exit_code == 2
    assert "out-line" in result.stdout
    assert "err-line" in result.stderr


def test_powershell_clixml_errors_are_cleaned(tools: SimpleNamespace) -> None:
    # нетерминающая ошибка cmdlet: stderr приходит CLIXML — должен стать читаемым текстом
    result = run(tools.t.powershell("Get-Item 'C:/definitely-missing-exity-xyz'; Write-Output 'after-error'", str(tools.tmp)))
    assert result.exit_code == 0
    assert "after-error" in result.stdout
    assert "CLIXML" not in result.stderr and "<Objs" not in result.stderr
    assert "definitely-missing-exity-xyz" in result.stderr
    assert "Не удается найти" in result.stderr or "не существует" in result.stderr

    # терминающая ошибка throw: ok=False, код 1, текст ошибки читаемый
    result = run(tools.t.powershell("throw 'boom-terminating'", str(tools.tmp)))
    assert result.ok is False
    assert result.exit_code == 1
    assert "boom-terminating" in result.stderr
    assert "CLIXML" not in result.stderr and "<Objs" not in result.stderr


def test_powershell_write_host_and_warning(tools: SimpleNamespace) -> None:
    result = run(tools.t.powershell("Write-Host 'хост-вывод'; Write-Warning 'предупреждение'; Write-Output 'после'", str(tools.tmp)))
    assert result.ok is True
    assert "хост-вывод" in result.stdout
    assert "после" in result.stdout
    assert "предупреждение" in result.stderr
    assert "CLIXML" not in result.stderr and "<Objs" not in result.stderr
    assert "хост-вывод" not in result.stderr  # information-запись не дублируется


def test_clean_clixml_unit() -> None:
    ns = 'xmlns="http://schemas.microsoft.com/powershell/2004/04"'
    warning = f'#< CLIXML\r\n<Objs Version="1.1.0.1" {ns}><S S="warning">предупреждение</S></Objs>'
    assert st.clean_clixml(warning) == "предупреждение"

    progress = (
        f'#< CLIXML\r\n<Objs Version="1.1.0.1" {ns}><Obj S="progress" RefId="0">'
        "<TN RefId=\"0\"><T>System.Management.Automation.PSCustomObject</T><T>System.Object</T></TN>"
        "<MS><I64 N=\"SourceId\">1</I64><PR N=\"Record\"><AV>Подготовка модулей</AV><AI>0</AI>"
        "<Nil /><PI>-1</PI><PC>-1</PC><T>Completed</T><SR>-1</SR><SD> </SD></PR></MS></Obj></Objs>"
    )
    assert st.clean_clixml(progress) == ""

    information = (
        f'#< CLIXML\r\n<Objs Version="1.1.0.1" {ns}><Obj S="information" RefId="0">'
        "<TN RefId=\"0\"><T>System.Management.Automation.InformationRecord</T><T>System.Object</T></TN>"
        "<ToString>хост-вывод</ToString><Props /></Obj></Objs>"
    )
    assert st.clean_clixml(information) == ""

    errors = (
        f'#< CLIXML\r\n<Objs Version="1.1.0.1" {ns}>'
        '<S S="Error">строка 1_x000D__x000A_строка 2_x000D__x000A_</S>'
        '<S S="Error">вторая ошибка</S></Objs>'
    )
    assert st.clean_clixml(errors) == "строка 1\nстрока 2\nвторая ошибка"

    mixed = "обычный текст до\n" + warning + "\nобычный текст после"
    assert st.clean_clixml(mixed) == "обычный текст до\nпредупреждение\nобычный текст после"

    truncated = "до\n#< CLIXML\r\n<Objs Version=\"1.1.0.1\"><S S=\"Error\">оборвано на середине"
    assert st.clean_clixml(truncated) == "до"

    assert st.clean_clixml("") == ""
    assert st.clean_clixml("просто ошибка\n") == "просто ошибка\n"
    assert st.clean_clixml(None) == ""  # type: ignore[arg-type]


def test_powershell_cwd_and_env(tools: SimpleNamespace) -> None:
    result = run(tools.t.powershell("(Get-Location).Path; Write-Output ($env:PYTHONUTF8 + '|' + $env:PYTHONIOENCODING)", str(tools.tmp)))
    assert result.ok is True, result.stderr
    lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    assert len(lines) >= 2
    assert Path(lines[0]).resolve() == tools.tmp
    assert lines[1] == "1|utf-8"


def test_powershell_validation_errors(tools: SimpleNamespace) -> None:
    result = run(tools.t.powershell("", str(tools.tmp)))
    assert result.ok is False and result.stderr
    result = run(tools.t.powershell("   ", str(tools.tmp)))
    assert result.ok is False and result.stderr
    result = run(tools.t.powershell(None, str(tools.tmp)))  # type: ignore[arg-type]
    assert result.ok is False and result.stderr

    result = run(tools.t.powershell("Write-Output 'x' " + "a" * 20001, str(tools.tmp)))
    assert result.ok is False
    assert "20000" in result.stderr or "длинн" in result.stderr.lower()

    result = run(tools.t.powershell("Write-Output 'x'", str(tools.tmp / "нет-такой-папки")))
    assert result.ok is False
    assert "не найдена" in result.stderr.lower() or "рабочая папка" in result.stderr.lower()

    (tools.tmp / "afile.txt").write_text("x", encoding="utf-8")
    result = run(tools.t.powershell("Write-Output 'x'", str(tools.tmp / "afile.txt")))
    assert result.ok is False and result.stderr

    result = run(tools.t.powershell("Write-Output 'x'", ""))
    assert result.ok is False and result.stderr
    result = run(tools.t.powershell("Write-Output 'x'", None))  # type: ignore[arg-type]
    assert result.ok is False and result.stderr


def test_powershell_timeout_kills_process_tree(tools: SimpleNamespace) -> None:
    started = time.monotonic()
    result = run(
        tools.t.powershell(
            "Write-Output 'early'; Start-Sleep -Seconds 30; Write-Output 'late'",
            str(tools.tmp),
            timeout_seconds=1,
        )
    )
    elapsed = time.monotonic() - started
    assert result.ok is False
    assert result.timed_out is True
    assert elapsed < 12.0, f"таймаут не сработал: {elapsed:.1f} с"
    assert result.duration_ms < 12000
    assert isinstance(result.exit_code, int) or result.exit_code is None


def test_powershell_timeout_keeps_partial_output(tools: SimpleNamespace) -> None:
    # cmd успевает вывести строку до таймаута: частичный stdout не должен теряться
    started = time.monotonic()
    result = run(
        tools.t.powershell(
            'cmd /c "echo early-cmd & ping -n 30 127.0.0.1 >nul"',
            str(tools.tmp),
            timeout_seconds=1,
        )
    )
    elapsed = time.monotonic() - started
    assert result.ok is False
    assert result.timed_out is True
    assert "early-cmd" in result.stdout
    assert elapsed < 12.0


def test_powershell_encoded_command_is_utf16le(tools: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    class _FakeStream:
        def __init__(self, data: bytes) -> None:
            self._data = data

        async def read(self, size: int = -1) -> bytes:
            chunk, self._data = self._data, b""
            return chunk

    class _FakeProc:
        pid = 1234

        def __init__(self) -> None:
            self.returncode: int | None = None
            self.stdout = _FakeStream("Привет".encode("utf-8"))
            self.stderr = _FakeStream(b"")

        async def wait(self) -> int:
            self.returncode = 0
            return 0

        def kill(self) -> None:
            self.returncode = 1

    async def fake_exec(*args: Any, **kwargs: Any) -> _FakeProc:
        captured["args"] = list(args)
        captured["kwargs"] = dict(kwargs)
        return _FakeProc()

    monkeypatch.setattr(st.asyncio, "create_subprocess_exec", fake_exec)
    result = run(tools.t.powershell("Write-Output 'тест'", str(tools.tmp), timeout_seconds=5))
    assert result.ok is True
    assert result.stdout == "Привет"
    assert result.exit_code == 0
    assert result.timed_out is False
    args = captured["args"]
    assert "-NoProfile" in args and "-NonInteractive" in args and "-ExecutionPolicy" in args and "Bypass" in args
    index = args.index("-EncodedCommand")
    script = __import__("base64").b64decode(args[index + 1]).decode("utf-16-le")
    assert script.endswith("Write-Output 'тест'")
    assert "[Console]::OutputEncoding" in script
    kwargs = captured["kwargs"]
    assert kwargs["cwd"] == str(tools.tmp)
    assert kwargs["env"]["PYTHONUTF8"] == "1"
    assert kwargs["env"]["PYTHONIOENCODING"] == "utf-8"
    assert "shell" not in kwargs
    if IS_WINDOWS:
        assert kwargs["creationflags"] == st._CREATE_NO_WINDOW


def test_decode_output_handles_encodings() -> None:
    assert st._decode_output("Привет".encode("utf-8")) == "Привет"
    assert st._decode_output("Привет".encode("utf-8-sig")) == "Привет"
    assert st._decode_output(b"") == ""
    if IS_WINDOWS:
        assert st._decode_output("Привет".encode("cp1251")) == "Привет"
    # битые байты не роняют декодер
    assert isinstance(st._decode_output(b"\xff\xfe\xff\x80"), str)


# ---------------------------------------------------------------------------
# launch_program: валидация и подмена запуска
# ---------------------------------------------------------------------------
def test_launch_program_unknown(tools: SimpleNamespace) -> None:
    result = run(tools.t.launch_program("definitely-not-a-program"))
    assert result.ok is False
    assert result.exit_code is None
    assert result.duration_ms >= 0
    for name in ("vscode", "browser", "explorer", "notepad", "calculator", "terminal"):
        assert name in result.stderr
    for bad in ("", "   ", None, 123):
        result = run(tools.t.launch_program(bad))  # type: ignore[arg-type]
        assert result.ok is False and result.stderr


@pytest.mark.parametrize(
    "bad_url",
    [
        "ftp://example.com/file",
        "javascript:alert(1)",
        "file:///C:/Windows/win.ini",
        "example.com",
        "http://",
        "https://",
        "http://user:pass@example.com/",
        "http://user@example.com/",
        "data:text/html,<h1>x</h1>",
        "http://example.com:notaport/",
        "http://example.com:99999/",
    ],
)
def test_launch_program_browser_rejects_bad_urls(tools: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, bad_url: str) -> None:
    opened: list[str] = []
    monkeypatch.setattr(st.webbrowser, "open", lambda url: (opened.append(url), True)[1])
    result = run(tools.t.launch_program("browser", url=bad_url))
    assert result.ok is False, bad_url
    assert result.stderr
    assert opened == []


def test_launch_program_browser_requires_url_or_path(tools: SimpleNamespace) -> None:
    result = run(tools.t.launch_program("browser"))
    assert result.ok is False
    assert "URL" in result.stderr and "путь" in result.stderr
    result = run(tools.t.launch_program("browser", url="   "))
    assert result.ok is False
    result = run(tools.t.launch_program("browser", path=str(tools.tmp / "missing.html")))
    assert result.ok is False and "не найден" in result.stderr.lower()


def test_launch_program_browser_url_calls_webbrowser(tools: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(st.webbrowser, "open", lambda url: (opened.append(url), True)[1])
    result = run(tools.t.launch_program("browser", url="https://example.com/page?q=1"))
    assert result.ok is True
    assert result.exit_code == 0
    assert "Запущено" in result.stdout
    assert opened == ["https://example.com/page?q=1"]

    monkeypatch.setattr(st.webbrowser, "open", lambda url: False)
    result = run(tools.t.launch_program("browser", url="https://example.com/"))
    assert result.ok is False and result.stderr


def test_launch_program_browser_path_opens_file(tools: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tools.tmp / "doc.html"
    target.write_text("<h1>x</h1>", encoding="utf-8")
    opened: list[str] = []
    if IS_WINDOWS:
        monkeypatch.setattr(st.os, "startfile", lambda p: opened.append(p), raising=False)
    else:
        monkeypatch.setattr(st.webbrowser, "open", lambda url: (opened.append(url), True)[1])
    result = run(tools.t.launch_program("browser", path=str(target)))
    assert result.ok is True, result.stderr
    assert opened == [str(target.resolve())]


def test_launch_notepad_with_fake_popen(tools: SimpleNamespace, fake_popen: list) -> None:
    target = tools.tmp / "note.txt"
    target.write_text("t", encoding="utf-8")
    result = run(tools.t.launch_program("notepad", path=str(target)))
    assert result.ok is True and result.exit_code == 0
    args, kwargs = fake_popen[0]
    assert args == ["notepad.exe", str(target.resolve())]
    assert kwargs.get("shell") is not True

    result = run(tools.t.launch_program("Notepad"))
    assert result.ok is True
    assert fake_popen[1][0] == ["notepad.exe"]

    result = run(tools.t.launch_program("notepad", path=str(tools.tmp / "nope.txt")))
    assert result.ok is False and "не найден" in result.stderr.lower()
    assert len(fake_popen) == 2


def test_launch_explorer_with_fake_popen(tools: SimpleNamespace, fake_popen: list) -> None:
    target = tools.tmp / "folder"
    target.mkdir()
    result = run(tools.t.launch_program("explorer", path=str(target)))
    assert result.ok is True
    args, kwargs = fake_popen[0]
    assert args[0].lower().startswith("explorer") or args[0].lower() == "xdg-open"
    assert args[1] == str(target.resolve())
    assert kwargs.get("shell") is not True

    result = run(tools.t.launch_program("explorer"))
    assert result.ok is True
    assert fake_popen[1][0][1] == str(tools.home)

    result = run(tools.t.launch_program("explorer", path=str(tools.tmp / "нет-папки")))
    assert result.ok is False and "не найден" in result.stderr.lower()
    assert len(fake_popen) == 2


def test_launch_vscode_not_found(tools: SimpleNamespace, fake_popen: list, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(st, "_find_vscode", lambda: None)
    result = run(tools.t.launch_program("vscode"))
    assert result.ok is False
    assert "Visual Studio Code" in result.stderr and "PATH" in result.stderr
    result = run(tools.t.launch_program("vscode", path=str(tools.tmp / "missing.txt")))
    assert result.ok is False and "не найден" in result.stderr.lower()
    assert fake_popen == []


def test_launch_vscode_with_fake_exe(tools: SimpleNamespace, fake_popen: list, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_exe = tools.tmp / "Code.exe"
    fake_exe.write_bytes(b"")
    monkeypatch.setattr(st, "_find_vscode", lambda: str(fake_exe))
    target = tools.tmp / "project"
    target.mkdir()
    result = run(tools.t.launch_program("vscode", path=str(target)))
    assert result.ok is True, result.stderr
    assert fake_popen[0][0] == [str(fake_exe), str(target.resolve())]
    assert "Visual Studio Code" in result.stdout
    result = run(tools.t.launch_program("vscode"))
    assert result.ok is True
    assert fake_popen[1][0] == [str(fake_exe)]


def test_launch_calculator_and_terminal_with_fake_popen(tools: SimpleNamespace, fake_popen: list) -> None:
    result = run(tools.t.launch_program("calculator"))
    assert result.ok is True
    assert fake_popen[0][0][0].lower().startswith("calc")
    result = run(tools.t.launch_program("terminal"))
    assert result.ok is True
    assert fake_popen[1][0] and all(isinstance(part, str) for part in fake_popen[1][0])
    assert fake_popen[1][1].get("shell") is not True


def test_launch_spawn_error_is_reported(tools: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    def failing(*args: Any, **kwargs: Any) -> None:
        raise OSError("нет такого файла")

    monkeypatch.setattr(st.subprocess, "Popen", failing)
    result = run(tools.t.launch_program("calculator"))
    assert result.ok is False
    assert "Не удалось запустить" in result.stderr


# ---------------------------------------------------------------------------
# fetch_url
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "bad",
    [
        "ftp://example.com/", "file:///C:/Windows/win.ini", "javascript:alert(1)",
        "data:text/plain,hi", "example.com", "", "   ", "http://", "https://",
        "http://user:pass@example.com/", "http://user@example.com/",
        "http://example.com:99999/", "http://example.com:abc/",
        "http://exa mple.com/",
    ],
)
def test_fetch_url_rejects_bad_urls(tools: SimpleNamespace, bad: str) -> None:
    result = run(tools.t.fetch_url(bad))
    assert result.ok is False, bad
    assert result.stderr and result.timed_out is False
    assert result.exit_code is None


def test_fetch_url_blocks_loopback_server_and_never_contacts_it(tools: SimpleNamespace) -> None:
    hits: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            hits.append(self.path)
            body = "<html><body>secret-local-data</body></html>".encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: Any) -> None:
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        urls = [
            f"http://127.0.0.1:{port}/",
            f"http://localhost:{port}/",
            f"http://[::1]:{port}/",
            "http://10.0.0.1/",
            "http://192.168.1.1/",
            "http://172.16.0.1/",
            "http://169.254.169.254/latest/meta-data/",
            "http://0.0.0.0/",
            "http://[::ffff:127.0.0.1]/",
            "http://[fe80::1]/",
            "http://100.64.0.1/",
        ]
        for url in urls:
            result = run(tools.t.fetch_url(url, timeout_seconds=5))
            assert result.ok is False, url
            assert "запрещ" in result.stderr.lower(), (url, result.stderr)
            assert "secret-local-data" not in result.stdout
        assert hits == [], f"локальный сервер получил запросы: {hits}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


@pytest.mark.parametrize(
    ("ip", "blocked"),
    [
        ("127.0.0.1", True), ("127.255.255.254", True), ("10.1.2.3", True), ("172.16.0.1", True),
        ("172.31.255.255", True), ("192.168.1.1", True), ("169.254.169.254", True), ("100.64.0.1", True),
        ("100.127.255.255", True), ("0.0.0.0", True), ("0.1.2.3", True), ("224.0.0.1", True),
        ("255.255.255.255", True), ("198.18.0.1", True), ("192.0.2.1", True), ("240.0.0.1", True),
        ("::1", True), ("fc00::1", True), ("fd12:3456::1", True), ("fe80::1", True),
        ("::ffff:127.0.0.1", True), ("::ffff:10.0.0.1", True), ("::ffff:192.168.0.1", True),
        ("::", True), ("ff02::1", True),
        ("8.8.8.8", False), ("1.1.1.1", False), ("93.184.216.34", False), ("172.32.0.1", False),
        ("100.128.0.1", False), ("2606:4700:4700::1111", False), ("2001:4860:4860::8888", False),
        ("not-an-ip", True), ("", True),
    ],
)
def test_ip_is_blocked(ip: str, blocked: bool) -> None:
    assert st._ip_is_blocked(ip) is blocked


def test_validate_http_url() -> None:
    url, error = st.validate_http_url("https://example.com/a?b=1#c")
    assert url == "https://example.com/a?b=1#c" and error is None
    url, error = st.validate_http_url("  http://example.com  ")
    assert url == "http://example.com" and error is None
    url, error = st.validate_http_url("http://example.com:8080/path")
    assert url == "http://example.com:8080/path" and error is None
    for bad in ("ftp://example.com/", "javascript:alert(1)", "example.com", "", "http://", "http://a:b@example.com/", "http://example.com:99999/"):
        url, error = st.validate_http_url(bad)
        assert url is None and error, bad


def test_html_to_text_strips_scripts_and_styles() -> None:
    markup = (
        "<!doctype html><html><head><title>Заголовок</title>"
        "<style>body { color: red; }</style>"
        "<script>var secret = 1; alert('x');</script></head>"
        "<body><h1>Привет, мир!</h1><p>Это <b>жирный</b> &amp; <i>курсив</i>&nbsp;текст.</p>"
        "<div>Строка 1<br>Строка 2</div>"
        "<script>evil()</script><noscript>выключите js</noscript>"
        "<ul><li>Первый</li><li>Второй</li></ul></body></html>"
    )
    text = st.html_to_text(markup)
    assert text.startswith("Заголовок")
    assert "Привет, мир!" in text
    assert "Это жирный & курсив текст." in text
    assert "Строка 1" in text and "Строка 2" in text
    assert "Первый" in text and "Второй" in text
    for hidden in ("color: red", "var secret", "alert", "evil()", "выключите js"):
        assert hidden not in text


def test_html_to_text_entities_and_whitespace() -> None:
    assert st.html_to_text("<p>a&nbsp;&nbsp;   b</p>\n\n\n<p>c</p>  <p>d</p>") == "a b\n\nc\n\nd"
    assert st.html_to_text("") == ""
    assert st.html_to_text("<script>only script</script>") == ""
    assert st.html_to_text("<p>&lt;тег&gt; &quot;цитата&quot; &#39;апостроф&#39;</p>") == "<тег> \"цитата\" 'апостроф'"
    assert st.html_to_text("<svg><text>скрыто</text></svg><p>видно</p>") == "видно"


def test_truncate_text() -> None:
    assert st.truncate_text("abc", 10) == "abc"
    assert st.truncate_text("abcdefghij", 5) == "abcde"
    long_text = "я" * 20000
    truncated = st.truncate_text(long_text)
    assert len(truncated) == 12000
    assert truncated == "я" * 12000
    assert st.truncate_text(None) == ""  # type: ignore[arg-type]


def test_detect_charset_and_decode_body() -> None:
    assert st.detect_charset("text/html; charset=windows-1251", b"") == "windows-1251"
    assert st.detect_charset('text/html; charset="utf-8"', b"") == "utf-8"
    body = '<html><head><meta charset="cp1251"></head><body>Привет</body></html>'.encode("cp1251")
    assert st.detect_charset("text/html", body) == "cp1251"
    meta_http = '<meta http-equiv="Content-Type" content="text/html; charset=KOI8-R">'.encode("ascii")
    assert st.detect_charset("text/html", meta_http) == "KOI8-R"
    assert st.detect_charset("text/html", b"<html></html>") is None
    assert st.detect_charset("", b"<html></html>") is None

    raw = "Привет, мир".encode("cp1251")
    assert st.decode_body(raw, "cp1251") == "Привет, мир"
    assert st.decode_body("Привет".encode("utf-8"), None) == "Привет"
    assert st.decode_body("Привет".encode("utf-8"), "no-such-charset") == "Привет"
    assert st.decode_body(b"\xff\xfe\xff", None) == "\ufffd\ufffd\ufffd"
    assert st.decode_body("Привет".encode("utf-8"), "utf-8") == "Привет"


def test_looks_like_html() -> None:
    assert st._looks_like_html(b"<!DOCTYPE html><html>") is True
    assert st._looks_like_html(b"<HTML><body>x") is True
    assert st._looks_like_html(b"just plain text") is False
    assert st._looks_like_html(b"") is False


# ---------------------------------------------------------------------------
# Окна
# ---------------------------------------------------------------------------
def test_list_windows_returns_titles(tools: SimpleNamespace) -> None:
    if not IS_WINDOWS:
        pytest.skip("только Windows")
    result = run(tools.t.list_windows())
    assert result.ok is True
    assert result.exit_code == 0
    assert result.stderr == ""
    lines = result.stdout.split("\n") if result.stdout else []
    assert len(lines) <= 60
    assert all(line and line == line.strip() for line in lines)
    assert len(lines) == len({line.lower() for line in lines})
    assert isinstance(result.duration_ms, int)


def test_focus_window_not_found(tools: SimpleNamespace) -> None:
    if not IS_WINDOWS:
        pytest.skip("только Windows")
    missing_title = "EXITY-НЕТ-ТАКОГО-ОКНА-" + uuid.uuid4().hex
    result = run(tools.t.focus_window(missing_title))
    assert result.ok is False
    assert "не найдено" in result.stderr.lower()
    assert result.exit_code is None
    for bad in ("", "   ", None, 123):
        result = run(tools.t.focus_window(bad))  # type: ignore[arg-type]
        assert result.ok is False and result.stderr


# ---------------------------------------------------------------------------
# Скриншот
# ---------------------------------------------------------------------------
def test_screenshot_saves_jpeg(tools: SimpleNamespace) -> None:
    from exity_agent.capture import ScreenCapture

    result = tools.t.screenshot("pytest")
    assert isinstance(result, ScreenshotResult)
    assert result.ok is True, result.error
    assert result.error == ""
    path = Path(result.path)
    assert path.is_file()
    assert path.parent == tools.shots.resolve()
    assert path.name.endswith("_pytest.jpg")
    assert result.data == path.read_bytes()
    assert result.data[:2] == b"\xff\xd8"
    assert len(result.data) > 500

    image = Image.open(io.BytesIO(result.data))
    image.load()
    assert image.format == "JPEG"
    assert (image.width, image.height) == (result.width, result.height)
    assert 0 < result.width <= 1280

    screen_w, screen_h = ScreenCapture().screen_size()
    if screen_w > 1280:
        assert result.width == 1280
        assert abs(result.height - round(screen_h * 1280 / screen_w)) <= 1
    else:
        assert (result.width, result.height) == (screen_w, screen_h)


def test_screenshot_sanitizes_prefix(tools: SimpleNamespace) -> None:
    result = tools.t.screenshot("../../evil name")
    assert result.ok is True, result.error
    path = Path(result.path)
    assert path.parent == tools.shots.resolve()
    assert ".." not in path.name and "/" not in path.name and "\\" not in path.name
    assert path.name.endswith("_evil_name.jpg")
    assert path.is_file()

    result = tools.t.screenshot("")
    assert result.ok is True
    assert Path(result.path).parent == tools.shots.resolve()
    assert Path(result.path).name.endswith("_screen.jpg")
    assert Path(result.path).is_file()


def test_sanitize_prefix() -> None:
    assert st._sanitize_prefix("../../evil name") == "evil_name"
    assert st._sanitize_prefix("screen") == "screen"
    assert st._sanitize_prefix("отчёт-1") == "отчёт-1"
    assert st._sanitize_prefix("") == "screen"
    assert st._sanitize_prefix("...///") == "screen"
    assert st._sanitize_prefix(None) == "screen"  # type: ignore[arg-type]
    assert len(st._sanitize_prefix("a" * 100)) == 40


def test_screenshot_error_is_returned(tmp_path: Path) -> None:
    # путь для скриншотов занят файлом → mkdir невозможен → ok=False с русской ошибкой
    blocker = tmp_path / "shots_file"
    blocker.write_text("x", encoding="utf-8")
    tools = SystemTools(screenshots_dir=blocker, home_dir=tmp_path)
    result = tools.screenshot("x")
    assert result.ok is False
    assert result.error
    assert "Не удалось" in result.error
    assert result.data == b""
