"""Исходящее WSS-подключение агента к relay и HTTP-вызовы API привязки."""
from __future__ import annotations

import asyncio
import json
import logging
import random
from typing import Any, Awaitable, Callable
from urllib.parse import quote

import httpx
import websockets
from websockets.exceptions import ConnectionClosed, InvalidStatus

from .config import AgentConfig

logger = logging.getLogger("exity.relay")

MAX_WS_MESSAGE = 4 * 1024 * 1024
HTTP_TIMEOUT = httpx.Timeout(20.0, connect=8.0)
AUTH_TIMEOUT = 12.0


class RelayError(RuntimeError):
    """Ошибка взаимодействия с relay (человекочитаемое сообщение)."""


class RelayClient:
    def __init__(
        self,
        config: AgentConfig,
        *,
        on_message: Callable[[dict[str, Any]], Awaitable[None]],
        on_binary: Callable[[bytes], Awaitable[None]] | None = None,
        on_state: Callable[[bool, str | None], Awaitable[None]] | None = None,
    ) -> None:
        self.config = config
        self._on_message = on_message
        self._on_binary = on_binary
        self._on_state = on_state
        self._ws: Any = None
        self._loop_task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._connected = False
        self._last_error: str | None = None
        self._registered = False
        self._register_lock = asyncio.Lock()
        self._http = httpx.AsyncClient(timeout=HTTP_TIMEOUT)
        self._closed = False
        self._connect_waiters: list[asyncio.Future[None]] = []

    # ---- состояние ------------------------------------------------------
    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def last_error(self) -> str | None:
        return self._last_error

    def _set_connected(self, value: bool) -> None:
        self._connected = value
        if value:
            self._last_error = None
            for waiter in self._connect_waiters:
                if not waiter.done():
                    waiter.set_result(None)
            self._connect_waiters.clear()

    async def _notify_state(self, connected: bool, error: str | None) -> None:
        self._set_connected(connected)
        if error:
            self._last_error = error
        if self._on_state is not None:
            try:
                await self._on_state(connected, error)
            except Exception:
                logger.exception("Ошибка обработчика состояния relay")

    async def wait_connected(self, timeout: float = 8.0) -> bool:
        if self._connected:
            return True
        loop = asyncio.get_running_loop()
        waiter: asyncio.Future[None] = loop.create_future()
        self._connect_waiters.append(waiter)
        try:
            await asyncio.wait_for(waiter, timeout=timeout)
            return True
        except asyncio.TimeoutError:
            return False
        finally:
            if waiter in self._connect_waiters:
                self._connect_waiters.remove(waiter)

    # ---- HTTP API relay -------------------------------------------------
    def _http_base(self) -> str:
        base = self.config.relay_http_url.strip().rstrip("/")
        if not (base.startswith("http://") or base.startswith("https://")):
            raise RelayError("Некорректный relay_http_url: ожидается http:// или https://")
        return base

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.config.device_token}"}

    async def _http_json(self, method: str, path: str, *, json_body: dict[str, Any] | None = None, auth: bool = False) -> dict[str, Any]:
        url = self._http_base() + path
        headers = self._auth_headers() if auth else {}
        try:
            response = await self._http.request(method, url, json=json_body, headers=headers)
        except httpx.TimeoutException as exc:
            raise RelayError(f"Relay не отвечает по адресу {self._http_base()}. Проверьте, что сервер запущен и доступен.") from exc
        except httpx.HTTPError as exc:
            raise RelayError(f"Не удалось подключиться к relay {self._http_base()}: {type(exc).__name__}. Проверьте адрес и сеть.") from exc
        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.status_code >= 400:
            error_code = data.get("error") if isinstance(data, dict) else None
            if response.status_code == 401:
                raise RelayError("Relay отклонил токен устройства. Проверьте, что data_dir агента не менялся и relay использует ту же базу.")
            if response.status_code == 409:
                raise RelayError("Relay уже знает это устройство с другим токеном. Если база relay пересоздана — удалите config.json агента или базу relay.")
            raise RelayError(f"Relay вернул ошибку {response.status_code}" + (f" ({error_code})" if error_code else ""))
        if not isinstance(data, dict):
            raise RelayError("Relay вернул неожиданный ответ")
        return data

    async def ensure_registered(self, force: bool = False) -> None:
        if self._registered and not force:
            return
        async with self._register_lock:
            if self._registered and not force:
                return
            await self._http_json(
                "POST",
                "/api/devices/register",
                json_body={
                    "deviceId": self.config.device_id,
                    "token": self.config.device_token,
                    "name": self.config.device_name,
                },
            )
            self._registered = True

    async def create_pairing(self, pair_id: str, proof: str, ttl_seconds: int = 600) -> dict[str, Any]:
        await self.ensure_registered()
        path = f"/api/devices/{quote(self.config.device_id, safe='')}/pairing"
        return await self._http_json(
            "POST", path,
            json_body={"pairId": pair_id, "proof": proof, "ttlSeconds": ttl_seconds},
            auth=True,
        )

    async def revoke_phones(self) -> int:
        path = f"/api/devices/{quote(self.config.device_id, safe='')}/phones"
        data = await self._http_json("DELETE", path, auth=True)
        revoked = data.get("revoked", 0)
        return int(revoked) if isinstance(revoked, int) else 0

    # ---- WebSocket ------------------------------------------------------
    async def send_json(self, obj: dict[str, Any]) -> bool:
        ws = self._ws
        if ws is None or not self._connected:
            return False
        try:
            await ws.send(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))
            return True
        except Exception as exc:
            logger.debug("Не удалось отправить JSON в relay: %s", type(exc).__name__)
            return False

    async def send_bytes(self, data: bytes) -> bool:
        ws = self._ws
        if ws is None or not self._connected:
            return False
        try:
            await ws.send(data)
            return True
        except Exception as exc:
            logger.debug("Не удалось отправить кадр в relay: %s", type(exc).__name__)
            return False

    async def _connect_ws(self) -> None:
        await self.ensure_registered()
        url = self.config.relay_url.strip()
        if not (url.startswith("ws://") or url.startswith("wss://")):
            raise RelayError("Некорректный relay_url: ожидается ws:// или wss://")
        ws = await websockets.connect(
            url,
            open_timeout=10,
            ping_interval=20,
            ping_timeout=20,
            close_timeout=3,
            max_size=MAX_WS_MESSAGE,
        )
        self._ws = ws
        try:
            await ws.send(json.dumps({
                "type": "auth", "role": "agent",
                "deviceId": self.config.device_id, "token": self.config.device_token,
            }))
            raw = await asyncio.wait_for(ws.recv(), timeout=AUTH_TIMEOUT)
            try:
                auth_msg = json.loads(raw) if isinstance(raw, str) else {}
            except json.JSONDecodeError:
                auth_msg = {}
            if auth_msg.get("type") != "auth_ok":
                raise RelayError("Relay отклонил подключение агента (проверьте токен устройства)")
            await self._notify_state(True, None)
            await self._on_message(auth_msg)
            while True:
                message = await ws.recv()
                if isinstance(message, (bytes, bytearray)):
                    if self._on_binary is not None:
                        await self._on_binary(bytes(message))
                    continue
                try:
                    obj = json.loads(message)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict):
                    await self._on_message(obj)
        finally:
            self._ws = None
            if not ws.close_code:
                try:
                    await ws.close()
                except Exception:
                    pass

    async def run(self) -> None:
        """Бесконечный цикл подключения с экспоненциальной задержкой."""
        backoff = 1.0
        while not self._stop_event.is_set():
            error: str | None = None
            try:
                await self._connect_ws()
                error = None
                backoff = 1.0
            except asyncio.CancelledError:
                raise
            except RelayError as exc:
                error = str(exc)
            except InvalidStatus as exc:
                error = f"Relay отклонил подключение (HTTP {exc.response.status_code}). Проверьте адрес relay."
            except ConnectionClosed as exc:
                error = f"Соединение с relay закрыто ({exc.code}). Переподключение…"
            except (OSError, asyncio.TimeoutError) as exc:
                error = f"Relay недоступен ({type(exc).__name__}). Переподключение…"
            except Exception as exc:  # noqa: BLE001 - цикл должен переживать любые сбои сети
                logger.exception("Непредвиденная ошибка relay-клиента")
                error = f"Ошибка связи с relay ({type(exc).__name__}). Переподключение…"
            if self._stop_event.is_set():
                break
            if error:
                logger.warning("%s", error)
                await self._notify_state(False, error)
            delay = min(backoff, 15.0) + random.uniform(0, 0.4)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
                break
            except asyncio.TimeoutError:
                pass
            backoff = min(backoff * 2.0, 15.0)
        await self._notify_state(False, None)

    def start(self) -> asyncio.Task[None]:
        if self._loop_task is None or self._loop_task.done():
            self._stop_event.clear()
            self._loop_task = asyncio.create_task(self.run(), name="exity-relay-client")
        return self._loop_task

    async def close(self) -> None:
        self._closed = True
        self._stop_event.set()
        ws = self._ws
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass
        task = self._loop_task
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        self._loop_task = None
        try:
            await self._http.aclose()
        except Exception:
            pass
        for waiter in self._connect_waiters:
            if not waiter.done():
                waiter.cancel()
        self._connect_waiters.clear()
        self._set_connected(False)

