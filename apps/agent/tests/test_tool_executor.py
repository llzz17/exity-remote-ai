"""Тесты исполнителя инструментов AI (tool_executor.py).

Системные модули не импортируются: используется утиный FakeTools, который
повторяет контракт SystemTools (CommandResult/ScreenshotResult).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from exity_agent.tool_executor import (
    TOOL_CONTENT_LIMIT,
    TOOL_DETAIL_LIMIT,
    TOOL_LABELS,
    TOOL_SCHEMAS,
    TOOL_SUMMARY_LIMIT,
    ToolExecutor,
    ToolOutcome,
)

# ---------------------------------------------------------------------------
# Заглушки SystemTools / approval
# ---------------------------------------------------------------------------


class FakeResult:
    """Аналог exity_agent.system_tools.CommandResult."""

    def __init__(self, ok=True, exit_code=0, stdout="", stderr="", duration_ms=5, timed_out=False):
        self.ok = ok
        self.exit_code = exit_code
        self.stdout = stdout
        self.stderr = stderr
        self.duration_ms = duration_ms
        self.timed_out = timed_out

    def combined(self, limit=12000):
        text = self.stdout.rstrip() if self.stdout else ""
        err = self.stderr.rstrip() if self.stderr else ""
        if err:
            text = f"{text}\n{err}" if text else err
        if len(text) <= limit:
            return text
        return text[:limit]


class FakeTools:
    def __init__(self):
        self.calls = []
        self.powershell_result = FakeResult(stdout="hello")
        self.powershell_exc = None
        self.launch_result = FakeResult(stdout="launched")
        self.launch_exc = None
        self.fetch_result = FakeResult(stdout="<html>ok</html>")
        self.fetch_exc = None
        self.windows_result = FakeResult(stdout="Блокнот\nChrome")
        self.windows_exc = None
        self.focus_result = FakeResult(stdout="focused")
        self.focus_exc = None
        self.screenshot_result = SimpleNamespace(
            ok=True, path=r"C:\tmp\shot.jpg", data=b"\xff\xd8\xff\xd9", width=800, height=600, error=""
        )
        self.screenshot_exc = None

    async def powershell(self, command, cwd, timeout_seconds=60.0):
        self.calls.append(("powershell", command, cwd, timeout_seconds))
        if self.powershell_exc:
            raise self.powershell_exc
        return self.powershell_result

    async def launch_program(self, program, path=None, url=None):
        self.calls.append(("launch_program", program, path, url))
        if self.launch_exc:
            raise self.launch_exc
        return self.launch_result

    async def fetch_url(self, url, timeout_seconds=20.0):
        self.calls.append(("fetch_url", url))
        if self.fetch_exc:
            raise self.fetch_exc
        return self.fetch_result

    async def list_windows(self):
        self.calls.append(("list_windows",))
        if self.windows_exc:
            raise self.windows_exc
        return self.windows_result

    async def focus_window(self, title):
        self.calls.append(("focus_window", title))
        if self.focus_exc:
            raise self.focus_exc
        return self.focus_result

    def screenshot(self, prefix="screen"):
        self.calls.append(("screenshot", prefix))
        if self.screenshot_exc:
            raise self.screenshot_exc
        return self.screenshot_result


class Approval:
    """Заглушка request_approval: пишет запросы и возвращает approved (или ответ функции)."""

    def __init__(self, approved=True, error=None):
        self.approved = approved
        self.error = error
        self.requests = []

    async def __call__(self, request):
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        result = self.approved(request) if callable(self.approved) else self.approved
        if asyncio.iscoroutine(result):
            result = await result
        return bool(result)


def make_executor(tmp_path: Path, *, workspace=None, data_dir=None, tools=None, approval=None, approved=True, **kwargs):
    ws = Path(workspace) if workspace is not None else tmp_path / "ws"
    dd = Path(data_dir) if data_dir is not None else tmp_path / "data"
    ws.mkdir(parents=True, exist_ok=True)
    dd.mkdir(parents=True, exist_ok=True)
    tools = tools if tools is not None else FakeTools()
    approval = approval if approval is not None else Approval(approved)
    executor = ToolExecutor(tools, str(ws), str(dd), approval, **kwargs)
    return executor, tools, approval, ws, dd


def _has_cyrillic(text: str) -> bool:
    return any("а" <= ch.lower() <= "я" or ch.lower() == "ё" for ch in text)


# ---------------------------------------------------------------------------
# Схемы, подписи, сводки
# ---------------------------------------------------------------------------

def test_tool_schemas_and_labels_are_consistent():
    names = [schema["function"]["name"] for schema in TOOL_SCHEMAS]
    assert len(names) == len(set(names)) == 12
    assert set(names) == set(TOOL_LABELS)
    for schema in TOOL_SCHEMAS:
        assert schema["type"] == "function"
        fn = schema["function"]
        assert fn["name"] in TOOL_LABELS
        assert fn["description"] and _has_cyrillic(fn["description"])
        params = fn["parameters"]
        assert params["type"] == "object"
        assert isinstance(params["properties"], dict)
        for required in params.get("required", []):
            assert required in params["properties"], f"{fn['name']}: required {required} отсутствует в properties"
    # точные подписи из спецификации
    assert TOOL_LABELS == {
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
    schema_by_name = {s["function"]["name"]: s["function"] for s in TOOL_SCHEMAS}
    assert schema_by_name["launch_program"]["parameters"]["properties"]["program"]["enum"] == [
        "vscode", "browser", "explorer", "notepad", "calculator", "terminal",
    ]
    assert schema_by_name["powershell"]["parameters"]["required"] == ["command"]
    assert schema_by_name["edit_file"]["parameters"]["required"] == ["path", "old_text", "new_text"]
    assert schema_by_name["screenshot"]["parameters"]["properties"] == {}


def test_summarize_returns_single_line_within_limit():
    long_command = "Get-ChildItem -Path C:\\Users\\Owner\\Documents -Recurse |\n  Select-Object Name, Length"
    cases = [
        ("powershell", {"command": long_command}, "Get-ChildItem -Path"),
        ("powershell", {"command": "  "}, "Команда PowerShell"),
        ("read_file", {"path": "src\\main.py"}, "src\\main.py"),
        ("write_file", {"path": "C:\\ws\\a.txt", "content": "x"}, "C:\\ws\\a.txt"),
        ("edit_file", {"path": "a.py"}, "a.py"),
        ("delete_path", {"path": "old.txt", "recursive": True}, "old.txt (рекурсивно)"),
        ("list_directory", {}, "рабочая папка"),
        ("find_files", {"query": "report", "path": "docs"}, "report в docs"),
        ("find_files", {"query": "report"}, "report в рабочая папка"),
        ("launch_program", {"program": "vscode", "path": "project"}, "vscode: project"),
        ("launch_program", {"program": "browser", "url": "https://example.com"}, "browser: https://example.com"),
        ("launch_program", {"program": "calculator"}, "calculator"),
        ("fetch_url", {"url": "https://example.com/page"}, "https://example.com/page"),
        ("focus_window", {"title": "Блокнот — документ"}, "Блокнот — документ"),
        ("screenshot", {}, "Снимок экрана"),
        ("list_windows", {}, "Список окон"),
        ("unknown_tool", {"x": 1}, "unknown_tool"),
    ]
    for tool, args, expected_prefix in cases:
        summary = ToolExecutor.summarize(tool, args)
        assert summary.startswith(expected_prefix), f"{tool}: {summary!r}"
        assert "\n" not in summary and "\r" not in summary
        assert len(summary) <= TOOL_SUMMARY_LIMIT, summary


def test_summarize_clips_long_values():
    summary = ToolExecutor.summarize("powershell", {"command": "echo " + "я" * 1000})
    assert len(summary) == TOOL_SUMMARY_LIMIT
    assert summary.endswith("…")
    assert ToolExecutor.summarize("powershell", None)  # type: ignore[arg-type] — не падает на не-dict


def test_tool_outcome_status_property():
    assert ToolOutcome(ok=True).status == "done"
    assert ToolOutcome(ok=False).status == "error"
    assert ToolOutcome(ok=True, denied=True).status == "denied"
    assert ToolOutcome(ok=False, denied=True).status == "denied"


# ---------------------------------------------------------------------------
# powershell
# ---------------------------------------------------------------------------

def test_allow_command_no_approval_executes(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        outcome = await executor.execute("powershell", {"command": "Get-ChildItem"})
        assert outcome.ok is True
        assert outcome.status == "done"
        assert approval.requests == []
        assert tools.calls == [("powershell", "Get-ChildItem", str(ws.resolve()), 60.0)]
        assert outcome.content.startswith("exit_code: 0")
        assert "hello" in outcome.content
        assert outcome.summary == "Get-ChildItem"

    asyncio.run(run())


@pytest.mark.parametrize(
    "raw, expected",
    [
        (None, 60.0),
        (999, 180.0),
        (0, 1.0),
        (-5, 1.0),
        ("45", 45.0),
        ("abc", 60.0),
        (30.9, 30.0),
        (True, 60.0),
        (180, 180.0),
    ],
)
def test_powershell_timeout_clamped(tmp_path: Path, raw, expected):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        args = {"command": "git status"}
        if raw is not None:
            args["timeout_seconds"] = raw
        outcome = await executor.execute("powershell", args)
        assert outcome.ok is True
        assert tools.calls[0][3] == expected

    asyncio.run(run())


def test_dangerous_command_asks_approval_and_executes_when_approved(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path, approved=True)
        command = "Remove-Item C:\\temp\\x.txt -Force"
        outcome = await executor.execute("powershell", {"command": command})

        assert len(approval.requests) == 1
        request = approval.requests[0]
        assert request["kind"] == "tool"
        assert request["tool"] == "powershell"
        assert request["risk"] == "high"
        assert request["title"] and _has_cyrillic(request["title"])
        assert command in request["detail"]
        assert request["argsPreview"] == ToolExecutor.summarize("powershell", {"command": command})
        assert len(request["detail"]) <= 4000

        assert tools.calls == [("powershell", command, str(ws.resolve()), 60.0)]
        assert outcome.ok is True
        assert outcome.status == "done"
        assert outcome.summary == command

    asyncio.run(run())


def test_dangerous_command_denied_by_owner_does_not_execute(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path, approved=False)
        outcome = await executor.execute("powershell", {"command": "Remove-Item C:\\temp\\x.txt -Force"})
        assert len(approval.requests) == 1
        assert tools.calls == []
        assert outcome.ok is False
        assert outcome.denied is True
        assert outcome.status == "denied"
        assert outcome.summary == "Отклонено владельцем"
        assert outcome.content == "Действие отклонено владельцем. Не пытайся обойти отказ."

    asyncio.run(run())


def test_policy_block_no_approval_and_no_call(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        secret = data / "config.json"
        outcome = await executor.execute("powershell", {"command": f"Get-Content '{secret}'"})
        assert approval.requests == []
        assert tools.calls == []
        assert outcome.ok is False and outcome.denied is True
        assert outcome.status == "denied"
        assert outcome.summary == "Запрещено политикой безопасности"
        assert outcome.content.startswith("Действие запрещено политикой безопасности: ")

    asyncio.run(run())


def test_policy_block_for_agent_process_and_panel(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        for command in ("Stop-Process -Name exity_agent -Force", "iwr http://127.0.0.1:8790/api/state"):
            outcome = await executor.execute("powershell", {"command": command})
            assert outcome.denied is True and outcome.ok is False
        assert approval.requests == []
        assert tools.calls == []

    asyncio.run(run())


def test_approval_exception_counts_as_denial(tmp_path: Path):
    async def run():
        tools = FakeTools()
        approval = Approval(error=RuntimeError("approval service is down"))
        executor, tools, approval, ws, data = make_executor(tmp_path, tools=tools, approval=approval)
        outcome = await executor.execute("powershell", {"command": "Remove-Item x.txt"})
        assert outcome.denied is True
        assert outcome.summary == "Отклонено владельцем"
        assert tools.calls == []

    asyncio.run(run())


def test_powershell_timed_out_result(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        tools.powershell_result = FakeResult(ok=False, exit_code=None, stdout="partial output", timed_out=True)
        outcome = await executor.execute("powershell", {"command": "Get-ChildItem", "timeout_seconds": 7})
        assert outcome.ok is False
        assert outcome.status == "error"
        assert "exit_code: None" in outcome.content
        assert "таймаут 7 с" in outcome.content
        assert "прервана" in outcome.content
        assert "partial output" in outcome.content

    asyncio.run(run())


def test_powershell_failed_exit_code_in_content(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        tools.powershell_result = FakeResult(ok=False, exit_code=1, stderr="boom")
        outcome = await executor.execute("powershell", {"command": "git status"})
        assert outcome.ok is False and outcome.status == "error"
        assert "exit_code: 1" in outcome.content
        assert "boom" in outcome.content

    asyncio.run(run())


def test_powershell_empty_output(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        tools.powershell_result = FakeResult(stdout="", stderr="")
        outcome = await executor.execute("powershell", {"command": "git status"})
        assert outcome.ok is True
        assert "(пустой вывод)" in outcome.content

    asyncio.run(run())


def test_powershell_exception_wrapped_into_error_outcome(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        tools.powershell_exc = RuntimeError("kaboom internal details")
        outcome = await executor.execute("powershell", {"command": "git status"})
        assert outcome.ok is False and outcome.status == "error" and outcome.denied is False
        assert _has_cyrillic(outcome.content)
        assert "kaboom" not in outcome.content
        assert "Traceback" not in outcome.content

    asyncio.run(run())


def test_powershell_content_and_detail_caps(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        tools.powershell_result = FakeResult(stdout="x" * 50000)
        outcome = await executor.execute("powershell", {"command": "Get-Content big.txt"})
        assert outcome.ok is True
        assert len(outcome.content) <= TOOL_CONTENT_LIMIT
        assert len(outcome.detail) <= TOOL_DETAIL_LIMIT
        assert len(outcome.summary) <= TOOL_SUMMARY_LIMIT
        assert outcome.content.endswith("… (вывод обрезан)")

    asyncio.run(run())


def test_powershell_invalid_args(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        for args in ({}, {"command": ""}, {"command": "   "}, {"command": 42}):
            outcome = await executor.execute("powershell", args)
            assert outcome.ok is False and outcome.status == "error"
            assert "Ошибка аргументов" in outcome.content
        assert tools.calls == []

    asyncio.run(run())


# ---------------------------------------------------------------------------
# write_file
# ---------------------------------------------------------------------------

def test_write_file_inside_workspace_no_approval(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        content = "первая строка\nвторая строка\n\nprint('ok')\n"
        outcome = await executor.execute("write_file", {"path": "notes/файл.txt", "content": content})
        assert outcome.ok is True and outcome.status == "done"
        assert approval.requests == []
        target = ws / "notes" / "файл.txt"
        assert target.exists()
        assert target.read_bytes() == content.encode("utf-8")  # без CRLF-искажений
        assert outcome.summary == f"notes/файл.txt · {len(content)} символов"
        assert "записан" in outcome.content

    asyncio.run(run())


def test_write_file_empty_content_creates_empty_file(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        outcome = await executor.execute("write_file", {"path": "empty.txt", "content": ""})
        assert outcome.ok is True
        assert (ws / "empty.txt").read_bytes() == b""
        assert approval.requests == []

    asyncio.run(run())


def test_write_file_outside_workspace_asks_approval(tmp_path: Path):
    async def run():
        outside = tmp_path / "outside" / "file.txt"
        executor, tools, approval, ws, data = make_executor(tmp_path, approved=True)
        outcome = await executor.execute("write_file", {"path": str(outside), "content": "данные"})
        assert len(approval.requests) == 1
        request = approval.requests[0]
        assert request["kind"] == "tool"
        assert request["tool"] == "write_file"
        assert request["risk"] == "medium"
        assert "вне рабочей папки" in request["title"]
        assert str(outside.resolve()) in request["detail"]
        assert "6 символов" in request["detail"]  # «данные» — 6 символов
        assert outside.exists() and outside.read_text(encoding="utf-8") == "данные"
        assert outcome.ok is True

    asyncio.run(run())


def test_write_file_outside_workspace_denied(tmp_path: Path):
    async def run():
        outside = tmp_path / "outside" / "file.txt"
        executor, tools, approval, ws, data = make_executor(tmp_path, approved=False)
        outcome = await executor.execute("write_file", {"path": str(outside), "content": "данные"})
        assert len(approval.requests) == 1
        assert not outside.exists()
        assert outcome.denied is True and outcome.summary == "Отклонено владельцем"

    asyncio.run(run())


def test_write_file_to_data_dir_blocked(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        target = data / "hacked.txt"
        outcome = await executor.execute("write_file", {"path": str(target), "content": "x"})
        assert outcome.denied is True
        assert outcome.summary == "Запрещено политикой безопасности"
        assert approval.requests == []
        assert not target.exists()

    asyncio.run(run())


def test_write_file_overwrite_false_existing_is_error(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        target = ws / "keep.txt"
        target.write_text("original", encoding="utf-8")
        outcome = await executor.execute("write_file", {"path": "keep.txt", "content": "new", "overwrite": False})
        assert outcome.ok is False and outcome.status == "error"
        assert "уже существует" in outcome.content
        assert target.read_text(encoding="utf-8") == "original"
        assert approval.requests == []
        # overwrite=true (по умолчанию) перезаписывает
        outcome2 = await executor.execute("write_file", {"path": "keep.txt", "content": "new"})
        assert outcome2.ok is True
        assert target.read_text(encoding="utf-8") == "new"

    asyncio.run(run())


def test_write_file_too_large_rejected(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        outcome = await executor.execute("write_file", {"path": "big.txt", "content": "a" * 300_001})
        assert outcome.ok is False
        assert "слишком большой" in outcome.content.lower()
        assert not (ws / "big.txt").exists()

    asyncio.run(run())


def test_write_file_target_is_directory(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        (ws / "adir").mkdir()
        outcome = await executor.execute("write_file", {"path": "adir", "content": "x"})
        assert outcome.ok is False
        assert "папка" in outcome.content.lower()

    asyncio.run(run())


def test_write_file_invalid_args(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        for args in ({}, {"path": "a.txt"}, {"content": "x"}, {"path": "", "content": "x"}, {"path": 5, "content": "x"}):
            outcome = await executor.execute("write_file", args)
            assert outcome.ok is False and outcome.status == "error"
            assert "Ошибка аргументов" in outcome.content
        assert not (ws / "a.txt").exists()

    asyncio.run(run())


# ---------------------------------------------------------------------------
# read_file
# ---------------------------------------------------------------------------

def test_read_file_whole_file_with_line_numbers(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        (ws / "doc.txt").write_text("alpha\nbeta\nГамма\n", encoding="utf-8")
        outcome = await executor.execute("read_file", {"path": "doc.txt"})
        assert outcome.ok is True
        assert outcome.content == "1: alpha\n2: beta\n3: Гамма"
        assert "строки 1–3 из 3" in outcome.summary
        assert approval.requests == []

    asyncio.run(run())


def test_read_file_line_range(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        (ws / "doc.txt").write_text("l1\nl2\nl3\nl4\nl5\n", encoding="utf-8")
        outcome = await executor.execute("read_file", {"path": "doc.txt", "start_line": 2, "end_line": 4})
        assert outcome.ok is True
        assert outcome.content == "2: l2\n3: l3\n4: l4\n… (показаны строки 2–4 из 5)"
        assert "строки 2–4 из 5" in outcome.summary
        outcome2 = await executor.execute("read_file", {"path": "doc.txt", "start_line": 4})
        assert outcome2.content == "4: l4\n5: l5"

    asyncio.run(run())


def test_read_file_start_after_end_is_arg_error(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        (ws / "doc.txt").write_text("a\nb\nc\n", encoding="utf-8")
        outcome = await executor.execute("read_file", {"path": "doc.txt", "start_line": 3, "end_line": 1})
        assert outcome.ok is False
        assert "end_line" in outcome.content and "start_line" in outcome.content

    asyncio.run(run())


def test_read_file_start_out_of_range(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        (ws / "doc.txt").write_text("a\nb\n", encoding="utf-8")
        outcome = await executor.execute("read_file", {"path": "doc.txt", "start_line": 10})
        assert outcome.ok is True
        assert "всего 2 строк" in outcome.content

    asyncio.run(run())


def test_read_file_missing_and_directory_errors(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        missing = await executor.execute("read_file", {"path": "nope.txt"})
        assert missing.ok is False and missing.status == "error"
        assert "не найден" in missing.content
        (ws / "adir").mkdir()
        is_dir = await executor.execute("read_file", {"path": "adir"})
        assert is_dir.ok is False
        assert "папка" in is_dir.content.lower()
        assert approval.requests == []

    asyncio.run(run())


def test_read_file_binary_is_error(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        (ws / "data.bin").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
        outcome = await executor.execute("read_file", {"path": "data.bin"})
        assert outcome.ok is False
        assert "двоичн" in outcome.content.lower()
        assert "PNG" not in outcome.content

    asyncio.run(run())


def test_read_file_empty_file(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        (ws / "empty.txt").write_text("", encoding="utf-8")
        outcome = await executor.execute("read_file", {"path": "empty.txt"})
        assert outcome.ok is True
        assert "пуст" in outcome.content

    asyncio.run(run())


def test_read_file_data_dir_blocked(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        secret = data / "chat.json"
        secret.write_text('{"display": []}', encoding="utf-8")
        outcome = await executor.execute("read_file", {"path": str(secret)})
        assert outcome.denied is True and outcome.ok is False
        assert outcome.summary == "Запрещено политикой безопасности"
        assert approval.requests == []
        assert "display" not in outcome.content

    asyncio.run(run())


def test_read_file_caps_lines_and_chars(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        (ws / "many.txt").write_text("\n".join(f"line {i}" for i in range(3000)), encoding="utf-8")
        outcome = await executor.execute("read_file", {"path": "many.txt"})
        assert outcome.ok is True
        lines = outcome.content.splitlines()
        # текст с примечанием умещается в лимит для модели (12 000 символов)
        assert len(outcome.content) <= TOOL_CONTENT_LIMIT
        assert lines[0] == "1: line 0"
        shown = len(lines) - 1  # последняя строка — примечание
        assert 1 <= shown < 2000  # сработал лимит символов раньше лимита строк
        assert lines[shown - 1].startswith(f"{shown}: line {shown - 1}")
        assert f"показаны строки 1–{shown} из 3000" in lines[-1]
        assert "вывод обрезан" not in outcome.content

        # много коротких строк: лимит строк (2000) не превышается, примечание на месте
        (ws / "tiny.txt").write_text("\n".join("x" for _ in range(2500)), encoding="utf-8")
        outcome_tiny = await executor.execute("read_file", {"path": "tiny.txt"})
        assert outcome_tiny.ok is True
        tiny_lines = outcome_tiny.content.splitlines()
        tiny_shown = len(tiny_lines) - 1
        assert 1 <= tiny_shown <= 2000
        assert tiny_lines[-1] == f"… (показаны строки 1–{tiny_shown} из 2500)"
        assert len(outcome_tiny.content) <= TOOL_CONTENT_LIMIT

        # одна огромная строка — обрезается по символам, примечание сохраняется
        (ws / "long.txt").write_text("y" * 70_000 + "\nshort\n", encoding="utf-8")
        outcome2 = await executor.execute("read_file", {"path": "long.txt"})
        assert outcome2.ok is True
        assert len(outcome2.content) <= TOOL_CONTENT_LIMIT
        assert "строка обрезана" in outcome2.content
        assert "показаны строки 1–1 из 2" in outcome2.content

    asyncio.run(run())


def test_read_text_file_line_cap_is_2000(tmp_path: Path, monkeypatch):
    """Лимит в 2000 строк для read_file (проверяется напрямую, без лимита символов)."""
    import exity_agent.tool_executor as te

    monkeypatch.setattr(te, "READ_MAX_CHARS", 10**9)
    source = tmp_path / "many.txt"
    source.write_text("\n".join("x" for _ in range(2500)), encoding="utf-8")
    info = te._read_text_file(source, 1, None)
    assert info["shown"] == 2000
    assert info["first"] == 1 and info["last"] == 2000 and info["total"] == 2500
    # диапазон с end_line тоже ограничен 2000 строками
    info2 = te._read_text_file(source, 100, 5000)
    assert info2["shown"] == 2000
    assert (info2["first"], info2["last"]) == (100, 2099)


def test_read_file_bom_and_cp1251_fallbacks(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        (ws / "bom.txt").write_bytes("\ufeffпривет\nмир\n".encode("utf-8"))
        outcome = await executor.execute("read_file", {"path": "bom.txt"})
        assert outcome.ok is True
        assert outcome.content == "1: привет\n2: мир"
        (ws / "legacy.txt").write_bytes("старый файл\nстрока".encode("cp1251"))
        outcome2 = await executor.execute("read_file", {"path": "legacy.txt"})
        assert outcome2.ok is True
        assert outcome2.content.startswith("1: старый файл")

    asyncio.run(run())


# ---------------------------------------------------------------------------
# edit_file
# ---------------------------------------------------------------------------

def test_edit_file_unique_replacement(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        target = ws / "code.py"
        target.write_text("def foo():\n    return 1\n\ndef bar():\n    return 2\n", encoding="utf-8")
        outcome = await executor.execute("edit_file", {"path": "code.py", "old_text": "return 1", "new_text": "return 42"})
        assert outcome.ok is True
        assert outcome.summary == "code.py · заменено 1"
        assert target.read_text(encoding="utf-8") == "def foo():\n    return 42\n\ndef bar():\n    return 2\n"
        assert approval.requests == []

    asyncio.run(run())


def test_edit_file_ambiguous_requires_more_context_or_replace_all(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        target = ws / "dup.txt"
        target.write_text("x = 1\nx = 1\n", encoding="utf-8")
        outcome = await executor.execute("edit_file", {"path": "dup.txt", "old_text": "x = 1", "new_text": "x = 2"})
        assert outcome.ok is False and outcome.status == "error"
        assert "2 раз" in outcome.content
        assert "replace_all=true" in outcome.content
        assert target.read_text(encoding="utf-8") == "x = 1\nx = 1\n"

        outcome2 = await executor.execute(
            "edit_file", {"path": "dup.txt", "old_text": "x = 1", "new_text": "x = 2", "replace_all": True}
        )
        assert outcome2.ok is True
        assert outcome2.summary == "dup.txt · заменено 2"
        assert target.read_text(encoding="utf-8") == "x = 2\nx = 2\n"

    asyncio.run(run())


def test_edit_file_old_text_not_found(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        target = ws / "a.txt"
        target.write_text("hello world", encoding="utf-8")
        outcome = await executor.execute("edit_file", {"path": "a.txt", "old_text": "missing", "new_text": "x"})
        assert outcome.ok is False
        assert "не найден" in outcome.content
        assert target.read_text(encoding="utf-8") == "hello world"

    asyncio.run(run())


def test_edit_file_missing_file_and_empty_old_text(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        missing = await executor.execute("edit_file", {"path": "nope.txt", "old_text": "a", "new_text": "b"})
        assert missing.ok is False
        assert "не найден" in missing.content
        (ws / "a.txt").write_text("abc", encoding="utf-8")
        for bad_old in ("", "   "):
            empty = await executor.execute("edit_file", {"path": "a.txt", "old_text": bad_old, "new_text": "x"})
            assert empty.ok is False
            assert "Ошибка аргументов" in empty.content
        assert (ws / "a.txt").read_text(encoding="utf-8") == "abc"

    asyncio.run(run())


def test_edit_file_delete_text_with_empty_new_text(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        target = ws / "a.txt"
        target.write_text("keep REMOVE keep", encoding="utf-8")
        outcome = await executor.execute("edit_file", {"path": "a.txt", "old_text": "REMOVE ", "new_text": ""})
        assert outcome.ok is True
        assert target.read_text(encoding="utf-8") == "keep keep"

    asyncio.run(run())


def test_edit_file_outside_workspace_requires_approval(tmp_path: Path):
    async def run():
        outside = tmp_path / "outside.txt"
        outside.write_text("old value", encoding="utf-8")
        executor, tools, approval, ws, data = make_executor(tmp_path, approved=False)
        outcome = await executor.execute("edit_file", {"path": str(outside), "old_text": "old", "new_text": "new"})
        assert len(approval.requests) == 1
        request = approval.requests[0]
        assert request["tool"] == "edit_file" and request["kind"] == "tool" and request["risk"] == "medium"
        assert "вне рабочей папки" in request["title"]
        assert outcome.denied is True
        assert outside.read_text(encoding="utf-8") == "old value"

        approval2 = Approval(approved=True)
        executor2, tools2, approval2, ws2, data2 = make_executor(tmp_path, approval=approval2)
        outcome2 = await executor2.execute("edit_file", {"path": str(outside), "old_text": "old", "new_text": "new"})
        assert len(approval2.requests) == 1
        assert outcome2.ok is True
        assert outside.read_text(encoding="utf-8") == "new value"

    asyncio.run(run())


def test_edit_file_data_dir_blocked(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        target = data / "chat.json"
        target.write_text('{"a": 1}', encoding="utf-8")
        outcome = await executor.execute("edit_file", {"path": str(target), "old_text": "1", "new_text": "2"})
        assert outcome.denied is True
        assert approval.requests == []
        assert target.read_text(encoding="utf-8") == '{"a": 1}'

    asyncio.run(run())


# ---------------------------------------------------------------------------
# delete_path
# ---------------------------------------------------------------------------

def test_delete_file_requires_approval_and_deletes(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path, approved=True)
        target = ws / "old.txt"
        target.write_text("bye", encoding="utf-8")
        outcome = await executor.execute("delete_path", {"path": "old.txt"})
        assert len(approval.requests) == 1
        request = approval.requests[0]
        assert request["kind"] == "tool"
        assert request["tool"] == "delete_path"
        assert request["risk"] == "high"
        assert "удалить" in request["title"].lower()
        assert str(target.resolve()) in request["detail"]
        assert outcome.ok is True and outcome.status == "done"
        assert outcome.summary == "Удалено: old.txt"
        assert not target.exists()

    asyncio.run(run())


def test_delete_file_denied_keeps_file(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path, approved=False)
        target = ws / "old.txt"
        target.write_text("bye", encoding="utf-8")
        outcome = await executor.execute("delete_path", {"path": "old.txt"})
        assert len(approval.requests) == 1
        assert target.exists()
        assert outcome.denied is True and outcome.summary == "Отклонено владельцем"

    asyncio.run(run())


def test_delete_directory_recursive_rules(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path, approved=True)
        folder = ws / "folder"
        (folder / "sub").mkdir(parents=True)
        (folder / "sub" / "file.txt").write_text("x", encoding="utf-8")

        # без recursive непустая папка не удаляется
        outcome = await executor.execute("delete_path", {"path": "folder"})
        assert outcome.ok is False and outcome.status == "error"
        assert "не пуста" in outcome.content
        assert "recursive=true" in outcome.content
        assert folder.exists()
        assert len(approval.requests) == 1
        assert "рекурсивно" not in approval.requests[0]["detail"]

        # с recursive=true — удаляется
        outcome2 = await executor.execute("delete_path", {"path": "folder", "recursive": True})
        assert outcome2.ok is True
        assert not folder.exists()
        assert len(approval.requests) == 2
        assert "рекурсивно" in approval.requests[1]["detail"]
        assert "рекурсивно" in approval.requests[1]["argsPreview"]
        assert outcome2.summary == "Удалено: folder"

        # пустая папка удаляется и без recursive
        empty = ws / "empty_dir"
        empty.mkdir()
        outcome3 = await executor.execute("delete_path", {"path": "empty_dir"})
        assert outcome3.ok is True
        assert not empty.exists()

    asyncio.run(run())


def test_delete_protected_paths_blocked_without_approval(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        (data / "x.txt").write_text("x", encoding="utf-8")
        for target in (str(data), str(data / "x.txt"), str(ws)):
            outcome = await executor.execute("delete_path", {"path": target})
            assert outcome.denied is True and outcome.ok is False, target
            assert outcome.summary == "Запрещено политикой безопасности"
        assert approval.requests == []
        assert (data / "x.txt").exists() and ws.exists()

    asyncio.run(run())


def test_delete_missing_path_reports_error_after_approval(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path, approved=True)
        outcome = await executor.execute("delete_path", {"path": "ghost.txt"})
        assert len(approval.requests) == 1
        assert outcome.ok is False
        assert "не найден" in outcome.content

    asyncio.run(run())


def test_delete_invalid_args(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        outcome = await executor.execute("delete_path", {})
        assert outcome.ok is False and "Ошибка аргументов" in outcome.content
        assert approval.requests == []

    asyncio.run(run())


# ---------------------------------------------------------------------------
# list_directory
# ---------------------------------------------------------------------------

def test_list_directory_default_workspace_and_depth(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        (ws / "src").mkdir()
        (ws / "src" / "main.py").write_bytes(b"print(1)\n")  # 9 байт, без CRLF-преобразования
        (ws / "src" / "util").mkdir()
        (ws / "src" / "util" / "helper.py").write_text("x" * 2048, encoding="utf-8")
        (ws / "README.md").write_text("12345", encoding="utf-8")  # 5 байт

        outcome = await executor.execute("list_directory", {})
        assert outcome.ok is True
        lines = outcome.content.splitlines()
        assert lines[0] == str(ws.resolve())
        assert "  [dir] src/" in lines
        assert "  [file] README.md (5 Б)" in lines
        assert not any("main.py" in line for line in lines)
        # папки идут раньше файлов
        assert lines.index("  [dir] src/") < lines.index("  [file] README.md (5 Б)")
        assert "объектов: 2" in outcome.summary
        assert outcome.summary.startswith(".") or "объектов: 2" in outcome.summary
        assert approval.requests == []

        outcome2 = await executor.execute("list_directory", {"depth": 2})
        assert "    [file] main.py (9 Б)" in outcome2.content
        assert any("[dir] util/" in line for line in outcome2.content.splitlines())
        assert not any("helper.py" in line for line in outcome2.content.splitlines())

        outcome3 = await executor.execute("list_directory", {"path": "src", "depth": 3})
        assert "[dir] util/" in outcome3.content
        assert "helper.py (2.0 КБ)" in outcome3.content
        assert "[file] main.py (9 Б)" in outcome3.content

    asyncio.run(run())


def test_list_directory_depth_is_clamped(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        for level in range(1, 8):
            d = ws / f"d{level}"
            if level > 1:
                d = ws.joinpath(*[f"d{i}" for i in range(1, level + 1)])
            d.mkdir(parents=True, exist_ok=True)
            (d / f"f{level}.txt").write_text("x", encoding="utf-8")
        outcome = await executor.execute("list_directory", {"depth": 99})
        assert outcome.ok is True
        # глубина ограничена 3: на третьем уровне показываются имена (d3/, f2.txt),
        # но содержимое d3 (f3.txt) уже не раскрывается
        assert "[dir] d3/" in outcome.content
        assert "[file] f2.txt (1 Б)" in outcome.content
        assert "f3.txt" not in outcome.content
        assert "f4.txt" not in outcome.content
        assert "d4/" not in outcome.content

    asyncio.run(run())


def test_list_directory_errors_and_data_dir(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        (ws / "file.txt").write_text("x", encoding="utf-8")
        missing = await executor.execute("list_directory", {"path": "nope"})
        assert missing.ok is False and "не найдена" in missing.content
        not_dir = await executor.execute("list_directory", {"path": "file.txt"})
        assert not_dir.ok is False and "не папка" in not_dir.content
        blocked = await executor.execute("list_directory", {"path": str(data)})
        assert blocked.denied is True
        assert approval.requests == []

    asyncio.run(run())


def test_list_directory_hides_data_dir_inside_listed_parent(tmp_path: Path):
    async def run():
        box = tmp_path / "box"
        secret = box / "secret"
        secret.mkdir(parents=True)
        (secret / "config.json").write_text("{}", encoding="utf-8")
        (box / "visible.txt").write_text("ok", encoding="utf-8")
        executor, tools, approval, ws, data = make_executor(tmp_path, data_dir=secret)
        outcome = await executor.execute("list_directory", {"path": str(box)})
        assert outcome.ok is True
        assert "visible.txt" in outcome.content
        assert "secret" not in outcome.content
        assert "config.json" not in outcome.content

    asyncio.run(run())


def test_list_directory_caps_entries(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        for i in range(320):
            (ws / f"f{i:03d}.txt").write_text("x", encoding="utf-8")
        outcome = await executor.execute("list_directory", {})
        assert outcome.ok is True
        assert "объектов: 300" in outcome.summary
        assert "список обрезан" in outcome.content
        assert "f299.txt" in outcome.content
        assert "f300.txt" not in outcome.content

    asyncio.run(run())


# ---------------------------------------------------------------------------
# find_files
# ---------------------------------------------------------------------------

def _build_find_tree(ws: Path) -> None:
    files = [
        "src/app.py",
        "src/APP.test.py",
        "src/main.py",
        "docs/readme.md",
        "docs/app-guide.md",
        "node_modules/pkg/app.py",
        ".git/app-hook",
        ".venv/lib/app.py",
        "venv/lib/app.py",
        "__pycache__/app.pyc",
        "build/app.exe",
        "appdir/inner.txt",
    ]
    for rel in files:
        p = ws / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x", encoding="utf-8")


def test_find_files_matches_case_insensitively_and_skips_ignored_dirs(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        _build_find_tree(ws)
        outcome = await executor.execute("find_files", {"query": "app"})
        assert outcome.ok is True
        found = [line for line in outcome.content.splitlines() if not line.startswith("…")]
        names = sorted(Path(line).name for line in found)
        assert "app.py" in names
        assert "APP.test.py" in names
        assert "app-guide.md" in names
        assert "app.exe" in names
        for line in found:
            lowered = line.replace("\\", "/").lower()
            assert "/node_modules/" not in lowered
            assert "/.git/" not in lowered
            assert "/.venv/" not in lowered
            assert "/venv/" not in lowered
            assert "/__pycache__/" not in lowered
        # appdir — папка, имя которой содержит app
        assert any(line.endswith("appdir") for line in found)
        assert approval.requests == []

    asyncio.run(run())


def test_find_files_path_query_max_results_and_truncation(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        _build_find_tree(ws)

        scoped = await executor.execute("find_files", {"path": "docs", "query": "APP"})
        assert scoped.ok is True
        assert "readme.md" not in scoped.content
        assert "app-guide.md" in scoped.content
        assert "найдено 1" in scoped.summary

        limited = await executor.execute("find_files", {"query": "app", "max_results": 1})
        assert limited.ok is True
        body_lines = [ln for ln in limited.content.splitlines() if not ln.startswith("…")]
        assert len(body_lines) == 1
        assert "совпадений больше" in limited.content
        assert "найдено 1" in limited.summary

        nothing = await executor.execute("find_files", {"query": "zzz-no-such"})
        assert nothing.ok is True
        assert nothing.content == "Ничего не найдено."
        assert "найдено 0" in nothing.summary

        empty_query = await executor.execute("find_files", {"query": "   "})
        assert empty_query.ok is False and "Ошибка аргументов" in empty_query.content

        missing_root = await executor.execute("find_files", {"query": "app", "path": "no-such-dir"})
        assert missing_root.ok is False and "не найдена" in missing_root.content

        blocked = await executor.execute("find_files", {"query": "chat", "path": str(data)})
        assert blocked.denied is True
        assert approval.requests == []

    asyncio.run(run())


def test_find_files_skips_data_dir_when_searching_ancestor(tmp_path: Path):
    async def run():
        box = tmp_path / "box"
        secret = box / "secret"
        secret.mkdir(parents=True)
        (secret / "app_secret.txt").write_text("s", encoding="utf-8")
        (box / "app_public.txt").write_text("p", encoding="utf-8")
        executor, tools, approval, ws, data = make_executor(tmp_path, data_dir=secret)
        outcome = await executor.execute("find_files", {"query": "app_", "path": str(box)})
        assert outcome.ok is True
        assert "app_public.txt" in outcome.content
        assert "app_secret" not in outcome.content
        assert "secret" not in outcome.content.lower()

    asyncio.run(run())


def test_find_files_respects_max_depth(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        deep = ws.joinpath(*[f"lvl{i}" for i in range(1, 10)])
        deep.mkdir(parents=True)
        (deep / "needle.txt").write_text("x", encoding="utf-8")
        shallow = ws.joinpath(*[f"lvl{i}" for i in range(1, 5)])
        (shallow / "needle_shallow.txt").write_text("x", encoding="utf-8")
        outcome = await executor.execute("find_files", {"query": "needle"})
        assert outcome.ok is True
        assert "needle_shallow.txt" in outcome.content
        assert "needle.txt" not in outcome.content.replace("needle_shallow.txt", "")

    asyncio.run(run())


# ---------------------------------------------------------------------------
# launch_program
# ---------------------------------------------------------------------------

def test_launch_program_vscode_relative_path(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        outcome = await executor.execute("launch_program", {"program": "vscode", "path": "project"})
        assert len(approval.requests) == 0
        resolved = str((ws / "project").resolve())
        assert tools.calls == [("launch_program", "vscode", resolved, None)]
        assert outcome.ok is True
        assert outcome.summary == f"vscode: {resolved}"
        assert "launched" in outcome.content

    asyncio.run(run())


def test_launch_program_browser_url_and_no_path(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        outcome = await executor.execute("launch_program", {"program": "browser", "url": "https://example.com"})
        assert tools.calls == [("launch_program", "browser", None, "https://example.com")]
        assert outcome.ok is True
        assert outcome.summary == "browser: https://example.com"
        outcome2 = await executor.execute("launch_program", {"program": "calculator"})
        assert tools.calls[-1] == ("launch_program", "calculator", None, None)
        assert outcome2.summary == "calculator"

    asyncio.run(run())


def test_launch_program_validation(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        invalid_program = await executor.execute("launch_program", {"program": "cmd"})
        assert invalid_program.ok is False and "Ошибка аргументов" in invalid_program.content
        missing = await executor.execute("launch_program", {})
        assert missing.ok is False
        for bad_url in ("ftp://example.com/x", "file:///C:/Windows/win.ini", "javascript:alert(1)", "example.com", "http://"):
            outcome = await executor.execute("launch_program", {"program": "browser", "url": bad_url})
            assert outcome.ok is False and "Ошибка аргументов" in outcome.content, bad_url
        assert tools.calls == []

    asyncio.run(run())


def test_launch_program_blocks_agent_panel_and_data_dir(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        panel = await executor.execute("launch_program", {"program": "browser", "url": "http://127.0.0.1:8790/api/state"})
        assert panel.denied is True
        inside_data = await executor.execute("launch_program", {"program": "explorer", "path": str(data)})
        assert inside_data.denied is True
        assert tools.calls == []
        assert approval.requests == []

    asyncio.run(run())


def test_launch_program_failure_result_and_exception(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        tools.launch_result = FakeResult(ok=False, exit_code=1, stderr="not installed")
        outcome = await executor.execute("launch_program", {"program": "vscode"})
        assert outcome.ok is False and outcome.status == "error"
        assert "not installed" in outcome.content
        tools.launch_exc = RuntimeError("spawn failed")
        outcome2 = await executor.execute("launch_program", {"program": "notepad"})
        assert outcome2.ok is False and "spawn failed" not in outcome2.content

    asyncio.run(run())


# ---------------------------------------------------------------------------
# screenshot
# ---------------------------------------------------------------------------

def test_screenshot_propagates_image_dict(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        outcome = await executor.execute("screenshot", {})
        assert outcome.ok is True and outcome.status == "done"
        assert tools.calls == [("screenshot", "ai")]
        assert outcome.screenshot == {
            "data": b"\xff\xd8\xff\xd9",
            "width": 800,
            "height": 600,
            "path": r"C:\tmp\shot.jpg",
        }
        assert outcome.summary == "Снимок экрана 800x600"
        assert r"C:\tmp\shot.jpg" in outcome.content
        assert "800x600" in outcome.content
        assert "не можешь анализировать пиксели" in outcome.content
        assert approval.requests == []

    asyncio.run(run())


def test_screenshot_failure_result(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        tools.screenshot_result = SimpleNamespace(ok=False, path="", data=b"", width=0, height=0, error="нет доступа к экрану")
        outcome = await executor.execute("screenshot", {})
        assert outcome.ok is False and outcome.status == "error"
        assert outcome.screenshot is None
        assert "нет доступа к экрану" in outcome.content

    asyncio.run(run())


def test_screenshot_exception_is_wrapped(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        tools.screenshot_exc = OSError("display is off")
        outcome = await executor.execute("screenshot", {})
        assert outcome.ok is False and outcome.status == "error"
        assert _has_cyrillic(outcome.content)
        assert "display is off" not in outcome.content

    asyncio.run(run())


# ---------------------------------------------------------------------------
# fetch_url
# ---------------------------------------------------------------------------

def test_fetch_url_ok(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        outcome = await executor.execute("fetch_url", {"url": "https://example.com/page"})
        assert tools.calls == [("fetch_url", "https://example.com/page")]
        assert outcome.ok is True
        assert outcome.content == "<html>ok</html>"
        assert outcome.summary == "https://example.com/page"
        assert approval.requests == []

    asyncio.run(run())


def test_fetch_url_validation_and_panel_block(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        for bad in ("ftp://example.com", "file:///C:/Windows/win.ini", "javascript:alert(1)", "not-a-url", "", "http://"):
            outcome = await executor.execute("fetch_url", {"url": bad})
            assert outcome.ok is False and outcome.status == "error", bad
        panel = await executor.execute("fetch_url", {"url": "http://localhost:8790/api/state"})
        assert panel.denied is True and panel.summary == "Запрещено политикой безопасности"
        panel6 = await executor.execute("fetch_url", {"url": "http://127.0.0.1:8790/"})
        assert panel6.denied is True
        assert tools.calls == []
        assert approval.requests == []

    asyncio.run(run())


def test_fetch_url_failure_and_exception(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        tools.fetch_result = FakeResult(ok=False, exit_code=28, stderr="timeout")
        outcome = await executor.execute("fetch_url", {"url": "https://example.com"})
        assert outcome.ok is False
        assert "timeout" in outcome.content
        tools.fetch_exc = ConnectionError("reset by peer")
        outcome2 = await executor.execute("fetch_url", {"url": "https://example.com"})
        assert outcome2.ok is False and "reset by peer" not in outcome2.content

    asyncio.run(run())


# ---------------------------------------------------------------------------
# list_windows / focus_window
# ---------------------------------------------------------------------------

def test_list_windows(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        outcome = await executor.execute("list_windows", {})
        assert tools.calls == [("list_windows",)]
        assert outcome.ok is True
        assert outcome.summary == "Список окон"
        assert "Блокнот" in outcome.content and "Chrome" in outcome.content
        assert approval.requests == []

    asyncio.run(run())


def test_list_windows_failure(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        tools.windows_result = FakeResult(ok=False, exit_code=1, stderr="enum failed")
        outcome = await executor.execute("list_windows", {})
        assert outcome.ok is False
        assert "enum failed" in outcome.content

    asyncio.run(run())


def test_focus_window(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        outcome = await executor.execute("focus_window", {"title": "  Блокнот   — документ  "})
        assert tools.calls == [("focus_window", "Блокнот — документ")]
        assert outcome.ok is True
        assert outcome.summary == "Фокус на окно: Блокнот — документ"
        assert approval.requests == []

    asyncio.run(run())


def test_focus_window_validation(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        for args in ({}, {"title": ""}, {"title": "   "}, {"title": 123}, {"title": "x" * 201}):
            outcome = await executor.execute("focus_window", args)
            assert outcome.ok is False and outcome.status == "error", args
        assert tools.calls == []

    asyncio.run(run())


# ---------------------------------------------------------------------------
# Прочее
# ---------------------------------------------------------------------------

def test_unknown_tool(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        outcome = await executor.execute("format_disk", {})
        assert outcome.ok is False and outcome.status == "error"
        assert "Неизвестный инструмент: format_disk" in outcome.content
        assert "Неизвестный инструмент" in outcome.summary
        assert tools.calls == []

    asyncio.run(run())


def test_non_dict_args_are_ignored(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        outcome = await executor.execute("list_windows", None)  # type: ignore[arg-type]
        assert outcome.ok is True
        assert tools.calls == [("list_windows",)]

    asyncio.run(run())


def test_workspace_and_data_dir_providers_are_dynamic(tmp_path: Path):
    async def run():
        ws1 = tmp_path / "ws1"
        ws2 = tmp_path / "ws2"
        data2 = tmp_path / "data2"
        for p in (ws1, ws2, data2):
            p.mkdir()
        (data2 / "secret.txt").write_text("top secret", encoding="utf-8")
        tools = FakeTools()
        approval = Approval()
        state = {"ws": str(ws1), "data": str(tmp_path / "data")}
        executor = ToolExecutor(
            tools,
            str(ws1),
            str(tmp_path / "data"),
            approval,
            workspace_provider=lambda: state["ws"],
            data_dir_provider=lambda: state["data"],
        )
        await executor.execute("powershell", {"command": "Get-ChildItem"})
        assert tools.calls[-1][2] == str(ws1.resolve())

        state["ws"] = str(ws2)
        state["data"] = str(data2)
        await executor.execute("powershell", {"command": "Get-ChildItem"})
        assert tools.calls[-1][2] == str(ws2.resolve())

        outcome = await executor.execute("read_file", {"path": str(data2 / "secret.txt")})
        assert outcome.denied is True
        # рабочая папка тоже берётся из провайдера: относительный путь пишется в ws2
        outcome2 = await executor.execute("write_file", {"path": "in_ws2.txt", "content": "ok"})
        assert outcome2.ok is True
        assert (ws2 / "in_ws2.txt").exists()
        assert not (ws1 / "in_ws2.txt").exists()
        assert approval.requests == []

    asyncio.run(run())


def test_tool_content_cap_for_generic_outputs(tmp_path: Path):
    async def run():
        executor, tools, approval, ws, data = make_executor(tmp_path)
        tools.windows_result = FakeResult(stdout="w" * 40000)
        outcome = await executor.execute("list_windows", {})
        assert outcome.ok is True
        assert len(outcome.content) <= TOOL_CONTENT_LIMIT
        assert len(outcome.detail) <= TOOL_DETAIL_LIMIT
        assert outcome.content.startswith("w")
        # если инструмент вернул больше лимита — срабатывает финальный ограничитель
        tools.windows_result = FakeResult(ok=True, stdout="w" * 20000)
        tools.windows_result.combined = lambda limit=12000: "w" * 20000  # type: ignore[method-assign]
        outcome2 = await executor.execute("list_windows", {})
        assert 11_900 <= len(outcome2.content) <= TOOL_CONTENT_LIMIT
        assert outcome2.content.endswith("… (вывод обрезан)")

    asyncio.run(run())
