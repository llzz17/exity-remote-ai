"""Тесты файлового менеджера (PROTOCOL §5.4). Все операции — только внутри tmp_path."""

from __future__ import annotations

import base64
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

import exity_agent.files as files_module
from exity_agent.files import DATA_DIR_ERROR, FileManager, FileManagerError, validate_name

IS_WINDOWS = os.name == "nt"


def _make_env(tmp_path: Path) -> SimpleNamespace:
    data_dir = tmp_path / "appdata" / "ExityRemoteAI"
    data_dir.mkdir(parents=True)
    (data_dir / "config.json").write_text('{"device_token": "secret-token"}', encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    workspace = tmp_path / "work" / "AI Projects"
    fm = FileManager(data_dir=data_dir, workspace_dir=workspace, home_dir=home)
    return SimpleNamespace(fm=fm, data_dir=data_dir.resolve(), home=home.resolve(), ws=workspace.resolve(), tmp=tmp_path.resolve())


@pytest.fixture()
def env(tmp_path: Path) -> SimpleNamespace:
    return _make_env(tmp_path)


# ---------------------------------------------------------------------------
# Инициализация, корни, список
# ---------------------------------------------------------------------------
def test_init_creates_workspace(tmp_path: Path) -> None:
    tmp = tmp_path.resolve()
    data_dir = tmp / "data"
    data_dir.mkdir()
    workspace = tmp / "deep" / "nested" / "work"
    fm = FileManager(data_dir=data_dir, workspace_dir=workspace, home_dir=tmp / "home")
    assert workspace.is_dir()
    assert fm.workspace_dir == workspace.resolve()
    # рабочая папка внутри служебной не создаётся и не используется
    inside = data_dir / "ws"
    fm2 = FileManager(data_dir=data_dir, workspace_dir=inside, home_dir=tmp / "home")
    assert not inside.exists()
    assert fm2.workspace_dir == inside.resolve()


def test_roots(env: SimpleNamespace) -> None:
    roots = env.fm.roots()
    assert isinstance(roots, list) and roots
    by_name = {item["name"]: item["path"] for item in roots}
    assert by_name["Домашняя папка"] == str(env.home)
    assert by_name["Рабочая папка AI"] == str(env.ws)
    # без дублей
    paths = [os.path.normcase(item["path"]) for item in roots]
    assert len(paths) == len(set(paths))
    for item in roots:
        assert set(item.keys()) == {"name", "path"}
    if IS_WINDOWS:
        assert any(item["name"] == "Диск C:" and item["path"] == "C:\\" for item in roots if Path("C:\\").exists())


def test_roots_dedupe_when_home_equals_workspace(tmp_path: Path) -> None:
    tmp = tmp_path.resolve()
    data_dir = tmp / "data"
    data_dir.mkdir()
    shared = tmp / "shared"
    fm = FileManager(data_dir=data_dir, workspace_dir=shared, home_dir=shared)
    roots = fm.roots()
    matching = [item for item in roots if item["path"] == str(shared.resolve())]
    assert len(matching) == 1


def test_list_dir_default_and_sorting(env: SimpleNamespace) -> None:
    ws = env.ws
    (ws / "b_dir").mkdir()
    (ws / "A_dir").mkdir()
    (ws / "b.txt").write_text("hello", encoding="utf-8")
    (ws / "A.txt").write_text("x", encoding="utf-8")

    response = env.fm.list_dir(None)
    assert response["path"] == str(ws)
    assert response["parent"] == str(ws.parent)
    assert "roots" in response and response["roots"]
    assert "truncated" not in response
    names = [entry["name"] for entry in response["entries"]]
    assert names == ["A_dir", "b_dir", "A.txt", "b.txt"]

    by_name = {entry["name"]: entry for entry in response["entries"]}
    file_entry = by_name["A.txt"]
    assert file_entry["type"] == "file"
    assert file_entry["path"] == str(ws / "A.txt")
    assert file_entry["size"] == 1
    assert file_entry["ext"] == "txt"
    assert isinstance(file_entry["modified"], int) and file_entry["modified"] > 0

    dir_entry = by_name["A_dir"]
    assert dir_entry["type"] == "dir"
    assert dir_entry["size"] == 0
    assert dir_entry["ext"] == ""
    assert isinstance(dir_entry["modified"], int)

    assert env.fm.list_dir("")["path"] == str(ws)
    assert env.fm.list_dir(str(ws))["path"] == str(ws)


def test_list_dir_roots_key_opens_home(env: SimpleNamespace) -> None:
    (env.home / "doc.txt").write_text("домашний файл", encoding="utf-8")
    response = env.fm.list_dir("roots")
    assert response["path"] == str(env.home)
    assert response["parent"] == str(env.home.parent)
    assert "doc.txt" in [entry["name"] for entry in response["entries"]]


def test_list_dir_relative_path_resolves_against_workspace(env: SimpleNamespace) -> None:
    (env.ws / "sub").mkdir()
    (env.ws / "sub" / "inner.txt").write_text("in", encoding="utf-8")
    response = env.fm.list_dir("sub")
    assert response["path"] == str(env.ws / "sub")
    assert [entry["name"] for entry in response["entries"]] == ["inner.txt"]


def test_list_dir_drive_root_parent_is_none(env: SimpleNamespace) -> None:
    if not IS_WINDOWS:
        pytest.skip("только Windows")
    response = env.fm.list_dir("C:\\")
    assert response["parent"] is None
    assert response["path"] == "C:\\"
    assert isinstance(response["entries"], list)


def test_list_dir_errors(env: SimpleNamespace) -> None:
    (env.ws / "file.txt").write_text("x", encoding="utf-8")
    with pytest.raises(FileManagerError, match="не является|не папка|не найдена"):
        env.fm.list_dir(str(env.ws / "file.txt"))
    with pytest.raises(FileManagerError):
        env.fm.list_dir(str(env.ws / "нет-такой-папки"))
    with pytest.raises(FileManagerError):
        env.fm.list_dir(str(env.ws / "file.txt") + "\\..\\нет")  # разный результат на разных ОС, но ошибка обязательна


def test_list_dir_truncation(env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(files_module, "_MAX_LIST_ENTRIES", 3)
    for index in range(7):
        (env.ws / f"f{index}.txt").write_text(str(index), encoding="utf-8")
    response = env.fm.list_dir(None)
    assert response["truncated"] is True
    assert [entry["name"] for entry in response["entries"]] == ["f0.txt", "f1.txt", "f2.txt"]


def test_list_dir_skips_data_dir(env: SimpleNamespace) -> None:
    # parent служебной папки — её не показываем
    listing = env.fm.list_dir(str(env.data_dir.parent))
    assert env.data_dir.name not in [entry["name"] for entry in listing["entries"]]
    # при этом сама родительская папка — обычная
    (env.data_dir.parent / "other.txt").write_text("ok", encoding="utf-8")
    listing = env.fm.list_dir(str(env.data_dir.parent))
    assert [entry["name"] for entry in listing["entries"]] == ["other.txt"]


# ---------------------------------------------------------------------------
# Запрет служебной папки
# ---------------------------------------------------------------------------
def test_data_dir_forbidden_everywhere(env: SimpleNamespace) -> None:
    fm, data_dir, ws = env.fm, env.data_dir, env.ws
    config = data_dir / "config.json"
    traversal_dir = ws / ".." / ".." / "appdata" / "ExityRemoteAI"
    traversal_file = traversal_dir / "config.json"
    assert traversal_dir.resolve() == data_dir

    operations = [
        lambda: fm.list_dir(str(data_dir)),
        lambda: fm.list_dir(str(data_dir / "sub")),
        lambda: fm.list_dir(str(traversal_dir)),
        lambda: fm.preview(str(config)),
        lambda: fm.preview(str(traversal_file)),
        lambda: fm.mkdir(str(data_dir), "newdir"),
        lambda: fm.create_file(str(data_dir), "new.txt", "x"),
        lambda: fm.rename(str(config), "renamed.json"),
        lambda: fm.delete(str(config)),
        lambda: fm.delete(str(data_dir)),
        lambda: fm.search(str(data_dir), "config"),
        lambda: fm.set_workspace(str(data_dir)),
        lambda: fm.reveal(str(config)),
    ]
    for operation in operations:
        with pytest.raises(FileManagerError) as exc_info:
            operation()
        assert str(exc_info.value) == DATA_DIR_ERROR
    assert config.exists()
    assert not (data_dir / "newdir").exists()
    assert not (data_dir / "new.txt").exists()
    assert fm.workspace_dir == ws


def test_data_dir_inside_by_name_is_pruned_in_search_and_listing(tmp_path: Path) -> None:
    tmp = tmp_path.resolve()
    home = tmp / "home"
    home.mkdir()
    data_dir = home / "secrets"  # служебная папка с «обычным» именем внутри home
    data_dir.mkdir()
    (data_dir / "report_secret.txt").write_text("секрет", encoding="utf-8")
    (home / "report_public.txt").write_text("публичный", encoding="utf-8")
    workspace = tmp / "work"
    fm = FileManager(data_dir=data_dir, workspace_dir=workspace, home_dir=home)

    listing = fm.list_dir(str(home))
    assert [entry["name"] for entry in listing["entries"]] == ["report_public.txt"]

    found = fm.search(str(home), "report")
    names = sorted(entry["name"] for entry in found["results"])
    assert names == ["report_public.txt"]
    assert all(not str(entry["path"]).startswith(str(data_dir)) for entry in found["results"])
    with pytest.raises(FileManagerError) as exc_info:
        fm.preview(str(data_dir / "report_secret.txt"))
    assert str(exc_info.value) == DATA_DIR_ERROR


def test_symlink_into_data_dir_is_blocked(env: SimpleNamespace) -> None:
    link_dir = env.ws / "link_to_data"
    try:
        os.symlink(str(env.data_dir), str(link_dir), target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("создание символических ссылок недоступно без прав")
    try:
        with pytest.raises(FileManagerError) as exc_info:
            env.fm.list_dir(str(link_dir))
        assert str(exc_info.value) == DATA_DIR_ERROR
        with pytest.raises(FileManagerError) as exc_info:
            env.fm.preview(str(link_dir / "config.json"))
        assert str(exc_info.value) == DATA_DIR_ERROR
        listing = env.fm.list_dir(str(env.ws))
        assert "link_to_data" not in [entry["name"] for entry in listing["entries"]]
        found = env.fm.search(str(env.ws), "config", max_results=10)
        assert found["results"] == []
        link_file = env.ws / "config_link.json"
        try:
            os.symlink(str(env.data_dir / "config.json"), str(link_file))
        except (OSError, NotImplementedError):
            return
        with pytest.raises(FileManagerError) as exc_info:
            env.fm.preview(str(link_file))
        assert str(exc_info.value) == DATA_DIR_ERROR
        listing = env.fm.list_dir(str(env.ws))
        assert "config_link.json" not in [entry["name"] for entry in listing["entries"]]
    finally:
        for link in (link_dir, env.ws / "config_link.json"):
            try:
                if os.path.lexists(str(link)):
                    os.unlink(str(link))
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Предпросмотр
# ---------------------------------------------------------------------------
def test_preview_text(env: SimpleNamespace) -> None:
    content = "Привет, мир!\nВторая строка.\n"
    (env.ws / "note.txt").write_bytes(content.encode("utf-8"))
    response = env.fm.preview(str(env.ws / "note.txt"))
    assert response["kind"] == "text"
    assert response["content"] == content
    assert response["mime"].startswith("text/plain")
    assert response["name"] == "note.txt"
    assert response["path"] == str(env.ws / "note.txt")
    assert response["size"] == len(content.encode("utf-8"))
    assert isinstance(response["modified"], int)
    assert "truncated" not in response
    assert "dataUrl" not in response


def test_preview_text_bom_and_relative_path(env: SimpleNamespace) -> None:
    (env.ws / "bom.txt").write_bytes(b"\xef\xbb\xbf" + "текст".encode("utf-8"))
    response = env.fm.preview("bom.txt")
    assert response["kind"] == "text"
    assert response["content"] == "текст"


def test_preview_text_truncation(env: SimpleNamespace) -> None:
    limit = 200 * 1024
    (env.ws / "big.txt").write_bytes(b"x" * (limit + 50 * 1024))
    response = env.fm.preview(str(env.ws / "big.txt"))
    assert response["kind"] == "text"
    assert response["truncated"] is True
    assert len(response["content"].encode("utf-8")) == limit
    assert response["size"] == limit + 50 * 1024


def test_preview_text_exactly_limit_not_truncated(env: SimpleNamespace) -> None:
    limit = 200 * 1024
    (env.ws / "exact.txt").write_bytes(b"y" * limit)
    response = env.fm.preview(str(env.ws / "exact.txt"))
    assert "truncated" not in response
    assert len(response["content"]) == limit


def test_preview_unknown_extension_is_sniffed(env: SimpleNamespace) -> None:
    (env.ws / "notes.unknownext").write_text("plain text here", encoding="utf-8")
    response = env.fm.preview(str(env.ws / "notes.unknownext"))
    assert response["kind"] == "text"
    assert response["content"] == "plain text here"

    (env.ws / "blob.dat").write_bytes(b"\x00\x01\x02\x00" * 64)
    response = env.fm.preview(str(env.ws / "blob.dat"))
    assert response["kind"] == "other"
    assert response["message"] == "Предпросмотр этого типа файлов недоступен."
    assert "content" not in response and "dataUrl" not in response

    (env.ws / "blob.bin").write_bytes(b"\xff\xfe\x00\x00binary")
    response = env.fm.preview(str(env.ws / "blob.bin"))
    assert response["kind"] == "other"
    assert response["message"] == "Предпросмотр этого типа файлов недоступен."


def test_preview_image_small(env: SimpleNamespace) -> None:
    image_path = env.ws / "pic.png"
    Image.new("RGB", (16, 12), (200, 10, 10)).save(image_path, format="PNG")
    raw = image_path.read_bytes()
    response = env.fm.preview(str(image_path))
    assert response["kind"] == "image"
    assert response["mime"] == "image/png"
    assert response["dataUrl"].startswith("data:image/png;base64,")
    encoded = response["dataUrl"].split(",", 1)[1]
    assert base64.b64decode(encoded) == raw
    assert response["size"] == len(raw)
    assert response["name"] == "pic.png"
    assert "content" not in response

    jpeg_path = env.ws / "photo.JPG"
    Image.new("RGB", (10, 10), (10, 200, 10)).save(jpeg_path, format="JPEG")
    response = env.fm.preview(str(jpeg_path))
    assert response["kind"] == "image"
    assert response["mime"] == "image/jpeg"
    assert response["dataUrl"].startswith("data:image/jpeg;base64,")


def test_preview_image_too_large(env: SimpleNamespace) -> None:
    big = env.ws / "big.png"
    big.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * (1536 * 1024 + 10))
    response = env.fm.preview(str(big))
    assert response["kind"] == "other"
    assert "message" in response and response["message"]
    assert "dataUrl" not in response
    assert response["mime"] == "image/png"
    assert response["size"] == 1536 * 1024 + 18


def test_preview_errors(env: SimpleNamespace) -> None:
    (env.ws / "folder").mkdir()
    with pytest.raises(FileManagerError):
        env.fm.preview(str(env.ws / "нет-файла.txt"))
    with pytest.raises(FileManagerError):
        env.fm.preview(str(env.ws / "folder"))


# ---------------------------------------------------------------------------
# Валидация имён
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "bad_name",
    [
        "", "   ", "a/b", "a\\b", "a:b", "a*b", "a?b", "a<b", "a>b", 'a"b', "a|b",
        "CON", "con", "CON.txt", "con.tar.gz", "PRN", "AUX.log", "NUL", "nul.txt",
        "COM1", "com9.txt", "LPT1", "lpt9.abc", "COM1 .txt",
        ".", "..", "trail.", "trail ", "x" * 256, "bad\x00name", "bad\nname", "tab\tname", "del\x7f",
    ],
)
def test_validate_name_rejects(bad_name: str) -> None:
    with pytest.raises(FileManagerError):
        validate_name(bad_name)


@pytest.mark.parametrize(
    "good_name",
    ["отчёт 2024.txt", "a.b.c", "hello world.md", ".gitignore", "COM10", "CONSOLE.txt", "LPT0", "x" * 255, "файл", "with-dash_and.dot"],
)
def test_validate_name_accepts(good_name: str) -> None:
    assert validate_name(good_name) == good_name


def test_mutation_methods_reject_bad_names(env: SimpleNamespace) -> None:
    (env.ws / "existing.txt").write_text("x", encoding="utf-8")
    for method, args in [
        (env.fm.mkdir, (str(env.ws), "CON")),
        (env.fm.mkdir, (str(env.ws), "a/b")),
        (env.fm.create_file, (str(env.ws), "bad?.txt", "x")),
        (env.fm.create_file, (str(env.ws), "", "x")),
        (env.fm.rename, (str(env.ws / "existing.txt"), "aux")),
        (env.fm.rename, (str(env.ws / "existing.txt"), "..")),
    ]:
        with pytest.raises(FileManagerError):
            method(*args)
    assert (env.ws / "existing.txt").exists()


# ---------------------------------------------------------------------------
# mkdir / create_file / rename / delete
# ---------------------------------------------------------------------------
def test_mkdir_and_create_file(env: SimpleNamespace) -> None:
    created_dir = env.fm.mkdir(str(env.ws), "Новая папка")
    assert created_dir == str(env.ws / "Новая папка")
    assert (env.ws / "Новая папка").is_dir()
    with pytest.raises(FileManagerError, match="уже существует"):
        env.fm.mkdir(str(env.ws), "Новая папка")

    created_file = env.fm.create_file(str(env.ws / "Новая папка"), "заметка.txt", "содержимое")
    assert created_file == str(env.ws / "Новая папка" / "заметка.txt")
    assert (env.ws / "Новая папка" / "заметка.txt").read_text(encoding="utf-8") == "содержимое"

    with pytest.raises(FileManagerError, match="уже существует"):
        env.fm.create_file(str(env.ws / "Новая папка"), "заметка.txt", "другое")
    with pytest.raises(FileManagerError, match="уже существует"):
        env.fm.create_file(str(env.ws), "Новая папка", "x")
    with pytest.raises(FileManagerError, match="уже существует"):
        env.fm.mkdir(str(env.ws), "Новая папка")

    empty = env.fm.create_file(str(env.ws), "пусто.txt")
    assert Path(empty).read_bytes() == b""

    env.fm.create_file(None, "от-рабочей.txt", "раз")  # type: ignore[arg-type]
    assert (env.ws / "от-рабочей.txt").read_text(encoding="utf-8") == "раз"

    with pytest.raises(FileManagerError):
        env.fm.mkdir(str(env.ws / "нет-папки"), "x")
    with pytest.raises(FileManagerError):
        env.fm.mkdir(str(env.ws / "пусто.txt"), "x")
    with pytest.raises(FileManagerError):
        env.fm.create_file(str(env.ws / "нет-папки"), "x.txt", "x")
    with pytest.raises(FileManagerError):
        env.fm.create_file(str(env.ws), "x.txt", 123)  # type: ignore[arg-type]


def test_rename(env: SimpleNamespace) -> None:
    (env.ws / "old.txt").write_text("данные", encoding="utf-8")
    new_path = env.fm.rename(str(env.ws / "old.txt"), "новое имя.txt")
    assert new_path == str(env.ws / "новое имя.txt")
    assert not (env.ws / "old.txt").exists()
    assert (env.ws / "новое имя.txt").read_text(encoding="utf-8") == "данные"

    (env.ws / "other.txt").write_text("x", encoding="utf-8")
    with pytest.raises(FileManagerError, match="уже существует"):
        env.fm.rename(str(env.ws / "other.txt"), "новое имя.txt")
    with pytest.raises(FileManagerError):
        env.fm.rename(str(env.ws / "other.txt"), "плохое/имя")
    with pytest.raises(FileManagerError):
        env.fm.rename(str(env.ws / "нет-файла.txt"), "x.txt")

    # переименование папки в той же директории
    (env.ws / "dir_a").mkdir()
    (env.ws / "dir_a" / "f.txt").write_text("f", encoding="utf-8")
    renamed_dir = env.fm.rename(str(env.ws / "dir_a"), "dir_b")
    assert renamed_dir == str(env.ws / "dir_b")
    assert (env.ws / "dir_b" / "f.txt").exists()

    # no-op переименование в то же имя
    assert env.fm.rename(str(env.ws / "other.txt"), "other.txt") == str(env.ws / "other.txt")

    # критические пути переименовать нельзя
    for protected in (env.home, env.ws, env.ws.parent):
        with pytest.raises(FileManagerError):
            env.fm.rename(str(protected), "нельзя_переименовать")
        assert protected.exists()
    with pytest.raises(FileManagerError) as exc_info:
        env.fm.rename(str(env.data_dir / "config.json"), "x.json")
    assert str(exc_info.value) == DATA_DIR_ERROR
    assert (env.data_dir / "config.json").exists()


def test_delete(env: SimpleNamespace) -> None:
    (env.ws / "file.txt").write_text("x", encoding="utf-8")
    env.fm.delete(str(env.ws / "file.txt"))
    assert not (env.ws / "file.txt").exists()

    (env.ws / "tree" / "sub").mkdir(parents=True)
    (env.ws / "tree" / "sub" / "a.txt").write_text("a", encoding="utf-8")
    (env.ws / "tree" / "b.txt").write_text("b", encoding="utf-8")
    env.fm.delete(str(env.ws / "tree"))
    assert not (env.ws / "tree").exists()

    with pytest.raises(FileManagerError):
        env.fm.delete(str(env.ws / "нет-такого"))
    with pytest.raises(FileManagerError):
        env.fm.delete(str(env.ws / "file.txt"))  # уже удалён

    # защищённые объекты
    for protected in (env.home, env.ws, env.ws.parent, env.tmp):
        with pytest.raises(FileManagerError):
            env.fm.delete(str(protected))
        assert protected.exists()

    with pytest.raises(FileManagerError) as exc_info:
        env.fm.delete(str(env.data_dir))
    assert str(exc_info.value) == DATA_DIR_ERROR
    with pytest.raises(FileManagerError) as exc_info:
        env.fm.delete(str(env.data_dir / "config.json"))
    assert str(exc_info.value) == DATA_DIR_ERROR
    assert (env.data_dir / "config.json").exists()


def test_delete_protected_system_paths(env: SimpleNamespace) -> None:
    if not IS_WINDOWS:
        pytest.skip("системные пути Windows")
    system_root = os.environ.get("SystemRoot", r"C:\Windows")
    program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    program_data = os.environ.get("ProgramData", r"C:\ProgramData")
    for protected in ("C:\\", system_root, program_files, program_data, "C:\\Users"):
        with pytest.raises(FileManagerError):
            env.fm.delete(protected)
        assert env.fm.is_protected_for_delete(protected) is True


def test_is_protected_for_delete(env: SimpleNamespace) -> None:
    scratch = env.tmp / "scratch"
    scratch.mkdir()
    (scratch / "f.txt").write_text("x", encoding="utf-8")
    (env.home / "h.txt").write_text("x", encoding="utf-8")
    (env.ws / "w.txt").write_text("x", encoding="utf-8")

    assert env.fm.is_protected_for_delete(env.data_dir) is True
    assert env.fm.is_protected_for_delete(env.data_dir / "config.json") is True
    assert env.fm.is_protected_for_delete(env.home) is True
    assert env.fm.is_protected_for_delete(env.ws) is True
    assert env.fm.is_protected_for_delete(env.ws.parent) is True
    assert env.fm.is_protected_for_delete(env.tmp) is True
    assert env.fm.is_protected_for_delete(env.home / "h.txt") is False
    assert env.fm.is_protected_for_delete(env.ws / "w.txt") is False
    assert env.fm.is_protected_for_delete(scratch) is False
    assert env.fm.is_protected_for_delete(scratch / "f.txt") is False
    if IS_WINDOWS:
        system_root = os.environ.get("SystemRoot", r"C:\Windows")
        program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
        program_data = os.environ.get("ProgramData", r"C:\ProgramData")
        assert env.fm.is_protected_for_delete("C:\\") is True
        assert env.fm.is_protected_for_delete(system_root) is True
        assert env.fm.is_protected_for_delete(Path(system_root) / "System32") is True
        assert env.fm.is_protected_for_delete(program_files) is True
        assert env.fm.is_protected_for_delete(Path(program_files) / "SomeApp" / "app.exe") is True
        assert env.fm.is_protected_for_delete(program_data) is True
        assert env.fm.is_protected_for_delete("C:\\Users") is True
        assert env.fm.is_protected_for_delete("C:\\Users\\Public") is False
        assert env.fm.is_protected_for_delete("D:\\") is True
    # несуществующий путь внутри tmp — не защищён, но и не удаляется
    assert env.fm.is_protected_for_delete(scratch / "nope" / "x.txt") is False

    env.fm.delete(str(scratch / "f.txt"))
    assert not (scratch / "f.txt").exists()
    env.fm.delete(str(scratch))
    assert not scratch.exists()


# ---------------------------------------------------------------------------
# Поиск
# ---------------------------------------------------------------------------
def _build_search_tree(home: Path) -> None:
    (home / "Report_2024.txt").write_text("1", encoding="utf-8")
    (home / "sub").mkdir()
    (home / "sub" / "report_final.md").write_text("2", encoding="utf-8")
    (home / "sub" / "other.txt").write_text("no", encoding="utf-8")
    for skipped in ("node_modules", ".git", "__pycache__", "venv", ".venv", "AppData", "Windows", "ProgramData", "$Recycle.Bin", "System Volume Information"):
        target = home / skipped
        target.mkdir(parents=True, exist_ok=True)
        (target / "report_skipped.txt").write_text("skip", encoding="utf-8")
    (home / "upper").mkdir()
    (home / "upper" / "REPORT_UPPER.TXT").write_text("3", encoding="utf-8")
    (home / "reports_dir").mkdir()
    # глубокая ветка: файл на глубине 8 включается, на глубине 9 — нет
    current = home
    for level in range(1, 9):
        current = current / f"d{level}"
        current.mkdir()
    (current / "report_d8.txt").write_text("8", encoding="utf-8")
    deeper = current / "d9"
    deeper.mkdir()
    (deeper / "report_d9.txt").write_text("9", encoding="utf-8")


def test_search(env: SimpleNamespace) -> None:
    _build_search_tree(env.home)
    response = env.fm.search(str(env.home), "report")
    assert response["root"] == str(env.home)
    assert response["truncated"] is False
    names = {entry["name"] for entry in response["results"]}
    assert {"Report_2024.txt", "report_final.md", "REPORT_UPPER.TXT", "reports_dir", "report_d8.txt"} <= names
    assert "report_d9.txt" not in names
    for skipped in ("report_skipped.txt",):
        assert skipped not in names
    for entry in response["results"]:
        assert "report" in entry["name"].lower()
        assert set(entry.keys()) == {"name", "path", "type", "size", "modified"}
        assert entry["type"] in ("dir", "file")
        assert isinstance(entry["size"], int)
        assert isinstance(entry["modified"], int)
        assert not (env.data_dir == Path(entry["path"]) or env.data_dir in Path(entry["path"]).parents)
    by_name = {entry["name"]: entry for entry in response["results"]}
    assert by_name["Report_2024.txt"]["type"] == "file"
    assert by_name["Report_2024.txt"]["size"] == 1
    assert by_name["reports_dir"]["type"] == "dir"
    assert by_name["reports_dir"]["size"] == 0


def test_search_case_insensitive_query(env: SimpleNamespace) -> None:
    _build_search_tree(env.home)
    response = env.fm.search(str(env.home), "REPORT_2024")
    assert [entry["name"] for entry in response["results"]] == ["Report_2024.txt"]
    assert response["truncated"] is False


def test_search_caps_and_truncation(env: SimpleNamespace) -> None:
    many = env.home / "many"
    many.mkdir()
    for index in range(15):
        (many / f"report_{index:03}.txt").write_text("x", encoding="utf-8")
    response = env.fm.search(str(env.home), "report", max_results=5)
    assert len(response["results"]) == 5
    assert response["truncated"] is True

    # ровно один результат при лимите 1 — без truncated
    response = env.fm.search(str(env.home), "report_000", max_results=1)
    assert len(response["results"]) == 1
    assert response["truncated"] is False

    # лимит зажимается в 1..100
    response = env.fm.search(str(env.home), "report", max_results=0)
    assert len(response["results"]) == 1
    assert response["truncated"] is True
    response = env.fm.search(str(env.home), "report", max_results=100000)
    assert len(response["results"]) == 15
    assert response["truncated"] is False


def test_search_errors(env: SimpleNamespace) -> None:
    (env.ws / "file.txt").write_text("x", encoding="utf-8")
    with pytest.raises(FileManagerError):
        env.fm.search(str(env.home), "")
    with pytest.raises(FileManagerError):
        env.fm.search(str(env.home), "   ")
    with pytest.raises(FileManagerError):
        env.fm.search(str(env.home), "x" * 201)
    with pytest.raises(FileManagerError):
        env.fm.search(str(env.home / "нет-папки"), "x")
    with pytest.raises(FileManagerError):
        env.fm.search(str(env.ws / "file.txt"), "x")
    with pytest.raises(FileManagerError) as exc_info:
        env.fm.search(str(env.data_dir), "config")
    assert str(exc_info.value) == DATA_DIR_ERROR
    # запрос ровно 200 символов допустим
    response = env.fm.search(str(env.home), "q" * 200)
    assert response["results"] == []


# ---------------------------------------------------------------------------
# Рабочая папка
# ---------------------------------------------------------------------------
def test_set_workspace(env: SimpleNamespace) -> None:
    new_ws = env.tmp / "new_ws"
    new_ws.mkdir()
    (new_ws / "hello.txt").write_text("hi", encoding="utf-8")
    returned = env.fm.set_workspace(str(new_ws))
    assert returned == str(new_ws.resolve())
    assert env.fm.workspace_dir == new_ws.resolve()

    listing = env.fm.list_dir(None)
    assert listing["path"] == str(new_ws.resolve())
    assert [entry["name"] for entry in listing["entries"]] == ["hello.txt"]
    roots = {item["name"]: item["path"] for item in listing["roots"]}
    assert roots["Рабочая папка AI"] == str(new_ws.resolve())
    # относительные пути теперь идут от новой рабочей папки
    assert env.fm.preview("hello.txt")["content"] == "hi"
    # новая рабочая папка защищена от удаления, её содержимое — нет
    assert env.fm.is_protected_for_delete(new_ws) is True
    assert env.fm.is_protected_for_delete(new_ws / "hello.txt") is False


def test_set_workspace_errors(env: SimpleNamespace) -> None:
    (env.ws / "file.txt").write_text("x", encoding="utf-8")
    with pytest.raises(FileManagerError):
        env.fm.set_workspace(str(env.tmp / "нет-папки"))
    with pytest.raises(FileManagerError):
        env.fm.set_workspace(str(env.ws / "file.txt"))
    with pytest.raises(FileManagerError) as exc_info:
        env.fm.set_workspace(str(env.data_dir))
    assert str(exc_info.value) == DATA_DIR_ERROR
    with pytest.raises(FileManagerError) as exc_info:
        env.fm.set_workspace(str(env.data_dir / "sub"))
    assert str(exc_info.value) == DATA_DIR_ERROR
    assert env.fm.workspace_dir == env.ws


# ---------------------------------------------------------------------------
# Проводник
# ---------------------------------------------------------------------------
def test_reveal_missing_path(env: SimpleNamespace) -> None:
    with pytest.raises(FileManagerError):
        env.fm.reveal(str(env.ws / "нет-файла"))
    with pytest.raises(FileManagerError) as exc_info:
        env.fm.reveal(str(env.data_dir / "config.json"))
    assert str(exc_info.value) == DATA_DIR_ERROR


def test_reveal_spawns_explorer(env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    class _FakePopen:
        def __init__(self, args, *extra, **kwargs):
            calls.append(list(args))

    monkeypatch.setattr(files_module.subprocess, "Popen", _FakePopen)
    file_path = env.ws / "показать.txt"
    file_path.write_text("x", encoding="utf-8")
    env.fm.reveal(str(file_path))
    env.fm.reveal(str(env.ws))
    if IS_WINDOWS:
        assert calls[0] == ["explorer.exe", "/select,", str(file_path.resolve())]
        assert calls[1] == ["explorer.exe", str(env.ws)]
    else:
        assert calls[0][0] in ("xdg-open", "open")
        assert calls[1][0] in ("xdg-open", "open")
    with pytest.raises(FileManagerError) as exc_info:
        env.fm.reveal(str(env.data_dir / "config.json"))
    assert str(exc_info.value) == DATA_DIR_ERROR
    assert len(calls) == 2


def test_error_messages_are_russian(env: SimpleNamespace) -> None:
    with pytest.raises(FileManagerError) as exc_info:
        env.fm.list_dir(str(env.ws / "нет-папки"))
    message = str(exc_info.value)
    assert any("а" <= ch.lower() <= "я" or ch.lower() == "ё" for ch in message)
