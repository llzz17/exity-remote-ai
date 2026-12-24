"""FastAPI application: HTTP API (protocol §1), WebSocket relay (§2) and PWA hosting."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import mimetypes
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, AsyncIterator, Literal

from fastapi import FastAPI, Header, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field, field_validator
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from . import __version__
from .config import RelaySettings
from .hub import Connection, Hub
from .security import hash_token, mask_id
from .store import (
    DeviceConflictError,
    DeviceRecord,
    PairingConflictError,
    RelayStore,
    UnknownDeviceError,
)

logger = logging.getLogger("exity_relay.app")

# --------------------------------------------------------------------- constants

DEVICE_ID_PATTERN = r"^[A-Za-z0-9_-]{8,64}$"
TOKEN_PATTERN = r"^[A-Za-z0-9_-]{16,256}$"
PAIR_ID_PATTERN = r"^[A-Za-z0-9_-]{8,64}$"
PROOF_PATTERN = r"^[A-Za-z0-9_-]{16,128}$"

DEFAULT_PAIRING_TTL_SECONDS = 600
MIN_PAIRING_TTL_SECONDS = 120
MAX_PAIRING_TTL_SECONDS = 1800

WS_AUTH_TIMEOUT_SECONDS = 10.0
WS_CLOSE_CODE_UNAUTHORIZED = 4401
MAX_WS_AUTH_MESSAGE_CHARS = 4096

SERVICE_NAME = "exity-relay"

CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "media-src 'self' blob:; "
    "font-src 'self' data:; "
    "connect-src 'self' ws: wss:; "
    "worker-src 'self'; "
    "manifest-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'"
)

SECURITY_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Permissions-Policy": "camera=(self)",
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
}

CACHE_CONTROL_NO_CACHE = "no-cache"
CACHE_CONTROL_IMMUTABLE = "public, max-age=31536000, immutable"

_MIME_TYPES: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".map": "application/json",
    ".webmanifest": "application/manifest+json",
    ".manifest": "text/cache-manifest; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".avif": "image/avif",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
    ".wasm": "application/wasm",
    ".txt": "text/plain; charset=utf-8",
    ".xml": "application/xml",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".mp4": "video/mp4",
}


# ----------------------------------------------------------------- security headers


class SecurityHeadersMiddleware:
    """Adds hardening headers to every HTTP response (WebSocket untouched)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    headers[name] = value
            await send(message)

        await self.app(scope, receive, send_with_headers)


# ------------------------------------------------------------------- static PWA


def resolve_static_file(static_root: Path | None, relative: str) -> Path | None:
    """Resolve ``relative`` inside ``static_root``; ``None`` if missing or outside."""
    if static_root is None or not relative:
        return None
    if "\x00" in relative:
        return None
    try:
        candidate = (static_root / relative).resolve()
        if not candidate.is_relative_to(static_root):
            return None
        if not candidate.is_file():
            return None
    except (OSError, ValueError):
        return None
    return candidate


def guess_media_type(path: Path) -> str:
    """Explicit MIME map first (independent of the host registry), then mimetypes."""
    mapped = _MIME_TYPES.get(path.suffix.lower())
    if mapped:
        return mapped
    guessed, _ = mimetypes.guess_type(path.name)
    return guessed or "application/octet-stream"


def _json_not_found() -> JSONResponse:
    return JSONResponse(status_code=404, content={"ok": False, "error": "not_found"})


def _file_response(
    path: Path, *, cache_control: str, extra_headers: dict[str, str] | None = None
) -> FileResponse:
    headers = {"Cache-Control": cache_control}
    if extra_headers:
        headers.update(extra_headers)
    return FileResponse(path, media_type=guess_media_type(path), headers=headers)


def _not_built_hint() -> HTMLResponse:
    body = (
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        "<title>EXITY Remote AI relay</title></head><body>"
        "<h1>EXITY Remote AI relay</h1>"
        "<p>The relay is running, but the mobile PWA is not built yet. "
        "Build <code>apps/mobile</code> (npm install &amp;&amp; npm run build) or point "
        "<code>EXITY_RELAY_STATIC_DIR</code> at the built <code>dist</code> directory.</p>"
        "<p>Мобильное PWA ещё не собрано — API relay доступен по <a href=\"/api/health\">/api/health</a>.</p>"
        "</body></html>"
    )
    return HTMLResponse(
        content=body, status_code=200, headers={"Cache-Control": CACHE_CONTROL_NO_CACHE}
    )


def static_response(static_root: Path | None, full_path: str) -> Response:
    """Serve the built PWA: hashed assets, ``sw.js``, files and the SPA index.

    * ``/api`` and ``/ws`` namespaces are never served from the static tree.
    * ``index.html`` and ``sw.js`` are served with ``Cache-Control: no-cache``;
      hashed files under ``/assets/`` are immutable for a year.
    * Unknown extension-less paths fall back to ``index.html`` (SPA routing);
      missing files (paths with an extension) and missing ``/assets/*`` are 404.
    """
    path = (full_path or "").strip("/")

    # Never shadow the API or the WebSocket route.
    if path == "api" or path.startswith("api/") or path == "ws":
        return _json_not_found()

    if static_root is None or not static_root.is_dir():
        if path in ("", "index.html"):
            return _not_built_hint()
        return _json_not_found()

    if path == "sw.js":
        file = resolve_static_file(static_root, "sw.js")
        if file is None:
            return _json_not_found()
        return _file_response(
            file,
            cache_control=CACHE_CONTROL_NO_CACHE,
            extra_headers={"Service-Worker-Allowed": "/"},
        )

    if path == "assets" or path.startswith("assets/"):
        # Hashed build assets: only files inside <static>/assets are reachable
        # here, so "assets/../index.html" cannot be smuggled into this branch.
        assets_root = (static_root / "assets").resolve()
        relative = path[len("assets/") :] if path.startswith("assets/") else ""
        file = resolve_static_file(assets_root, relative) if assets_root.is_dir() else None
        if file is None:
            return _json_not_found()
        return _file_response(file, cache_control=CACHE_CONTROL_IMMUTABLE)

    if path in ("", "index.html"):
        index = resolve_static_file(static_root, "index.html")
        if index is None:
            return _not_built_hint()
        return _file_response(index, cache_control=CACHE_CONTROL_NO_CACHE)

    # Other real files (manifest, icons, robots.txt, ...): revalidate every time
    # so a PWA update is picked up immediately.
    file = resolve_static_file(static_root, path)
    if file is not None:
        return _file_response(file, cache_control=CACHE_CONTROL_NO_CACHE)

    # Missing file with an extension (favicon.ico, manifest, chunk, ...) is 404.
    if "." in path.rsplit("/", 1)[-1]:
        return _json_not_found()

    # SPA fallback for navigation routes.
    index = resolve_static_file(static_root, "index.html")
    if index is None:
        return _json_not_found()
    return _file_response(index, cache_control=CACHE_CONTROL_NO_CACHE)


# ---------------------------------------------------------------------- API errors


def _error_body(code: str, message: str | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"ok": False, "error": code}
    if message:
        body["message"] = message
    return body


class ApiError(Exception):
    """Error with the protocol's ``{ok:false, error, message?}`` shape."""

    def __init__(self, status_code: int, error: str, message: str | None = None) -> None:
        super().__init__(error)
        self.status_code = status_code
        self.error = error
        self.message = message


# ------------------------------------------------------------------- API schemas


class RegisterRequest(BaseModel):
    deviceId: str = Field(pattern=DEVICE_ID_PATTERN)
    token: str = Field(pattern=TOKEN_PATTERN)
    name: str = Field(min_length=1, max_length=64)

    @field_validator("name", mode="before")
    @classmethod
    def _strip_name(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class PairingCreateRequest(BaseModel):
    pairId: str = Field(pattern=PAIR_ID_PATTERN)
    proof: str = Field(pattern=PROOF_PATTERN)
    ttlSeconds: int | None = None


class PairingClaimRequest(BaseModel):
    pairId: str = Field(pattern=PAIR_ID_PATTERN)
    proof: str = Field(pattern=PROOF_PATTERN)


AuthorizationHeader = Annotated[str | None, Header(alias="Authorization")]


def parse_bearer_token(authorization: str | None) -> str | None:
    """Extract a bearer token from an ``Authorization`` header value."""
    if not authorization:
        return None
    scheme, separator, credentials = authorization.partition(" ")
    if not separator or scheme.lower() != "bearer":
        return None
    token = credentials.strip()
    if not token or len(token) > 256:
        return None
    return token


def clamp_pairing_ttl(ttl_seconds: int | None) -> int:
    """TTL default 600 s, clamped to 120..1800 s (protocol §1)."""
    if ttl_seconds is None:
        return DEFAULT_PAIRING_TTL_SECONDS
    return max(MIN_PAIRING_TTL_SECONDS, min(MAX_PAIRING_TTL_SECONDS, int(ttl_seconds)))


# --------------------------------------------------------------------- app factory


def create_app(settings: RelaySettings | None = None) -> FastAPI:
    """Build the relay application. Docs/OpenAPI are disabled in production."""
    resolved = settings if settings is not None else RelaySettings.from_env()
    store = RelayStore(resolved.db_file)
    hub = Hub()
    static_root: Path | None = (
        Path(resolved.static_dir).resolve() if resolved.static_dir is not None else None
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        logger.info(
            "exity-relay %s ready: db=%s static=%s",
            __version__,
            resolved.db_file,
            static_root if static_root is not None else "disabled",
        )
        try:
            yield
        finally:
            await hub.shutdown()
            store.close()

    app = FastAPI(
        title=SERVICE_NAME,
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.settings = resolved
    app.state.store = store
    app.state.hub = hub
    app.add_middleware(SecurityHeadersMiddleware)

    # ----------------------------------------------------------- error handlers

    @app.exception_handler(ApiError)
    async def _handle_api_error(_: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code, content=_error_body(exc.error, exc.message)
        )

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        parts: list[str] = []
        for error in exc.errors():
            location = ".".join(
                str(part) for part in error.get("loc", ()) if part not in ("body", "query", "path")
            )
            message = str(error.get("msg", "invalid value"))
            parts.append(f"{location}: {message}" if location else message)
        # Only locations and messages are echoed — never the submitted values.
        text = "; ".join(parts)[:500]
        return JSONResponse(
            status_code=422, content=_error_body("validation_error", text or "invalid request")
        )

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http_exception(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        codes = {
            400: "bad_request",
            401: "unauthorized",
            403: "forbidden",
            404: "not_found",
            405: "method_not_allowed",
            409: "conflict",
        }
        code = codes.get(exc.status_code, "http_error")
        detail = exc.detail if isinstance(exc.detail, str) else None
        if detail in ("Not Found", "Method Not Allowed"):
            detail = None
        return JSONResponse(
            status_code=exc.status_code,
            content=_error_body(code, detail),
            headers=dict(exc.headers) if exc.headers else None,
        )

    # ----------------------------------------------------------- auth helper

    async def authenticate_device(authorization: str | None, device_id: str) -> DeviceRecord:
        token = parse_bearer_token(authorization)
        if token is None:
            raise ApiError(401, "unauthorized")
        record = await asyncio.to_thread(store.find_device_by_token, hash_token(token))
        if record is None:
            raise ApiError(401, "unauthorized")
        if record.device_id != device_id:
            raise ApiError(403, "forbidden", "token does not belong to this deviceId")
        return record

    # ------------------------------------------------------------------- HTTP API

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return {"ok": True, "service": SERVICE_NAME, "version": __version__}

    @app.post("/api/devices/register")
    async def register_device(payload: RegisterRequest) -> dict[str, Any]:
        try:
            _, name = await asyncio.to_thread(
                store.register_device,
                payload.deviceId,
                hash_token(payload.token),
                payload.name,
            )
        except DeviceConflictError:
            logger.info("device register conflict device=%s", mask_id(payload.deviceId))
            raise ApiError(
                409,
                "device_conflict",
                "deviceId is already registered with a different token",
            ) from None
        logger.info("device registered device=%s", mask_id(payload.deviceId))
        return {"ok": True, "deviceId": payload.deviceId, "name": name}

    @app.post("/api/devices/{device_id}/pairing", status_code=201)
    async def create_pairing(
        device_id: str,
        payload: PairingCreateRequest,
        authorization: AuthorizationHeader = None,
    ) -> dict[str, Any]:
        await authenticate_device(authorization, device_id)
        ttl_seconds = clamp_pairing_ttl(payload.ttlSeconds)
        try:
            expires_at = await asyncio.to_thread(
                store.create_pairing,
                device_id,
                payload.pairId,
                hash_token(payload.proof),
                ttl_seconds,
            )
        except UnknownDeviceError:
            raise ApiError(401, "unauthorized") from None
        except PairingConflictError:
            raise ApiError(409, "pairing_conflict", "pairId is already in use") from None
        logger.info(
            "pairing created device=%s pair=%s ttl=%ds",
            mask_id(device_id),
            mask_id(payload.pairId),
            ttl_seconds,
        )
        return {"ok": True, "pairId": payload.pairId, "expiresAt": expires_at}

    @app.post("/api/pairing/claim")
    async def claim_pairing(payload: PairingClaimRequest) -> JSONResponse:
        claimed = await asyncio.to_thread(
            store.claim_pairing, payload.pairId, hash_token(payload.proof)
        )
        if claimed is None:
            logger.info("pairing claim rejected pair=%s", mask_id(payload.pairId))
            return JSONResponse(
                status_code=404, content={"ok": False, "error": "pairing_invalid"}
            )
        logger.info(
            "pairing claimed device=%s phone=%s", mask_id(claimed.device_id), claimed.phone_id
        )
        return JSONResponse(
            status_code=200,
            content={
                "ok": True,
                "phoneToken": claimed.phone_token,
                "phoneId": claimed.phone_id,
                "deviceId": claimed.device_id,
                "deviceName": claimed.device_name,
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.delete("/api/devices/{device_id}/phones")
    async def revoke_phones(
        device_id: str,
        authorization: AuthorizationHeader = None,
    ) -> dict[str, Any]:
        await authenticate_device(authorization, device_id)
        revoked = await asyncio.to_thread(store.revoke_phones, device_id)
        closed = await hub.disconnect_phones(device_id)
        logger.info(
            "phones revoked device=%s tokens=%d connections=%d",
            mask_id(device_id),
            revoked,
            closed,
        )
        return {"ok": True, "revoked": revoked}

    # ---------------------------------------------------------------- WebSocket

    async def _authenticate_ws(ws: WebSocket) -> tuple[Literal["agent", "mobile"], str] | None:
        """Wait for the first ``auth`` frame (10 s) and verify the token."""
        try:
            message = await asyncio.wait_for(ws.receive(), timeout=WS_AUTH_TIMEOUT_SECONDS)
        except (TimeoutError, WebSocketDisconnect, RuntimeError):
            return None
        if not isinstance(message, dict) or message.get("type") != "websocket.receive":
            return None
        text = message.get("text")
        if not isinstance(text, str) or len(text) > MAX_WS_AUTH_MESSAGE_CHARS:
            return None
        try:
            payload = json.loads(text)
        except (ValueError, TypeError):
            return None
        if not isinstance(payload, dict) or payload.get("type") != "auth":
            return None
        role = payload.get("role")
        device_id = payload.get("deviceId")
        token = payload.get("token")
        if role not in ("agent", "mobile"):
            return None
        if not isinstance(device_id, str) or not (1 <= len(device_id) <= 64):
            return None
        if not isinstance(token, str) or not (16 <= len(token) <= 256):
            return None

        token_hash = hash_token(token)
        if role == "agent":
            verified = await asyncio.to_thread(store.verify_device, device_id, token_hash)
            if not verified:
                logger.info("ws auth failed role=agent device=%s", mask_id(device_id))
                return None
            return "agent", device_id

        phone = await asyncio.to_thread(store.verify_phone, token_hash)
        if phone is None or phone.device_id != device_id:
            logger.info("ws auth failed role=mobile device=%s", mask_id(device_id))
            return None
        return "mobile", device_id

    async def _reject_ws(ws: WebSocket) -> None:
        with contextlib.suppress(Exception):
            await ws.send_text(
                json.dumps({"type": "auth_error", "error": "unauthorized"}, separators=(",", ":"))
            )
        with contextlib.suppress(Exception):
            await ws.close(code=WS_CLOSE_CODE_UNAUTHORIZED)

    @app.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket) -> None:
        await ws.accept()
        try:
            authenticated = await _authenticate_ws(ws)
            if authenticated is None:
                await _reject_ws(ws)
                return
            role, device_id = authenticated
            conn = Connection(
                role=role,
                device_id=device_id,
                connection_id=hub.new_connection_id(),
                ws=ws,
            )
            agent_online, phones_online = await hub.join(conn)
            try:
                auth_ok = {
                    "type": "auth_ok",
                    "role": role,
                    "deviceId": device_id,
                    "connectionId": conn.connection_id,
                    "agentOnline": agent_online,
                    "phonesOnline": phones_online,
                }
                # Sent directly before the writer task starts, so nothing else
                # can race with this very first frame. hub.join() has already
                # queued the join "presence" frame behind it.
                await ws.send_text(json.dumps(auth_ok, ensure_ascii=False, separators=(",", ":")))
                hub.start_writer(conn)
                logger.info(
                    "ws connected role=%s device=%s conn=%s agentOnline=%s phonesOnline=%d",
                    role,
                    mask_id(device_id),
                    conn.connection_id,
                    agent_online,
                    phones_online,
                )
                await hub.read_loop(conn)
            finally:
                await hub.leave(conn)
        except WebSocketDisconnect:
            pass
        except RuntimeError:
            # Sending/receiving on a socket that closed mid-handshake.
            pass

    # ------------------------------------------------------------------ static PWA

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_static(full_path: str) -> Response:
        return static_response(static_root, full_path)

    return app
