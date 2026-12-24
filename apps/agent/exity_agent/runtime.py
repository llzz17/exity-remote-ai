"""Ядро агента: связывает relay, E2E, экран, ввод, файлы, AI и локальную панель."""
from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import math
import os
import platform
import threading
import time
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import urlparse

import httpx

from .approval import ApprovalManager
from .config import (
    LOCAL_NO_KEY_PLACEHOLDER,
    AgentConfig,
    ConfigError,
    detect_lan_ip,
    normalize_ai_base_url,
    validate_ai_api_key,
    validate_ai_model,
)
from .crypto import (
    CryptoError,
    build_pairing_url,
    decrypt_json,
    encrypt_frame,
    encrypt_json,
    generate_pairing,
)
from .errors import ActionError, PairingError
from .files import FileManager, FileManagerError
from .relay_client import RelayClient, RelayError

logger = logging.getLogger("exity.runtime")

try:  # версия пакета
    from . import __version__ as AGENT_VERSION
except Exception:  # pragma: no cover
    AGENT_VERSION = "1.0.0"

AI_PROBE_TIMEOUT = 10.0
AI_PROBE_MODELS_LIMIT = 10


def _new_async_http_client(timeout: float) -> httpx.AsyncClient:
    """Фабрика HTTP-клиента для проверки подключения AI-провайдера (подменяется в тестах)."""
    return httpx.AsyncClient(timeout=timeout)


async def probe_ai_models(base_url: str, api_key: str = "", *, timeout: float = AI_PROBE_TIMEOUT) -> dict[str, Any]:
    """Проверка подключения к OpenAI-совместимому серверу: GET {base_url}/models.

    Ключ никогда не попадает в текст ошибки и не логируется.
    """
    url = str(base_url or "").rstrip("/") + "/models"
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    try:
        async with _new_async_http_client(timeout) as client:
            response = await client.get(url, headers=headers)
            status = response.status_code
            body = response.content
    except httpx.TimeoutException:
        return {"ok": False, "error": "Сервер не ответил вовремя (таймаут 10 с). Проверьте адрес и доступность сервера."}
    except httpx.HTTPError as exc:
        return {"ok": False, "error": f"Не удалось подключиться к серверу ({type(exc).__name__}). Проверьте адрес API и сеть."}
    except Exception as exc:  # noqa: BLE001
        logger.warning("Ошибка проверки AI-провайдера: %s", type(exc).__name__)
        return {"ok": False, "error": "Не удалось выполнить проверку подключения."}
    if status in (401, 403):
        return {"ok": False, "error": f"Сервер отклонил API-ключ (HTTP {status}). Проверьте ключ."}
    if status == 404:
        return {"ok": False, "error": "Эндпоинт /models не найден (HTTP 404). Проверьте адрес API — обычно он заканчивается на /v1."}
    if status == 405:
        return {"ok": False, "error": "Сервер не поддерживает GET /models (HTTP 405)."}
    if status < 200 or status >= 300:
        return {"ok": False, "error": f"Сервер API ответил ошибкой (HTTP {status})."}
    try:
        data = json.loads(body.decode("utf-8", "replace")) if body else None
    except (ValueError, TypeError, UnicodeDecodeError):
        data = None
    if data is None:
        return {"ok": False, "error": "Сервер ответил, но это не JSON OpenAI-совместимого API. Проверьте адрес."}
    models: list[str] = []
    if isinstance(data, dict):
        raw_items = data.get("data")
        if isinstance(raw_items, list):
            for item in raw_items:
                if isinstance(item, dict) and isinstance(item.get("id"), str):
                    models.append(item["id"])
                elif isinstance(item, str):
                    models.append(item)
        elif isinstance(data.get("models"), list):
            for item in data["models"]:
                if isinstance(item, dict):
                    name = item.get("id") or item.get("name") or item.get("model")
                    if isinstance(name, str):
                        models.append(name)
    elif isinstance(data, list):
        for item in data:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                models.append(item["id"])
    return {"ok": True, "models": models[:AI_PROBE_MODELS_LIMIT]}

MIN_STREAM_QUALITY = 40
MAX_STREAM_QUALITY = 85
# 60 — только для обратной совместимости со старыми клиентами (LAN-профиль
# >30 fps). Новый целевой профиль — стабильные 30 fps (LAN и туннель):
# для запросов <= 30 эффективный FPS не меняется и всегда равен 30.
MAX_STREAM_FPS = 60.0
# Лестница эффективного FPS для адаптации LAN-профиля (старые клиенты >30 fps):
# вниз по ступеням при плохом канале, вверх — к запрошенному значению. Ниже
# 30 FPS не опускаемся (24/15 убраны), а для «лёгких» запросов (<= 30 — туннель
# и новый LAN-профиль) FPS вообще не адаптируется: см. STREAM_LIGHT_PROFILE_MAX_FPS.
STREAM_FPS_LADDER = (60.0, 50.0, 40.0, 30.0)
STREAM_MIN_EFFECTIVE_FPS = 30.0
STREAM_LIGHT_PROFILE_MAX_FPS = 30.0
STREAM_QUALITY_DOWN_STEP = 5
STREAM_QUALITY_UP_STEP = 3
# Адаптивное разрешение: после пола качества (и пола FPS для LAN) снижаем
# масштаб кадра, чтобы поднять фактический FPS на медленном канале.
STREAM_RESOLUTION_SCALES = (1.0, 0.75, 0.6, 0.45)
STREAM_MIN_EFFECTIVE_WIDTH = 480
STREAM_MIN_EFFECTIVE_HEIGHT = 270
# «Плохо» — приём ниже 85% от эффективной цели: для 30 fps это <25.5
# (24 fps — уже плохо: качество/разрешение снижаются, пока не станет стабильно
# ~30), для 60 fps (старые клиенты) — <51.
STREAM_FPS_BAD_RATIO = 0.85
# «Хорошо» — не ниже 90% от цели: для 30 fps это >=27, для 60 fps >=54.
# Между 0.85 и 0.9 — нейтральная зона гистерезиса (25.5–27 при 30 fps):
# на ровных 30 fps настройки не дёргаются. RTT туннеля ~250 мс — норма,
# поэтому порог мягкий (800 мс): на туннеле качество/разрешение восстанавливаются.
STREAM_FPS_GOOD_RATIO = 0.9
STREAM_RTT_GOOD_MS = 800.0
# Экстремальный RTT (авария канала/буфер) режет только вместе с просевшим
# приёмом ниже 90% — самостоятельным основанием RTT не является.
STREAM_RTT_EXTREME_RECV_RATIO = 0.9
# RTT сам по себе (даже джиттер туннеля 250–350 мс) не причина снижения;
# учитываем только совсем экстремальный RTT и только вместе с просевшим recv.
STREAM_RTT_EXTREME_MS = 1200.0
STREAM_BAD_STREAK_TO_DOWNGRADE = 2
STREAM_GOOD_STREAK_TO_UPGRADE = 4
# Минимальный интервал между любыми изменениями настроек потока (против качелей).
STREAM_DOWNGRADE_MIN_INTERVAL = 2.5
STREAM_UPGRADE_MIN_INTERVAL = 3.0
# Восстановление — только после непрерывно хороших фидбэков не менее 4 с.
STREAM_RECOVERY_STABLE_SECONDS = 4.0
STREAM_STALL_SECONDS = 3.0
STREAM_RESTART_COOLDOWN_SECONDS = 3.0
STREAM_WATCHDOG_INTERVAL_SECONDS = 1.0
# Ack-window flow control (новые клиенты: stream_start{ackFlow:true} +
# stream_ack{n}): в «полёте» не больше N кадров, чтобы не раздувать буферы
# relay/туннеля (иначе RTT растёт до десятков секунд, а FPS падает до 4–7).
STREAM_ACK_DEFAULT_RTT_MS = 250.0
STREAM_ACK_RTT_MIN_MS = 20.0
# Верхняя граница RTT в формуле окна. Берём 500 мс, чтобы при туннельном
# джиттере 300–500 мс окно не ограничивало 30 fps (при 250 мс — те же 10
# кадров, при 500 мс — 17, но >600 мс окно всё равно сжимается до ≤4).
STREAM_ACK_RTT_MAX_MS = 500.0
STREAM_ACK_WINDOW_MIN = 2
STREAM_ACK_WINDOW_MAX = 24
STREAM_ACK_HIGH_RTT_MS = 600.0
STREAM_ACK_HIGH_RTT_WINDOW = 4
STREAM_ACK_EXTREME_RTT_MS = 1500.0
STREAM_ACK_EXTREME_RTT_WINDOW = 2
STREAM_ACK_STALL_SECONDS = 3.0
STREAM_ACK_WAIT_SECONDS = 0.2
FILE_TASKS_LIMIT = 64

_LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1", "[::1]")


def _is_loopback_url(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return host in _LOOPBACK_HOSTS


def _as_int(value: Any, default: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    if isinstance(value, bool):
        return default
    return max(low, min(high, number))


def _as_float(value: Any, default: float, low: float, high: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if isinstance(value, bool) or number != number or number in (float("inf"), float("-inf")):
        return default
    return max(low, min(high, number))


def _feedback_number(value: Any) -> float | None:
    """Неотрицательное число из stream_feedback (recvFps / rttMs), иначе None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return max(0.0, number)


def _next_lower_fps(current: float, requested: float) -> float:
    """Следующая нижняя ступень FPS (не ниже min(requested, 15))."""
    floor = min(float(requested), STREAM_MIN_EFFECTIVE_FPS)
    candidates = [rung for rung in STREAM_FPS_LADDER if floor <= rung < current - 1e-6]
    if candidates:
        return float(max(candidates))
    if current > floor + 1e-6:
        return float(max(floor, current - 5.0))
    return float(current)


def _next_higher_fps(current: float, requested: float) -> float:
    """Следующая верхняя ступень FPS (не выше запрошенного значения)."""
    candidates = [rung for rung in STREAM_FPS_LADDER if current + 1e-6 < rung <= requested + 1e-6]
    if candidates:
        return float(min(candidates))
    if current + 1e-6 < requested:
        return float(requested)
    return float(current)


def _next_lower_scale(current: float) -> float | None:
    """Следующий меньший масштаб разрешения из STREAM_RESOLUTION_SCALES."""
    for scale in STREAM_RESOLUTION_SCALES:
        if scale < current - 1e-9:
            return float(scale)
    return None


def _next_higher_scale(current: float) -> float | None:
    """Следующий больший масштаб разрешения (в сторону 1.0)."""
    for scale in reversed(STREAM_RESOLUTION_SCALES):
        if scale > current + 1e-9:
            return float(scale)
    return None


def _scaled_dimension(requested: int, scale: float, minimum: int) -> int:
    """Эффективный размер = чётное round(requested * scale), не ниже minimum и
    не больше запрошенного (если запрошенное меньше минимума — не увеличиваем;
    если запрошенное нечётное — берём ближайшее чётное ≤ запрошенного)."""
    requested = int(requested)
    limit = max(2, requested if requested % 2 == 0 else requested - 1)
    scaled = int(round(requested * float(scale) / 2.0)) * 2
    return int(min(limit, max(int(minimum), scaled)))


class AuditLog:
    """Журнал действий агента (JSON Lines), только для владельца."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def append(self, kind: str, summary: str, meta: dict[str, Any] | None = None) -> None:
        entry: dict[str, Any] = {"ts": int(time.time() * 1000), "kind": str(kind)[:40], "summary": str(summary)[:500]}
        if meta:
            safe_meta: dict[str, Any] = {}
            for key, value in list(meta.items())[:12]:
                if isinstance(value, (str, int, float, bool)) or value is None:
                    safe_meta[str(key)[:40]] = value[:300] if isinstance(value, str) else value
            if safe_meta:
                entry["meta"] = safe_meta
        line = json.dumps(entry, ensure_ascii=False) + "\n"
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.path, "a", encoding="utf-8") as fh:
                    fh.write(line)
        except OSError as exc:
            logger.warning("Не удалось записать аудит: %s", exc)

    def tail(self, limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, min(200, int(limit)))
        try:
            with self._lock:
                if not self.path.exists():
                    return []
                with open(self.path, "r", encoding="utf-8", errors="replace") as fh:
                    lines = fh.readlines()
        except OSError as exc:
            logger.warning("Не удалось прочитать аудит: %s", exc)
            return []
        result: list[dict[str, Any]] = []
        for line in reversed(lines):
            if len(result) >= limit:
                break
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(entry, dict):
                result.append(entry)
        return result


class AgentRuntime:
    """Среда выполнения агента. Компоненты можно подменять в тестах."""

    def __init__(
        self,
        config: AgentConfig,
        *,
        capture: Any | None = None,
        inputs: Any | None = None,
        file_manager: FileManager | None = None,
        tools: Any | None = None,
        orchestrator: Any | None = None,
        relay: RelayClient | None = None,
        executor: Any | None = None,
        stream_start: Any | None = None,
        ai_client_factory: Any | None = None,
    ) -> None:
        self.config = config
        self.loop: asyncio.AbstractEventLoop | None = None
        self._key = config.e2e_key_bytes
        self._stopping = False
        self._phones_online = 0
        self._relay_connected = False
        self.audit = AuditLog(config.audit_path)

        if capture is None:
            from .capture import ScreenCapture
            capture = ScreenCapture(on_frame=self._on_frame_thread, on_error=self._on_capture_error)
        self.capture = capture
        if inputs is None:
            from .input_controller import InputController
            inputs = InputController()
        self.inputs = inputs
        self.files = file_manager or FileManager(config.data_dir, config.workspace_dir)
        if tools is None:
            from .system_tools import SystemTools
            tools = SystemTools(config.data_dir / "screenshots")
        self.tools = tools

        self.relay = relay or RelayClient(
            config,
            on_message=self._handle_relay_message,
            on_state=self._on_relay_state,
        )

        self.approvals = ApprovalManager(
            self._send_encrypted,
            timeout_seconds=120.0,
            is_available=self._approval_available,
            audit=self.audit.append,
        )

        self._active_ai_request_id: str | None = None
        self._executor = executor
        if orchestrator is None:
            from .orchestrator import AIOrchestrator
            from .tool_executor import ToolExecutor
            if self._executor is None:
                self._executor = ToolExecutor(
                    self.tools,
                    str(self.files.workspace_dir),
                    str(config.data_dir),
                    self._request_tool_approval,
                    workspace_provider=lambda: str(self.files.workspace_dir),
                    data_dir_provider=lambda: str(config.data_dir),
                )
            orchestrator = AIOrchestrator(
                data_dir=config.data_dir,
                emit=self._ai_emit,
                request_approval=self._ai_request_approval,
                tools=self.tools,
                get_settings=self._ai_settings,
                client_factory=ai_client_factory,
            )
        self.orchestrator = orchestrator

        # Stream state
        self._stream_active = False
        self._stream_settings: Any | None = None
        # Запрошенные клиентом значения (потолок для адаптации) и эффективные
        # (то, что реально применяется к захвату).
        self._requested_fps = 14.0
        self._effective_fps = 14.0
        self._requested_quality = 58
        self._effective_quality = 58
        self._requested_width = 960
        self._requested_height = 540
        self._resolution_scale = 1.0
        self._base_quality = 58  # совместимость: база = запрошенное качество
        self._current_quality = 58  # совместимость: текущее эффективное качество
        self._bad_streak = 0
        self._good_streak = 0
        self._good_since = 0.0  # monotonic: начало текущей серии «хороших» фидбэков
        self._last_adapt_change = 0.0
        self._last_frame_ts = 0.0
        self._stream_started_ts = 0.0
        self._last_stream_restart = 0.0
        self._latest_frame: tuple[dict[str, Any], bytes] | None = None
        self._frame_event = asyncio.Event()
        self._frame_sender_task: asyncio.Task[None] | None = None
        self._stream_watchdog_task: asyncio.Task[None] | None = None
        self._stream_lock = asyncio.Lock()
        # Ack-window flow control (только если клиент прислал ackFlow: true).
        self._ack_flow = False
        self._frames_sent = 0
        self._frames_acked = 0
        self._ack_event = asyncio.Event()
        self._ack_last_rx = 0.0  # monotonic: последний валидный stream_ack (или старт потока)
        self._last_feedback_rtt_ms: float | None = None
        self._pairing: dict[str, Any] | None = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self.tunnel: Any | None = None
        self._tunnel_error: str | None = None
        self._last_tunnel_report: tuple[str, str | None] | None = None

    # =====================================================================
    # Управление жизненным циклом
    # =====================================================================
    async def start(self) -> None:
        self.loop = asyncio.get_running_loop()
        self._stopping = False
        self._frame_sender_task = asyncio.create_task(self._frame_sender_loop(), name="exity-frame-sender")
        self._stream_watchdog_task = asyncio.create_task(self._stream_watchdog_loop(), name="exity-stream-watchdog")
        self.relay.start()
        await self._start_tunnel()

    async def _start_tunnel(self) -> None:
        """Запустить Cloudflare Quick Tunnel, если он включён в конфигурации."""
        if not self.config.tunnel_enabled:
            return
        from .tunnel import CloudflaredTunnel, find_cloudflared

        roots = [Path.cwd(), Path(__file__).resolve().parents[3], Path(self.config.data_dir)]
        binary = find_cloudflared(self.config.cloudflared_path or None, roots=roots)
        if binary is None:
            self._tunnel_error = (
                "cloudflared не найден (ожидается bin\\cloudflared.exe). "
                "QR-код будет использовать локальный адрес."
            )
            logger.warning(self._tunnel_error)
            self.audit.append("tunnel_error", "Не найден cloudflared", {})
            self._last_tunnel_report = ("error", self._tunnel_error)
            return
        target = (self.config.relay_http_url or "http://127.0.0.1:8787").rstrip("/")
        tunnel = CloudflaredTunnel(
            target,
            binary=binary,
            log_path=self.config.data_dir / "logs" / "cloudflared.log",
            on_change=self._on_tunnel_status,
            startup_timeout=45.0,
        )
        self.tunnel = tunnel
        await tunnel.start()

    def _on_tunnel_status(self, status: Any) -> None:
        report = (str(status.state), status.url or status.error)
        if report == self._last_tunnel_report:
            return
        self._last_tunnel_report = report
        if status.state == "running" and status.url:
            logger.info("Публичный туннель Cloudflare запущен: %s", status.url)
            try:
                self.audit.append("tunnel_started", "Публичный туннель Cloudflare запущен", {"url": status.url})
            except Exception:
                logger.exception("Не удалось записать событие аудита туннеля")
            if self.loop is not None:
                try:
                    self._spawn(self._broadcast_status())
                except Exception:
                    pass
        elif status.state == "error":
            logger.warning("Туннель Cloudflare: %s", status.error or "неизвестная ошибка")
            try:
                self.audit.append("tunnel_error", "Ошибка публичного туннеля Cloudflare", {"error": status.error or ""})
            except Exception:
                logger.exception("Не удалось записать событие аудита туннеля")

    def tunnel_info(self) -> dict[str, Any]:
        if not self.config.tunnel_enabled:
            return {"enabled": False, "state": "disabled", "url": None, "error": None}
        if self.tunnel is not None:
            status = self.tunnel.status
            return {
                "enabled": True,
                "state": status.state,
                "url": status.url,
                "error": status.error,
            }
        return {
            "enabled": True,
            "state": "error",
            "url": None,
            "error": self._tunnel_error or "Туннель ещё не запущен",
        }

    def _lan_relay_http_url(self) -> str:
        """HTTP-адрес relay в локальной сети (для QR, когда туннель не работает).

        Если настроенный relay_http_url сам указывает на localhost, подменяем
        хост на реальный LAN-IP этого компьютера: телефон не сможет открыть
        127.0.0.1 (это будет сам телефон).
        """
        raw = (self.config.relay_http_url or "").strip() or "http://127.0.0.1:8787"
        parsed = urlparse(raw)
        host = (parsed.hostname or "").lower()
        port = parsed.port or 8787
        if parsed.scheme in ("http", "https") and host and host not in _LOOPBACK_HOSTS:
            return raw.rstrip("/")
        lan_ip = detect_lan_ip()
        if not lan_ip or lan_ip.startswith("127.") or lan_ip == "0.0.0.0":
            return ""
        return f"http://{lan_ip}:{port}"

    def effective_public_url(self) -> str:
        info = self.tunnel_info()
        if info["state"] == "running" and info.get("url"):
            return str(info["url"]).rstrip("/")
        public = (self.config.public_relay_url or "").strip().rstrip("/")
        if public and not _is_loopback_url(public):
            return public
        return self._lan_relay_http_url() or public

    async def stop(self) -> None:
        if self._stopping:
            return
        self._stopping = True
        try:
            await self._stop_stream(notify=False)
        except Exception:
            logger.exception("Ошибка остановки потока экрана")
        self.approvals.deny_all("shutdown")
        if self.tunnel is not None:
            try:
                await self.tunnel.stop()
            except Exception:
                logger.exception("Ошибка остановки туннеля Cloudflare")
            self.tunnel = None
        try:
            await self.orchestrator.aclose()
        except Exception:
            logger.exception("Ошибка остановки AI-оркестратора")
        sender = self._frame_sender_task
        self._frame_sender_task = None
        if sender is not None and not sender.done():
            sender.cancel()
            try:
                await sender
            except (asyncio.CancelledError, Exception):
                pass
        watchdog = self._stream_watchdog_task
        self._stream_watchdog_task = None
        if watchdog is not None and not watchdog.done():
            watchdog.cancel()
            try:
                await watchdog
            except (asyncio.CancelledError, Exception):
                pass
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
        self._tasks.clear()
        try:
            await self.relay.close()
        except Exception:
            logger.exception("Ошибка закрытия relay-клиента")
        self._relay_connected = False
        self._phones_online = 0

    def _spawn(self, coro: Awaitable[Any]) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro)  # type: ignore[arg-type]
        self._tasks.add(task)

        def _done(t: asyncio.Task[Any]) -> None:
            self._tasks.discard(t)
            if t.cancelled():
                return
            exc = t.exception()
            if exc is not None:
                logger.error("Фоновая задача завершилась с ошибкой: %s", type(exc).__name__, exc_info=exc)

        task.add_done_callback(_done)
        return task

    # =====================================================================
    # Отправка / шифрование
    # =====================================================================
    async def _send_encrypted(self, message: dict[str, Any]) -> bool:
        if not self.relay.connected:
            return False
        try:
            payload = encrypt_json(self._key, self.config.device_id, message)
        except CryptoError:
            logger.exception("Не удалось зашифровать исходящее сообщение")
            return False
        return await self.relay.send_json({"type": "data", "payload": payload})

    def _screen_dims(self) -> tuple[int, int]:
        try:
            width, height = self.capture.screen_size()
            width, height = int(width), int(height)
            if width > 0 and height > 0:
                return width, height
        except Exception:
            logger.debug("Не удалось получить размер экрана", exc_info=True)
        return 1920, 1080

    def _ai_summary(self) -> dict[str, Any]:
        provider = self.config.active_provider()
        return {
            "configured": self.config.api_configured(),
            "model": self.config.deepseek_model,
            "provider": str(provider.get("name") or "") if provider else "",
            "providerId": str(provider.get("id") or "") if provider else "",
        }

    def _ai_status_block(self) -> dict[str, Any]:
        return {
            **self._ai_summary(),
            "busy": bool(getattr(self.orchestrator, "busy", False)),
        }

    def _build_hello(self) -> dict[str, Any]:
        width, height = self._screen_dims()
        return {
            "t": "hello",
            "protocol": 1,
            "deviceId": self.config.device_id,
            "deviceName": self.config.device_name,
            "version": AGENT_VERSION,
            "os": platform.platform(),
            "screen": {"width": width, "height": height},
            "remoteEnabled": self.config.remote_enabled,
            "ai": {**self._ai_summary(), "workspace": str(self.files.workspace_dir)},
            "stream": {"active": self._stream_active},
        }

    def _build_status(self) -> dict[str, Any]:
        width, height = self._screen_dims()
        ai = self._ai_status_block()
        ai["workspace"] = str(self.files.workspace_dir)
        stream: dict[str, Any] = {"active": self._stream_active}
        settings = self._stream_settings
        if settings is not None:
            # fps/quality — эффективные (после адаптации) значения; requested* —
            # то, что запросил клиент. Доп. поля, старые ключи сохранены.
            stream["fps"] = float(self._effective_fps)
            stream["width"] = int(getattr(settings, "max_width", 960))
            stream["height"] = int(getattr(settings, "max_height", 540))
            stream["quality"] = int(self._effective_quality)
            stream["requestedFps"] = float(self._requested_fps)
            stream["requestedQuality"] = int(self._requested_quality)
            stream["requestedWidth"] = int(self._requested_width)
            stream["requestedHeight"] = int(self._requested_height)
            stream["resolutionScale"] = float(self._resolution_scale)
        return {
            "t": "status",
            "remoteEnabled": self.config.remote_enabled,
            "screen": {"width": width, "height": height},
            "ai": ai,
            "stream": stream,
        }

    async def _broadcast_status(self) -> None:
        if not self.relay.connected:
            return
        try:
            await self._send_encrypted(self._build_status())
        except Exception:
            logger.exception("Не удалось отправить статус")

    def _schedule_status(self, delay: float = 0.05) -> None:
        async def _later() -> None:
            await asyncio.sleep(delay)
            await self._broadcast_status()
        self._spawn(_later())

    # =====================================================================
    # Relay: входящие события
    # =====================================================================
    async def _on_relay_state(self, connected: bool, error: str | None) -> None:
        self._relay_connected = connected
        if connected:
            logger.info("Relay подключён")
            return
        if error:
            logger.info("Relay недоступен: %s", error)
        if self._phones_online:
            await self._no_phones("relay_disconnected")
        else:
            self._phones_online = 0

    async def _handle_relay_message(self, msg: dict[str, Any]) -> None:
        kind = msg.get("type")
        if kind == "auth_ok":
            phones = msg.get("phonesOnline", 0)
            self._phones_online = phones if isinstance(phones, int) and phones >= 0 else 0
            self._relay_connected = True
            return
        if kind == "presence":
            phones = msg.get("phonesOnline", 0)
            await self._set_phones_online(phones if isinstance(phones, int) and phones >= 0 else 0)
            return
        if kind != "data":
            return
        if msg.get("from") != "mobile":
            return
        payload = msg.get("payload")
        try:
            inner = decrypt_json(self._key, self.config.device_id, payload)
        except CryptoError as exc:
            logger.warning("Отброшено сообщение, не прошедшее расшифровку: %s", exc)
            return
        try:
            await self._handle_client_message(inner)
        except Exception:
            logger.exception("Ошибка обработки сообщения телефона (t=%r)", inner.get("t"))
            request_id = inner.get("requestId")
            if isinstance(request_id, str) and request_id:
                try:
                    await self._send_encrypted({
                        "t": "error", "requestId": request_id, "code": "internal_error",
                        "message": "Внутренняя ошибка агента. Подробности в журнале на компьютере.",
                    })
                except Exception:
                    pass

    async def _set_phones_online(self, count: int) -> None:
        previous = self._phones_online
        self._phones_online = max(0, int(count))
        if self._phones_online == 0 and previous > 0:
            await self._no_phones("no_phones")

    async def _no_phones(self, reason: str) -> None:
        """Телефон отключился: остановить поток, отклонить подтверждения, прервать AI."""
        self._phones_online = 0
        try:
            await self._stop_stream(notify=False)
        except Exception:
            logger.exception("Ошибка остановки потока при отключении телефона")
        self.approvals.deny_all(reason)
        if getattr(self.orchestrator, "busy", False):
            try:
                await self.orchestrator.cancel()
            except Exception:
                logger.exception("Ошибка отмены AI-задачи")

    # =====================================================================
    # Поток экрана
    # =====================================================================
    def _on_frame_thread(self, header: dict[str, Any], jpeg: bytes) -> None:
        loop = self.loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(self._set_latest_frame, header, jpeg)
        except RuntimeError:
            pass

    def _set_latest_frame(self, header: dict[str, Any], jpeg: bytes) -> None:
        if not self._stream_active or not self.config.remote_enabled or self._stopping:
            return
        self._latest_frame = (header, jpeg)
        self._last_frame_ts = time.monotonic()
        self._frame_event.set()

    def _on_capture_error(self, message: str) -> None:
        logger.warning("Ошибка захвата экрана: %s", message)

    async def _frame_sender_loop(self) -> None:
        try:
            while True:
                try:
                    await self._frame_event.wait()
                    self._frame_event.clear()
                    if not (self._stream_active and self.config.remote_enabled and self.relay.connected and self._phones_online > 0):
                        continue
                    # Ack-window: пока в «полёте» уже window кадров, новый кадр
                    # не отправляем (capture продолжает обновлять _latest_frame,
                    # очередь не копится). Работает только если клиент прислал
                    # stream_start{ackFlow:true}.
                    if self._ack_flow:
                        await self._wait_ack_window()
                        if not (
                            self._stream_active
                            and self.config.remote_enabled
                            and self.relay.connected
                            and self._phones_online > 0
                            and not self._stopping
                        ):
                            continue
                        # Кадры, пришедшие пока ждали окно, перекрыты самым
                        # свежим _latest_frame — сбрасываем их сигнал, чтобы
                        # после отправки не отправить тот же кадр повторно.
                        self._frame_event.clear()
                    frame = self._latest_frame
                    if frame is None:
                        continue
                    header, jpeg = frame
                    try:
                        blob = encrypt_frame(self._key, self.config.device_id, header, jpeg)
                    except CryptoError:
                        logger.exception("Не удалось зашифровать кадр")
                        continue
                    except Exception:
                        logger.exception("Не удалось подготовить кадр к отправке")
                        continue
                    try:
                        sent = await self.relay.send_bytes(blob)
                    except Exception:
                        logger.debug("Не удалось отправить кадр в relay", exc_info=True)
                        sent = False
                    if sent is not False:
                        self._frames_sent += 1
                except asyncio.CancelledError:
                    raise
                except Exception:
                    # Любая неожиданная ошибка итерации не должна убивать цикл
                    # отправки кадров (иначе поток «залипает» без изображения).
                    logger.exception("Ошибка в цикле отправки кадров")
                    await asyncio.sleep(0.01)
        except asyncio.CancelledError:
            raise

    def _ack_window(self) -> int:
        """Размер окна «в полёте» по ack-window:
        window = clamp(ceil(effective_fps * clamp(rtt, 20, 300) / 1000) + 2, 2, 24);
        rtt = последний rttMs из stream_feedback (по умолчанию 250 мс).
        Дополнительно: rtt > 600 мс → window <= 4; rtt > 1500 мс → window <= 2.
        """
        fps = max(1.0, float(self._effective_fps))
        raw_rtt = self._last_feedback_rtt_ms
        rtt = STREAM_ACK_DEFAULT_RTT_MS if raw_rtt is None else float(raw_rtt)
        clamped_rtt = min(max(rtt, STREAM_ACK_RTT_MIN_MS), STREAM_ACK_RTT_MAX_MS)
        window = int(math.ceil(fps * clamped_rtt / 1000.0)) + 2
        window = max(STREAM_ACK_WINDOW_MIN, min(STREAM_ACK_WINDOW_MAX, window))
        if raw_rtt is not None:
            if raw_rtt > STREAM_ACK_EXTREME_RTT_MS:
                window = min(window, STREAM_ACK_EXTREME_RTT_WINDOW)
            elif raw_rtt > STREAM_ACK_HIGH_RTT_MS:
                window = min(window, STREAM_ACK_HIGH_RTT_WINDOW)
        return int(window)

    async def _wait_ack_window(self) -> None:
        """Ждать, пока в «полёте» станет меньше окна (или flow control/поток
        выключен). Ждём короткими шагами по STREAM_ACK_WAIT_SECONDS, чтобы
        stream_stop / обрыв relay не подвешивали цикл.

        Окно НЕ выключается по «тишине» ack'ов: при паузе кадров (сбой захвата
        или кратковременный обрыв туннеля) телефон физически не может
        подтверждать кадры, и отключение окна именно в этот момент приводило к
        неограниченному залпу кадров и раздуванию буфера (RTT 43000 мс) после
        восстановления. Если кадры не идут, телефонный watchdog через 4.5 с
        присылает новый stream_start — счётчики и окно сбрасываются."""
        while True:
            self._ack_event.clear()
            if (
                not self._ack_flow
                or not self._stream_active
                or self._stopping
                or not self.relay.connected
            ):
                return
            window = self._ack_window()
            if self._frames_sent - self._frames_acked < window:
                return
            try:
                await asyncio.wait_for(self._ack_event.wait(), timeout=STREAM_ACK_WAIT_SECONDS)
            except asyncio.TimeoutError:
                pass

    def _handle_stream_ack(self, raw_n: Any) -> None:
        """Кумулятивный ack: n полученных кадров текущего потока. На адаптацию
        качества/FPS не влияет — только двигает окно отправки."""
        if not self._stream_active:
            return
        if isinstance(raw_n, bool) or not isinstance(raw_n, (int, float)):
            return
        if isinstance(raw_n, float) and (raw_n != raw_n or raw_n != int(raw_n)):
            return
        n = int(raw_n)
        if n < 0 or n > self._frames_sent:
            return
        now = time.monotonic()
        self._ack_last_rx = now
        if n > self._frames_acked:
            self._frames_acked = n
            self._ack_event.set()

    async def _start_stream(self, msg: dict[str, Any]) -> None:
        if not self.config.remote_enabled:
            return
        from .capture import StreamSettings
        max_width = _as_int(msg.get("maxWidth"), 960, 320, 1920)
        max_height = _as_int(msg.get("maxHeight"), 540, 240, 1200)
        max_fps = _as_float(msg.get("maxFps"), 14.0, 1.0, MAX_STREAM_FPS)
        quality = _as_int(msg.get("quality"), 58, MIN_STREAM_QUALITY, MAX_STREAM_QUALITY)
        settings = StreamSettings(
            max_width=_scaled_dimension(max_width, 1.0, STREAM_MIN_EFFECTIVE_WIDTH),
            max_height=_scaled_dimension(max_height, 1.0, STREAM_MIN_EFFECTIVE_HEIGHT),
            quality=quality,
            max_fps=max_fps,
        )
        # Ack-window flow control включает только новый клиент (ackFlow: true);
        # старые клиенты поле не шлют и работают как раньше — без ожидания ack.
        ack_flow = msg.get("ackFlow") is True
        async with self._stream_lock:
            if not self.config.remote_enabled:
                return
            # Новый stream_start сбрасывает всю адаптацию: эффективные значения
            # снова равны запрошенным, серии «плохо/хорошо» обнулены.
            self._requested_fps = max_fps
            self._effective_fps = max_fps
            self._requested_quality = quality
            self._effective_quality = quality
            # Базовые (запрошенные) размеры и масштаб разрешения: новый
            # stream_start всегда стартует с полного разрешения (scale 1.0).
            self._requested_width = max_width
            self._requested_height = max_height
            self._resolution_scale = 1.0
            self._base_quality = quality
            self._current_quality = quality
            self._bad_streak = 0
            self._good_streak = 0
            self._good_since = 0.0
            now = time.monotonic()
            self._last_adapt_change = now
            self._stream_started_ts = now
            self._last_frame_ts = now
            self._last_stream_restart = 0.0
            # Ack-window: новый stream_start сбрасывает счётчики кадров/ack'ов.
            self._ack_flow = ack_flow
            self._frames_sent = 0
            self._frames_acked = 0
            self._ack_last_rx = now
            self._last_feedback_rtt_ms = None
            self._ack_event.clear()
            self._stream_settings = settings
            self._latest_frame = None
            self._frame_event.clear()
            self._stream_active = True
            try:
                await asyncio.to_thread(self.capture.start, settings)
            except Exception as exc:
                self._stream_active = False
                logger.exception("Не удалось запустить захват экрана")
                await self._send_encrypted({
                    "t": "error", "code": "stream_failed",
                    "message": f"Не удалось запустить захват экрана: {type(exc).__name__}.",
                })
                return
        await self._broadcast_status()

    async def _stop_stream(self, *, notify: bool = True) -> None:
        async with self._stream_lock:
            was_active = self._stream_active
            self._stream_active = False
            self._latest_frame = None
            self._frame_event.clear()
            # Разбудить отправителя, если он ждёт окно ack; счётчики сбросит
            # следующий stream_start.
            self._ack_flow = False
            self._ack_event.set()
            self._bad_streak = 0
            self._good_streak = 0
            self._good_since = 0.0
            try:
                await asyncio.to_thread(self.capture.stop)
            except Exception:
                logger.exception("Не удалось остановить захват экрана")
            if was_active:
                logger.info("Поток экрана остановлен")
        if notify and was_active:
            await self._broadcast_status()

    def _handle_stream_feedback(self, msg: dict[str, Any]) -> None:
        """Адаптация потока по фидбэку телефона (recvFps/rttMs).

        Приоритет «качество → FPS» и профиль запроса:
        - новый целевой профиль — стабильные 30 fps (LAN и туннель; 60 fps
          остаётся только для старых клиентов, запрашивающих >30);
        - «плохо» = recvFps < 0.85·effective: для 30 fps это <25.5 (24 fps —
          уже плохо: снижаем качество, затем разрешение, пока не станет
          стабильно ~30), для 60 fps <51. RTT сам по себе не причина снижения:
          только экстремальный RTT (> 1200 мс) и только вместе с просевшим
          recv (< 0.9·effective);
        - «хорошо» = recvFps >= 0.9·effective и RTT < 800 мс (туннель ~250 мс
          считается нормой, качество на нём восстанавливается); между 0.85 и
          0.9 — нейтрально (25.5–27 при 30 fps: настройки не дёргаются);
        - 2 «плохих» подряд (не чаще раза в 2.5 с) → качество −5 до пола
          MIN_STREAM_QUALITY=40. Пока качество выше пола, FPS не трогаем;
        - когда качество уже на полу: для «лёгкого» профиля (requested <= 30,
          туннель) FPS НЕ меняется вообще (остаётся ровно requested); для
          LAN-профиля (requested > 30) эффективный FPS идёт вниз по лестнице
          60→50→40→30 и останавливается на 30;
        - восстановление — после 4 «хороших» подряд И не менее 4 с
          непрерывно хорошего приёма, и не чаще раза в 3 с с последнего
          изменения: качество +3 (до requested) и для LAN FPS на ступень вверх
          (для requested <= 30 FPS не меняется). Никаких мгновенных обвалов
          от одного фидбэка.
        """
        settings = self._stream_settings
        if not self._stream_active or settings is None:
            return
        effective_fps = float(self._effective_fps)
        recv = _feedback_number(msg.get("recvFps"))
        rtt = _feedback_number(msg.get("rttMs"))
        now = time.monotonic()
        if rtt is not None:
            # Последний измеренный RTT — для окна ack-window (не для адаптации
            # качества/FPS: там RTT сам по себе причиной снижения не является).
            self._last_feedback_rtt_ms = float(rtt)
        if recv is None and rtt is None:
            # Фидбэк без метрик (например, только targetFps от старого клиента)
            # адаптацию не двигает.
            self._bad_streak = 0
            self._good_streak = 0
            self._good_since = 0.0
            return

        bad = False
        good = False
        if recv is not None and recv < effective_fps * STREAM_FPS_BAD_RATIO:
            bad = True
        elif (
            recv is not None
            and rtt is not None
            and rtt > STREAM_RTT_EXTREME_MS
            and recv < effective_fps * STREAM_RTT_EXTREME_RECV_RATIO
        ):
            # RTT сам по себе не режет поток; только совсем экстремальный
            # вместе с уже просевшим (< 0.9 от цели) приёмом.
            bad = True
        if recv is not None and recv >= effective_fps * STREAM_FPS_GOOD_RATIO and (
            rtt is None or rtt < STREAM_RTT_GOOD_MS
        ):
            good = True

        if bad:
            self._bad_streak += 1
            self._good_streak = 0
            self._good_since = 0.0
        elif good:
            self._good_streak += 1
            self._bad_streak = 0
            if self._good_since <= 0.0:
                self._good_since = now
        else:
            # Промежуточный фидбэк (0.85–0.9 от цели, либо без recvFps):
            # не снижаемся и не поднимаемся, серии сбрасываем.
            self._bad_streak = 0
            self._good_streak = 0
            self._good_since = 0.0
            return

        if self._bad_streak >= STREAM_BAD_STREAK_TO_DOWNGRADE:
            if now - self._last_adapt_change >= STREAM_DOWNGRADE_MIN_INTERVAL:
                if self._apply_stream_downgrade():
                    logger.info(
                        "Адаптация потока (снижение): fps %.0f, качество %d, масштаб %.2f",
                        self._effective_fps, self._effective_quality, self._resolution_scale,
                    )
                self._last_adapt_change = now
                self._bad_streak = 0
                self._good_streak = 0
                self._good_since = 0.0
        elif self._good_streak >= STREAM_GOOD_STREAK_TO_UPGRADE:
            stable = now - self._good_since >= STREAM_RECOVERY_STABLE_SECONDS
            if stable and now - self._last_adapt_change >= STREAM_UPGRADE_MIN_INTERVAL:
                if self._apply_stream_upgrade():
                    logger.info(
                        "Адаптация потока (повышение): fps %.0f, качество %d, масштаб %.2f",
                        self._effective_fps, self._effective_quality, self._resolution_scale,
                    )
                self._last_adapt_change = now
                self._good_streak = 0
                self._good_since = 0.0

    def _set_effective_settings(
        self,
        *,
        fps: float | None = None,
        quality: int | None = None,
        scale: float | None = None,
    ) -> bool:
        """Применить эффективные fps/quality/масштаб разрешения к захвату.

        Размеры каждый раз пересчитываются из запрошенных (requested) и
        текущего масштаба: round_even(requested * scale) с клампом к минимумам
        (480×270) и не больше запрошенного. Изменение только scale тоже
        применяется и возвращает True."""
        settings = self._stream_settings
        if settings is None:
            return False
        current_fps = float(self._effective_fps)
        current_quality = int(self._effective_quality)
        current_scale = float(self._resolution_scale)
        current_width = int(getattr(settings, "max_width", 0) or 0)
        current_height = int(getattr(settings, "max_height", 0) or 0)
        new_fps = current_fps if fps is None else float(fps)
        new_quality = current_quality if quality is None else int(quality)
        new_scale = current_scale if scale is None else float(scale)
        new_fps = max(1.0, min(float(self._requested_fps), new_fps))
        new_quality = max(MIN_STREAM_QUALITY, min(int(self._requested_quality), new_quality))
        new_width = _scaled_dimension(self._requested_width, new_scale, STREAM_MIN_EFFECTIVE_WIDTH)
        new_height = _scaled_dimension(self._requested_height, new_scale, STREAM_MIN_EFFECTIVE_HEIGHT)
        if (
            abs(new_fps - current_fps) < 1e-6
            and new_quality == current_quality
            and abs(new_scale - current_scale) < 1e-9
            and new_width == current_width
            and new_height == current_height
        ):
            return False
        from .capture import StreamSettings
        new_settings = StreamSettings(
            max_width=int(new_width),
            max_height=int(new_height),
            quality=int(new_quality),
            max_fps=float(new_fps),
        )
        self._effective_fps = float(new_fps)
        self._effective_quality = int(new_quality)
        self._current_quality = int(new_quality)
        self._resolution_scale = float(new_scale)
        self._stream_settings = new_settings
        try:
            self.capture.update_settings(new_settings)
        except Exception:
            logger.debug("Не удалось применить настройки потока", exc_info=True)
        return True

    def _apply_stream_downgrade(self) -> bool:
        """Один шаг снижения. Порядок: качество → FPS (только LAN) → разрешение.
        1) quality > MIN_STREAM_QUALITY (40): качество −5;
        2) качество на полу, «лёгкий» профиль (requested <= 30, туннель):
           FPS не трогаем, понижаем масштаб разрешения (1.0→0.75→0.6→0.45);
        3) качество на полу, LAN (requested > 30): сначала FPS по лестнице
           60→50→40→30, затем (когда FPS уже 30) — масштаб разрешения.
        Если всё уже на минимумах — False.
        """
        fps = float(self._effective_fps)
        quality = int(self._effective_quality)
        if quality > MIN_STREAM_QUALITY:
            return self._set_effective_settings(
                quality=max(MIN_STREAM_QUALITY, quality - STREAM_QUALITY_DOWN_STEP)
            )
        if float(self._requested_fps) <= STREAM_LIGHT_PROFILE_MAX_FPS:
            lower = _next_lower_scale(self._resolution_scale)
            if lower is not None:
                return self._set_effective_settings(scale=lower)
            return False
        new_fps = _next_lower_fps(fps, self._requested_fps)
        if abs(new_fps - fps) >= 1e-6:
            return self._set_effective_settings(fps=new_fps)
        lower = _next_lower_scale(self._resolution_scale)
        if lower is not None:
            return self._set_effective_settings(scale=lower)
        return False

    def _apply_stream_upgrade(self) -> bool:
        """Один шаг восстановления: сначала разрешение к 1.0 (0.45→0.6→0.75→1.0),
        и только когда scale == 1.0 — качество +3 (не выше base) и, если это
        LAN-профиль (requested > 30) и effective FPS ниже запрошенного, подъём
        FPS на ступень лестницы. Для requested <= 30 FPS не меняется."""
        if float(self._resolution_scale) < 1.0 - 1e-9:
            higher = _next_higher_scale(self._resolution_scale)
            if higher is not None:
                return self._set_effective_settings(scale=higher)
        fps = float(self._effective_fps)
        quality = int(self._effective_quality)
        new_quality = min(int(self._requested_quality), quality + STREAM_QUALITY_UP_STEP)
        if float(self._requested_fps) <= STREAM_LIGHT_PROFILE_MAX_FPS:
            return self._set_effective_settings(quality=new_quality)
        new_fps = _next_higher_fps(fps, self._requested_fps)
        return self._set_effective_settings(fps=new_fps, quality=new_quality)

    # =====================================================================
    # Watchdog потока экрана
    # =====================================================================
    async def _stream_watchdog_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(STREAM_WATCHDOG_INTERVAL_SECONDS)
                try:
                    await self._check_stream_watchdog()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("Ошибка watchdog потока экрана")
        except asyncio.CancelledError:
            raise

    async def _check_stream_watchdog(self) -> bool:
        """Если поток активен, но кадров нет дольше STREAM_STALL_SECONDS —
        перезапустить захват (не чаще раза в STREAM_RESTART_COOLDOWN_SECONDS).
        Возвращает True, если перезапуск был выполнен.
        """
        if not self._stream_active or self._stopping:
            return False
        now = time.monotonic()
        last_activity = max(self._last_frame_ts, self._stream_started_ts)
        if now - last_activity < STREAM_STALL_SECONDS:
            return False
        if now - self._last_stream_restart < STREAM_RESTART_COOLDOWN_SECONDS:
            return False
        async with self._stream_lock:
            settings = self._stream_settings
            if not self._stream_active or self._stopping or settings is None:
                return False
            self._last_stream_restart = now
            logger.warning(
                "Поток экрана: кадры не поступают %.1f с — перезапускаю захват",
                now - last_activity,
            )
            try:
                await asyncio.to_thread(self.capture.stop)
                await asyncio.to_thread(self.capture.start, settings)
            except Exception:
                logger.exception("Не удалось перезапустить захват экрана")
                return False
            self._stream_started_ts = time.monotonic()
            self._latest_frame = None
            self._frame_event.clear()
        return True

    # =====================================================================
    # Входящие сообщения телефона
    # =====================================================================
    async def _handle_client_message(self, msg: dict[str, Any]) -> None:
        t = msg.get("t")
        if not isinstance(t, str):
            return
        request_id = msg.get("requestId") if isinstance(msg.get("requestId"), str) else None

        if t == "ping":
            await self._send_encrypted({"t": "pong", "ts": msg.get("ts"), "serverTs": int(time.time() * 1000)})
            return
        if t == "approval_decision":
            decision_id = msg.get("id")
            if isinstance(decision_id, str):
                self.approvals.handle_decision(decision_id, msg.get("approved"))
            return
        if t == "client_hello":
            await self._send_encrypted(self._build_hello())
            await self._send_encrypted(self._build_status())
            if self.config.remote_enabled:
                await self._send_encrypted({"t": "chat_history", "messages": list(self.orchestrator.history())})
            return

        if not self.config.remote_enabled:
            if t == "input":
                return
            if t in ("stream_feedback", "stream_stop", "stream_ack"):
                return
            await self._send_encrypted({
                "t": "error", "requestId": request_id, "code": "remote_disabled",
                "message": "Удалённый доступ отключён на компьютере. Включить его можно только в локальной панели агента.",
            })
            return

        if t == "stream_start":
            await self._start_stream(msg)
        elif t == "stream_stop":
            await self._stop_stream(notify=True)
        elif t == "stream_feedback":
            self._handle_stream_feedback(msg)
        elif t == "stream_ack":
            self._handle_stream_ack(msg.get("n"))
        elif t == "input":
            try:
                self.inputs.execute_input(msg)
            except Exception:
                logger.debug("Ошибка выполнения ввода", exc_info=True)
        elif t in (
            "files_list", "files_preview", "files_mkdir", "files_create", "files_rename",
            "files_delete", "files_search", "files_set_workspace", "files_reveal",
        ):
            if len(self._tasks) < FILE_TASKS_LIMIT:
                self._spawn(self._handle_files(msg))
            else:
                logger.warning("Слишком много одновременных файловых операций — запрос отклонён")
                await self._send_files_error(t, request_id, "Слишком много одновременных файловых операций. Повторите позже.", op=self._file_op(t))
        elif t == "ai_chat":
            if not isinstance(msg.get("text"), str) or not request_id:
                await self._send_encrypted({
                    "t": "ai_error", "requestId": request_id or "", "code": "bad_request",
                    "message": "Некорректный запрос AI: нужен requestId и текст.",
                })
                await self._send_encrypted({"t": "ai_done", "requestId": request_id or "", "ok": False})
                return
            await self.orchestrator.start_chat(request_id, msg["text"])
            self._schedule_status(0.05)
        elif t == "ai_cancel":
            await self.orchestrator.cancel(request_id)
            self.approvals.deny_all("ai_cancel")
            self._schedule_status(0.05)
        elif t == "ai_clear":
            self.approvals.deny_all("ai_clear")
            await self.orchestrator.clear()
            self._schedule_status(0.05)
        else:
            logger.debug("Неизвестный тип сообщения от телефона: %r", t)

    # =====================================================================
    # Файловый менеджер
    # =====================================================================
    @staticmethod
    def _file_op(t: str) -> str:
        return {
            "files_mkdir": "mkdir", "files_create": "create", "files_rename": "rename",
            "files_delete": "delete", "files_set_workspace": "set_workspace", "files_reveal": "reveal",
        }.get(t, "unknown")

    async def _send_files_error(self, t: str, request_id: str | None, message: str, *, op: str | None = None, denied: bool = False) -> None:
        rid = request_id or ""
        if t == "files_list":
            await self._send_encrypted({"t": "files_list", "requestId": rid, "ok": False, "error": message})
        elif t == "files_preview":
            await self._send_encrypted({"t": "files_preview", "requestId": rid, "ok": False, "error": message})
        elif t == "files_search":
            await self._send_encrypted({"t": "files_search", "requestId": rid, "ok": False, "results": [], "error": message})
        else:
            payload: dict[str, Any] = {"t": "files_op", "requestId": rid, "op": op or "unknown", "ok": False, "error": message}
            if denied:
                payload["denied"] = True
            await self._send_encrypted(payload)

    async def _files_send(self, t: str, request_id: str | None, data: dict[str, Any], *, op: str | None = None) -> None:
        payload = {"t": t, "requestId": request_id or "", **data}
        if op is not None:
            payload["op"] = op
        await self._send_encrypted(payload)

    async def _handle_files(self, msg: dict[str, Any]) -> None:
        t = str(msg.get("t") or "")
        request_id = msg.get("requestId") if isinstance(msg.get("requestId"), str) else None
        op = self._file_op(t)
        path_arg = msg.get("path") if isinstance(msg.get("path"), str) else None
        try:
            if t == "files_list":
                data = await asyncio.to_thread(self.files.list_dir, path_arg)
                await self._files_send("files_list", request_id, {"ok": True, **data})
            elif t == "files_preview":
                if path_arg is None:
                    raise FileManagerError("Не указан путь к файлу.")
                data = await asyncio.to_thread(self.files.preview, path_arg)
                await self._files_send("files_preview", request_id, {"ok": True, **data})
            elif t == "files_mkdir":
                name = msg.get("name") if isinstance(msg.get("name"), str) else ""
                new_path = await asyncio.to_thread(self.files.mkdir, path_arg or "", name)
                self.audit.append("file_mkdir", f"Создана папка: {new_path[:300]}")
                await self._files_send("files_op", request_id, {"ok": True, "path": new_path}, op=op)
            elif t == "files_create":
                name = msg.get("name") if isinstance(msg.get("name"), str) else ""
                content = msg.get("content") if isinstance(msg.get("content"), str) else ""
                new_path = await asyncio.to_thread(self.files.create_file, path_arg or "", name, content)
                self.audit.append("file_create", f"Создан файл: {new_path[:300]}")
                await self._files_send("files_op", request_id, {"ok": True, "path": new_path}, op=op)
            elif t == "files_rename":
                new_name = msg.get("newName") if isinstance(msg.get("newName"), str) else ""
                if path_arg is None:
                    raise FileManagerError("Не указан путь для переименования.")
                new_path = await asyncio.to_thread(self.files.rename, path_arg, new_name)
                self.audit.append("file_rename", f"Переименовано: {path_arg[:150]} → {new_path[:150]}")
                await self._files_send("files_op", request_id, {"ok": True, "path": new_path}, op=op)
            elif t == "files_delete":
                await self._files_delete(request_id or "", path_arg, op)
            elif t == "files_search":
                root = msg.get("root") if isinstance(msg.get("root"), str) else ""
                query = msg.get("query") if isinstance(msg.get("query"), str) else ""
                data = await asyncio.to_thread(self.files.search, root, query)
                await self._files_send("files_search", request_id, {"ok": True, **data})
            elif t == "files_set_workspace":
                if path_arg is None:
                    raise FileManagerError("Не указан путь к папке.")
                new_path = await asyncio.to_thread(self.files.set_workspace, path_arg)
                self.config.workspace_dir = new_path
                try:
                    self.config.save()
                except ConfigError as exc:
                    logger.warning("Не удалось сохранить рабочую папку: %s", exc)
                self.audit.append("workspace_changed", f"Рабочая папка AI: {new_path[:300]}")
                await self._files_send("files_op", request_id, {"ok": True, "path": new_path}, op=op)
                await self._broadcast_status()
            elif t == "files_reveal":
                if path_arg is None:
                    raise FileManagerError("Не указан путь.")
                await asyncio.to_thread(self.files.reveal, path_arg)
                await self._files_send("files_op", request_id, {"ok": True, "path": path_arg}, op=op)
        except FileManagerError as exc:
            await self._send_files_error(t, request_id, str(exc), op=op)
        except Exception:
            logger.exception("Ошибка файловой операции %s", t)
            await self._send_files_error(t, request_id, "Внутренняя ошибка файловой операции.", op=op)

    def _is_service_path(self, resolved: Path) -> bool:
        data_dir = self.config.data_dir.resolve()
        try:
            resolved.relative_to(data_dir)
            return True
        except ValueError:
            return False

    async def _files_delete(self, request_id: str, path_arg: str | None, op: str) -> None:
        rid = request_id
        if not path_arg or not path_arg.strip():
            await self._send_files_error("files_delete", rid, "Не указан путь для удаления.", op=op)
            return
        try:
            resolved = Path(path_arg).expanduser().resolve()
        except (OSError, RuntimeError, ValueError):
            await self._send_files_error("files_delete", rid, "Некорректный путь.", op=op)
            return
        if self._is_service_path(resolved):
            await self._send_files_error("files_delete", rid, "Доступ к служебной папке агента запрещён.", op=op)
            return
        try:
            protected = self.files.is_protected_for_delete(resolved)
        except Exception:
            protected = True
        if protected:
            await self._send_files_error("files_delete", rid, "Этот путь защищён от удаления.", op=op)
            return
        if not os.path.lexists(resolved):
            await self._send_files_error("files_delete", rid, "Файл или папка не найдены.", op=op)
            return
        is_dir = resolved.is_dir()
        title = "Удалить папку на компьютере?" if is_dir else "Удалить файл на компьютере?"
        detail = str(resolved)
        if is_dir:
            detail += "\nПапка будет удалена вместе со всем содержимым без возможности восстановления."
        approved = await self.approvals.request(
            kind="file_delete", title=title, detail=detail, risk="high", context_id=request_id,
        )
        if not approved:
            await self._send_files_error("files_delete", rid, "Удаление отклонено владельцем.", op=op, denied=True)
            return
        try:
            await asyncio.to_thread(self.files.delete, str(resolved))
        except FileManagerError as exc:
            await self._send_files_error("files_delete", rid, str(exc), op=op)
            return
        self.audit.append("file_delete", f"Удалено: {str(resolved)[:300]}", {"via": "files"})
        await self._files_send("files_op", rid, {"ok": True, "path": str(resolved)}, op=op)

    # =====================================================================
    # AI: события, настройки, подтверждения
    # =====================================================================
    def _ai_settings(self) -> dict[str, Any]:
        provider = self.config.active_provider()
        api_key = self.config.api_key()
        if not api_key and self.config.api_configured():
            # Локальный сервер без ключа (Ollama/LM Studio/vLLM): оркестратор и
            # DeepSeekClient требуют непустой api_key, сервер игнорирует заголовок.
            api_key = LOCAL_NO_KEY_PLACEHOLDER
        return {
            "api_key": api_key,
            "model": self.config.deepseek_model,
            "base_url": self.config.deepseek_base_url,
            "workspace_dir": str(self.files.workspace_dir),
            "provider_id": str(provider.get("id") or "") if provider else "",
            "provider_name": str(provider.get("name") or "") if provider else "",
        }

    def _approval_available(self) -> bool:
        return bool(self.config.remote_enabled and self.relay.connected and self._phones_online > 0)

    async def _ai_emit(self, event: dict[str, Any]) -> None:
        if not isinstance(event, dict):
            return
        t = event.get("t")
        request_id = event.get("requestId")
        if isinstance(request_id, str) and request_id:
            if t in ("ai_status", "ai_delta", "ai_tool_start", "ai_tool_end", "ai_screenshot"):
                self._active_ai_request_id = request_id
        if t == "ai_tool_end":
            self.audit.append(
                "ai_tool",
                f"{event.get('label') or event.get('tool')}: {event.get('summary', '')}"[:480],
                {"tool": event.get("tool"), "status": event.get("status"), "callId": event.get("callId")},
            )
        elif t == "ai_error":
            self.audit.append("ai_error", str(event.get("message", ""))[:480], {"code": event.get("code")})
        elif t == "ai_done":
            self._active_ai_request_id = None
            self._schedule_status(0.12)
        await self._send_encrypted(event)

    async def _ai_request_approval(self, info: dict[str, Any]) -> bool:
        await self._send_encrypted({
            "t": "ai_status", "requestId": self._active_ai_request_id or "",
            "phase": "approval", "label": "Ожидает подтверждения владельца…",
        })
        return await self._ask_approval(info)

    async def _request_tool_approval(self, info: dict[str, Any]) -> bool:
        if self._active_ai_request_id:
            await self._send_encrypted({
                "t": "ai_status", "requestId": self._active_ai_request_id,
                "phase": "approval", "label": "Ожидает подтверждения владельца…",
            })
        return await self._ask_approval(info)

    async def _ask_approval(self, info: dict[str, Any]) -> bool:
        data = info if isinstance(info, dict) else {}
        try:
            return await self.approvals.request(
                kind=str(data.get("kind") or "tool"),
                title=str(data.get("title") or "Подтверждение действия AI"),
                detail=str(data.get("detail") or ""),
                risk=str(data.get("risk") or "high"),
                tool=data.get("tool") if isinstance(data.get("tool"), str) else None,
                args_preview=data.get("argsPreview") if isinstance(data.get("argsPreview"), str) else None,
            )
        except Exception:
            logger.exception("Ошибка запроса подтверждения")
            return False

    # =====================================================================
    # Локальная панель (API)
    # =====================================================================
    def pairing_state(self) -> dict[str, Any]:
        pairing = self._pairing
        if not pairing:
            return {"active": False}
        if int(time.time() * 1000) >= int(pairing.get("expiresAt", 0)):
            self._pairing = None
            return {"active": False}
        return {
            "active": True,
            "expiresAt": pairing["expiresAt"],
            "url": pairing["url"],
            "qrDataUrl": pairing.get("qrDataUrl", ""),
            "warning": pairing.get("warning", ""),
        }

    async def local_state(self) -> dict[str, Any]:
        return {
            "deviceId": self.config.device_id,
            "deviceName": self.config.device_name,
            "remoteEnabled": bool(self.config.remote_enabled),
            "relay": {
                "url": self.config.relay_url,
                "httpUrl": self.config.relay_http_url,
                "publicUrl": self.config.public_relay_url,
                "connected": bool(self.relay.connected),
                "lastError": self.relay.last_error,
            },
            "publicUrl": self.effective_public_url(),
            "tunnel": self.tunnel_info(),
            "phonesOnline": int(self._phones_online),
            "ai": {
                **self._ai_summary(),
                "workspace": str(self.files.workspace_dir),
                "providers": self.config.public_providers(),
            },
            "pairing": self.pairing_state(),
            "version": AGENT_VERSION,
        }

    @staticmethod
    def _make_qr_data_url(url: str) -> str:
        import qrcode
        qr = qrcode.QRCode(
            version=None,
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=10,
            border=3,
        )
        qr.add_data(url)
        qr.make(fit=True)
        image = qr.make_image(fill_color="#050607", back_color="#ffffff")
        image = image.convert("RGB") if hasattr(image, "convert") else image
        buffer = io.BytesIO()
        image.save(buffer, format="PNG", optimize=True)
        return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")

    async def prepare_pairing(self) -> dict[str, Any]:
        warning_parts: list[str] = []
        tunnel_state = self.tunnel_info()
        public = ""
        tunnel_failed = False
        if tunnel_state["enabled"]:
            if tunnel_state["state"] == "running" and tunnel_state.get("url"):
                public = str(tunnel_state["url"]).strip().rstrip("/")
            else:
                tunnel_url: str | None = None
                if self.tunnel is not None:
                    try:
                        tunnel_url = await self.tunnel.wait_ready(timeout=45.0)
                    except Exception:
                        tunnel_url = None
                if tunnel_url:
                    public = tunnel_url.strip().rstrip("/")
                else:
                    tunnel_failed = True
                    detail = self.tunnel_info().get("error") or ""
                    message = "Публичный туннель Cloudflare не запустился"
                    if detail:
                        message += f": {detail}"
                    message = message.rstrip(".") + (
                        ". QR-код использует LAN-адрес этого компьютера — телефон сможет подключиться только в той же Wi-Fi сети."
                    )
                    warning_parts.append(message)
        if not public:
            configured = (self.config.public_relay_url or "").strip().rstrip("/")
            if configured and not _is_loopback_url(configured):
                public = configured
            else:
                lan = self._lan_relay_http_url()
                if lan:
                    public = lan
                    if not tunnel_state["enabled"] and not tunnel_failed:
                        warning_parts.append(
                            "Публичный доступ выключен — QR-код использует LAN-адрес этого компьютера "
                            "(телефон сможет подключиться только в той же Wi-Fi сети)."
                        )
                else:
                    # Нет LAN-адреса — оставляем как есть, ниже сработает
                    # предупреждение про localhost или ошибка PairingError.
                    public = configured
        parsed = urlparse(public)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise PairingError(
                "Не задан корректный public_relay_url (например, https://exity.example.com или http://192.168.0.119:8787). "
                "Укажите его в переменной EXITY_PUBLIC_RELAY_URL."
            )
        pair_id, pair_secret, proof = generate_pairing()
        try:
            result = await self.relay.create_pairing(pair_id, proof, ttl_seconds=600)
        except RelayError as exc:
            raise PairingError(str(exc)) from exc
        expires_at = result.get("expiresAt") if isinstance(result, dict) else None
        if not isinstance(expires_at, int) or expires_at <= int(time.time() * 1000):
            expires_at = int(time.time() * 1000) + 600_000
        url = build_pairing_url(
            public,
            device_id=self.config.device_id,
            pair_id=pair_id,
            pair_secret=pair_secret,
            e2e_key_b64=self.config.e2e_key,
            device_name=self.config.device_name,
        )
        try:
            qr_data_url = await asyncio.to_thread(self._make_qr_data_url, url)
        except Exception as exc:
            logger.exception("Не удалось сгенерировать QR-код")
            raise PairingError("Не удалось сгенерировать QR-код для привязки.") from exc
        host = (parsed.hostname or "").lower()
        if host in ("localhost", "127.0.0.1", "::1"):
            warning_parts.append(
                "Адрес relay указывает на localhost — телефон не сможет открыть эту ссылку. "
                "Запустите relay в локальной сети или укажите публичный HTTPS-адрес (EXITY_PUBLIC_RELAY_URL)."
            )
        elif parsed.scheme == "http":
            warning_parts.append(
                "Ссылка использует HTTP. Приложение откроется в браузере (Safari на iPhone, Chrome на Android) и будет работать, "
                "но установка на экран «Домой» и встроенный сканер QR требуют HTTPS-адреса relay."
            )
        warning = " ".join(part for part in warning_parts if part)
        self._pairing = {
            "url": url, "expiresAt": expires_at, "qrDataUrl": qr_data_url, "warning": warning,
        }
        self.audit.append("pairing_prepared", "Подготовлена привязка телефона по QR-коду", {"expiresAt": expires_at})
        response: dict[str, Any] = {
            "ok": True, "url": url, "qrDataUrl": qr_data_url, "expiresAt": expires_at,
        }
        if warning:
            response["warning"] = warning
        return response

    async def update_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ActionError("Некорректные настройки.")
        api_key = payload.get("deepseekApiKey")
        model = payload.get("deepseekModel")
        workspace = payload.get("workspaceDir")
        key_changed = False
        changed: list[str] = []
        pending_key: str | None = None
        pending_model: str | None = None
        if isinstance(api_key, str) and api_key.strip():
            try:
                pending_key = validate_ai_api_key(api_key)
            except ValueError as exc:
                raise ActionError(str(exc)) from exc
        if isinstance(model, str) and model.strip():
            try:
                pending_model = validate_ai_model(model)
            except ValueError as exc:
                raise ActionError(str(exc)) from exc
        if isinstance(workspace, str) and workspace.strip():
            try:
                new_workspace = await asyncio.to_thread(self.files.set_workspace, workspace.strip())
            except FileManagerError as exc:
                raise ActionError(str(exc)) from exc
            self.config.workspace_dir = new_workspace
            if hasattr(self.config, "_stored"):
                self.config._stored["workspace_dir"] = new_workspace
            changed.append("workspace")
        provider = self.config.active_provider()
        if pending_model is not None and provider is not None:
            try:
                self.config.update_provider(provider["id"], model=pending_model)
            except ValueError as exc:
                raise ActionError(str(exc)) from exc
            changed.append("model")
        if pending_key is not None:
            try:
                self.config.set_api_key(pending_key)
            except Exception as exc:
                logger.exception("Не удалось защитить API-ключ через DPAPI")
                raise ActionError("Не удалось сохранить API-ключ на этом компьютере.", 500) from exc
            key_changed = True
            changed.append("api_key")
        if changed:
            try:
                await asyncio.to_thread(self.config.save)
            except ConfigError as exc:
                raise ActionError(str(exc), 500) from exc
            self.audit.append("settings_updated", "Обновлены настройки: " + ", ".join(changed))
            await self._broadcast_status()
        return {
            "ok": True,
            "ai": {"configured": self.config.api_configured(), "model": self.config.deepseek_model},
            "workspace": str(self.files.workspace_dir),
            "apiKeyChanged": key_changed,
        }

    # ---- Управление AI-провайдерами (локальная панель) -------------------
    def ai_providers_state(self) -> dict[str, Any]:
        return {
            "ok": True,
            "activeProviderId": self.config.active_provider_id(),
            "providers": self.config.public_providers(),
            "ai": self._ai_summary(),
        }

    def _ai_providers_payload(self) -> dict[str, Any]:
        return {
            "activeProviderId": self.config.active_provider_id(),
            "providers": self.config.public_providers(),
        }

    async def _commit_ai_providers(self, kind: str, summary: str, meta: dict[str, Any] | None = None) -> None:
        try:
            await asyncio.to_thread(self.config.save)
        except ConfigError as exc:
            raise ActionError(str(exc), 500) from exc
        self.audit.append(kind, summary[:480], meta or {})
        await self._broadcast_status()

    async def add_ai_provider(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ActionError("Некорректные данные AI-провайдера.")
        base_url = payload.get("baseUrl", payload.get("base_url"))
        model = payload.get("model")
        name = payload.get("name")
        api_key = payload.get("apiKey", payload.get("api_key"))
        try:
            provider = self.config.add_provider(
                base_url=base_url, model=model, name=name, api_key=api_key,
                activate=bool(payload.get("activate")),
            )
        except ValueError as exc:
            raise ActionError(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - ошибка DPAPI и т.п.
            logger.exception("Не удалось сохранить API-ключ AI-провайдера")
            raise ActionError("Не удалось сохранить API-ключ на этом компьютере.", 500) from exc
        public = self.config.public_provider(provider)
        await self._commit_ai_providers(
            "ai_provider_added",
            f"Добавлен AI-провайдер: {public['name']} ({public['baseUrl']}, модель {public['model']})",
            {"id": public["id"], "active": public["active"]},
        )
        return {"ok": True, "provider": public, **self._ai_providers_payload()}

    async def update_ai_provider(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ActionError("Некорректные данные AI-провайдера.")
        provider_id = payload.get("id")
        if not isinstance(provider_id, str) or not provider_id.strip():
            raise ActionError("Не указан идентификатор AI-провайдера.")
        base_url = payload.get("baseUrl", payload.get("base_url")) if ("baseUrl" in payload or "base_url" in payload) else None
        api_key = payload.get("apiKey", payload.get("api_key")) if ("apiKey" in payload or "api_key" in payload) else None
        try:
            provider = self.config.update_provider(
                provider_id.strip(),
                name=payload.get("name") if "name" in payload else None,
                base_url=base_url,
                model=payload.get("model") if "model" in payload else None,
                api_key=api_key,
                clear_api_key=bool(payload.get("clearApiKey")),
            )
        except ValueError as exc:
            raise ActionError(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            logger.exception("Не удалось сохранить API-ключ AI-провайдера")
            raise ActionError("Не удалось сохранить API-ключ на этом компьютере.", 500) from exc
        public = self.config.public_provider(provider)
        await self._commit_ai_providers(
            "ai_provider_updated",
            f"Изменён AI-провайдер: {public['name']} ({public['baseUrl']}, модель {public['model']})",
            {"id": public["id"], "active": public["active"]},
        )
        return {"ok": True, "provider": public, **self._ai_providers_payload()}

    async def delete_ai_provider(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ActionError("Некорректные данные AI-провайдера.")
        provider_id = payload.get("id")
        if not isinstance(provider_id, str) or not provider_id.strip():
            raise ActionError("Не указан идентификатор AI-провайдера.")
        existing = self.config.get_provider(provider_id.strip())
        old_name = str(existing.get("name") or "") if existing else ""
        try:
            deleted = self.config.delete_provider(provider_id.strip())
        except ValueError as exc:
            raise ActionError(str(exc)) from exc
        await self._commit_ai_providers(
            "ai_provider_deleted",
            f"Удалён AI-провайдер: {old_name or deleted}",
            {"id": deleted},
        )
        return {"ok": True, "deleted": deleted, **self._ai_providers_payload()}

    async def activate_ai_provider(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ActionError("Некорректные данные AI-провайдера.")
        provider_id = payload.get("id")
        if not isinstance(provider_id, str) or not provider_id.strip():
            raise ActionError("Не указан идентификатор AI-провайдера.")
        try:
            provider = self.config.set_active_provider(provider_id.strip())
        except ValueError as exc:
            raise ActionError(str(exc)) from exc
        public = self.config.public_provider(provider)
        await self._commit_ai_providers(
            "ai_provider_activated",
            f"Активный AI-провайдер: {public['name']} ({public['baseUrl']}, модель {public['model']})",
            {"id": public["id"]},
        )
        return {"ok": True, "provider": public, **self._ai_providers_payload()}

    async def test_ai_provider(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ActionError("Некорректные данные для проверки подключения.")
        provider_id = payload.get("id")
        provider: dict[str, Any] | None = None
        if isinstance(provider_id, str) and provider_id.strip():
            provider = self.config.get_provider(provider_id.strip())
            if provider is None:
                raise ActionError("AI-провайдер не найден.")
        raw_base = payload.get("baseUrl", payload.get("base_url"))
        if isinstance(raw_base, str) and raw_base.strip():
            try:
                base_url = normalize_ai_base_url(raw_base)
            except ValueError as exc:
                raise ActionError(str(exc)) from exc
        elif provider is not None:
            base_url = str(provider.get("base_url") or "")
        else:
            raise ActionError("Укажите адрес API для проверки подключения.")
        raw_key = payload.get("apiKey", payload.get("api_key"))
        api_key = ""
        if isinstance(raw_key, str) and raw_key.strip():
            try:
                api_key = validate_ai_api_key(raw_key) or ""
            except ValueError as exc:
                raise ActionError(str(exc)) from exc
        elif provider is not None:
            api_key = self.config.provider_api_key(provider)
        result = await probe_ai_models(base_url, api_key)
        name = (str(provider.get("name") or "") if provider is not None else "") or base_url
        if result.get("ok"):
            count = len(result.get("models") or [])
            summary = f"Проверка AI-провайдера {name}: успех" + (f" ({count} моделей)" if count else "")
        else:
            summary = f"Проверка AI-провайдера {name}: ошибка — {str(result.get('error') or '')[:200]}"
        self.audit.append(
            "ai_provider_tested",
            summary[:480],
            {"id": str(provider.get("id")) if provider else "", "ok": bool(result.get("ok"))},
        )
        return result

    async def set_remote_enabled(self, enabled: bool, *, source: str = "panel") -> bool:
        enabled = bool(enabled)
        previous = bool(self.config.remote_enabled)
        self.config.remote_enabled = enabled
        try:
            await asyncio.to_thread(self.config.save)
        except ConfigError as exc:
            self.config.remote_enabled = previous
            raise ActionError(str(exc), 500) from exc
        if not enabled:
            await self._stop_stream(notify=False)
            self.approvals.deny_all("remote_disabled")
            if getattr(self.orchestrator, "busy", False):
                try:
                    await self.orchestrator.cancel()
                except Exception:
                    logger.exception("Ошибка отмены AI-задачи при выключении доступа")
        if enabled != previous:
            self.audit.append("remote_access", ("Удалённый доступ включён" if enabled else "Удалённый доступ выключен") + f" ({source})")
        await self._broadcast_status()
        return enabled

    async def revoke_phones(self) -> int:
        try:
            await self.relay.ensure_registered()
            revoked = await self.relay.revoke_phones()
        except RelayError as exc:
            raise ActionError(str(exc), 502) from exc
        self.audit.append("phones_revoked", f"Отозвано устройств: {revoked}")
        await self._broadcast_status()
        return revoked

    def audit_entries(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.audit.tail(limit)
