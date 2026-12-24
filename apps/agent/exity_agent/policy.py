"""Политика безопасности EXITY Remote AI.

Модуль не является песочницей: AI-исполнитель работает на компьютере владельца
с его правами. Классификатор — это слой безопасности и UX, который делит
действия на три уровня:

* ``allow``   — безопасное действие, выполняется без подтверждения;
* ``confirm`` — действие отправляется на подтверждение владельцу на телефон;
* ``block``   — действие запрещено безусловно (служебные данные агента,
  критические системные папки, попытки остановить агента или обратиться
  к локальной панели).

Для PowerShell используется трёхступенчатый разбор:

1. Безусловные запреты (block) проверяются по всему тексту команды.
2. Опасные шаблоны (удаление, реестр, службы, загрузка из сети, запуск кода,
   перенаправления и т.п.) и динамические конструкции проверяются по всему
   тексту команды, независимо от остальных токенов → confirm.
3. Только если ничего из перечисленного не найдено, команда разбирается на
   операторы и конвейеры: каждое звено должно начинаться с безопасной
   read-only команды или безопасной dev-команды. Иначе → confirm.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

Action = Literal["allow", "confirm", "block"]
Risk = Literal["low", "medium", "high"]

__all__ = [
    "Action",
    "Risk",
    "Decision",
    "normalize_path",
    "is_path_within",
    "is_agent_data_path",
    "classify_write",
    "classify_delete",
    "classify_powershell",
]


@dataclass(frozen=True)
class Decision:
    action: Action
    risk: Risk
    reason: str


# ---------------------------------------------------------------------------
# Пути
# ---------------------------------------------------------------------------

def _default_agent_data_dir() -> Path | None:
    """Каталог данных агента по умолчанию (%APPDATA%\\ExityRemoteAI)."""
    if os.name != "nt":
        return None
    appdata = os.environ.get("APPDATA")
    if not appdata:
        appdata = str(Path.home() / "AppData" / "Roaming")
    return Path(appdata) / "ExityRemoteAI"


def normalize_path(path: str | Path, base: str | Path | None = None) -> Path:
    """Нормализовать путь: раскрыть ``~``/переменные окружения, привести
    относительный путь к ``base`` (или текущему каталогу) и разрешить его.

    Для несуществующих путей ``Path.resolve()`` в Python 3.12 работает без
    ошибок; если всё же возникает ошибка, используется ``abspath``.
    """
    raw = os.path.expandvars(os.path.expanduser(str(path)))
    candidate = Path(raw)
    if not candidate.is_absolute():
        base_raw = (
            os.path.expandvars(os.path.expanduser(str(base)))
            if base is not None
            else os.getcwd()
        )
        base_path = Path(base_raw)
        if not base_path.is_absolute():
            try:
                base_path = base_path.resolve()
            except (OSError, RuntimeError):
                base_path = Path(os.path.abspath(str(base_path)))
        candidate = base_path / candidate
    try:
        return candidate.resolve()
    except (OSError, RuntimeError):
        return Path(os.path.abspath(str(candidate)))


def _within(path: Path, parent: Path) -> bool:
    """Сравнение нормализованных путей (без учёта регистра на Windows)."""
    try:
        p = os.path.normcase(str(path))
        par = os.path.normcase(str(parent))
        common = os.path.commonpath([p, par])
    except (ValueError, OSError):
        return False
    # commonpath убирает завершающие разделители, поэтому у корня "C:\\"
    # сравниваем ещё и без хвостовых слэшей.
    if common == par:
        return True
    return common == par.rstrip("\\/") and par.rstrip("\\/") != ""


def is_path_within(path: str | Path, parent: str | Path) -> bool:
    """True, если ``path`` совпадает с ``parent`` или находится внутри него.

    Регистр не учитывается на Windows; символические ссылки разрешаются.
    """
    if parent is None or str(parent) == "":
        return False
    try:
        p = normalize_path(path)
        par = normalize_path(parent)
    except (OSError, ValueError, RuntimeError, TypeError):
        return False
    return _within(p, par)


def is_agent_data_path(path: str | Path, data_dir: str | Path | None) -> bool:
    """True, если путь указывает на служебную папку агента или внутрь неё."""
    try:
        target = normalize_path(path)
    except (OSError, ValueError, RuntimeError, TypeError):
        return False
    candidates: list[Path] = []
    if data_dir is not None and str(data_dir).strip():
        try:
            candidates.append(normalize_path(data_dir))
        except (OSError, ValueError, RuntimeError):
            pass
    default_dir = _default_agent_data_dir()
    if default_dir is not None:
        try:
            candidates.append(normalize_path(default_dir))
        except (OSError, ValueError, RuntimeError):
            pass
    for candidate in candidates:
        if _within(target, candidate):
            return True
    return False


def _is_root(path: Path) -> bool:
    """Корень диска (C:\\), UNC-шара (\\\\server\\share) или "/"."""
    try:
        if path.parent == path:
            return True
    except (OSError, ValueError):
        pass
    return False


def _system_dirs() -> dict[str, Path]:
    env = os.environ
    drive = env.get("SystemDrive") or "C:"
    windows = env.get("SystemRoot") or env.get("WINDIR") or os.path.join(f"{drive}\\", "Windows")
    program_files = env.get("ProgramFiles") or f"{drive}\\Program Files"
    program_files_x86 = env.get("ProgramFiles(x86)") or f"{drive}\\Program Files (x86)"
    program_data = env.get("ProgramData") or f"{drive}\\ProgramData"
    users = os.path.join(os.path.dirname(windows.rstrip("\\/")) or f"{drive}\\", "Users")
    result: dict[str, Path] = {}
    for key, value in (
        ("windows", windows),
        ("program_files", program_files),
        ("program_files_x86", program_files_x86),
        ("programdata", program_data),
        ("users", users),
    ):
        try:
            result[key] = normalize_path(value)
        except (OSError, ValueError, RuntimeError):
            continue
    return result


# ---------------------------------------------------------------------------
# Запись и удаление
# ---------------------------------------------------------------------------

def classify_write(path: str | Path, workspace_dir: str | Path, data_dir: str | Path | None) -> Decision:
    """Классификация записи файла: data_dir → block, workspace → allow, иначе confirm."""
    try:
        base = workspace_dir if workspace_dir is not None and str(workspace_dir).strip() else None
        target = normalize_path(path, base)
    except (OSError, ValueError, RuntimeError, TypeError):
        return Decision("confirm", "high", "Не удалось разобрать путь — требуется подтверждение владельца")
    if is_agent_data_path(target, data_dir):
        return Decision("block", "high", "Доступ к служебным данным агента запрещён")
    if workspace_dir is not None and str(workspace_dir).strip() and is_path_within(target, workspace_dir):
        return Decision("allow", "low", "Файл находится внутри рабочей папки AI")
    return Decision("confirm", "medium", "Запись вне рабочей папки AI — требуется подтверждение владельца")


def classify_delete(
    path: str | Path,
    workspace_dir: str | Path,
    data_dir: str | Path | None,
    critical_dirs: list[str] | None = None,
) -> Decision:
    """Классификация удаления.

    Безусловно запрещено удалять: служебную папку агента, корни дисков,
    домашний каталог, рабочую папку AI, каталог данных и их предков,
    ``Windows``, ``Program Files``, ``ProgramData``, ``C:\\Users`` и
    переданные ``critical_dirs`` (сами каталоги и их предков), а также
    содержимое системных каталогов. Всё остальное — confirm с риском high.
    """
    try:
        base = workspace_dir if workspace_dir is not None and str(workspace_dir).strip() else None
        target = normalize_path(path, base)
    except (OSError, ValueError, RuntimeError, TypeError):
        return Decision("block", "high", "Не удалось разобрать путь — удаление запрещено")

    if is_agent_data_path(target, data_dir):
        return Decision("block", "high", "Служебная папка агента защищена от удаления")

    if _is_root(target):
        return Decision("block", "high", "Корень диска защищён от удаления")

    protected: list[tuple[str, Path]] = []
    try:
        protected.append(("Домашняя папка", normalize_path(Path.home())))
    except (OSError, ValueError, RuntimeError):
        pass
    for key, label in (
        ("windows", "Системная папка Windows"),
        ("program_files", "Program Files"),
        ("program_files_x86", "Program Files (x86)"),
        ("programdata", "ProgramData"),
        ("users", "Каталог пользователей"),
    ):
        p = _system_dirs().get(key)
        if p is not None:
            protected.append((label, p))
    if workspace_dir is not None and str(workspace_dir).strip():
        try:
            protected.append(("Рабочая папка AI", normalize_path(workspace_dir)))
        except (OSError, ValueError, RuntimeError):
            pass
    if data_dir is not None and str(data_dir).strip():
        try:
            protected.append(("Папка данных агента", normalize_path(data_dir)))
        except (OSError, ValueError, RuntimeError):
            pass
    for extra in critical_dirs or []:
        if extra is None or str(extra).strip() == "":
            continue
        try:
            protected.append(("Критическая папка", normalize_path(extra)))
        except (OSError, ValueError, RuntimeError):
            continue

    # Сам защищённый каталог и любые его предки (например, C:\Users или
    # родитель рабочей папки) удалять нельзя.
    for label, root in protected:
        if target == root or _within(root, target):
            return Decision("block", "high", f"Защищённая папка ({label}) — удаление запрещено: {root}")

    # Содержимое системных каталогов тоже неприкосновенно.
    sysdirs = _system_dirs()
    for key, label in (
        ("windows", "Системная папка Windows"),
        ("program_files", "Program Files"),
        ("program_files_x86", "Program Files (x86)"),
        ("programdata", "ProgramData"),
    ):
        root = sysdirs.get(key)
        if root is not None and _within(target, root):
            return Decision("block", "high", f"{label} — удаление запрещено")

    return Decision("confirm", "high", "Удаление файла или папки — требуется подтверждение владельца")


# ---------------------------------------------------------------------------
# PowerShell: вспомогательный разбор
# ---------------------------------------------------------------------------

def _clip(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: max(0, limit - 1)] + "…"


def _top_scan(command: str) -> tuple[list[tuple[int, str]], bool]:
    """Вернуть (позиции и символы вне кавычек и комментариев, кавычки сбалансированы).

    Учитываются одинарные кавычки ('' — экранирование), двойные кавычки
    (backtick-экранирование и ""), строчные комментарии ``#`` и блочные
    ``<# ... #>``.
    """
    top: list[tuple[int, str]] = []
    in_single = False
    in_double = False
    i = 0
    n = len(command)
    while i < n:
        ch = command[i]
        if in_single:
            if ch == "'":
                if i + 1 < n and command[i + 1] == "'":
                    i += 2
                    continue
                in_single = False
            i += 1
            continue
        if in_double:
            if ch == "`" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                if i + 1 < n and command[i + 1] == '"':
                    i += 2
                    continue
                in_double = False
            i += 1
            continue
        if ch == "'":
            in_single = True
            i += 1
            continue
        if ch == '"':
            in_double = True
            i += 1
            continue
        # Блочный комментарий <# ... #>
        if ch == "<" and i + 1 < n and command[i + 1] == "#":
            end = command.find("#>", i + 2)
            if end == -1:
                break
            i = end + 2
            continue
        # Строчный комментарий # (в начале или после разделителя/пробела)
        if ch == "#" and (i == 0 or command[i - 1] in " \t\r\n;|&(){"):
            newline = command.find("\n", i)
            if newline == -1:
                break
            i = newline
            continue
        top.append((i, ch))
        i += 1
    balanced = not (in_single or in_double)
    return top, balanced


def _statement_spans(command: str, top: list[tuple[int, str]]) -> list[tuple[int, int]]:
    """Разбить команду на операторы по ;, переводу строки, && и ||."""
    seps: list[tuple[int, int]] = []
    n = len(command)
    for i, ch in top:
        if ch in ";\n\r":
            seps.append((i, i + 1))
        elif ch == "&":
            if i > 0 and command[i - 1] == "&":
                continue  # второй символ &&
            if i + 1 < n and command[i + 1] == "&":
                seps.append((i, i + 2))
        elif ch == "|":
            if i > 0 and command[i - 1] == "|":
                continue  # второй символ ||
            if i + 1 < n and command[i + 1] == "|":
                seps.append((i, i + 2))
    spans: list[tuple[int, int]] = []
    prev = 0
    for s, e in seps:
        spans.append((prev, s))
        prev = e
    spans.append((prev, n))
    return spans


def _split_statements(command: str) -> list[str]:
    top, _balanced = _top_scan(command)
    out: list[str] = []
    for s, e in _statement_spans(command, top):
        text = command[s:e].strip()
        if text:
            out.append(text)
    return out


def _split_pipeline(statement: str) -> list[str]:
    top, _balanced = _top_scan(statement)
    n = len(statement)
    cuts: list[int] = []
    for i, ch in top:
        if ch != "|":
            continue
        if i > 0 and statement[i - 1] == "|":
            continue
        if i + 1 < n and statement[i + 1] == "|":
            continue
        cuts.append(i)
    if not cuts:
        return [statement]
    parts: list[str] = []
    prev = 0
    for c in cuts:
        parts.append(statement[prev:c])
        prev = c + 1
    parts.append(statement[prev:])
    return parts


def _has_file_redirect(command: str) -> bool:
    """True, если есть перенаправление в файл (кроме 2>&1, >&2, >$null и т.п.)."""
    top, _balanced = _top_scan(command)
    for i, ch in top:
        if ch == "<":
            return True
        if ch == ">":
            rest = command[i:]
            if re.match(r">\s*(?:&\s*\d|\$null\b)", rest, re.IGNORECASE):
                continue
            if re.match(r">>\s*\$null\b", rest, re.IGNORECASE):
                continue
            return True
    return False


_SINK_REDIRECT_RE = re.compile(r"(?:\d|\*)?>\s*(?:&\s*\d|\$null\b)", re.IGNORECASE)


def _split_args(text: str) -> list[str]:
    tokens: list[str] = []
    for m in re.finditer(r'"(?:[^"`]|`.)*"|\'(?:[^\']|\'\')*\'|[^\s]+', text):
        tok = m.group(0)
        if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in "'\"":
            tok = tok[1:-1]
        tokens.append(tok)
    return tokens


# ---------------------------------------------------------------------------
# PowerShell: безусловные запреты (block)
# ---------------------------------------------------------------------------

_LOCAL_PANEL_RE = re.compile(
    r"(?:127\.0\.0\.1|localhost|\[::1\]|0\.0\.0\.0|::1)\s*:\s*8790\b", re.IGNORECASE
)
_ENV_DUMP_RE = re.compile(
    r"\b(?:get-childitem|gci|ls|dir|get-item|gi)\s+(?:-path\s+|--\s+)?['\"]?env:(?:\s|$|[;|&'\"])",
    re.IGNORECASE,
)
_SECRET_TOKENS = (
    "local_admin_token",
    "device_token",
    "e2e_key",
    "deepseek_api_key",
    "exity_agent_data_dir",
)
_AGENT_NAMES = ("exity_agent", "exity-agent", "exity remote ai", "exityremoteai")


def _block_reason(command: str, data_dir: str | None) -> str | None:
    low = command.lower()

    # 1. Служебная папка агента и её содержимое.
    candidates: set[str] = set()
    if data_dir is not None and str(data_dir).strip():
        try:
            dd = normalize_path(data_dir)
            for variant in (
                str(dd),
                str(dd).rstrip("\\/"),
                str(dd).replace("\\", "/"),
                str(dd).replace("\\", "/").rstrip("/"),
            ):
                if len(variant) >= 5:
                    candidates.add(variant.lower())
        except (OSError, ValueError, RuntimeError):
            raw = str(data_dir).strip()
            if len(raw) >= 5:
                candidates.add(raw.lower())
    for candidate in candidates:
        if candidate in low:
            return "Доступ к служебным данным агента запрещён"

    # 2. Имя папки данных по умолчанию, имена процесса/продукта и env-переменная.
    for name in _AGENT_NAMES:
        if name in low:
            return "Вмешательство в работу агента и доступ к его служебным данным запрещены"

    # 3. Секреты агента.
    for token in _SECRET_TOKENS:
        if token in low:
            return "Доступ к секретам и служебным данным агента запрещён"

    # 4. Локальная панель агента.
    if _LOCAL_PANEL_RE.search(command):
        return "Доступ к локальной панели агента запрещён"

    # 5. Полный дамп переменных окружения (может содержать секреты).
    if _ENV_DUMP_RE.search(command):
        return "Доступ к переменным окружения агента запрещён"

    return None


# ---------------------------------------------------------------------------
# PowerShell: опасные шаблоны (confirm, риск high)
# ---------------------------------------------------------------------------

_CONFIRM_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (label, re.compile(pattern, re.IGNORECASE))
    for label, pattern in (
        # Удаление файлов и папок
        ("удаление файлов", r"\b(?:remove-item|ri|rm|del|erase|rmdir|rd)\b"),
        ("очистка содержимого", r"\b(?:clear-item|clc)\b"),
        ("изменение свойств", r"\b(?:set-itemproperty|new-itemproperty|remove-itemproperty|clear-itemproperty|rename-itemproperty|copy-itemproperty)\b"),
        # Диски и питание
        ("форматирование диска", r"\b(?:format-volume|clear-disk|initialize-disk|diskpart)\b|\bformat(?:\.com|\.exe)?\s+(?:[a-z]:|[/\\])"),
        ("управление питанием", r"\b(?:shutdown|restart-computer|stop-computer|logoff)\b"),
        # Процессы
        ("остановка процессов", r"\b(?:stop-process|taskkill|kill|tskill|pkill)\b"),
        # Службы
        ("управление службами", r"\b(?:set-service|stop-service|start-service|restart-service|new-service|remove-service|suspend-service|resume-service)\b|\bsc(?:\.exe)?\s+(?:start|stop|config|delete|create|pause|continue|failure|sdset|description|privs|qc|queryex)\b"),
        # Реестр
        ("изменение реестра", r"\breg(?:\.exe)?\s+(?:add|delete|import|copy|save|restore|load|unload)\b|\b(?:hklm|hkcu|hkcr|hku|hkcc):|\bregistry::"),
        ("изменение политик запуска", r"\bset-executionpolicy\b|\b-executionpolicy\b"),
        # Пакетные менеджеры и установка ПО
        ("установка или удаление ПО", r"\b(?:winget|choco|scoop)\b|\b(?:install|uninstall|remove|update)-(?:package|module|script)\b|\bremove-appxpackage\b|\badd-appxpackage\b|\bmsiexec\b"),
        ("изменение системных настроек", r"\b(?:disable|enable)-[a-z]+\b"),
        # Локальные пользователи и группы
        ("управление пользователями", r"\bnet(?:\.exe)?\s+(?:user|localgroup|group|accounts|share|use|session)\b|\b(?:new-localuser|set-localuser|remove-localuser|rename-localuser|new-localgroup|set-localgroup|remove-localgroup|add-localgroupmember|remove-localgroupmember)\b"),
        # Права и владение
        ("изменение прав доступа", r"\b(?:takeown|icacls|cacls|set-acl)\b"),
        ("резервное копирование и копирование", r"\brobocopy\b"),
        # Планировщик и системные утилиты
        ("планировщик заданий", r"\b(?:schtasks|register-scheduledtask|unregister-scheduledtask|set-scheduledtask|new-scheduledtask|disable-scheduledtask|enable-scheduledtask)\b"),
        ("системные утилиты", r"\b(?:bcdedit|vssadmin|manage-bde|cipher|cmdkey|vaultcmd|wevtutil|attrib|setx|subst|mountvol)\b"),
        ("буфер обмена", r"\bset-clipboard\b|\bclip(?:\.exe)?\b"),
        # Сеть и загрузка из интернета
        ("загрузка из интернета", r"\b(?:invoke-webrequest|iwr|invoke-restmethod|irm|curl|wget|start-bitstransfer|bitsadmin|downloadstring|downloadfile|webclient)\b"),
        ("запуск внешних сценариев", r"\b(?:mshta|regsvr32|rundll32|certutil)\b"),
        ("удалённое выполнение", r"\b(?:enable-psremoting|enter-pssession|invoke-command|icm|invoke-expression|iex)\b"),
        ("межсетевой экран", r"\b(?:netsh|new-netfirewallrule|set-netfirewallrule|remove-netfirewallrule|show-netfirewallrule|get-netfirewallrule|netfirewall\w*)\b"),
        ("защита Windows", r"\b(?:set-mppreference|add-mppreference|remove-mppreference)\b"),
        # Запуск процессов и кода
        ("запуск программ", r"\bstart-process\b|\bnew-object\b|\badd-type\b|\bwscript\.shell\b|\bcomobject\b"),
        ("фоновая работа", r"\b(?:start-job|start-threadjob|register-objectevent|register-wmievent|register-engineevent)\b"),
        ("вложенный PowerShell", r"\b(?:powershell|pwsh)(?:\.exe)?\b|\b-(?:encodedcommand|enc|ec)\b"),
        ("командная оболочка cmd", r"\bcmd(?:\.exe)?\b"),
        # Изменение файлов
        ("изменение файлов", r"\b(?:new-item|set-content|add-content|out-file|set-item|move-item|rename-item|copy-item|export-csv|export-clixml|tee-object)\b|\b(?:mkdir|mv|cp|copy|ren|move)\b"),
        # Пакетные менеджеры npm / pnpm / yarn / bun
        ("управление пакетами npm", r"\bnpm\s+(?:publish|unpublish|exec|config|login|adduser|logout|token|owner|team|access|deprecate|star|version|link|init|pack|prune|dedupe|rebuild|audit|uninstall|remove|update|upgrade|install-test|it)\b|\bnpm\b[^|;&\n]*\s(?:-g|--global|--location=global)\b"),
        ("удалённый запуск пакетов", r"\b(?:npx|bunx)\b|\b(?:pnpm|yarn|bun)\s+(?:dlx|exec|publish|create|global|config|login|link|unlink|upgrade|up|remove|rm|uninstall|patch|node|set)\b|\b(?:pnpm|yarn|bun|npm)\b[^|;&\n]*\s(?:-g|--global)\b"),
        ("установка пакетов Python", r"\bpip[\d.]*\s+(?:install|uninstall|download|wheel)\b|\b-m\s+pip\b[^|;&\n]*\b(?:install|uninstall|download|wheel)\b|\b(?:uv\s+(?:pip\s+install|add|remove|tool|venv|sync)|poetry\s+(?:add|remove|install|update)|conda\s+(?:install|remove|update|create|env)|mamba\s+(?:install|remove|update|create|env))\b"),
        ("встроенный код (eval)", r"\b(?:python[\d.]*|py|node|nodejs|tsx|ts-node|deno|bun|perl|ruby|php)(?:\.exe)?\s+(?:(?:-\w+|--[\w-]+)\s+)*(?:-c|-e|-p|-r|--eval|--print|--require|--import)\b"),
        # Git
        ("опасная операция git", r"\bgit(?:\.exe)?\b[^|;&\n]*\s(?:push|reset|clean|rebase|config|remote|filter-branch|filter-repo|gc|prune|reflog|update-ref|credential|submodule|worktree)\b"),
        # Сеть
        ("изменение сетевых настроек", r"\bipconfig\b[^|;&\n]*/(?:release|renew|flushdns|registerdns|release6|renew6)\b"),
    )
)

# Динамические конструкции (confirm, риск high)
_DYNAMIC_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (label, re.compile(pattern, re.IGNORECASE))
    for label, pattern in (
        ("подстановка команды $(...)", r"\$\("),
        ("обратные кавычки", r"`"),
        ("оператор вызова &", r"(?<![&<>])&(?![&>])"),
        ("вызов метода .Invoke(", r"\.\s*invoke\s*\("),
        ("вызов метода объекта", r"\$[\w{}.:]+\s*\.\s*[a-z_]\w*\s*\("),
        ("статический вызов ::", r"::"),
        ("обращение к типам .NET", r"\[\s*(?:system|io|microsoft|reflection|diagnostics|runtime|net|security|text|environment|convert|management|globalization|xml|scriptblock)\b"),
        ("динамический код (New-Object/Add-Type)", r"\b(?:new-object|add-type)\b"),
    )
)


# ---------------------------------------------------------------------------
# PowerShell: белые списки
# ---------------------------------------------------------------------------

# Безопасные read-only командлеты и их алиасы.
SAFE_READONLY_CMDLETS: frozenset[str] = frozenset(
    {
        # Файлы и папки (только чтение)
        "get-childitem", "gci", "ls", "dir",
        "get-content", "gc", "cat", "type",
        "select-string", "sls",
        "get-item", "gi",
        "test-path", "resolve-path", "get-filehash",
        "get-itemproperty", "gp", "get-acl",
        # Процессы, службы, система
        "get-process", "gps", "ps",
        "get-service",
        "get-computerinfo", "get-ciminstance", "gcim", "get-wmiobject", "gwmi",
        "get-date", "get-location", "pwd", "get-command", "get-help", "help",
        "get-volume", "get-psdrive", "get-executionpolicy", "get-host",
        "get-culture", "get-uiculture", "get-timezone", "get-module",
        # Конвейерные командлеты обработки (без записи)
        "measure-object", "measure",
        "sort-object", "sort",
        "select-object", "select",
        "where-object", "where", "?",
        "format-table", "ft",
        "format-list", "fl",
        "convertto-json", "convertfrom-json",
        "out-string",
        # Вывод
        "write-output", "write-host", "echo",
    }
)

# Безопасные нативные утилиты только для чтения.
SAFE_NATIVE_READONLY: frozenset[str] = frozenset(
    {
        "hostname", "whoami", "systeminfo", "tasklist", "where",
    }
)

DEV_COMMANDS: frozenset[str] = frozenset(
    {
        "git", "npm", "pnpm", "yarn", "bun", "node", "nodejs",
        "python", "python3", "py", "pytest", "pip", "pip3",
        "tsc", "eslint", "prettier", "vite", "vitest", "jest", "tsx", "ts-node",
        "dotnet", "cargo", "go", "java", "javac", "make", "cmake", "ipconfig",
    }
)

_GIT_ALLOWED_SUBCOMMANDS = frozenset(
    {
        "status", "diff", "log", "show", "add", "commit", "branch", "checkout",
        "switch", "init", "clone", "fetch", "pull", "rev-parse", "ls-files",
        "blame", "help", "version",
    }
)
_GIT_VALUE_FLAGS = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env"})

_NPM_ALLOWED_SUBCOMMANDS = frozenset(
    {"install", "i", "ci", "run", "run-script", "test", "t", "start", "create", "ls", "list", "outdated"}
)
_PNPM_YARN_BUN_ALLOWED_SUBCOMMANDS = frozenset(
    {"install", "i", "add", "run", "test", "start", "build", "dev", "serve", "lint", "format", "typecheck", "tsc"}
)
_NODE_BAD_FLAGS = frozenset(
    {"-e", "--eval", "-p", "--print", "-r", "--require", "--import", "--loader", "--experimental-loader", "-i", "--interactive", "--inspect", "--inspect-brk"}
)
_TSX_BAD_FLAGS = frozenset({"-e", "--eval", "-p", "--print", "-r", "--require", "--import"})
_PYTHON_BENIGN_FLAGS = frozenset({"-u", "-B", "-O", "-OO", "-s", "-S", "-E", "-I", "-q", "-b", "-bb"})
_PYTHON_VERSION_FLAGS = frozenset({"-V", "--version", "-VV"})
_PIP_READ_SUBCOMMANDS = frozenset({"list", "freeze", "show", "--version", "-v", "check", "debug", "inspect"})


def _check_git(args: list[str]) -> tuple[bool, str, str]:
    i = 0
    while i < len(args) and args[i].startswith("-"):
        flag = args[i]
        if flag in _GIT_VALUE_FLAGS and i + 1 < len(args):
            i += 2
        else:
            i += 1
    if i >= len(args):
        return True, "", ""
    sub = args[i].lower()
    if sub in _GIT_ALLOWED_SUBCOMMANDS:
        return True, "", ""
    return False, f"Команда git {_clip(sub, 30)} может изменить репозиторий — требуется подтверждение владельца", "high"


def _check_npm(args: list[str]) -> tuple[bool, str, str]:
    if any(a in ("-g", "--global", "--location=global") for a in args):
        return False, "Глобальная установка пакетов npm — требуется подтверждение владельца", "high"
    if not args:
        return False, "Команда npm без подкоманды — требуется подтверждение владельца", "medium"
    first = args[0].lower()
    if first in ("-v", "--version", "version"):
        return True, "", ""
    if first in _NPM_ALLOWED_SUBCOMMANDS:
        return True, "", ""
    return False, f"Команда npm {_clip(first, 30)} требует подтверждения владельца", "medium"


def _check_js_pm(name: str, args: list[str]) -> tuple[bool, str, str]:
    if any(a in ("-g", "--global") for a in args):
        return False, f"Глобальная установка пакетов {name} — требуется подтверждение владельца", "high"
    if not args:
        return False, f"Команда {name} без подкоманды — требуется подтверждение владельца", "medium"
    first = args[0].lower()
    if first in ("-v", "--version"):
        return True, "", ""
    if first in _PNPM_YARN_BUN_ALLOWED_SUBCOMMANDS:
        return True, "", ""
    return False, f"Команда {name} {_clip(first, 30)} требует подтверждения владельца", "medium"


def _check_node(args: list[str]) -> tuple[bool, str, str]:
    if not args:
        return False, "Интерактивный Node.js — требуется подтверждение владельца", "medium"
    for a in args:
        if a in _NODE_BAD_FLAGS or a.startswith("--inspect"):
            return False, "Встроенный код Node.js (eval) — требуется подтверждение владельца", "high"
    return True, "", ""


def _check_python(args: list[str]) -> tuple[bool, str, str]:
    if not args:
        return False, "Интерактивный Python — требуется подтверждение владельца", "medium"
    i = 0
    while i < len(args) and args[i].startswith("-"):
        flag = args[i]
        if flag in _PYTHON_VERSION_FLAGS:
            return True, "", ""
        if flag in _PYTHON_BENIGN_FLAGS or re.fullmatch(r"-[23](?:\.\d+)?", flag):
            i += 1
            continue
        if flag in ("-W", "-X"):
            i += 2
            continue
        if flag == "-m":
            module = args[i + 1].lower() if i + 1 < len(args) else ""
            rest = args[i + 2:]
            if module in ("pytest", "unittest", "venv"):
                return True, "", ""
            if module == "pip":
                if rest and rest[0].lower() in _PIP_READ_SUBCOMMANDS:
                    return True, "", ""
                return False, "Команда pip может устанавливать или удалять пакеты — требуется подтверждение владельца", "high"
            return False, f"Модуль Python «{_clip(module, 40) or '—'}» требует подтверждения владельца", "medium"
        # -c и любые другие ключи (включая -c "код") — только через подтверждение
        return False, "Встроенный код Python (eval) — требуется подтверждение владельца", "high"
    if i < len(args) and args[i].lower().endswith(".py"):
        return True, "", ""
    return False, "Команда Python требует подтверждения владельца", "medium"


def _check_pytest(args: list[str]) -> tuple[bool, str, str]:
    return True, "", ""


def _check_pip(args: list[str]) -> tuple[bool, str, str]:
    if args and args[0].lower() in _PIP_READ_SUBCOMMANDS:
        return True, "", ""
    return False, "Команда pip может устанавливать или удалять пакеты — требуется подтверждение владельца", "high"


def _check_tsx(args: list[str]) -> tuple[bool, str, str]:
    for a in args:
        if a in _TSX_BAD_FLAGS:
            return False, "Встроенный код (eval) — требуется подтверждение владельца", "high"
    if any(
        not a.startswith("-") and a.lower().endswith((".ts", ".tsx", ".js", ".mjs", ".cjs", ".mts", ".cts"))
        for a in args
    ):
        return True, "", ""
    return False, "Запуск tsx требует подтверждения владельца", "medium"


def _check_dotnet(args: list[str]) -> tuple[bool, str, str]:
    if args and args[0].lower() in ("--version", "--info", "--list-sdks", "--list-runtimes"):
        return True, "", ""
    sub = next((a.lower() for a in args if not a.startswith("-")), "")
    if sub in ("build", "test", "run", "restore"):
        return True, "", ""
    return False, f"Команда dotnet {_clip(sub, 30) or '—'} требует подтверждения владельца", "medium"


def _check_cargo(args: list[str]) -> tuple[bool, str, str]:
    if args and args[0].lower() in ("--version", "-V"):
        return True, "", ""
    sub = next((a.lower() for a in args if not a.startswith(("-", "+"))), "")
    if sub in ("build", "test", "run", "check", "fmt", "clippy"):
        return True, "", ""
    return False, f"Команда cargo {_clip(sub, 30) or '—'} требует подтверждения владельца", "medium"


def _check_go(args: list[str]) -> tuple[bool, str, str]:
    if args and args[0].lower() in ("version", "env"):
        return True, "", ""
    sub = args[0].lower() if args else ""
    if sub in ("build", "test", "run", "vet"):
        return True, "", ""
    return False, f"Команда go {_clip(sub, 30) or '—'} требует подтверждения владельца", "medium"


def _check_ipconfig(args: list[str]) -> tuple[bool, str, str]:
    if not args or all(a.lower() in ("/all", "-all") for a in args):
        return True, "", ""
    return False, "Команда ipconfig с параметрами требует подтверждения владельца", "medium"


def _check_simple_dev(name: str) -> tuple[bool, str, str]:
    return True, "", ""


_DEV_CHECKERS: dict[str, tuple[bool, str, str] | object] = {
    "git": _check_git,
    "npm": _check_npm,
    "pnpm": _check_js_pm,
    "yarn": _check_js_pm,
    "bun": _check_js_pm,
    "node": _check_node,
    "nodejs": _check_node,
    "python": _check_python,
    "python3": _check_python,
    "py": _check_python,
    "pytest": _check_pytest,
    "pip": _check_pip,
    "pip3": _check_pip,
    "tsx": _check_tsx,
    "ts-node": _check_tsx,
    "dotnet": _check_dotnet,
    "cargo": _check_cargo,
    "go": _check_go,
    "ipconfig": _check_ipconfig,
    "tsc": _check_simple_dev,
    "eslint": _check_simple_dev,
    "prettier": _check_simple_dev,
    "vite": _check_simple_dev,
    "vitest": _check_simple_dev,
    "jest": _check_simple_dev,
    "java": _check_simple_dev,
    "javac": _check_simple_dev,
    "make": _check_simple_dev,
    "cmake": _check_simple_dev,
}


def _evaluate_segment(segment: str) -> tuple[bool, str, str]:
    """Проверить одно звено конвейера. Возвращает (можно_без_подтверждения, причина, риск)."""
    seg = _SINK_REDIRECT_RE.sub(" ", segment).strip()
    if not seg:
        return False, "Пустая команда — требуется подтверждение владельца", "medium"
    tokens = _split_args(seg)
    if not tokens:
        return False, "Пустая команда — требуется подтверждение владельца", "medium"
    first = tokens[0]
    low = first.lower()
    if low[0] in ("(", "$", "{", ".", "&", "@", "%", "[", "'", '"', "`", ","):
        return False, f"Команда «{_clip(first, 40)}» не входит в список безопасных — требуется подтверждение владельца", "medium"
    if any(c in first for c in ("\\", "/", ":")):
        return False, f"Запуск программы по пути «{_clip(first, 60)}» — требуется подтверждение владельца", "medium"
    name = low[:-4] if low.endswith(".exe") else low
    args = tokens[1:]

    if name in SAFE_READONLY_CMDLETS:
        return True, "", ""
    if name in SAFE_NATIVE_READONLY:
        return True, "", ""
    checker = _DEV_CHECKERS.get(name)
    if checker is not None:
        if checker is _check_js_pm:
            return checker(name, args)
        return checker(args)  # type: ignore[operator]
    return False, f"Команда «{_clip(name, 40)}» не входит в список безопасных — требуется подтверждение владельца", "medium"


# ---------------------------------------------------------------------------
# PowerShell: классификатор
# ---------------------------------------------------------------------------

def classify_powershell(command: str, workspace_dir: str, data_dir: str | None = None) -> Decision:
    """Классифицировать команду PowerShell.

    ``allow`` — каждое звено конвейера начинается с безопасной read-only
    команды или безопасной dev-команды, а опасных шаблонов и динамических
    конструкций нет. ``block`` — безусловные запреты. Иначе ``confirm``.
    """
    _ = workspace_dir  # зарезервировано для будущих проверок относительно рабочей папки
    text = command if isinstance(command, str) else ("" if command is None else str(command))

    # 1. Безусловные запреты.
    block = _block_reason(text, data_dir)
    if block:
        return Decision("block", "high", block)

    if not text.strip():
        return Decision("confirm", "medium", "Пустая команда — нечего выполнять")

    # 2. Опасные шаблоны по всему тексту команды.
    for label, rx in _CONFIRM_PATTERNS:
        if rx.search(text):
            return Decision(
                "confirm",
                "high",
                f"Опасное действие ({label}) — требуется подтверждение владельца",
            )

    # 3. Динамические конструкции.
    for label, rx in _DYNAMIC_PATTERNS:
        if rx.search(text):
            return Decision(
                "confirm",
                "high",
                f"Динамический код ({label}) — требуется подтверждение владельца",
            )

    # 4. Незакрытые кавычки.
    _top, balanced = _top_scan(text)
    if not balanced:
        return Decision("confirm", "medium", "Незакрытые кавычки в команде — требуется подтверждение владельца")

    # 5. Перенаправление вывода в файл.
    if _has_file_redirect(text):
        return Decision("confirm", "medium", "Перенаправление вывода в файл — требуется подтверждение владельца")

    # 6. Разбор на операторы и конвейеры.
    statements = _split_statements(text)
    if not statements:
        return Decision("confirm", "medium", "Пустая команда — нечего выполнять")
    segments: list[str] = []
    for statement in statements:
        parts = _split_pipeline(statement)
        if not parts:
            continue
        if any(not part.strip() for part in parts):
            return Decision("confirm", "medium", "Некорректная команда (пустая часть конвейера) — требуется подтверждение владельца")
        segments.extend(parts)
    if not segments:
        return Decision("confirm", "medium", "Пустая команда — нечего выполнять")

    for segment in segments:
        ok, reason, risk = _evaluate_segment(segment)
        if not ok:
            return Decision("confirm", risk, reason)

    return Decision("allow", "low", "Команда только читает данные или запускает безопасные команды разработки")
