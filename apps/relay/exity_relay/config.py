"""Relay configuration (protocol §8).

Everything is read from the environment at call time (``RelaySettings.from_env``)
so tests and wrappers can adjust the environment between calls.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8787
DEFAULT_DATA_DIR = "./data"

ENV_DATA_DIR = "EXITY_RELAY_DATA_DIR"
ENV_HOST = "EXITY_RELAY_HOST"
ENV_PORT = "EXITY_RELAY_PORT"
ENV_STATIC_DIR = "EXITY_RELAY_STATIC_DIR"
ENV_DB_PATH = "EXITY_RELAY_DB_PATH"


def default_static_dir() -> Path:
    """``<repo>/apps/mobile/dist`` resolved relative to this package."""
    # <repo>/apps/relay/exity_relay/config.py -> parents[2] == <repo>/apps
    return Path(__file__).resolve().parents[2] / "mobile" / "dist"


def _parse_port(value: object) -> int:
    try:
        port = int(str(value).strip())
    except (TypeError, ValueError):
        return DEFAULT_PORT
    if not 1 <= port <= 65535:
        return DEFAULT_PORT
    return port


@dataclass(frozen=True)
class RelaySettings:
    """Resolved relay settings.

    ``db_path`` may be omitted: it then defaults to ``<data_dir>/relay.db``.
    Relative paths are resolved against the current working directory at
    construction time; ``__post_init__`` normalises everything to absolute
    :class:`~pathlib.Path` objects.
    """

    data_dir: Path = field(default_factory=lambda: Path(DEFAULT_DATA_DIR))
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    static_dir: Path | None = field(default_factory=default_static_dir)
    db_path: Path | None = None

    def __post_init__(self) -> None:
        data_dir = Path(self.data_dir).expanduser().resolve()
        object.__setattr__(self, "data_dir", data_dir)
        object.__setattr__(self, "host", (self.host or "").strip() or DEFAULT_HOST)
        object.__setattr__(self, "port", _parse_port(self.port))
        if self.static_dir is not None:
            object.__setattr__(self, "static_dir", Path(self.static_dir).expanduser().resolve())
        if self.db_path is None:
            object.__setattr__(self, "db_path", data_dir / "relay.db")
        else:
            object.__setattr__(self, "db_path", Path(self.db_path).expanduser().resolve())

    @property
    def db_file(self) -> Path:
        """Absolute path of the SQLite database (``db_path`` after normalisation)."""
        assert self.db_path is not None
        return self.db_path

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "RelaySettings":
        source = os.environ if env is None else env

        data_raw = (source.get(ENV_DATA_DIR) or "").strip() or DEFAULT_DATA_DIR
        data_dir = Path(data_raw).expanduser().resolve()

        host = (source.get(ENV_HOST) or "").strip() or DEFAULT_HOST
        port = _parse_port(source.get(ENV_PORT) if source.get(ENV_PORT) not in (None, "") else DEFAULT_PORT)

        static_raw = (source.get(ENV_STATIC_DIR) or "").strip()
        static_dir = Path(static_raw).expanduser().resolve() if static_raw else default_static_dir()

        db_raw = (source.get(ENV_DB_PATH) or "").strip()
        db_path = Path(db_raw).expanduser().resolve() if db_raw else data_dir / "relay.db"

        return cls(data_dir=data_dir, host=host, port=port, static_dir=static_dir, db_path=db_path)
