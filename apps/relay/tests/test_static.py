"""Static PWA hosting tests: headers, cache policy, SPA fallback, API isolation."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from exity_relay.app import create_app, static_response
from exity_relay.config import RelaySettings
from helpers import DEVICE_ID, DEVICE_TOKEN, provision_device

SECURITY_HEADER_EXPECTATIONS = {
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "x-frame-options": "DENY",
    "permissions-policy": "camera=(self)",
}


def assert_security_headers(response) -> None:
    for header, expected in SECURITY_HEADER_EXPECTATIONS.items():
        assert response.headers[header] == expected
    csp = response.headers["content-security-policy"]
    for directive in (
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob:",
        "media-src 'self' blob:",
        "font-src 'self' data:",
        "connect-src 'self' ws: wss:",
        "worker-src 'self'",
        "manifest-src 'self'",
        "frame-ancestors 'none'",
        "base-uri 'self'",
    ):
        assert directive in csp, directive


def test_index_is_served_at_root_with_no_cache(client):
    response = client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-cache"
    assert 'id="root"' in response.text
    assert_security_headers(response)


def test_index_is_also_served_at_index_html_and_spa_fallbacks(client):
    for path in ("/index.html", "/device", "/pair/device-0001", "/settings"):
        response = client.get(path)
        assert response.status_code == 200, path
        assert response.headers["content-type"].startswith("text/html")
        assert response.headers["cache-control"] == "no-cache"
        assert 'id="root"' in response.text


def test_service_worker_headers(client):
    response = client.get("/sw.js")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/javascript")
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["service-worker-allowed"] == "/"
    assert "addEventListener" in response.text
    assert_security_headers(response)


def test_hashed_assets_are_immutable(client):
    script = client.get("/assets/index-abc123.js")
    assert script.status_code == 200
    assert script.headers["content-type"].startswith("text/javascript")
    assert "max-age=31536000" in script.headers["cache-control"]
    assert "immutable" in script.headers["cache-control"]
    assert "exity-test-asset" in script.text
    assert_security_headers(script)

    style = client.get("/assets/index-abc123.css")
    assert style.status_code == 200
    assert style.headers["content-type"].startswith("text/css")
    assert "immutable" in style.headers["cache-control"]


def test_other_root_files_are_served_with_revalidation(client):
    response = client.get("/manifest.webmanifest")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/manifest+json")
    assert response.headers["cache-control"] == "no-cache"


def test_missing_files_and_assets_return_json_404(client):
    for path in ("/assets/missing.js", "/assets/", "/favicon.ico", "/missing.webmanifest", "/assets"):
        response = client.get(path)
        assert response.status_code == 404, path
        assert response.json() == {"ok": False, "error": "not_found"}


def test_static_never_shadows_api_or_websocket(client):
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["service"] == "exity-relay"

    unknown_api = client.get("/api/does-not-exist")
    assert unknown_api.status_code == 404
    assert unknown_api.json() == {"ok": False, "error": "not_found"}
    assert unknown_api.headers["content-type"].startswith("application/json")

    # A real API POST still works with the static catch-all registered.
    assert provision_device(client)["phoneToken"]
    assert client.post("/api/pairing/claim", json={"pairId": "short", "proof": "x"}).status_code == 422

    ws_get = client.get("/ws")
    assert ws_get.status_code == 404
    assert ws_get.json() == {"ok": False, "error": "not_found"}

    # The WebSocket route itself is not shadowed either.
    with client.websocket_connect("/ws") as ws:
        ws.send_json(
            {"type": "auth", "role": "agent", "deviceId": DEVICE_ID, "token": DEVICE_TOKEN}
        )
        ok = ws.receive_json()
        assert ok["type"] == "auth_ok"
        assert ws.receive_json()["type"] == "presence"


def test_static_path_traversal_is_blocked(tmp_path: Path, static_dir: Path):
    secret = tmp_path / "secret.txt"
    secret.write_text("top-secret", encoding="utf-8")
    root = static_dir.resolve()

    # Direct unit checks on the resolver/serving function.
    for relative in (
        "../secret.txt",
        "assets/../../secret.txt",
        "assets/..%2F..%2Fsecret.txt",
        "..\\secret.txt",
        str(secret),
        "assets/\x00.js",
    ):
        response = static_response(root, relative)
        assert response.status_code == 404, relative

    # The empty path is the SPA root, not a traversal: it serves index.html.
    assert static_response(root, "").status_code == 200

    # assets/../index.html stays inside the static root, but the /assets/ branch
    # must still refuse it (404) instead of serving index.html as immutable.
    assert static_response(root, "assets/../index.html").status_code == 404
    assert static_response(root, "assets/../sw.js").status_code == 404

    # ... and through the HTTP layer with percent-encoded traversal.
    app = create_app(
        RelaySettings(data_dir=tmp_path / "data2", static_dir=static_dir, db_path=tmp_path / "data2" / "relay.db")
    )
    with TestClient(app) as client:
        response = client.get("/assets/..%2F..%2Fsecret.txt")
        assert response.status_code == 404
        assert "top-secret" not in response.text
        response = client.get("/..%2Fsecret.txt")
        assert response.status_code == 404
        assert "top-secret" not in response.text


def test_missing_static_dir_returns_build_hint_only_at_root(tmp_path: Path):
    missing = tmp_path / "not-built"
    app = create_app(
        RelaySettings(data_dir=tmp_path / "data", static_dir=missing, db_path=tmp_path / "data" / "relay.db")
    )
    with TestClient(app) as client:
        root = client.get("/")
        assert root.status_code == 200
        assert root.headers["content-type"].startswith("text/html")
        assert root.headers["cache-control"] == "no-cache"
        assert "not built" in root.text
        assert_security_headers(root)

        assert client.get("/index.html").status_code == 200
        assert "not built" in client.get("/index.html").text

        for path in ("/assets/index-abc123.js", "/sw.js", "/device", "/favicon.ico"):
            response = client.get(path)
            assert response.status_code == 404, path
            assert response.json() == {"ok": False, "error": "not_found"}

        # The API still works without a built PWA.
        assert client.get("/api/health").status_code == 200


def test_static_dir_none_is_supported(tmp_path: Path):
    app = create_app(
        RelaySettings(
            data_dir=tmp_path / "data",
            static_dir=None,
            db_path=tmp_path / "data" / "relay.db",
        )
    )
    with TestClient(app) as client:
        root = client.get("/")
        assert root.status_code == 200
        assert "not built" in root.text
        assert client.get("/sw.js").status_code == 404


def test_static_dir_built_after_start_is_picked_up(tmp_path: Path):
    static_dir = tmp_path / "late-static"
    app = create_app(
        RelaySettings(data_dir=tmp_path / "data", static_dir=static_dir, db_path=tmp_path / "data" / "relay.db")
    )
    with TestClient(app) as client:
        assert "not built" in client.get("/").text
        (static_dir / "assets").mkdir(parents=True)
        (static_dir / "index.html").write_text("<div id=\"root\">late</div>", encoding="utf-8")
        (static_dir / "sw.js").write_text("// late sw", encoding="utf-8")
        assert "late" in client.get("/").text
        assert client.get("/sw.js").status_code == 200
        assert client.get("/assets/whatever.js").status_code == 404
