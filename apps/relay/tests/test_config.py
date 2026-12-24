"""RelaySettings tests: defaults, env overrides, call-time loading."""

from __future__ import annotations

from pathlib import Path

from exity_relay.config import RelaySettings, default_static_dir

ENV_VARS = (
    "EXITY_RELAY_DATA_DIR",
    "EXITY_RELAY_HOST",
    "EXITY_RELAY_PORT",
    "EXITY_RELAY_STATIC_DIR",
    "EXITY_RELAY_DB_PATH",
)


def clear_env(monkeypatch) -> None:
    for name in ENV_VARS:
        monkeypatch.delenv(name, raising=False)


def test_defaults(monkeypatch, tmp_path: Path):
    clear_env(monkeypatch)
    monkeypatch.chdir(tmp_path)
    settings = RelaySettings.from_env()
    assert settings.data_dir == tmp_path.resolve() / "data"
    assert settings.host == "0.0.0.0"
    assert settings.port == 8787
    assert settings.db_file == tmp_path.resolve() / "data" / "relay.db"
    # Default static dir is <repo>/apps/mobile/dist, relative to the package.
    package = Path(__import__("exity_relay").__file__).resolve()
    expected_static = package.parents[2] / "mobile" / "dist"
    assert default_static_dir() == expected_static
    assert settings.static_dir == expected_static
    assert expected_static.name == "dist"
    assert expected_static.parent.name == "mobile"


def test_env_overrides(monkeypatch, tmp_path: Path):
    clear_env(monkeypatch)
    monkeypatch.setenv("EXITY_RELAY_DATA_DIR", str(tmp_path / "custom-data"))
    monkeypatch.setenv("EXITY_RELAY_HOST", "127.0.0.1")
    monkeypatch.setenv("EXITY_RELAY_PORT", "9001")
    monkeypatch.setenv("EXITY_RELAY_STATIC_DIR", str(tmp_path / "web"))
    monkeypatch.setenv("EXITY_RELAY_DB_PATH", str(tmp_path / "db" / "custom.sqlite3"))
    settings = RelaySettings.from_env()
    assert settings.data_dir == (tmp_path / "custom-data").resolve()
    assert settings.host == "127.0.0.1"
    assert settings.port == 9001
    assert settings.static_dir == (tmp_path / "web").resolve()
    assert settings.db_file == (tmp_path / "db" / "custom.sqlite3").resolve()


def test_env_loaded_at_call_time(monkeypatch, tmp_path: Path):
    clear_env(monkeypatch)
    monkeypatch.setenv("EXITY_RELAY_PORT", "8801")
    monkeypatch.setenv("EXITY_RELAY_DATA_DIR", str(tmp_path / "one"))
    first = RelaySettings.from_env()
    assert first.port == 8801

    monkeypatch.setenv("EXITY_RELAY_PORT", "8802")
    monkeypatch.setenv("EXITY_RELAY_DATA_DIR", str(tmp_path / "two"))
    second = RelaySettings.from_env()
    assert second.port == 8802
    assert second.data_dir != first.data_dir
    assert first.port == 8801  # frozen snapshot


def test_invalid_port_falls_back_to_default(monkeypatch):
    clear_env(monkeypatch)
    for bad in ("not-a-number", "0", "-1", "70000", " "):
        monkeypatch.setenv("EXITY_RELAY_PORT", bad)
        assert RelaySettings.from_env().port == 8787, bad


def test_explicit_settings_defaults(tmp_path: Path):
    settings = RelaySettings(data_dir=tmp_path / "d", static_dir=None)
    assert settings.db_file == (tmp_path / "d").resolve() / "relay.db"
    assert settings.host == "0.0.0.0"
    assert settings.port == 8787
    assert settings.static_dir is None
