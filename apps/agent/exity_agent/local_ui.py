"""Локальная панель владельца на 127.0.0.1: привязка телефона по QR, настройки, аудит."""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import threading
from concurrent.futures import TimeoutError as FutureTimeoutError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

logger = logging.getLogger("exity.panel")

ASSETS_DIR = Path(__file__).resolve().parent / "local_assets"
STATIC_FILES = {
    "/assets/panel.css": ("panel.css", "text/css; charset=utf-8"),
    "/assets/panel.js": ("panel.js", "application/javascript; charset=utf-8"),
    "/assets/favicon.svg": ("favicon.svg", "image/svg+xml; charset=utf-8"),
}
MAX_BODY_BYTES = 64 * 1024
CALL_TIMEOUT = 40.0

PANEL_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
    "connect-src 'self'; font-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
COMMON_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cache-Control": "no-store",
}


class LocalPanelServer:
    """HTTP-сервер локальной панели (только loopback, доступ по токену)."""

    def __init__(self, runtime: Any, *, host: str = "127.0.0.1", port: int = 8790, assets_dir: Path | None = None) -> None:
        self.runtime = runtime
        self.host = host
        self.requested_port = int(port)
        self.assets_dir = assets_dir or ASSETS_DIR
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.port: int = 0

    def start(self) -> str:
        if self._server is not None:
            return self.url
        panel = self

        class Handler(_PanelHandler):
            pass

        Handler.panel = panel
        try:
            server = ThreadingHTTPServer((self.host, self.requested_port), Handler)
        except OSError as exc:
            raise RuntimeError(
                f"Не удалось запустить локальную панель на {self.host}:{self.requested_port}: {exc}. "
                "Возможно, порт занят — укажите другой EXITY_LOCAL_UI_PORT."
            ) from exc
        server.daemon_threads = True
        server.allow_reuse_address = True
        self._server = server
        self.port = int(server.server_address[1])
        self._thread = threading.Thread(target=server.serve_forever, name="exity-local-panel", daemon=True)
        self._thread.start()
        logger.info("Локальная панель: http://%s:%s", self.host, self.port)
        return self.url

    @property
    def url(self) -> str:
        token = quote(str(getattr(self.runtime.config, "local_admin_token", "")), safe="")
        return f"http://{self.host}:{self.port}/?token={token}"

    def stop(self) -> None:
        server = self._server
        self._server = None
        if server is not None:
            try:
                server.shutdown()
            except Exception:
                pass
            try:
                server.server_close()
            except Exception:
                pass
        thread = self._thread
        self._thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=3.0)


class _PanelHandler(BaseHTTPRequestHandler):
    panel: LocalPanelServer
    protocol_version = "HTTP/1.1"
    server_version = "ExityPanel/1.0"
    sys_version = ""

    # ---- инфраструктура -------------------------------------------------
    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003 - сигнатура BaseHTTPRequestHandler
        logger.debug("panel %s - %s", self.address_string(), fmt % args)

    def _send(self, status: int, body: bytes, content_type: str, *, extra: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        for key, value in COMMON_HEADERS.items():
            self.send_header(key, value)
        if extra:
            for key, value in extra.items():
                self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass
        self.close_connection = True

    def _json(self, status: int, obj: Any) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _token_ok(self, query: dict[str, list[str]]) -> bool:
        expected = str(getattr(self.panel.runtime.config, "local_admin_token", ""))
        if not expected:
            return False
        supplied = self.headers.get("X-Exity-Token")
        if not supplied:
            values = query.get("token") or []
            supplied = values[0] if values else ""
        return hmac.compare_digest(str(supplied), expected)

    def _call(self, coro: Any) -> Any:
        runtime = self.panel.runtime
        loop = getattr(runtime, "loop", None)
        if loop is None or loop.is_closed() or not loop.is_running():
            raise RuntimeError("Агент ещё не запущен или уже остановлен.")
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        try:
            return future.result(timeout=CALL_TIMEOUT)
        except FutureTimeoutError as exc:
            future.cancel()
            raise RuntimeError("Превышено время ожидания ответа агента.") from exc

    def _read_json(self) -> dict[str, Any] | None:
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            return None
        if length < 0 or length > MAX_BODY_BYTES:
            return None
        raw = self.rfile.read(length) if length else b"{}"
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None
        return data if isinstance(data, dict) else None

    def _serve_asset(self, name: str, content_type: str) -> None:
        path = self.panel.assets_dir / name
        try:
            body = path.read_bytes()
        except OSError:
            self._json(404, {"ok": False, "error": "not_found"})
            return
        extra = {"Content-Security-Policy": PANEL_CSP} if content_type.startswith("text/html") else None
        self._send(200, body, content_type, extra=extra)

    # ---- маршруты ---------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        if path in STATIC_FILES:
            name, content_type = STATIC_FILES[path]
            self._serve_asset(name, content_type)
            return
        if path == "/api/health":
            # Публичный (без токена) health-check для супервизора службы; секретов не содержит.
            self._json(200, {"ok": True, "service": "exity-agent"})
            return
        if path in ("/", "/index.html"):
            if not self._token_ok(query):
                self._send(401, "Доступ к панели агента только по ссылке с токеном из трея EXITY.".encode("utf-8"), "text/plain; charset=utf-8")
                return
            self._serve_asset("panel.html", "text/html; charset=utf-8")
            return
        if not path.startswith("/api/"):
            self._json(404, {"ok": False, "error": "not_found"})
            return
        if not self._token_ok(query):
            self._json(401, {"ok": False, "error": "unauthorized"})
            return
        try:
            if path == "/api/state":
                self._json(200, self._call(self.panel.runtime.local_state()))
            elif path == "/api/ai/providers":
                self._json(200, self.panel.runtime.ai_providers_state())
            elif path == "/api/audit":
                try:
                    limit = int((query.get("limit") or ["50"])[0])
                except ValueError:
                    limit = 50
                self._json(200, {"ok": True, "entries": self.panel.runtime.audit_entries(limit)})
            else:
                self._json(404, {"ok": False, "error": "not_found"})
        except Exception as exc:  # noqa: BLE001
            self._handle_error(exc)

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        if not path.startswith("/api/"):
            self._json(404, {"ok": False, "error": "not_found"})
            return
        if not self._token_ok(query):
            self._json(401, {"ok": False, "error": "unauthorized"})
            return
        body = self._read_json()
        if body is None:
            self._json(400, {"ok": False, "error": "Некорректный JSON в теле запроса."})
            return
        runtime = self.panel.runtime
        try:
            if path == "/api/pairing/start":
                result = self._call(runtime.prepare_pairing())
                status = 200 if isinstance(result, dict) and result.get("ok") else 502
                self._json(status, result)
            elif path == "/api/settings":
                self._json(200, self._call(runtime.update_settings(body)))
            elif path == "/api/ai/providers":
                self._json(200, self._call(runtime.add_ai_provider(body)))
            elif path == "/api/ai/providers/update":
                self._json(200, self._call(runtime.update_ai_provider(body)))
            elif path == "/api/ai/providers/delete":
                self._json(200, self._call(runtime.delete_ai_provider(body)))
            elif path == "/api/ai/providers/activate":
                self._json(200, self._call(runtime.activate_ai_provider(body)))
            elif path == "/api/ai/providers/test":
                self._json(200, self._call(runtime.test_ai_provider(body)))
            elif path == "/api/remote/toggle":
                enabled = body.get("enabled")
                if not isinstance(enabled, bool):
                    self._json(400, {"ok": False, "error": "Поле enabled должно быть true или false."})
                    return
                result = self._call(runtime.set_remote_enabled(enabled, source="panel"))
                self._json(200, {"ok": True, "remoteEnabled": result})
            elif path == "/api/phones/revoke":
                revoked = self._call(runtime.revoke_phones())
                self._json(200, {"ok": True, "revoked": int(revoked)})
            else:
                self._json(404, {"ok": False, "error": "not_found"})
        except Exception as exc:  # noqa: BLE001
            self._handle_error(exc)

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._json(405, {"ok": False, "error": "method_not_allowed"})

    def do_PUT(self) -> None:  # noqa: N802
        self._json(405, {"ok": False, "error": "method_not_allowed"})

    def do_DELETE(self) -> None:  # noqa: N802
        self._json(405, {"ok": False, "error": "method_not_allowed"})

    def _handle_error(self, exc: Exception) -> None:
        status = getattr(exc, "status_code", None)
        if isinstance(status, int) and 400 <= status <= 599:
            message = getattr(exc, "message", None) or str(exc)
            self._json(status, {"ok": False, "error": message})
            return
        logger.exception("Ошибка обработки запроса локальной панели")
        self._json(500, {"ok": False, "error": "Внутренняя ошибка агента. Подробности в журнале."})
