"""Pytest fixtures: temporary DB, fake built PWA directory and TestClient."""

from __future__ import annotations

from pathlib import Path
from typing import Iterator

import pytest
from fastapi.testclient import TestClient

from exity_relay.app import create_app
from exity_relay.config import RelaySettings

INDEX_HTML = (
    "<!doctype html><html><head><meta charset=\"utf-8\"><title>EXITY</title>"
    "<link rel=\"manifest\" href=\"/manifest.webmanifest\"></head>"
    "<body><div id=\"root\">exity-test</div>"
    "<script type=\"module\" src=\"/assets/index-abc123.js\"></script></body></html>"
)
SW_JS = "self.addEventListener('fetch', () => {});"
ASSET_JS = "console.log('exity-test-asset');"


@pytest.fixture
def static_dir(tmp_path: Path) -> Path:
    """A minimal Vite-style build output."""
    root = tmp_path / "static"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text(INDEX_HTML, encoding="utf-8")
    (root / "sw.js").write_text(SW_JS, encoding="utf-8")
    (root / "manifest.webmanifest").write_text(
        '{"name": "EXITY Remote AI", "start_url": "/"}', encoding="utf-8"
    )
    (root / "assets" / "index-abc123.js").write_text(ASSET_JS, encoding="utf-8")
    (root / "assets" / "index-abc123.css").write_text("body{color:#fff}", encoding="utf-8")
    return root


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "data" / "relay.db"


@pytest.fixture
def settings(tmp_path: Path, static_dir: Path, db_path: Path) -> RelaySettings:
    return RelaySettings(
        data_dir=tmp_path / "data",
        host="127.0.0.1",
        port=8787,
        static_dir=static_dir,
        db_path=db_path,
    )


@pytest.fixture
def app(settings: RelaySettings):
    return create_app(settings)


@pytest.fixture
def client(app) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client
