"""In-memory WebSocket hub.

Each connection owns an outbound queue drained by exactly one writer task, so
concurrent producers (forwarded envelopes, presence broadcasts, binary screen
frames) never call ``send_*`` on the same socket at the same time.

Queueing policy
---------------
* **JSON / text frames** are enqueued reliably: ``enqueue_text`` waits for room
  in the queue. If the queue stays full for ``JSON_ENQUEUE_TIMEOUT_SECONDS``
  the peer is too slow to keep up and is evicted instead of letting memory
  grow without bound or silently losing control messages.
* **Binary frames** (agent -> mobile only) are enqueued with ``put_nowait``.
  When the queue is full the **oldest** binary frame is evicted to make room
  for the newest one (matching protocol §2 "при переполнении очереди кадр
  отбрасывается"): latency beats completeness for video frames, the freshest
  frame always gets through, and the reader is never blocked. Text frames are
  never evicted by this policy.

The hub never looks at E2E keys; it only validates envelope shapes and forwards
ciphertext.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import secrets
from dataclasses import dataclass, field
from typing import Any, Literal

from starlette.websockets import WebSocket, WebSocketDisconnect

from .security import mask_id

logger = logging.getLogger("exity_relay.hub")

Role = Literal["agent", "mobile"]
FrameKind = Literal["text", "bytes"]

MAX_WS_MESSAGE_BYTES = 4 * 1024 * 1024
"""Protocol §2: maximum WebSocket message size (4 MiB)."""

MAX_PAYLOAD_NONCE_CHARS = 1024
MAX_PAYLOAD_CIPHERTEXT_CHARS = 2_000_000

OUTBOUND_QUEUE_MAXSIZE = 32
JSON_ENQUEUE_TIMEOUT_SECONDS = 5.0

CLOSE_CODE_GOING_AWAY = 1001
CLOSE_CODE_INTERNAL_ERROR = 1011
CLOSE_CODE_REPLACED = 4001
CLOSE_CODE_REVOKED = 4403


def _dumps(value: dict[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


@dataclass(frozen=True)
class OutboundFrame:
    kind: FrameKind
    data: str | bytes


@dataclass(eq=False)
class Connection:
    """One authenticated WebSocket connection (identity equality)."""

    role: Role
    device_id: str
    connection_id: str
    ws: WebSocket
    queue: asyncio.Queue[OutboundFrame] = field(
        default_factory=lambda: asyncio.Queue(maxsize=OUTBOUND_QUEUE_MAXSIZE)
    )
    writer_task: asyncio.Task[None] | None = None
    removed: bool = False
    closed: bool = False
    dropped_frames: int = 0


def parse_data_message(message: Any) -> tuple[str, str] | None:
    """Validate a client ``data`` envelope; return ``(n, c)`` or ``None``.

    Only ``payload.n`` and ``payload.c`` are read: any client-supplied
    ``from``/``to`` field is ignored because the relay rebuilds the envelope.
    """
    if not isinstance(message, dict) or message.get("type") != "data":
        return None
    payload = message.get("payload")
    if not isinstance(payload, dict):
        return None
    nonce = payload.get("n")
    ciphertext = payload.get("c")
    if not isinstance(nonce, str) or not isinstance(ciphertext, str):
        return None
    if not nonce or len(nonce) > MAX_PAYLOAD_NONCE_CHARS:
        return None
    if not ciphertext or len(ciphertext) > MAX_PAYLOAD_CIPHERTEXT_CHARS:
        return None
    return nonce, ciphertext


def data_envelope(from_role: Role, nonce: str, ciphertext: str) -> dict[str, Any]:
    """Server-built ``data`` envelope with the authoritative ``from``."""
    return {"type": "data", "from": from_role, "payload": {"n": nonce, "c": ciphertext}}


def presence_message(agent_online: bool, phones_online: int) -> dict[str, Any]:
    return {"type": "presence", "agentOnline": agent_online, "phonesOnline": phones_online}


class Hub:
    """Registry of live connections per device plus forwarding logic."""

    def __init__(self) -> None:
        self._connections: dict[str, list[Connection]] = {}

    # --------------------------------------------------------------- registry

    def new_connection_id(self) -> str:
        return "c_" + secrets.token_hex(12)

    def _device_connections(self, device_id: str) -> list[Connection]:
        return self._connections.get(device_id, [])

    def counts(self, device_id: str) -> tuple[bool, int]:
        """Return ``(agentOnline, phonesOnline)`` for a device."""
        agent_online = False
        phones_online = 0
        for conn in self._device_connections(device_id):
            if conn.role == "agent":
                agent_online = True
            else:
                phones_online += 1
        return agent_online, phones_online

    def _unregister(self, conn: Connection) -> bool:
        """Remove ``conn`` from the registry (idempotent, synchronous)."""
        if conn.removed:
            return False
        conn.removed = True
        conns = self._connections.get(conn.device_id)
        if conns is not None:
            try:
                conns.remove(conn)
            except ValueError:
                pass
            if not conns:
                self._connections.pop(conn.device_id, None)
        return True

    async def join(self, conn: Connection) -> tuple[bool, int]:
        """Register a freshly authenticated connection and announce presence.

        A new agent displaces any previous agent connection of the same device
        (protocol allows a single agent); the old socket is closed with code
        4001 without a presence broadcast of its own (the join broadcast covers
        the resulting state). The ``presence`` frame is queued for every
        connection of the device, including ``conn`` itself: the caller must
        send ``auth_ok`` directly on the socket *before* starting ``conn``'s
        writer, so the client sees ``auth_ok`` first and its queued presence
        right after. Returns the device's counts *including* ``conn``.
        """
        displaced: list[Connection] = []
        if conn.role == "agent":
            for existing in list(self._device_connections(conn.device_id)):
                if existing is not conn and existing.role == "agent" and self._unregister(existing):
                    displaced.append(existing)
        self._connections.setdefault(conn.device_id, []).append(conn)
        counts = self.counts(conn.device_id)
        for old in displaced:
            await self._close_connection(old, CLOSE_CODE_REPLACED)
        if displaced:
            logger.info(
                "displaced %d old agent connection(s) for device=%s",
                len(displaced),
                mask_id(conn.device_id),
            )
        await self.broadcast_presence(conn.device_id)
        return counts

    async def leave(self, conn: Connection) -> None:
        """Cleanup after the reader loop ends (idempotent)."""
        was_registered = self._unregister(conn)
        conn.closed = True
        await self._cancel_writer(conn)
        if was_registered:
            await self.broadcast_presence(conn.device_id)
            logger.info(
                "connection closed role=%s device=%s conn=%s dropped_frames=%d",
                conn.role,
                mask_id(conn.device_id),
                conn.connection_id,
                conn.dropped_frames,
            )

    async def _cancel_writer(self, conn: Connection) -> None:
        task = conn.writer_task
        conn.writer_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    async def _close_connection(self, conn: Connection, code: int) -> None:
        conn.closed = True
        await self._cancel_writer(conn)
        with contextlib.suppress(Exception):
            await conn.ws.close(code=code)

    async def _evict(self, conn: Connection) -> None:
        if self._unregister(conn):
            await self._close_connection(conn, CLOSE_CODE_INTERNAL_ERROR)

    # ---------------------------------------------------------------- outbound

    def start_writer(self, conn: Connection) -> None:
        """Start the single writer task draining ``conn.queue``."""
        if conn.writer_task is None or conn.writer_task.done():
            conn.writer_task = asyncio.create_task(
                self._writer_loop(conn), name=f"exity-relay-writer-{conn.connection_id}"
            )

    async def _writer_loop(self, conn: Connection) -> None:
        try:
            while True:
                item = await conn.queue.get()
                if item.kind == "text":
                    assert isinstance(item.data, str)
                    await conn.ws.send_text(item.data)
                else:
                    assert isinstance(item.data, bytes)
                    await conn.ws.send_bytes(item.data)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # socket closed, protocol error, ...
            logger.info(
                "writer stopped role=%s device=%s conn=%s (%s)",
                conn.role,
                mask_id(conn.device_id),
                conn.connection_id,
                type(exc).__name__,
            )
            # Wake the reader; it owns registry cleanup via hub.leave().
            conn.closed = True
            with contextlib.suppress(Exception):
                await conn.ws.close(code=CLOSE_CODE_INTERNAL_ERROR)

    async def enqueue_text(self, conn: Connection, text: str) -> bool:
        """Queue a text frame reliably. Evicts a peer that stays blocked."""
        if conn.removed:
            return False
        try:
            await asyncio.wait_for(
                conn.queue.put(OutboundFrame("text", text)),
                timeout=JSON_ENQUEUE_TIMEOUT_SECONDS,
            )
            return True
        except (TimeoutError, asyncio.QueueFull):
            logger.warning(
                "outbound queue stuck for %.1fs; evicting role=%s device=%s conn=%s",
                JSON_ENQUEUE_TIMEOUT_SECONDS,
                conn.role,
                mask_id(conn.device_id),
                conn.connection_id,
            )
            await self._evict(conn)
            return False

    def enqueue_frame(self, conn: Connection, data: bytes) -> bool:
        """Queue a binary frame, evicting the oldest binary frame if the queue is full.

        Keeping the newest frame instead of dropping it matters for live video:
        a stalled receiver otherwise stays behind an old queue and sees a frozen
        picture even though fresh frames are being produced.
        """
        if conn.removed:
            return False
        item = OutboundFrame("bytes", data)
        try:
            conn.queue.put_nowait(item)
            return True
        except asyncio.QueueFull:
            conn.dropped_frames += 1
            # asyncio.Queue is FIFO and its underlying deque is only touched
            # from the event-loop thread; drop the oldest binary entry.
            queue = conn.queue
            for index, queued in enumerate(queue._queue):  # type: ignore[attr-defined]
                if queued.kind == "bytes":
                    del queue._queue[index]  # type: ignore[attr-defined]
                    break
            else:
                # The queue is full of text frames only — never drop those.
                return False
            try:
                queue.put_nowait(item)
            except asyncio.QueueFull:
                return False
            return True

    # -------------------------------------------------------------- broadcasting

    async def broadcast_presence(self, device_id: str) -> None:
        """Send current presence to every connection of the device."""
        for _ in range(3):
            conns = list(self._device_connections(device_id))
            if not conns:
                return
            agent_online, phones_online = self.counts(device_id)
            text = _dumps(presence_message(agent_online, phones_online))
            dropped = False
            for conn in conns:
                if not await self.enqueue_text(conn, text):
                    dropped = True
            if not dropped:
                return

    async def forward_data(self, conn: Connection, nonce: str, ciphertext: str) -> bool:
        """Forward a JSON ``data`` envelope to the opposite role of the device."""
        target_role: Role = "mobile" if conn.role == "agent" else "agent"
        targets = [
            target
            for target in self._device_connections(conn.device_id)
            if target.role == target_role
        ]
        if not targets:
            return False
        text = _dumps(data_envelope(conn.role, nonce, ciphertext))
        delivered = False
        for target in targets:
            if await self.enqueue_text(target, text):
                delivered = True
        return delivered

    def forward_frame_to_phones(self, device_id: str, data: bytes) -> int:
        """Forward a binary frame from the agent to all phones (drop on full)."""
        delivered = 0
        for conn in self._device_connections(device_id):
            if conn.role == "mobile" and self.enqueue_frame(conn, data):
                delivered += 1
        return delivered

    async def disconnect_phones(self, device_id: str) -> int:
        """Close every mobile connection of a device (token revocation)."""
        phones = [
            conn for conn in self._device_connections(device_id) if conn.role == "mobile"
        ]
        evicted = [conn for conn in phones if self._unregister(conn)]
        for conn in evicted:
            await self._close_connection(conn, CLOSE_CODE_REVOKED)
        if evicted:
            await self.broadcast_presence(device_id)
            logger.info(
                "disconnected %d phone connection(s) for device=%s",
                len(evicted),
                mask_id(device_id),
            )
        return len(evicted)

    async def shutdown(self) -> None:
        """Close all connections (application shutdown)."""
        conns = [conn for conns in self._connections.values() for conn in conns]
        self._connections.clear()
        for conn in conns:
            conn.removed = True
        for conn in conns:
            await self._close_connection(conn, CLOSE_CODE_GOING_AWAY)

    # ------------------------------------------------------------------ reader

    async def read_loop(self, conn: Connection) -> None:
        """Read frames from an authenticated connection until it disconnects."""
        try:
            while True:
                message = await conn.ws.receive()
                message_type = message.get("type")
                if message_type == "websocket.disconnect":
                    break
                if message_type != "websocket.receive":
                    continue
                text = message.get("text")
                data = message.get("bytes")
                if text is not None:
                    await self._handle_text(conn, text)
                elif data is not None:
                    self._handle_binary(conn, data)
        except WebSocketDisconnect:
            pass
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # e.g. RuntimeError: receive after close
            logger.info(
                "reader stopped role=%s device=%s conn=%s (%s)",
                conn.role,
                mask_id(conn.device_id),
                conn.connection_id,
                type(exc).__name__,
            )
        finally:
            await self.leave(conn)

    async def _handle_text(self, conn: Connection, text: str) -> None:
        if len(text.encode("utf-8")) > MAX_WS_MESSAGE_BYTES:
            logger.warning(
                "dropped oversized text frame (%d chars) role=%s device=%s conn=%s",
                len(text),
                conn.role,
                mask_id(conn.device_id),
                conn.connection_id,
            )
            return
        try:
            message = json.loads(text)
        except (ValueError, TypeError):
            logger.debug("ignoring non-JSON text frame role=%s conn=%s", conn.role, conn.connection_id)
            return
        if not isinstance(message, dict):
            return
        message_type = message.get("type")
        if message_type == "data":
            parsed = parse_data_message(message)
            if parsed is None:
                logger.debug(
                    "ignoring malformed data frame role=%s device=%s conn=%s",
                    conn.role,
                    mask_id(conn.device_id),
                    conn.connection_id,
                )
                return
            nonce, ciphertext = parsed
            await self.forward_data(conn, nonce, ciphertext)
        elif message_type == "auth":
            # Authentication is only honoured as the first frame.
            logger.debug("ignoring duplicate auth frame conn=%s", conn.connection_id)
        # Unknown message types are ignored for forward compatibility.

    def _handle_binary(self, conn: Connection, data: bytes) -> None:
        if conn.role != "agent":
            # Binary frames are agent -> relay -> mobile only.
            return
        if not data:
            return
        if len(data) > MAX_WS_MESSAGE_BYTES:
            logger.warning(
                "rejected binary frame of %d bytes (> %d) device=%s conn=%s",
                len(data),
                MAX_WS_MESSAGE_BYTES,
                mask_id(conn.device_id),
                conn.connection_id,
            )
            return
        self.forward_frame_to_phones(conn.device_id, data)
