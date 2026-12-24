"""Тесты политики безопасности EXITY Remote AI (policy.py)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from exity_agent.policy import (
    Decision,
    classify_delete,
    classify_powershell,
    classify_write,
    is_agent_data_path,
    is_path_within,
    normalize_path,
)

WORKSPACE = r"C:\Users\Owner\Documents\Exity AI Projects"
DATA_DIR = r"C:\Users\Owner\AppData\Roaming\ExityRemoteAI"


def _has_cyrillic(text: str) -> bool:
    return any("а" <= ch.lower() <= "я" or ch.lower() == "ё" for ch in text)


# ---------------------------------------------------------------------------
# Decision
# ---------------------------------------------------------------------------

def test_decision_is_frozen_dataclass():
    d = Decision(action="allow", risk="low", reason="ok")
    assert d.action == "allow" and d.risk == "low" and d.reason == "ok"
    with pytest.raises(Exception):
        d.action = "block"  # type: ignore[misc]


# ---------------------------------------------------------------------------
# classify_powershell: allow
# ---------------------------------------------------------------------------

ALLOW_COMMANDS = [
    # read-only cmdlets
    "Get-ChildItem",
    "Get-ChildItem -Path C:\\Windows\\System32",
    "Get-Content 'C:\\путь\\файл.txt' -Encoding UTF8",
    'Get-Content "C:\\Users\\Owner\\Documents\\отчёт.txt" -Encoding UTF8',
    "Get-Content README.md -Encoding UTF8",
    "ls",
    "dir",
    "pwd",
    "Get-Location",
    "Get-Process | Sort-Object CPU -Descending | Select-Object -First 5",
    "Get-Service",
    "Test-Path C:\\Windows",
    "Get-FileHash README.md",
    "Get-CimInstance Win32_OperatingSystem",
    "Get-ChildItem | Select-Object Name",
    "Get-ChildItem | Select-Object Name,Length | Format-Table",
    "Get-ChildItem | Where-Object { $_.Extension -eq '.py' } | Select-Object Name",
    "Get-ChildItem | Measure-Object",
    "Get-Content log.txt | Select-String -Pattern error",
    "Get-ChildItem | ConvertTo-Json",
    "Write-Output 'готово'",
    "echo hello",
    "Get-ChildItem 2>&1 | Select-Object Name",
    "Get-ChildItem 2>$null",
    # several statements / pipelines / quoted separators
    "Get-ChildItem; git status",
    "Get-ChildItem; Get-Date",
    "npm install && npm test",
    "npm run build || echo failed",
    "Get-Content 'C:\\tmp\\a;b.txt'",
    'Write-Output "hello; world"',
    'Write-Output "a && b | c"',
    "Get-ChildItem # обычный комментарий",
    # safe dev commands
    "git status",
    "git diff",
    "git log --oneline -5",
    'git log --format="%h %s"',
    'git commit -m "initial commit"',
    "git add .",
    "git add -A && git commit -m \"done\"",
    "git branch",
    "git checkout -b feature/x",
    "git switch main",
    "git init",
    "git fetch origin",
    "git pull",
    "git rev-parse HEAD",
    "git ls-files",
    "git blame README.md",
    "npm install",
    "npm ci",
    "npm install --save-dev typescript",
    "npm run build",
    "npm run dev",
    "npm test",
    "npm run-script lint",
    "npm ls --depth=0",
    "npm outdated",
    "npm create vite@latest my-app -- --template react",
    "node --version",
    "node -v",
    "node scripts/check.js",
    "node --check app.js",
    "python script.py",
    "python -u scripts/build.py --flag value",
    "python -m pytest -q",
    "python -m unittest discover",
    "python -m venv .venv",
    "python -m pip list",
    "python -m pip freeze",
    "pip list",
    "pip freeze",
    "pip show requests",
    "pytest -q",
    "pnpm install",
    "pnpm run build",
    "yarn install",
    "yarn build",
    "yarn test",
    "bun install",
    "tsc --noEmit",
    "eslint src --ext .ts",
    "prettier --check .",
    "vitest run",
    "jest --coverage",
    "tsx scripts/run.ts",
    "dotnet build",
    "dotnet test",
    "dotnet run",
    "cargo build --release",
    "cargo test",
    "cargo clippy",
    "go build ./...",
    "go test ./...",
    "go vet ./...",
    "java -version",
    "javac Main.java",
    "make",
    "cmake -S . -B build",
    "hostname",
    "whoami",
    "systeminfo",
    "tasklist",
    "tasklist | Select-String chrome",
    "where node",
    "where.exe git",
    "ipconfig",
    "ipconfig /all",
]


@pytest.mark.parametrize("command", ALLOW_COMMANDS)
def test_allow_safe_commands(command: str):
    d = classify_powershell(command, WORKSPACE, DATA_DIR)
    assert d.action == "allow", f"{command!r} -> {d}"
    assert d.risk == "low"
    assert isinstance(d.reason, str) and d.reason
    assert _has_cyrillic(d.reason)


# ---------------------------------------------------------------------------
# classify_powershell: confirm
# ---------------------------------------------------------------------------

CONFIRM_COMMANDS = [
    # delete / clear / properties
    "Remove-Item C:\\temp\\x.txt",
    "Remove-Item -Recurse -Force build",
    "Remove-Item C:\\temp\\x.txt -Force",
    "ri x.txt",
    "del x",
    "del /f /q x.txt",
    "erase x.txt",
    "rm -rf build",
    "rmdir empty",
    "rd /s /q folder",
    "Clear-Content notes.txt",
    "Remove-ItemProperty HKCU:\\Software\\X -Name a",
    "Set-ItemProperty HKCU:\\Software\\X -Name a -Value b",
    "New-ItemProperty HKCU:\\Software\\X -Name a -Value b",
    # disks / power
    "format C:",
    "Format-Volume -DriveLetter D",
    "Clear-Disk -Number 1 -RemoveData",
    "Initialize-Disk -Number 1",
    "diskpart",
    "shutdown /s /t 0",
    "Restart-Computer",
    "Stop-Computer",
    "logoff",
    # processes / services
    "Stop-Process -Id 1234",
    "Stop-Process -Name notepad",
    "taskkill /IM notepad.exe /F",
    "kill 1234",
    "Stop-Service Spooler",
    "Start-Service Spooler",
    "Restart-Service Spooler",
    "Set-Service Spooler -StartupType Disabled",
    "New-Service -Name x -BinaryPathName x.exe",
    "sc.exe stop Spooler",
    "sc stop Spooler",
    # registry / execution policy
    "reg add HKCU\\Software\\X /v a /d b",
    "reg delete HKCU\\Software\\X /f",
    "reg import file.reg",
    "reg save HKLM\\SAM sam.hiv",
    "Set-ItemProperty HKLM:\\Software\\X -Name a -Value b",
    "Set-ExecutionPolicy Bypass -Scope Process",
    "powershell -ExecutionPolicy Bypass -File x.ps1",
    # package managers
    "winget install Notepad++",
    "winget uninstall Notepad++",
    "choco install git",
    "scoop install curl",
    "Remove-AppxPackage -Package x",
    "Uninstall-Package -Name x",
    # Disable-* / Enable-*
    "Disable-WindowsOptionalFeature -Online -FeatureName X",
    "Enable-PSRemoting -Force",
    # users / groups
    "net user admin /add",
    "net user",
    "net localgroup administrators bob /add",
    "net localgroup",
    "New-LocalUser -Name bob",
    "Set-LocalUser -Name bob",
    "Add-LocalGroupMember -Group Administrators -Member bob",
    "Remove-LocalGroupMember -Group Administrators -Member bob",
    # ACL / copy / tasks / system utilities
    "takeown /f C:\\temp\\x",
    "icacls C:\\temp\\x /grant Everyone:F",
    "cacls C:\\temp\\x /e /g Everyone:F",
    "robocopy C:\\a C:\\b /MIR",
    "schtasks /create /tn x /tr calc.exe",
    "Register-ScheduledTask -TaskName x -Action $a",
    "Unregister-ScheduledTask -TaskName x",
    "bcdedit /set safe boot",
    "vssadmin delete shadows /all",
    "manage-bde -off C:",
    "cipher /w:C:",
    "cmdkey /add:server /user:u /pass:p",
    "vaultcmd /listcreds",
    "Set-Clipboard -Value x",
    "setx PATH \"%PATH%;C:\\x\"",
    "subst X: C:\\temp",
    "mountvol X: /D",
    "Enable-PSRemoting",
    "Enter-PSSession -ComputerName srv",
    "Invoke-Command -ComputerName srv -ScriptBlock { hostname }",
    "New-NetFirewallRule -DisplayName x -Direction Inbound",
    "netsh advfirewall set allprofiles state off",
    "Set-MpPreference -DisableRealtimeMonitoring $true",
    "Add-MpPreference -ExclusionPath C:\\temp",
    "Set-Acl C:\\temp\\x $acl",
    "New-Object System.Net.WebClient",
    "Add-Type -TypeDefinition 'public class X {}'",
    "Start-Job { Get-Date }",
    "Start-ThreadJob { Get-Date }",
    "Register-ObjectEvent -InputObject $x -EventName Elapsed -Action { }",
    "WScript.Shell",
    "New-Object -ComObject COMObject",
    # network / download / inline
    "Invoke-WebRequest https://example.com",
    "iwr https://example.com -OutFile x.html",
    "Invoke-RestMethod https://api.example.com",
    "irm https://api.example.com",
    "curl https://example.com",
    "curl.exe -s https://example.com",
    "wget https://example.com",
    "Start-BitsTransfer -Source https://example.com/a.zip -Destination a.zip",
    "bitsadmin /transfer x https://example.com/a",
    "mshta https://example.com/x.hta",
    "regsvr32 /s x.dll",
    "rundll32 shell32.dll,ShellExec_RunDLL calc",
    "certutil -urlcache -f https://example.com/a a",
    "(New-Object Net.WebClient).DownloadString('https://x')",
    # inline code / eval
    "Invoke-Expression 'Get-Date'",
    "iex (Get-Content x.ps1)",
    "python -c \"import os\"",
    "python -c \"import os; os.remove('x')\"",
    "node -e \"console.log(1)\"",
    "node --eval \"console.log(1)\"",
    "node -p \"1+1\"",
    "node script.js -e x",
    "py -c \"print(1)\"",
    # npm / npx / pnpm / pip
    "npm publish",
    "npm unpublish x@1.0.0",
    "npm exec -- vite",
    "npm config set registry https://x",
    "npm audit fix",
    "npm audit",
    "npm link",
    "npm init -y",
    "npm uninstall x",
    "npx create-vite",
    "npx vite",
    "npm install -g typescript",
    "npm i -g typescript",
    "npm install --global typescript",
    "pnpm dlx create-vite",
    "yarn dlx create-vite",
    "yarn add -g x",
    "pnpm add -g x",
    "pnpm publish",
    "bunx cowsay hi",
    "pip install requests",
    "pip3 install requests",
    "pip uninstall requests",
    "python -m pip install requests",
    "python -m pip uninstall requests",
    # git
    "git push",
    "git push origin main",
    "git reset --hard HEAD~1",
    "git reset --soft HEAD~1",
    "git clean -fd",
    "git rebase -i HEAD~2",
    "git config user.name x",
    "git config --global user.email a@b.c",
    "git remote add origin https://example.com/r.git",
    "git remote -v",
    "git -C repo push",
    "git tag -d v1.0",
    # unknown commands and other tools
    "foo bar",
    "npm run build; del x",
    "Get-ChildItem && Remove-Item x",
    "Get-ChildItem; Remove-Item x",
    "Get-ChildItem | Remove-Item",
    "Get-Content x | Out-File y",
    "Set-Content out.txt 'x'",
    "Add-Content out.txt 'x'",
    "Out-File out.txt",
    "echo x > file.txt",
    "echo x >> file.txt",
    "echo x > file.txt 2>&1",
    "Get-ChildItem > out.txt",
    "Get-ChildItem >> out.txt",
    "Get-Content x < in.txt",
    "New-Item -ItemType Directory foo",
    "ni out.txt -ItemType File",
    "mkdir foo",
    "md foo",
    "Move-Item a b",
    "mv a b",
    "Copy-Item a b",
    "cp a b",
    "copy a b",
    "Rename-Item a b",
    "ren a b",
    "Start-Process notepad",
    "start notepad",
    "cmd /c dir",
    "cmd.exe /c del x",
    # ForEach-Object / % (script blocks are not allowed without confirmation)
    "Get-ChildItem | ForEach-Object { $_.Name }",
    "Get-ChildItem | % { $_.Name }",
    "Get-ChildItem | foreach { $_.Name }",
    # partial / unsupported dev subcommands
    "dotnet publish",
    "cargo install cargo-edit",
    "go mod tidy",
    "go install example.com/x@latest",
    "ipconfig /flushdns",
    "ipconfig /release",
    "node",
    "python",
    "tsx -e \"console.log(1)\"",
    # empty commands
    "",
    "   ",
    "\n\t",
    # dynamic constructs
    "& $x",
    "& \"C:\\Program Files\\app.exe\" args",
    "& { Get-Date }",
    "$cmd = 'calc'; & $cmd",
    "Get-Date $(whoami)",
    "Write-Output $(Get-Content x)",
    "echo `n",
    "Get-Content x`; Get-Date",
    "[System.IO.File]::Delete('x')",
    "[IO.File]::ReadAllText('x')",
    "[System.Environment]::Exit(0)",
    "Write-Output [System.DateTime]::Now",
    "PowerShell -EncodedCommand SQBFAFgA",
    "powershell -enc SQBFAFgA",
    "pwsh -c Get-Date",
    "Invoke-Expression 'x'",
    "iex 'x'",
    "Get-ChildItem | Invoke-Expression",
    "$items = Get-ChildItem; $items",
    "(Get-ChildItem).Count",
    "Get-Date | $_.Delete()",
    # unclosed quote
    "echo \"unterminated",
    # empty pipeline segment
    "Get-ChildItem |",
]


@pytest.mark.parametrize("command", CONFIRM_COMMANDS)
def test_confirm_dangerous_or_unknown_commands(command: str):
    d = classify_powershell(command, WORKSPACE, DATA_DIR)
    assert d.action == "confirm", f"{command!r} -> {d}"
    assert d.risk in ("medium", "high")
    assert _has_cyrillic(d.reason)


@pytest.mark.parametrize(
    "command",
    [
        "Remove-Item x",
        "shutdown /s",
        "reg add HKCU\\Software\\X /v a /d b",
        "Invoke-WebRequest https://example.com",
        "iex 'x'",
        "Set-ExecutionPolicy Bypass",
        "[System.IO.File]::Delete('x')",
        "$(Get-Date)",
        "& $x",
        "python -c \"import os\"",
        "npm publish",
        "git push",
    ],
)
def test_confirm_dangerous_commands_have_high_risk(command: str):
    d = classify_powershell(command, WORKSPACE, DATA_DIR)
    assert d.action == "confirm", d
    assert d.risk == "high", f"{command!r} -> {d}"


def test_confirm_unknown_command_risk_medium():
    d = classify_powershell("foo bar", WORKSPACE, DATA_DIR)
    assert d.action == "confirm"
    assert d.risk == "medium"
    assert "foo" in d.reason


def test_confirm_redirection_risk_medium():
    d = classify_powershell("echo x > file.txt", WORKSPACE, DATA_DIR)
    assert d.action == "confirm"
    assert d.risk == "medium"
    assert "Перенаправление" in d.reason


def test_dangerous_word_inside_comment_is_still_confirmed():
    # Опасные шаблоны ищутся по всему тексту команды, включая комментарии:
    # безопаснее лишний раз спросить, чем пропустить замаскированную команду.
    d = classify_powershell("Get-ChildItem # Remove-Item x", WORKSPACE, DATA_DIR)
    assert d.action == "confirm" and d.risk == "high"


# ---------------------------------------------------------------------------
# classify_powershell: block
# ---------------------------------------------------------------------------

BLOCK_COMMANDS = [
    # data_dir explicit path
    f'Get-Content "{DATA_DIR}\\config.json"',
    f"Get-ChildItem {DATA_DIR}",
    f"Remove-Item -Recurse -Force {DATA_DIR}",
    "Get-Content C:\\Users\\Owner\\AppData\\Roaming\\ExityRemoteAI\\config.json",
    "Get-ChildItem $env:APPDATA\\ExityRemoteAI",
    "Copy-Item \"$env:APPDATA\\ExityRemoteAI\\config.json\" C:\\temp\\c.json",
    "Get-ChildItem \"$env:APPDATA/ExityRemoteAI\"",
    "echo ExityRemoteAI",
    "type %APPDATA%\\ExityRemoteAI\\audit.jsonl",
    # local agent panel
    "iwr http://127.0.0.1:8790/api/state",
    "curl http://localhost:8790/",
    "Invoke-WebRequest http://127.0.0.1:8790/ -Headers @{ 'X-Exity-Token' = 'x' }",
    "Get-Content http://localhost:8790/api/audit?limit=50",
    # agent process / product name
    "Stop-Process -Name exity_agent -Force",
    "taskkill /IM exity_agent.exe /F",
    "taskkill /IM exity-agent.exe /F",
    "Get-Process \"Exity Remote AI\" | Stop-Process",
    "python -m exity_agent",
    "Get-Process exity_agent",
    # agent secrets
    "echo $env:LOCAL_ADMIN_TOKEN",
    "Get-Content $env:APPDATA\\ExityRemoteAI\\config.json | Select-String device_token",
    "Write-Output $env:DEEPSEEK_API_KEY",
    "echo $env:EXITY_AGENT_DATA_DIR",
    "Get-ChildItem Env:",
    "dir env:",
    "gci -path env:",
]


@pytest.mark.parametrize("command", BLOCK_COMMANDS)
def test_block_agent_data_and_security(command: str):
    d = classify_powershell(command, WORKSPACE, DATA_DIR)
    assert d.action == "block", f"{command!r} -> {d}"
    assert d.risk == "high"
    assert _has_cyrillic(d.reason)


def test_block_uses_custom_data_dir(tmp_path: Path):
    data_dir = tmp_path / "custom_data"
    data_dir.mkdir()
    other_dir = tmp_path / "other"
    other_dir.mkdir()
    inside = str(data_dir / "chat.json")

    for command in (
        f"Get-Content '{inside}'",
        f"dir {data_dir}",
        f"Remove-Item '{data_dir}' -Recurse -Force",
        "Get-ChildItem " + inside.replace("\\", "/"),
    ):
        d = classify_powershell(command, str(tmp_path / "ws"), str(data_dir))
        assert d.action == "block", f"{command!r} -> {d}"
    # соседний каталог с другим именем не запрещён безусловно
    d = classify_powershell(f"Get-Content '{other_dir}\\file.txt'", str(tmp_path / "ws"), str(data_dir))
    assert d.action == "allow", d
    # путь, где имя служебной папки встречается как часть строки, тоже блокируется:
    # литеральное вхождение data_dir в команде — запрет (консервативно и безопасно)
    d = classify_powershell(f"Get-Content '{data_dir}\\..\\other.txt'", str(tmp_path / "ws"), str(data_dir))
    assert d.action == "block", d


def test_block_ignores_data_dir_case():
    d = classify_powershell("get-content c:\\users\\owner\\appdata\\roaming\\exityremoteai\\chat.json", WORKSPACE, DATA_DIR)
    assert d.action == "block"


def test_block_takes_priority_over_confirm():
    # Даже с опасной командой доступ к данным агента — безусловный запрет.
    d = classify_powershell("Remove-Item -Recurse -Force C:\\Users\\Owner\\AppData\\Roaming\\ExityRemoteAI", WORKSPACE, DATA_DIR)
    assert d.action == "block"


def test_none_and_non_string_command_do_not_crash():
    assert classify_powershell(None, WORKSPACE, DATA_DIR).action == "confirm"  # type: ignore[arg-type]
    assert classify_powershell("", WORKSPACE, DATA_DIR).action == "confirm"


# ---------------------------------------------------------------------------
# Пути
# ---------------------------------------------------------------------------

def test_normalize_path_relative_to_base(tmp_path: Path):
    base = tmp_path / "ws"
    base.mkdir()
    p = normalize_path("src\\main.py", base)
    assert p == (base / "src" / "main.py").resolve()
    assert p.is_absolute()
    # выход вверх через ..
    p2 = normalize_path("..\\other.txt", base)
    assert p2 == (tmp_path / "other.txt").resolve()


def test_normalize_path_absolute_and_user(tmp_path: Path):
    p = normalize_path(tmp_path / "a" / ".." / "b")
    assert p == (tmp_path / "b").resolve()
    home = normalize_path("~")
    assert home == Path.home().resolve()


def test_normalize_path_accepts_path_object(tmp_path: Path):
    p = normalize_path(Path(tmp_path) / "x.txt", tmp_path)
    assert p == (tmp_path / "x.txt").resolve()


def test_is_path_within_basic():
    assert is_path_within(r"C:\ws\a.txt", r"C:\ws") is True
    assert is_path_within(r"C:\ws\src\a.txt", r"C:\ws") is True
    assert is_path_within(r"C:\ws", r"C:\ws") is True  # родитель может совпадать
    assert is_path_within(r"C:\ws\\", r"C:\ws") is True
    assert is_path_within(r"C:\ws2\a.txt", r"C:\ws") is False  # общий префикс — не вхождение
    assert is_path_within(r"C:\ws_other", r"C:\ws") is False
    assert is_path_within(r"C:\ws", r"C:\ws\sub") is False
    assert is_path_within("C:\\", r"C:\ws") is False


@pytest.mark.skipif(os.name != "nt", reason="Windows-специфичное сравнение регистра и дисков")
def test_is_path_within_windows_case_and_drives():
    assert is_path_within(r"c:\WS\Sub\A.TXT", r"C:\ws") is True
    assert is_path_within(r"C:\ws\a.txt", r"c:/WS") is True
    assert is_path_within(r"D:\ws\a.txt", r"C:\ws") is False
    assert is_path_within(r"C:\ws\a.txt", r"D:\ws") is False
    assert is_path_within(r"C:\ws\a.txt", r"") is False


def test_is_path_within_with_tmp_paths(tmp_path: Path):
    ws = tmp_path / "ws"
    (ws / "sub").mkdir(parents=True)
    assert is_path_within(ws / "sub" / "file.txt", ws) is True
    assert is_path_within(ws / "sub", ws) is True
    assert is_path_within(ws, ws / "sub") is False
    assert is_path_within(tmp_path / "ws2", ws) is False


def test_is_path_within_resolves_dotdot(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    escape = ws / ".." / "ws" / "inside.txt"  # остаётся внутри после resolve
    assert is_path_within(escape, ws) is True
    outside = ws / ".." / "outside.txt"
    assert is_path_within(outside, ws) is False


def test_is_agent_data_path(tmp_path: Path):
    data = tmp_path / "data"
    data.mkdir()
    assert is_agent_data_path(data, data) is True
    assert is_agent_data_path(data / "config.json", data) is True
    assert is_agent_data_path(data / "sub" / "x", data) is True
    assert is_agent_data_path(str(data).upper(), str(data)) is True
    assert is_agent_data_path(tmp_path / "data2" / "x", data) is False
    assert is_agent_data_path(tmp_path / "other.txt", data) is False
    assert is_agent_data_path(tmp_path / "other.txt", None) is False


def test_is_agent_data_path_default_appdata_location():
    if os.name != "nt":
        pytest.skip("Windows-only: %APPDATA%\\ExityRemoteAI")
    appdata = os.environ.get("APPDATA")
    if not appdata:
        pytest.skip("APPDATA не задан")
    default_dir = Path(appdata) / "ExityRemoteAI"
    assert is_agent_data_path(default_dir / "config.json", None) is True
    assert is_agent_data_path(default_dir / "config.json", r"D:\some\other\data") is True
    assert is_agent_data_path(Path(appdata) / "OtherApp" / "x.json", None) is False


# ---------------------------------------------------------------------------
# classify_write
# ---------------------------------------------------------------------------

def test_classify_write_inside_workspace_allowed(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    d = classify_write(ws / "main.py", ws, tmp_path / "data")
    assert d.action == "allow" and d.risk == "low"
    assert _has_cyrillic(d.reason)
    # относительный путь разрешается относительно workspace
    d2 = classify_write("src\\app.js", ws, tmp_path / "data")
    assert d2.action == "allow"
    d3 = classify_write(ws, ws, tmp_path / "data")
    assert d3.action == "allow"


def test_classify_write_outside_workspace_requires_confirm(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    d = classify_write(tmp_path / "other.txt", ws, tmp_path / "data")
    assert d.action == "confirm" and d.risk == "medium"
    assert _has_cyrillic(d.reason)
    # соседняя папка с общим префиксом имени
    ws2 = tmp_path / "ws2"
    assert classify_write(ws2 / "a.txt", ws, tmp_path / "data").action == "confirm"


def test_classify_write_data_dir_blocked(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    for path in (data, data / "chat.json", data / "sub" / "x.txt"):
        d = classify_write(path, ws, data)
        assert d.action == "block" and d.risk == "high", d
        assert _has_cyrillic(d.reason)


def test_classify_write_dotdot_escape_to_data_dir_blocked(tmp_path: Path):
    ws = tmp_path / "docs" / "ws"
    ws.mkdir(parents=True)
    data = tmp_path / "data"
    data.mkdir()
    sneaky = str(ws) + r"\..\..\data\chat.json"
    d = classify_write(sneaky, ws, data)
    assert d.action == "block", d


# ---------------------------------------------------------------------------
# classify_delete
# ---------------------------------------------------------------------------

def test_classify_delete_regular_file_requires_high_confirm(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    target = ws / "old.txt"
    target.write_text("x", encoding="utf-8")
    d = classify_delete(target, ws, data)
    assert d.action == "confirm" and d.risk == "high"
    assert _has_cyrillic(d.reason)
    # файл вне workspace (но не в защищённом месте) — тоже confirm high
    other = tmp_path / "other.txt"
    assert classify_delete(other, ws, data).action == "confirm"
    # вложенная папка внутри workspace — confirm high
    assert classify_delete(ws / "sub" / "dir", ws, data).action == "confirm"


def test_classify_delete_workspace_and_ancestors_blocked(tmp_path: Path):
    ws = tmp_path / "projects" / "ws"
    ws.mkdir(parents=True)
    data = tmp_path / "data"
    data.mkdir()
    for target in (ws, ws.parent, tmp_path):
        d = classify_delete(target, ws, data)
        assert d.action == "block", f"{target} -> {d}"
        assert d.risk == "high"


def test_classify_delete_data_dir_and_ancestors_blocked(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    data = tmp_path / "data"
    (data / "sub").mkdir(parents=True)
    for target in (data, data / "sub", data / "chat.json", data.parent):
        d = classify_delete(target, ws, data)
        assert d.action == "block", f"{target} -> {d}"


def test_classify_delete_critical_dirs_blocked(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    important = tmp_path / "important"
    (important / "nested").mkdir(parents=True)
    for target in (important, tmp_path):
        d = classify_delete(target, ws, data, critical_dirs=[str(important)])
        assert d.action == "block", f"{target} -> {d}"
    # файл внутри critical_dir не является «критической папкой» — confirm
    d = classify_delete(important / "nested" / "file.txt", ws, data, critical_dirs=[str(important)])
    assert d.action == "confirm"


def test_classify_delete_empty_critical_dirs_ignored(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    target = tmp_path / "somefile.txt"
    d = classify_delete(target, ws, data, critical_dirs=[])
    assert d.action == "confirm"
    d2 = classify_delete(target, ws, data, critical_dirs=["", None])  # type: ignore[list-item]
    assert d2.action == "confirm"


@pytest.mark.skipif(os.name != "nt", reason="Windows-специфичные защищённые каталоги")
def test_classify_delete_system_locations_blocked():
    ws = r"C:\Users\Owner\Documents\Exity AI Projects"
    data = DATA_DIR

    class _FakePath:
        pass

    home = Path.home()
    candidates = [
        "C:\\",
        "C:\\Windows",
        "C:\\Windows\\System32",
        "C:\\Windows\\System32\\drivers\\etc\\hosts",
        "C:\\Program Files",
        "C:\\Program Files\\SomeApp\\app.exe",
        "C:\\Program Files (x86)",
        "C:\\Program Files (x86)\\SomeApp",
        "C:\\ProgramData",
        "C:\\ProgramData\\Microsoft\\x",
        "C:\\Users",
        str(home),
        "C:\\Users\\Owner\\Documents",  # предок workspace
        DATA_DIR,
        DATA_DIR + "\\config.json",
    ]
    for target in candidates:
        d = classify_delete(target, ws, data)
        assert d.action == "block", f"{target} -> {d}"
    # файл в профиле пользователя (не системный) — можно с подтверждением
    assert classify_delete(home / "Documents" / "note.txt", ws, data).action == "confirm"
    # рабочая папка защищена целиком
    assert classify_delete(ws, ws, data).action == "block"


def test_classify_delete_drive_root_other(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    for root in ("C:\\", "D:\\", "E:\\"):
        d = classify_delete(root, ws, data)
        assert d.action == "block", f"{root} -> {d}"
    # UNC-корень шары
    d = classify_delete(r"\\server\share", ws, data)
    assert d.action == "block", d
