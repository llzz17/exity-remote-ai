"""Файловый менеджер агента (PROTOCOL §5.4).

Все пользовательские ошибки — FileManagerError с русским текстом.
Доступ к служебной папке агента (data_dir) запрещён для любой операции,
включая переход по символическим ссылкам/точкам соединения.
"""

from __future__ import annotations

import base64
import mimetypes
import os
import shutil
import string
import subprocess
import sys
from pathlib import Path
from typing import Any

DATA_DIR_ERROR = "Доступ к служебной папке агента запрещён."

_MAX_LIST_ENTRIES = 2000
_MAX_PREVIEW_BYTES = 200 * 1024
_MAX_IMAGE_BYTES = 1536 * 1024  # 1.5 МиБ
_MAX_SEARCH_RESULTS = 100
_MAX_QUERY_LENGTH = 200
_MAX_SEARCH_DEPTH = 8
_MAX_DIR_DEPTH = 8

_IMAGE_MIMES: dict[str, str] = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
    "bmp": "image/bmp",
    "ico": "image/x-icon",
}

_TEXT_EXTENSIONS: frozenset[str] = frozenset({
    "txt", "text", "md", "markdown", "rst", "log", "json", "jsonc", "json5",
    "js", "mjs", "cjs", "jsx", "ts", "tsx", "css", "scss", "sass", "less",
    "html", "htm", "xhtml", "xml", "svg", "csv", "tsv", "yml", "yaml", "toml",
    "ini", "cfg", "conf", "properties", "env", "py", "pyw", "pyi", "c", "h",
    "cc", "cpp", "cxx", "hpp", "hh", "cs", "java", "kt", "kts", "go", "rs",
    "rb", "php", "pl", "lua", "r", "swift", "m", "mm", "scala", "sh", "bash",
    "zsh", "bat", "cmd", "ps1", "psd1", "psm1", "sql", "graphql", "gql", "vue",
    "svelte", "tex", "bib", "srt", "vtt", "ass", "diff", "patch", "gitignore",
    "gitattributes", "editorconfig", "cmake", "gradle", "proto", "tf", "hcl",
    "dart", "ex", "exs", "erl", "hs", "clj", "groovy", "vb", "asm", "s",
})

_SKIP_DIRS: frozenset[str] = frozenset({
    "node_modules", ".git", ".venv", "venv", "__pycache__", "appdata",
    "windows", "programdata", "$recycle.bin", "system volume information",
})

_RESERVED_NAMES: frozenset[str] = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)

_INVALID_NAME_CHARS = frozenset('<>:"/\\|?*')


class FileManagerError(Exception):
    """Пользовательская ошибка файлового менеджера (текст — на русском)."""


# ---------------------------------------------------------------------------
# Вспомогательные функции путей
# ---------------------------------------------------------------------------
def _is_same_or_inside(child: str | os.PathLike, parent: str | os.PathLike) -> bool:
    """True, если child совпадает с parent или находится внутри него (без учёта регистра на Windows)."""
    child_norm = os.path.normcase(os.path.normpath(os.fspath(child)))
    parent_norm = os.path.normcase(os.path.normpath(os.fspath(parent)))
    if child_norm == parent_norm:
        return True
    if not parent_norm.endswith(os.sep):
        parent_norm += os.sep
    return child_norm.startswith(parent_norm)


def _is_link_like(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
    except OSError:
        pass
    is_junction = getattr(os.path, "isjunction", None)
    if is_junction is not None:
        try:
            return bool(is_junction(path))
        except OSError:
            return False
    return False


def _extension(name: str) -> str:
    suffix = Path(name).suffix
    return suffix[1:].lower() if suffix.startswith(".") else suffix.lower()


def _lexists(path: Path) -> bool:
    try:
        return os.path.lexists(str(path))
    except (OSError, ValueError):
        return False


def validate_name(name: str) -> str:
    """Проверить имя файла/папки для Windows. Вернуть очищенное имя или бросить FileManagerError."""
    if not isinstance(name, str):
        raise FileManagerError("Некорректное имя файла или папки.")
    if name == "" or name.strip() == "":
        raise FileManagerError("Имя не может быть пустым.")
    if len(name) > 255:
        raise FileManagerError("Слишком длинное имя (максимум 255 символов).")
    if name in (".", ".."):
        raise FileManagerError("Недопустимое имя файла или папки.")
    if any(ch in _INVALID_NAME_CHARS for ch in name):
        raise FileManagerError('Имя не может содержать символы < > : " / \\ | ? *.')
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise FileManagerError("Имя не может содержать управляющие символы.")
    if name.endswith(".") or name.endswith(" "):
        raise FileManagerError("Имя не может заканчиваться точкой или пробелом.")
    base = name.split(".", 1)[0].strip().upper()
    if base in _RESERVED_NAMES:
        raise FileManagerError("Это имя зарезервировано системой Windows.")
    return name


class FileManager:
    """Операции с файлами для мобильного клиента и AI-инструментов."""

    def __init__(self, data_dir: str | Path, workspace_dir: str | Path, home_dir: str | Path | None = None) -> None:
        try:
            self._data_dir = Path(data_dir).expanduser().resolve(strict=False)
            self._workspace_dir = Path(workspace_dir).expanduser().resolve(strict=False)
            self._home_dir = (
                Path(home_dir).expanduser().resolve(strict=False)
                if home_dir is not None
                else Path.home().resolve(strict=False)
            )
        except (OSError, RuntimeError, ValueError) as exc:
            raise FileManagerError("Некорректный путь.") from exc

        # Рабочая папка создаётся при инициализации, если только она не внутри служебной.
        if not _is_same_or_inside(self._workspace_dir, self._data_dir):
            try:
                self._workspace_dir.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass

        # Системные каталоги, которые нельзя удалять (и всё внутри них).
        self._system_subtrees: list[Path] = []
        # Каталоги, которые нельзя удалять (и их родители), но содержимое которых удалять можно.
        self._system_exact: list[Path] = []
        if os.name == "nt":
            defaults = (
                ("SystemRoot", r"C:\Windows"),
                ("ProgramFiles", r"C:\Program Files"),
                ("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                ("ProgramData", r"C:\ProgramData"),
            )
            for env_name, default in defaults:
                raw = os.environ.get(env_name) or default
                try:
                    self._system_subtrees.append(Path(raw).resolve(strict=False))
                except (OSError, RuntimeError, ValueError):
                    continue
            system_drive = (os.environ.get("SystemDrive") or "C:").rstrip("\\/")
            try:
                self._system_exact.append(Path(f"{system_drive}\\Users").resolve(strict=False))
            except (OSError, RuntimeError, ValueError):
                pass

    # ------------------------------------------------------------- свойства
    @property
    def workspace_dir(self) -> Path:
        return self._workspace_dir

    @property
    def data_dir(self) -> Path:
        return self._data_dir

    @property
    def home_dir(self) -> Path:
        return self._home_dir

    # ------------------------------------------------------------- пути
    def _resolve_path(self, path: str | os.PathLike | None, default: str = "") -> Path:
        """Развернуть ~, относительный путь — от рабочей папки, и разрешить симлинки/.."""
        raw = "" if path is None else str(path).strip()
        if raw == "":
            raw = default
        try:
            expanded = os.path.expanduser(raw)
            candidate = Path(expanded)
            if not candidate.is_absolute():
                candidate = self._workspace_dir / candidate
            return candidate.resolve(strict=False)
        except (OSError, RuntimeError, ValueError) as exc:
            raise FileManagerError("Некорректный путь.") from exc

    def _ensure_not_data(self, resolved: Path) -> None:
        if _is_same_or_inside(resolved, self._data_dir):
            raise FileManagerError(DATA_DIR_ERROR)

    def _resolve_dir_arg(self, path: str | None) -> Path:
        """Существующая папка (пусто → рабочая), не служебная."""
        directory = self._resolve_path("" if path is None else str(path))
        self._ensure_not_data(directory)
        if not directory.exists():
            raise FileManagerError("Папка не найдена.")
        if not directory.is_dir():
            raise FileManagerError("Это не папка.")
        return directory

    # ------------------------------------------------------------- корни
    def roots(self) -> list[dict[str, str]]:
        """Диски, домашняя и рабочая папки (без дублей и без служебной папки)."""
        result: list[dict[str, str]] = []
        seen: set[str] = set()

        def add(name: str, path: Path) -> None:
            if _is_same_or_inside(path, self._data_dir):
                return
            key = os.path.normcase(os.path.normpath(str(path)))
            if key in seen:
                return
            seen.add(key)
            result.append({"name": name, "path": str(path)})

        if os.name == "nt":
            for letter in string.ascii_uppercase:
                drive = Path(f"{letter}:\\")
                try:
                    if drive.exists():
                        add(f"Диск {letter}:", drive)
                except OSError:
                    continue
        else:
            add("Диск /", Path("/"))
        add("Домашняя папка", self._home_dir)
        add("Рабочая папка AI", self._workspace_dir)
        return result

    # ------------------------------------------------------------- список
    def list_dir(self, path: str | None) -> dict[str, Any]:
        raw = "" if path is None else str(path).strip()
        if raw == "":
            directory = self._workspace_dir
        elif raw.lower() == "roots":
            directory = self._home_dir
        else:
            directory = self._resolve_path(raw)
        self._ensure_not_data(directory)
        if not directory.exists():
            raise FileManagerError("Папка не найдена.")
        if not directory.is_dir():
            raise FileManagerError("Это не папка.")

        entries: list[dict[str, Any]] = []
        try:
            with os.scandir(directory) as iterator:
                for entry in iterator:
                    candidate = Path(entry.path)
                    if _is_link_like(candidate):
                        try:
                            resolved_child = candidate.resolve(strict=False)
                        except (OSError, RuntimeError, ValueError):
                            continue
                    else:
                        resolved_child = candidate
                    if _is_same_or_inside(resolved_child, self._data_dir):
                        continue
                    try:
                        is_dir = entry.is_dir()
                    except OSError:
                        is_dir = False
                    size = 0
                    modified: int | None = None
                    try:
                        stat_result = entry.stat(follow_symlinks=True)
                        modified = int(stat_result.st_mtime * 1000)
                        if not is_dir:
                            size = int(stat_result.st_size)
                    except OSError:
                        pass
                    entries.append({
                        "name": entry.name,
                        "path": entry.path,
                        "type": "dir" if is_dir else "file",
                        "size": size,
                        "modified": modified,
                        "ext": "" if is_dir else _extension(entry.name),
                    })
        except PermissionError as exc:
            raise FileManagerError("Нет доступа к папке.") from exc
        except OSError as exc:
            raise FileManagerError(f"Не удалось открыть папку: {exc.strerror or exc}") from exc

        entries.sort(key=lambda item: (0 if item["type"] == "dir" else 1, item["name"].lower(), item["name"]))
        truncated = len(entries) > _MAX_LIST_ENTRIES
        if truncated:
            entries = entries[:_MAX_LIST_ENTRIES]

        parent: str | None
        try:
            parent = None if directory.parent == directory else str(directory.parent)
        except OSError:
            parent = None

        response: dict[str, Any] = {
            "path": str(directory),
            "parent": parent,
            "entries": entries,
            "roots": self.roots(),
        }
        if truncated:
            response["truncated"] = True
        return response

    # ------------------------------------------------------------- предпросмотр
    def preview(self, path: str) -> dict[str, Any]:
        target = self._resolve_path(path)
        self._ensure_not_data(target)
        if not target.exists():
            raise FileManagerError("Файл не найден.")
        if target.is_dir():
            raise FileManagerError("Предпросмотр папок недоступен.")
        try:
            stat_result = target.stat()
        except OSError as exc:
            raise FileManagerError(f"Не удалось получить информацию о файле: {exc.strerror or exc}") from exc

        size = int(stat_result.st_size)
        modified = int(stat_result.st_mtime * 1000)
        name = target.name
        ext = _extension(name)
        guessed = mimetypes.guess_type(name)[0] or "application/octet-stream"
        result: dict[str, Any] = {
            "path": str(target),
            "name": name,
            "size": size,
            "modified": modified,
        }

        if ext in _IMAGE_MIMES:
            mime = _IMAGE_MIMES[ext]
            result["mime"] = mime
            if size > _MAX_IMAGE_BYTES:
                result["kind"] = "other"
                result["message"] = "Файл слишком большой для предпросмотра изображения (максимум 1,5 МиБ)."
                return result
            try:
                data = target.read_bytes()
            except OSError as exc:
                raise FileManagerError(f"Не удалось прочитать файл: {exc.strerror or exc}") from exc
            encoded = base64.b64encode(data).decode("ascii")
            result["kind"] = "image"
            result["dataUrl"] = f"data:{mime};base64,{encoded}"
            return result

        try:
            with open(target, "rb") as handle:
                chunk = handle.read(_MAX_PREVIEW_BYTES)
        except OSError as exc:
            raise FileManagerError(f"Не удалось прочитать файл: {exc.strerror or exc}") from exc

        known_text = ext in _TEXT_EXTENSIONS
        if not known_text and b"\x00" in chunk[:8192]:
            result["mime"] = guessed
            result["kind"] = "other"
            result["message"] = "Предпросмотр этого типа файлов недоступен."
            return result

        content = chunk.decode("utf-8", errors="replace")
        if content.startswith("\ufeff"):
            content = content[1:]
        result["mime"] = guessed if guessed != "application/octet-stream" else "text/plain"
        result["kind"] = "text"
        result["content"] = content
        if size > _MAX_PREVIEW_BYTES:
            result["truncated"] = True
        return result

    # ------------------------------------------------------------- операции
    def mkdir(self, path: str, name: str) -> str:
        parent = self._resolve_dir_arg(path)
        clean = validate_name(name)
        target = parent / clean
        self._ensure_not_data(target)
        if _lexists(target):
            raise FileManagerError("Папка или файл с таким именем уже существует.")
        try:
            target.mkdir()
        except FileExistsError as exc:
            raise FileManagerError("Папка или файл с таким именем уже существует.") from exc
        except OSError as exc:
            raise FileManagerError(f"Не удалось создать папку: {exc.strerror or exc}") from exc
        return str(target)

    def create_file(self, path: str, name: str, content: str = "") -> str:
        parent = self._resolve_dir_arg(path)
        clean = validate_name(name)
        target = parent / clean
        self._ensure_not_data(target)
        if content is None:
            content = ""
        if not isinstance(content, str):
            raise FileManagerError("Содержимое файла должно быть текстом.")
        if _lexists(target):
            raise FileManagerError("Файл или папка с таким именем уже существует.")
        try:
            with open(target, "xb") as handle:
                handle.write(content.encode("utf-8", "replace"))
        except FileExistsError as exc:
            raise FileManagerError("Файл или папка с таким именем уже существует.") from exc
        except OSError as exc:
            raise FileManagerError(f"Не удалось создать файл: {exc.strerror or exc}") from exc
        return str(target)

    def rename(self, path: str, new_name: str) -> str:
        source = self._resolve_path(path)
        self._ensure_not_data(source)
        clean = validate_name(new_name)
        if not _lexists(source):
            raise FileManagerError("Файл или папка не найдены.")
        if self._is_protected_resolved(source):
            raise FileManagerError("Этот объект нельзя переименовать.")
        destination = source.parent / clean
        self._ensure_not_data(destination)
        same = os.path.normcase(str(destination)) == os.path.normcase(str(source))
        if same:
            if str(destination) == str(source):
                return str(source)
            # Переименование только с изменением регистра на Windows — допустимо.
        elif _lexists(destination):
            raise FileManagerError("Папка или файл с таким именем уже существует.")
        try:
            source.rename(destination)
        except OSError as exc:
            raise FileManagerError(f"Не удалось переименовать: {exc.strerror or exc}") from exc
        return str(destination)

    def delete(self, path: str) -> None:
        target = self._resolve_path(path)
        self._ensure_not_data(target)
        if self._is_protected_resolved(target):
            raise FileManagerError("Удаление этого объекта запрещено.")
        if not _lexists(target):
            raise FileManagerError("Файл или папка не найдены.")
        try:
            if _is_link_like(target):
                try:
                    target.unlink()
                except OSError:
                    os.rmdir(target)
            elif target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink()
        except OSError as exc:
            raise FileManagerError(f"Не удалось удалить: {exc.strerror or exc}") from exc

    # ------------------------------------------------------------- поиск
    def search(self, root: str, query: str, max_results: int = 50) -> dict[str, Any]:
        if not isinstance(query, str):
            raise FileManagerError("Некорректный поисковый запрос.")
        needle = query.strip().lower()
        if not needle:
            raise FileManagerError("Введите текст для поиска.")
        if len(needle) > _MAX_QUERY_LENGTH:
            raise FileManagerError("Слишком длинный поисковый запрос (максимум 200 символов).")
        root_path = self._resolve_path(root)
        self._ensure_not_data(root_path)
        if not root_path.exists():
            raise FileManagerError("Папка для поиска не найдена.")
        if not root_path.is_dir():
            raise FileManagerError("Поиск возможен только по папке.")
        try:
            limit = int(max_results)
        except (TypeError, ValueError):
            limit = 50
        limit = max(1, min(_MAX_SEARCH_RESULTS, limit))

        skip = _SKIP_DIRS | {self._data_dir.name.lower()}
        root_depth = len(root_path.parts)
        results: list[dict[str, Any]] = []
        truncated = False

        def walk_error(_exc: OSError) -> None:  # недоступные папки пропускаем молча
            return None

        def make_entry(candidate: Path, is_dir: bool) -> dict[str, Any] | None:
            try:
                stat_result = candidate.stat()
            except OSError:
                return None
            return {
                "name": candidate.name,
                "path": str(candidate),
                "type": "dir" if is_dir else "file",
                "size": 0 if is_dir else int(stat_result.st_size),
                "modified": int(stat_result.st_mtime * 1000),
            }

        def resolved_or_none(candidate: Path) -> Path | None:
            if _is_link_like(candidate):
                try:
                    return candidate.resolve(strict=False)
                except (OSError, RuntimeError, ValueError):
                    return None
            return candidate

        try:
            for dirpath, dirnames, filenames in os.walk(root_path, topdown=True, onerror=walk_error, followlinks=False):
                current = Path(dirpath)
                depth = len(current.parts) - root_depth

                kept: list[str] = []
                for dirname in dirnames:
                    if dirname.lower() in skip:
                        continue
                    if depth >= _MAX_SEARCH_DEPTH:
                        continue
                    candidate_resolved = resolved_or_none(current / dirname)
                    if candidate_resolved is None:
                        continue
                    if _is_same_or_inside(candidate_resolved, self._data_dir):
                        continue
                    kept.append(dirname)
                dirnames[:] = kept

                for dirname in kept:
                    if needle not in dirname.lower():
                        continue
                    entry = make_entry(current / dirname, True)
                    if entry is None:
                        continue
                    results.append(entry)
                    if len(results) > limit:
                        truncated = True
                        break
                if truncated:
                    break

                for filename in filenames:
                    if needle not in filename.lower():
                        continue
                    candidate = current / filename
                    candidate_resolved = resolved_or_none(candidate)
                    if candidate_resolved is None or _is_same_or_inside(candidate_resolved, self._data_dir):
                        continue
                    entry = make_entry(candidate, False)
                    if entry is None:
                        continue
                    results.append(entry)
                    if len(results) > limit:
                        truncated = True
                        break
                if truncated:
                    break
        except OSError as exc:
            raise FileManagerError(f"Ошибка поиска: {exc.strerror or exc}") from exc

        return {
            "root": str(root_path),
            "results": results[:limit],
            "truncated": truncated,
        }

    # ------------------------------------------------------------- рабочая папка
    def set_workspace(self, path: str) -> str:
        target = self._resolve_path(path)
        self._ensure_not_data(target)
        if not target.exists():
            raise FileManagerError("Папка не найдена.")
        if not target.is_dir():
            raise FileManagerError("Это не папка.")
        self._workspace_dir = target
        return str(target)

    # ------------------------------------------------------------- проводник
    def reveal(self, path: str) -> None:
        target = self._resolve_path(path)
        self._ensure_not_data(target)
        if not _lexists(target):
            raise FileManagerError("Файл или папка не найдены.")
        try:
            if os.name == "nt":
                if target.is_dir():
                    subprocess.Popen(["explorer.exe", str(target)])
                else:
                    subprocess.Popen(["explorer.exe", "/select,", str(target)])
            elif sys.platform == "darwin":
                if target.is_dir():
                    subprocess.Popen(["open", str(target)])
                else:
                    subprocess.Popen(["open", "-R", str(target)])
            else:
                subprocess.Popen(["xdg-open", str(target)])
        except OSError as exc:
            raise FileManagerError("Не удалось открыть Проводник.") from exc

    # ------------------------------------------------------------- защита удаления
    def is_protected_for_delete(self, path: str | Path) -> bool:
        try:
            resolved = self._resolve_path(str(path))
        except (FileManagerError, OSError, RuntimeError, ValueError):
            return True
        return self._is_protected_resolved(resolved)

    def _is_protected_resolved(self, target: Path) -> bool:
        try:
            resolved = target.resolve(strict=False)
        except (OSError, RuntimeError, ValueError):
            return True
        # Служебная папка агента: сама, всё внутри и все её родители.
        if _is_same_or_inside(resolved, self._data_dir) or _is_same_or_inside(self._data_dir, resolved):
            return True
        # Корень диска.
        try:
            if resolved.parent == resolved:
                return True
        except OSError:
            return True
        # Домашняя и рабочая папки: сами и все их родители (содержимое удалять можно).
        for base in (self._home_dir, self._workspace_dir):
            if _is_same_or_inside(base, resolved):
                return True
        # Системные каталоги: сами, всё внутри и их родители.
        for system_dir in self._system_subtrees:
            if _is_same_or_inside(resolved, system_dir) or _is_same_or_inside(system_dir, resolved):
                return True
        # C:\Users и его родители (содержимое профилей — можно, кроме home/workspace/data).
        for system_dir in self._system_exact:
            if _is_same_or_inside(system_dir, resolved):
                return True
        return False
