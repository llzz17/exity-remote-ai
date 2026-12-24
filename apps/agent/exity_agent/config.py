"""Конфигурация и локальные секреты Windows-агента."""
from __future__ import annotations

import base64
import json
import logging
import os
import secrets
import socket
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

from .crypto import b64url_decode, b64url_encode

logger = logging.getLogger("exity.config")

APP_DIR_NAME = "ExityRemoteAI"
CONFIG_VERSION = 1
DEFAULT_RELAY_URL = "ws://127.0.0.1:8787/ws"
DEFAULT_RELAY_HTTP_URL = "http://127.0.0.1:8787"
DEFAULT_LOCAL_UI_PORT = 8790
DEFAULT_DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DEFAULT_DEEPSEEK_MODEL = "deepseek-chat"
DEFAULT_RELAY_PORT = 8787


class ConfigError(RuntimeError):
    """Не удалось загрузить/сохранить конфигурацию агента."""


def generate_token(nbytes: int = 32) -> str:
    return b64url_encode(secrets.token_bytes(nbytes))


def default_data_dir() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("APPDATA")
        root = Path(base) if base else Path.home() / "AppData" / "Roaming"
        return root / APP_DIR_NAME
    base = os.environ.get("XDG_CONFIG_HOME")
    return (Path(base) if base else Path.home() / ".config") / "exity-remote-ai"


def default_workspace_dir() -> Path:
    home = Path.home()
    documents = home / "Documents"
    if documents.is_dir() or sys.platform == "win32":
        return documents / "Exity AI Projects"
    return home / "Exity AI Projects"


def detect_lan_ip() -> str:
    """Определяет локальный IPv4-адрес, не отправляя пакетов."""
    for target in ("10.255.255.255", "8.8.8.8"):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect((target, 80))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127.") and ip != "0.0.0.0":
                return ip
        except OSError:
            pass
        finally:
            sock.close()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    return "127.0.0.1"


def _default_public_relay_url() -> str:
    return f"http://{detect_lan_ip()}:{DEFAULT_RELAY_PORT}"


# ---------------------------------------------------------------------------
# Windows DPAPI (защита API-ключа DeepSeek)
# ---------------------------------------------------------------------------

def _dpapi_protect(data: bytes) -> bytes:
    if sys.platform != "win32":
        return b"plain:" + data
    import ctypes
    from ctypes import wintypes

    class DataBlob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(DataBlob), wintypes.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DataBlob),
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    buf = ctypes.create_string_buffer(data, len(data))
    in_blob = DataBlob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = DataBlob()
    CRYPTPROTECT_UI_FORBIDDEN = 0x1
    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob), "EXITY REMOTE AI", None, None, None,
        CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob),
    )
    if not ok:
        err = ctypes.get_last_error()
        raise OSError(f"CryptProtectData failed: {err}")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(out_blob.pbData, ctypes.c_void_p))


def _dpapi_unprotect(data: bytes) -> bytes:
    if sys.platform != "win32":
        if data.startswith(b"plain:"):
            return data[len(b"plain:"):]
        raise OSError("DPAPI недоступен")
    import ctypes
    from ctypes import wintypes

    class DataBlob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(DataBlob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DataBlob),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    buf = ctypes.create_string_buffer(data, len(data))
    in_blob = DataBlob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = DataBlob()
    CRYPTPROTECT_UI_FORBIDDEN = 0x1
    ok = crypt32.CryptUnprotectData(ctypes.byref(in_blob), None, None, None, None, CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob))
    if not ok:
        err = ctypes.get_last_error()
        raise OSError(f"CryptUnprotectData failed: {err}")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(out_blob.pbData, ctypes.c_void_p))


def protect_api_key(api_key: str) -> str | None:
    key = (api_key or "").strip()
    if not key:
        return None
    blob = _dpapi_protect(key.encode("utf-8"))
    return base64.b64encode(blob).decode("ascii")


def unprotect_api_key(stored: str | None) -> str:
    if not stored:
        return ""
    try:
        raw = base64.b64decode(stored.encode("ascii"))
        return _dpapi_unprotect(raw).decode("utf-8")
    except Exception as exc:
        logger.warning("Не удалось расшифровать сохранённый ключ DeepSeek: %s", type(exc).__name__)
        return ""


def _derive_http_from_ws(ws_url: str) -> str:
    if ws_url.startswith("wss://"):
        return "https://" + ws_url[len("wss://"):].rstrip("/").removesuffix("/ws")
    if ws_url.startswith("ws://"):
        return "http://" + ws_url[len("ws://"):].rstrip("/").removesuffix("/ws")
    return DEFAULT_RELAY_HTTP_URL


@dataclass
class AgentConfig:
    data_dir: Path
    device_id: str = ""
    device_name: str = ""
    device_token: str = ""
    e2e_key: str = ""
    local_admin_token: str = ""
    relay_url: str = DEFAULT_RELAY_URL
    relay_http_url: str = DEFAULT_RELAY_HTTP_URL
    public_relay_url: str = ""
    local_ui_port: int = DEFAULT_LOCAL_UI_PORT
    remote_enabled: bool = True
    tunnel_enabled: bool = False
    cloudflared_path: str = ""
    deepseek_api_key_dpapi: str | None = None
    deepseek_base_url: str = DEFAULT_DEEPSEEK_BASE_URL
    deepseek_model: str = DEFAULT_DEEPSEEK_MODEL
    workspace_dir: str = ""
    # Не сохраняется в файл:
    _stored: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @property
    def config_path(self) -> Path:
        return self.data_dir / "config.json"

    @property
    def e2e_key_bytes(self) -> bytes:
        return b64url_decode(self.e2e_key)

    @property
    def chat_path(self) -> Path:
        return self.data_dir / "chat.json"

    @property
    def audit_path(self) -> Path:
        return self.data_dir / "audit.jsonl"

    def api_key(self) -> str:
        env_key = (os.environ.get("DEEPSEEK_API_KEY") or "").strip()
        if env_key:
            return env_key
        return unprotect_api_key(self.deepseek_api_key_dpapi)

    def set_api_key(self, api_key: str) -> None:
        self.deepseek_api_key_dpapi = protect_api_key(api_key)

    def api_configured(self) -> bool:
        return bool(self.api_key())

    def to_storage_dict(self) -> dict[str, Any]:
        return {
            "version": CONFIG_VERSION,
            "device_id": self.device_id,
            "device_name": self.device_name,
            "device_token": self.device_token,
            "e2e_key": self.e2e_key,
            "local_admin_token": self.local_admin_token,
            "relay_url": self._stored.get("relay_url", DEFAULT_RELAY_URL),
            "relay_http_url": self._stored.get("relay_http_url", DEFAULT_RELAY_HTTP_URL),
            "public_relay_url": self._stored.get("public_relay_url", _default_public_relay_url()),
            "local_ui_port": self._stored.get("local_ui_port", DEFAULT_LOCAL_UI_PORT),
            "remote_enabled": self.remote_enabled,
            "tunnel_enabled": self._stored.get("tunnel_enabled", self.tunnel_enabled),
            "cloudflared_path": self._stored.get("cloudflared_path", self.cloudflared_path),
            "deepseek_api_key_dpapi": self.deepseek_api_key_dpapi,
            "deepseek_base_url": self._stored.get("deepseek_base_url", DEFAULT_DEEPSEEK_BASE_URL),
            "deepseek_model": self._stored.get("deepseek_model", DEFAULT_DEEPSEEK_MODEL),
            "workspace_dir": self.workspace_dir,
        }

    def save(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        # Сохраняем «базовые» значения, без временных env-переопределений.
        payload = self.to_storage_dict()
        # env-переопределения не должны затирать сохранённые значения
        tmp = self.config_path.with_suffix(f".json.tmp-{os.getpid()}")
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.config_path)
            try:
                os.chmod(self.config_path, 0o600)
            except OSError:
                pass
        except OSError as exc:
            raise ConfigError(f"Не удалось сохранить конфигурацию {self.config_path}: {exc}") from exc
        self._stored = payload


def _safe_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def load_config(data_dir: str | Path | None = None) -> AgentConfig:
    """Загружает config.json, создаёт отсутствующие поля и применяет env-overrides."""
    env_dir = os.environ.get("EXITY_AGENT_DATA_DIR")
    directory = Path(data_dir) if data_dir is not None else Path(env_dir) if env_dir else default_data_dir()
    directory = directory.expanduser().resolve()
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ConfigError(f"Не удалось создать каталог данных агента {directory}: {exc}") from exc

    raw: dict[str, Any] = {}
    config_file = directory / "config.json"
    needs_save = not config_file.exists()
    if config_file.exists():
        try:
            loaded = json.loads(config_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                raw = loaded
            else:
                logger.warning("config.json не является объектом — пересоздаю конфигурацию")
                needs_save = True
        except (OSError, json.JSONDecodeError) as exc:
            backup = config_file.with_name(f"config.corrupt-{int(time.time())}.json")
            try:
                os.replace(config_file, backup)
                logger.warning("config.json повреждён (%s), резервная копия: %s", exc, backup.name)
            except OSError:
                logger.warning("config.json повреждён (%s), резервную копию создать не удалось", exc)
            raw = {}
            needs_save = True

    existing_keys = set(raw.keys())

    def ensure(field_name: str, factory) -> Any:
        nonlocal needs_save
        value = raw.get(field_name)
        if value in (None, "") or not isinstance(value, type(factory())) if not callable(factory) else False:
            pass
        return value

    device_id = raw.get("device_id")
    if not isinstance(device_id, str) or len(device_id) < 8:
        device_id = str(uuid4())
        needs_save = True
    device_name = raw.get("device_name")
    if not isinstance(device_name, str) or not device_name.strip():
        device_name = socket.gethostname() or "Windows PC"
        needs_save = True
    device_token = raw.get("device_token")
    if not isinstance(device_token, str) or len(device_token) < 16:
        device_token = generate_token(32)
        needs_save = True
    e2e_key = raw.get("e2e_key")
    if not isinstance(e2e_key, str):
        e2e_key = ""
    try:
        key_ok = len(b64url_decode(e2e_key)) == 32
    except Exception:
        key_ok = False
    if not key_ok:
        e2e_key = generate_token(32)
        needs_save = True
    local_admin_token = raw.get("local_admin_token")
    if not isinstance(local_admin_token, str) or len(local_admin_token) < 16:
        local_admin_token = generate_token(32)
        needs_save = True

    relay_url = raw.get("relay_url") if isinstance(raw.get("relay_url"), str) else DEFAULT_RELAY_URL
    relay_http_url = raw.get("relay_http_url") if isinstance(raw.get("relay_http_url"), str) else _derive_http_from_ws(relay_url)
    public_relay_url = raw.get("public_relay_url") if isinstance(raw.get("public_relay_url"), str) else ""
    if not public_relay_url:
        public_relay_url = _default_public_relay_url()
        needs_save = True
    local_ui_port = _safe_int(raw.get("local_ui_port"), DEFAULT_LOCAL_UI_PORT)
    if not (1 <= local_ui_port <= 65535):
        local_ui_port = DEFAULT_LOCAL_UI_PORT
    remote_enabled = raw.get("remote_enabled")
    if not isinstance(remote_enabled, bool):
        remote_enabled = True
        needs_save = True
    tunnel_enabled = raw.get("tunnel_enabled")
    if not isinstance(tunnel_enabled, bool):
        tunnel_enabled = False
    cloudflared_path = raw.get("cloudflared_path")
    if not isinstance(cloudflared_path, str):
        cloudflared_path = ""
    api_dpapi = raw.get("deepseek_api_key_dpapi")
    if api_dpapi is not None and not isinstance(api_dpapi, str):
        api_dpapi = None
        needs_save = True
    base_url = raw.get("deepseek_base_url") if isinstance(raw.get("deepseek_base_url"), str) and raw.get("deepseek_base_url") else DEFAULT_DEEPSEEK_BASE_URL
    model = raw.get("deepseek_model") if isinstance(raw.get("deepseek_model"), str) and raw.get("deepseek_model") else DEFAULT_DEEPSEEK_MODEL
    workspace_dir = raw.get("workspace_dir")
    if not isinstance(workspace_dir, str) or not workspace_dir.strip():
        workspace_dir = str(default_workspace_dir())
        needs_save = True

    stored = {
        "version": CONFIG_VERSION,
        "device_id": device_id,
        "device_name": device_name,
        "device_token": device_token,
        "e2e_key": e2e_key,
        "local_admin_token": local_admin_token,
        "relay_url": relay_url,
        "relay_http_url": relay_http_url,
        "public_relay_url": public_relay_url,
        "local_ui_port": local_ui_port,
        "remote_enabled": remote_enabled,
        "tunnel_enabled": tunnel_enabled,
        "cloudflared_path": cloudflared_path,
        "deepseek_api_key_dpapi": api_dpapi,
        "deepseek_base_url": base_url,
        "deepseek_model": model,
        "workspace_dir": workspace_dir,
    }
    cfg = AgentConfig(
        data_dir=directory,
        device_id=device_id,
        device_name=device_name,
        device_token=device_token,
        e2e_key=e2e_key,
        local_admin_token=local_admin_token,
        relay_url=relay_url,
        relay_http_url=relay_http_url,
        public_relay_url=public_relay_url,
        local_ui_port=local_ui_port,
        remote_enabled=remote_enabled,
        tunnel_enabled=tunnel_enabled,
        cloudflared_path=cloudflared_path,
        deepseek_api_key_dpapi=api_dpapi,
        deepseek_base_url=base_url,
        deepseek_model=model,
        workspace_dir=workspace_dir,
        _stored=stored,
    )

    # Временные env-переопределения (не сохраняются в config.json).
    env_ws = (os.environ.get("EXITY_RELAY_WS_URL") or "").strip()
    env_http = (os.environ.get("EXITY_RELAY_HTTP_URL") or "").strip()
    env_public = (os.environ.get("EXITY_PUBLIC_RELAY_URL") or "").strip()
    if env_ws:
        cfg.relay_url = env_ws
        if not env_http:
            cfg.relay_http_url = _derive_http_from_ws(env_ws)
    if env_http:
        cfg.relay_http_url = env_http
    if env_public:
        cfg.public_relay_url = env_public
    env_tunnel = (os.environ.get("EXITY_TUNNEL_ENABLED") or "").strip().lower()
    if env_tunnel in ("1", "true", "yes", "on"):
        cfg.tunnel_enabled = True
    elif env_tunnel in ("0", "false", "no", "off"):
        cfg.tunnel_enabled = False
    env_cloudflared = (os.environ.get("EXITY_CLOUDFLARED_PATH") or "").strip()
    if env_cloudflared:
        cfg.cloudflared_path = env_cloudflared
    env_port = os.environ.get("EXITY_LOCAL_UI_PORT")
    if env_port:
        port = _safe_int(env_port, cfg.local_ui_port)
        if 1 <= port <= 65535:
            cfg.local_ui_port = port
    env_base = (os.environ.get("DEEPSEEK_BASE_URL") or "").strip()
    if env_base:
        cfg.deepseek_base_url = env_base
    env_model = (os.environ.get("DEEPSEEK_MODEL") or "").strip()
    if env_model:
        cfg.deepseek_model = env_model

    if needs_save or config_file.exists() is False:
        cfg.save()
    return cfg
