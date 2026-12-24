"""Конфигурация и локальные секреты Windows-агента."""
from __future__ import annotations

import base64
import ipaddress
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
from urllib.parse import urlparse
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
DEFAULT_AI_PROVIDER_ID = "deepseek"
DEFAULT_AI_PROVIDER_NAME = "DeepSeek"
MAX_AI_PROVIDERS = 20
AI_NAME_MAX_LEN = 60
AI_MODEL_MAX_LEN = 120
AI_API_KEY_MAX_LEN = 400
AI_BASE_URL_MAX_LEN = 500
DEFAULT_RELAY_PORT = 8787

# Заглушка ключа для локальных OpenAI-совместимых серверов без авторизации:
# оркестратор и DeepSeekClient требуют непустой api_key, а Ollama/LM Studio/vLLM
# без ключа игнорируют заголовок Authorization.
LOCAL_NO_KEY_PLACEHOLDER = "exity-local-no-key"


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
        logger.warning("Не удалось расшифровать сохранённый API-ключ: %s", type(exc).__name__)
        return ""


# ---------------------------------------------------------------------------
# AI-провайдеры (OpenAI-совместимые: DeepSeek, OpenAI, локальные серверы)
# ---------------------------------------------------------------------------

def _has_control_or_space(text: str) -> bool:
    return any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in text)


def normalize_ai_base_url(value: Any) -> str:
    """Проверяет и нормализует адрес API провайдера.

    Принимает URL без схемы (``192.168.1.5:11434/v1`` → ``http://192.168.1.5:11434/v1``),
    допускает IP, порт, localhost и путь (/v1, /api/v1). Убирает завершающий ``/``.
    """
    if not isinstance(value, str):
        raise ValueError("Адрес API должен быть строкой (URL или IP-адрес).")
    raw = value.strip()
    if not raw:
        raise ValueError("Укажите адрес API (URL или IP-адрес сервера).")
    if len(raw) > AI_BASE_URL_MAX_LEN:
        raise ValueError(f"Слишком длинный адрес API (максимум {AI_BASE_URL_MAX_LEN} символов).")
    if _has_control_or_space(raw):
        raise ValueError("Адрес API не должен содержать пробелы и управляющие символы.")
    candidate = raw if "://" in raw else "http://" + raw
    try:
        parsed = urlparse(candidate)
    except ValueError as exc:
        raise ValueError("Некорректный адрес API.") from exc
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError("Адрес API должен начинаться с http:// или https://.")
    if not parsed.netloc or not parsed.hostname:
        raise ValueError("Некорректный адрес API: не указан сервер.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Адрес API не должен содержать логин или пароль.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Некорректный порт в адресе API.") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("Некорректный порт в адресе API.")
    if parsed.query or parsed.fragment:
        raise ValueError("Адрес API не должен содержать параметры (?…) или якорь (#…).")
    host = (parsed.hostname or "").strip()
    if _has_control_or_space(host) or any(ch in host for ch in "/\\"):
        raise ValueError("Некорректный адрес API.")
    path = parsed.path.rstrip("/")
    return f"{scheme}://{parsed.netloc}{path}"


def validate_ai_name(value: Any, *, base_url: str, model: str) -> str:
    """Проверяет отображаемое имя провайдера; пустое имя заменяется на host/модель."""
    try:
        default = (urlparse(base_url).hostname or "").strip()
    except ValueError:
        default = ""
    default = (default or model or "AI")[:AI_NAME_MAX_LEN]
    if value is None:
        return default
    if not isinstance(value, str):
        raise ValueError("Название провайдера должно быть строкой.")
    name = value.strip()
    if not name:
        return default
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise ValueError("Название провайдера содержит недопустимые символы.")
    if len(name) > AI_NAME_MAX_LEN:
        raise ValueError(f"Название провайдера слишком длинное (максимум {AI_NAME_MAX_LEN} символов).")
    return name


def validate_ai_model(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("Укажите имя модели.")
    model = value.strip()
    if not model:
        raise ValueError("Укажите имя модели (например, deepseek-chat или gpt-4o-mini).")
    if _has_control_or_space(model):
        raise ValueError("Имя модели не должно содержать пробелы и управляющие символы.")
    if len(model) > AI_MODEL_MAX_LEN:
        raise ValueError(f"Имя модели слишком длинное (максимум {AI_MODEL_MAX_LEN} символов).")
    return model


def validate_ai_api_key(value: Any) -> str | None:
    """Пустая строка/None → None (локальный сервер может работать без ключа)."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("API-ключ должен быть строкой.")
    key = value.strip()
    if not key:
        return None
    if _has_control_or_space(key):
        raise ValueError("Некорректный формат API-ключа (пробелы или управляющие символы).")
    if len(key) > AI_API_KEY_MAX_LEN:
        raise ValueError(f"API-ключ слишком длинный (максимум {AI_API_KEY_MAX_LEN} символов).")
    return key


def is_local_ai_base_url(base_url: Any) -> bool:
    """True для localhost / приватных IP (Ollama, LM Studio, vLLM в локальной сети)."""
    try:
        host = (urlparse(str(base_url or "").strip()).hostname or "").lower()
    except ValueError:
        return False
    if not host:
        return False
    if host in ("localhost", "::1", "0.0.0.0") or host.endswith(".localhost") or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return bool(ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_unspecified)


def make_default_ai_provider(
    *,
    base_url: str = DEFAULT_DEEPSEEK_BASE_URL,
    model: str = DEFAULT_DEEPSEEK_MODEL,
    api_key_dpapi: str | None = None,
) -> dict[str, Any]:
    return {
        "id": DEFAULT_AI_PROVIDER_ID,
        "name": DEFAULT_AI_PROVIDER_NAME,
        "base_url": base_url,
        "model": model,
        "api_key_dpapi": api_key_dpapi or None,
    }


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
    ai_providers: list[dict[str, Any]] = field(default_factory=lambda: [make_default_ai_provider()])
    ai_active_provider_id: str = DEFAULT_AI_PROVIDER_ID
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

    # ---- AI-провайдеры -------------------------------------------------
    def active_provider(self) -> dict[str, Any] | None:
        for provider in self.ai_providers:
            if provider.get("id") == self.ai_active_provider_id:
                return provider
        return self.ai_providers[0] if self.ai_providers else None

    def active_provider_id(self) -> str:
        provider = self.active_provider()
        return str(provider.get("id") or "") if provider else ""

    def get_provider(self, provider_id: Any) -> dict[str, Any] | None:
        pid = provider_id.strip() if isinstance(provider_id, str) else ""
        if not pid:
            return None
        for provider in self.ai_providers:
            if provider.get("id") == pid:
                return provider
        return None

    def _require_provider(self, provider_id: Any) -> dict[str, Any]:
        provider = self.get_provider(provider_id)
        if provider is None:
            raise ValueError("AI-провайдер не найден.")
        return provider

    def _provider_key(self, provider: dict[str, Any] | None) -> str:
        if provider is None:
            return ""
        # DEEPSEEK_API_KEY — временное env-переопределение только для встроенного DeepSeek.
        if provider.get("id") == DEFAULT_AI_PROVIDER_ID:
            env_key = (os.environ.get("DEEPSEEK_API_KEY") or "").strip()
            if env_key:
                return env_key
        stored = provider.get("api_key_dpapi")
        return unprotect_api_key(stored if isinstance(stored, str) else None)

    def provider_api_key(self, provider: dict[str, Any] | None) -> str:
        return self._provider_key(provider)

    def provider_has_key(self, provider: dict[str, Any] | None) -> bool:
        return bool(self._provider_key(provider))

    def provider_configured(self, provider: dict[str, Any] | None) -> bool:
        if not provider:
            return False
        base_url = str(provider.get("base_url") or "").strip()
        if provider.get("id") == DEFAULT_AI_PROVIDER_ID:
            env_base = (os.environ.get("DEEPSEEK_BASE_URL") or "").strip()
            if env_base:
                base_url = env_base
        model = str(provider.get("model") or "").strip()
        if not base_url or not model:
            return False
        if self._provider_key(provider):
            return True
        # Локальный сервер (Ollama/LM Studio/vLLM) может работать без ключа.
        return is_local_ai_base_url(base_url)

    def api_key(self) -> str:
        return self._provider_key(self.active_provider())

    def set_api_key(self, api_key: str) -> None:
        provider = self.active_provider()
        if provider is None:
            return
        provider["api_key_dpapi"] = protect_api_key(api_key)

    def api_configured(self) -> bool:
        return self.provider_configured(self.active_provider())

    # Обратная совместимость: старые свойства deepseek_* отражают активного провайдера.
    @property
    def deepseek_api_key_dpapi(self) -> str | None:
        provider = self.active_provider()
        if provider is None:
            return None
        value = provider.get("api_key_dpapi")
        return value if isinstance(value, str) and value else None

    @deepseek_api_key_dpapi.setter
    def deepseek_api_key_dpapi(self, value: str | None) -> None:
        provider = self.active_provider()
        if provider is None:
            return
        provider["api_key_dpapi"] = value if isinstance(value, str) and value else None

    @property
    def deepseek_base_url(self) -> str:
        provider = self.active_provider()
        base = str(provider.get("base_url") or DEFAULT_DEEPSEEK_BASE_URL) if provider else DEFAULT_DEEPSEEK_BASE_URL
        if provider is not None and provider.get("id") == DEFAULT_AI_PROVIDER_ID:
            env_base = (os.environ.get("DEEPSEEK_BASE_URL") or "").strip()
            if env_base:
                return env_base.rstrip("/")
        return base

    @deepseek_base_url.setter
    def deepseek_base_url(self, value: str) -> None:
        provider = self.active_provider()
        if provider is None:
            return
        try:
            provider["base_url"] = normalize_ai_base_url(value)
        except ValueError:
            provider["base_url"] = str(value or "").strip().rstrip("/")

    @property
    def deepseek_model(self) -> str:
        provider = self.active_provider()
        model = str(provider.get("model") or DEFAULT_DEEPSEEK_MODEL) if provider else DEFAULT_DEEPSEEK_MODEL
        if provider is not None and provider.get("id") == DEFAULT_AI_PROVIDER_ID:
            env_model = (os.environ.get("DEEPSEEK_MODEL") or "").strip()
            if env_model:
                return env_model
        return model

    @deepseek_model.setter
    def deepseek_model(self, value: str) -> None:
        provider = self.active_provider()
        if provider is None:
            return
        provider["model"] = str(value or "").strip()

    # ---- Управление провайдерами ---------------------------------------
    def _new_provider_id(self) -> str:
        existing = {str(p.get("id") or "") for p in self.ai_providers}
        for _ in range(10):
            candidate = uuid4().hex[:12]
            if candidate not in existing and candidate != DEFAULT_AI_PROVIDER_ID:
                return candidate
        raise ValueError("Не удалось создать идентификатор AI-провайдера.")

    def add_provider(
        self,
        *,
        base_url: Any,
        model: Any,
        name: Any = None,
        api_key: Any = None,
        activate: bool = False,
    ) -> dict[str, Any]:
        if len(self.ai_providers) >= MAX_AI_PROVIDERS:
            raise ValueError(
                f"Достигнут лимит AI-провайдеров ({MAX_AI_PROVIDERS}). Удалите ненужный провайдер."
            )
        clean_base = normalize_ai_base_url(base_url)
        clean_model = validate_ai_model(model)
        clean_name = validate_ai_name(name, base_url=clean_base, model=clean_model)
        clean_key = validate_ai_api_key(api_key)
        dpapi = protect_api_key(clean_key) if clean_key else None
        provider = {
            "id": self._new_provider_id(),
            "name": clean_name,
            "base_url": clean_base,
            "model": clean_model,
            "api_key_dpapi": dpapi,
        }
        self.ai_providers.append(provider)
        if activate or not self.ai_active_provider_id or self.get_provider(self.ai_active_provider_id) is None:
            self.ai_active_provider_id = provider["id"]
        return provider

    def update_provider(
        self,
        provider_id: Any,
        *,
        name: Any = None,
        base_url: Any = None,
        model: Any = None,
        api_key: Any = None,
        clear_api_key: bool = False,
    ) -> dict[str, Any]:
        provider = self._require_provider(provider_id)
        clean_base = (
            normalize_ai_base_url(base_url)
            if base_url is not None
            else str(provider.get("base_url") or DEFAULT_DEEPSEEK_BASE_URL)
        )
        clean_model = (
            validate_ai_model(model)
            if model is not None
            else str(provider.get("model") or DEFAULT_DEEPSEEK_MODEL)
        )
        clean_name = validate_ai_name(
            name if name is not None else provider.get("name"),
            base_url=clean_base,
            model=clean_model,
        )
        provided_key = validate_ai_api_key(api_key) if api_key is not None else None
        if clear_api_key and provided_key:
            raise ValueError("Нельзя одновременно задать новый API-ключ и очистить сохранённый.")
        new_dpapi = provider.get("api_key_dpapi")
        if clear_api_key:
            new_dpapi = None
        elif provided_key:
            new_dpapi = protect_api_key(provided_key)
        # Пустой/отсутствующий api_key — оставить сохранённый ключ.
        provider.update({
            "name": clean_name,
            "base_url": clean_base,
            "model": clean_model,
            "api_key_dpapi": new_dpapi if isinstance(new_dpapi, str) and new_dpapi else None,
        })
        return provider

    def delete_provider(self, provider_id: Any) -> str:
        provider = self._require_provider(provider_id)
        if len(self.ai_providers) <= 1:
            raise ValueError("Нельзя удалить единственного AI-провайдера.")
        pid = str(provider["id"])
        self.ai_providers = [p for p in self.ai_providers if p is not provider]
        if self.ai_active_provider_id == pid:
            self.ai_active_provider_id = str(self.ai_providers[0]["id"])
        return pid

    def set_active_provider(self, provider_id: Any) -> dict[str, Any]:
        provider = self._require_provider(provider_id)
        self.ai_active_provider_id = str(provider["id"])
        return provider

    def public_provider(self, provider: dict[str, Any]) -> dict[str, Any]:
        pid = str(provider.get("id") or "")
        base_url = str(provider.get("base_url") or "")
        return {
            "id": pid,
            "name": str(provider.get("name") or ""),
            "baseUrl": base_url,
            "model": str(provider.get("model") or ""),
            "hasKey": self.provider_has_key(provider),
            "active": pid == self.active_provider_id(),
            "configured": self.provider_configured(provider),
            "local": is_local_ai_base_url(base_url),
        }

    def public_providers(self) -> list[dict[str, Any]]:
        return [self.public_provider(provider) for provider in self.ai_providers]

    def _storage_providers(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for provider in self.ai_providers:
            dpapi = provider.get("api_key_dpapi")
            result.append({
                "id": str(provider.get("id") or ""),
                "name": str(provider.get("name") or ""),
                "base_url": str(provider.get("base_url") or ""),
                "model": str(provider.get("model") or ""),
                "api_key_dpapi": dpapi if isinstance(dpapi, str) and dpapi else None,
            })
        return result

    def to_storage_dict(self) -> dict[str, Any]:
        providers = self._storage_providers()
        active_id = self.active_provider_id() or DEFAULT_AI_PROVIDER_ID
        legacy = next((p for p in providers if p["id"] == active_id), None)
        if legacy is None and providers:
            legacy = providers[0]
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
            "ai_providers": providers,
            "ai_active_provider_id": active_id,
            # Устаревшие поля (для старых версий/совместимости) отражают активного провайдера.
            "deepseek_api_key_dpapi": legacy["api_key_dpapi"] if legacy else None,
            "deepseek_base_url": legacy["base_url"] if legacy else DEFAULT_DEEPSEEK_BASE_URL,
            "deepseek_model": legacy["model"] if legacy else DEFAULT_DEEPSEEK_MODEL,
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
    legacy_api_dpapi = raw.get("deepseek_api_key_dpapi")
    if legacy_api_dpapi is not None and not isinstance(legacy_api_dpapi, str):
        legacy_api_dpapi = None
    legacy_base_url = raw.get("deepseek_base_url") if isinstance(raw.get("deepseek_base_url"), str) and raw.get("deepseek_base_url") else DEFAULT_DEEPSEEK_BASE_URL
    legacy_model = raw.get("deepseek_model") if isinstance(raw.get("deepseek_model"), str) and raw.get("deepseek_model") else DEFAULT_DEEPSEEK_MODEL
    try:
        legacy_base_url = normalize_ai_base_url(legacy_base_url)
    except ValueError:
        legacy_base_url = DEFAULT_DEEPSEEK_BASE_URL
    try:
        legacy_model = validate_ai_model(legacy_model)
    except ValueError:
        legacy_model = DEFAULT_DEEPSEEK_MODEL
    # Список AI-провайдеров; в старых конфигурациях его нет — мигрируем deepseek_* поля.
    raw_providers = raw.get("ai_providers")
    providers: list[dict[str, Any]] = []
    if isinstance(raw_providers, list) and raw_providers:
        seen_ids: set[str] = set()
        providers_changed = False
        for index, entry in enumerate(raw_providers):
            if len(providers) >= MAX_AI_PROVIDERS:
                providers_changed = True
                break
            if not isinstance(entry, dict):
                providers_changed = True
                continue
            try:
                p_base = normalize_ai_base_url(entry.get("base_url"))
            except ValueError:
                providers_changed = True
                continue
            try:
                p_model = validate_ai_model(entry.get("model"))
            except ValueError:
                p_model = DEFAULT_DEEPSEEK_MODEL
                providers_changed = True
            try:
                p_name = validate_ai_name(entry.get("name"), base_url=p_base, model=p_model)
            except ValueError:
                p_name = validate_ai_name(None, base_url=p_base, model=p_model)
                providers_changed = True
            p_id = entry.get("id")
            if (
                not isinstance(p_id, str)
                or not p_id.strip()
                or p_id.strip() in seen_ids
                or _has_control_or_space(p_id.strip())
            ):
                p_id = f"p{index}-{uuid4().hex[:10]}"
                providers_changed = True
            p_id = p_id.strip()
            p_key = entry.get("api_key_dpapi")
            if not isinstance(p_key, str) or not p_key:
                p_key = None
            seen_ids.add(p_id)
            providers.append({
                "id": p_id,
                "name": p_name,
                "base_url": p_base,
                "model": p_model,
                "api_key_dpapi": p_key,
            })
        if providers_changed:
            needs_save = True
        if not providers:
            providers = [make_default_ai_provider(
                base_url=legacy_base_url, model=legacy_model, api_key_dpapi=legacy_api_dpapi,
            )]
            needs_save = True
    else:
        # Миграция старой конфигурации: deepseek_* → встроенный провайдер DeepSeek.
        providers = [make_default_ai_provider(
            base_url=legacy_base_url, model=legacy_model, api_key_dpapi=legacy_api_dpapi,
        )]
        needs_save = True

    provider_ids = {p["id"] for p in providers}
    active_id = raw.get("ai_active_provider_id")
    if not isinstance(active_id, str) or active_id.strip() not in provider_ids:
        active_id = DEFAULT_AI_PROVIDER_ID if DEFAULT_AI_PROVIDER_ID in provider_ids else providers[0]["id"]
        needs_save = True
    else:
        active_id = active_id.strip()
    active_provider = next((p for p in providers if p["id"] == active_id), providers[0])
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
        "ai_providers": [dict(p) for p in providers],
        "ai_active_provider_id": active_id,
        "deepseek_api_key_dpapi": active_provider.get("api_key_dpapi"),
        "deepseek_base_url": active_provider["base_url"],
        "deepseek_model": active_provider["model"],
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
        ai_providers=providers,
        ai_active_provider_id=active_id,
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
    # DEEPSEEK_BASE_URL / DEEPSEEK_MODEL / DEEPSEEK_API_KEY применяются лениво
    # в свойствах deepseek_* / api_key() и не сохраняются в config.json.

    if needs_save or config_file.exists() is False:
        cfg.save()
    return cfg
