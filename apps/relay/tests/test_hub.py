"""Hub unit tests: queue policy, envelope validation and routing rules."""

from __future__ import annotations

import asyncio
import json

import pytest

from exity_relay.hub import (
    MAX_WS_MESSAGE_BYTES,
    OUTBOUND_QUEUE_MAXSIZE,
    Connection,
    Hub,
    data_envelope,
    parse_data_message,
)

DEVICE = "device-0001"


class FakeWebSocket:
    """Just enough of Starlette's WebSocket for the hub's pure logic."""

    def __init__(self) -> None:
        self.sent_text: list[str] = []
        self.sent_bytes: list[bytes] = []
        self.closed_codes: list[int] = []

    async def send_text(self, data: str) -> None:
        self.sent_text.append(data)

    async def send_bytes(self, data: bytes) -> None:
        self.sent_bytes.append(data)

    async def close(self, code: int = 1000) -> None:
        self.closed_codes.append(code)


def make_conn(hub: Hub, role: str, device_id: str = DEVICE) -> tuple[Connection, FakeWebSocket]:
    ws = FakeWebSocket()
    conn = Connection(
        role=role,
        device_id=device_id,
        connection_id=hub.new_connection_id(),
        ws=ws,  # type: ignore[arg-type]
    )
    return conn, ws


def drain_text(conn: Connection) -> list[str]:
    out: list[str] = []
    while not conn.queue.empty():
        item = conn.queue.get_nowait()
        assert item.kind == "text"
        assert isinstance(item.data, str)
        out.append(item.data)
    return out


def drain_bytes(conn: Connection) -> list[bytes]:
    out: list[bytes] = []
    while not conn.queue.empty():
        item = conn.queue.get_nowait()
        assert item.kind == "bytes"
        assert isinstance(item.data, bytes)
        out.append(item.data)
    return out


# ---------------------------------------------------------------- validation


def test_parse_data_message_accepts_valid_envelopes_and_ignores_extras():
    assert parse_data_message({"type": "data", "payload": {"n": "nonce", "c": "cipher"}}) == (
        "nonce",
        "cipher",
    )
    # Extra fields (including a spoofed "from") are irrelevant to validation.
    assert parse_data_message(
        {"type": "data", "from": "agent", "payload": {"n": "n", "c": "c", "x": 1}}
    ) == ("n", "c")
    # Boundary: c of exactly 2,000,000 chars is accepted, 2,000,001 is not.
    assert parse_data_message({"type": "data", "payload": {"n": "n", "c": "c" * 2_000_000}})
    assert parse_data_message({"type": "data", "payload": {"n": "n", "c": "c" * 2_000_001}}) is None


@pytest.mark.parametrize(
    "message",
    [
        None,
        [],
        "data",
        {},
        {"type": "auth"},
        {"type": "data"},
        {"type": "data", "payload": None},
        {"type": "data", "payload": "n:c"},
        {"type": "data", "payload": []},
        {"type": "data", "payload": {}},
        {"type": "data", "payload": {"n": "n"}},
        {"type": "data", "payload": {"c": "c"}},
        {"type": "data", "payload": {"n": 1, "c": "c"}},
        {"type": "data", "payload": {"n": "n", "c": 2}},
        {"type": "data", "payload": {"n": None, "c": "c"}},
        {"type": "data", "payload": {"n": "", "c": "c"}},
        {"type": "data", "payload": {"n": "n", "c": ""}},
        {"type": "data", "payload": {"n": "x" * 1025, "c": "c"}},
    ],
)
def test_parse_data_message_rejects_malformed_envelopes(message):
    assert parse_data_message(message) is None


def test_data_envelope_shape_is_server_built():
    envelope = data_envelope("mobile", "nonce", "cipher")
    assert envelope == {"type": "data", "from": "mobile", "payload": {"n": "nonce", "c": "cipher"}}
    assert list(envelope) == ["type", "from", "payload"]
    assert list(envelope["payload"]) == ["n", "c"]


# ------------------------------------------------------------------- routing


async def test_forward_data_only_reaches_the_opposite_role():
    hub = Hub()
    agent, _ = make_conn(hub, "agent")
    phone_a, _ = make_conn(hub, "mobile")
    phone_b, _ = make_conn(hub, "mobile")
    hub._connections[DEVICE] = [agent, phone_a, phone_b]

    await hub._handle_text(
        phone_a,
        json.dumps({"type": "data", "from": "agent", "payload": {"n": "n1", "c": "c1"}, "x": 1}),
    )
    assert drain_text(agent) == [
        '{"type":"data","from":"mobile","payload":{"n":"n1","c":"c1"}}'
    ]
    # Other phones never see another phone's envelope.
    assert phone_a.queue.empty() and phone_b.queue.empty()

    await hub._handle_text(agent, json.dumps({"type": "data", "from": "mobile", "payload": {"n": "n2", "c": "c2"}}))
    expected = '{"type":"data","from":"agent","payload":{"n":"n2","c":"c2"}}'
    assert drain_text(phone_a) == [expected]
    assert drain_text(phone_b) == [expected]
    assert agent.queue.empty()


async def test_data_for_offline_peer_and_invalid_frames_are_dropped_silently():
    hub = Hub()
    phone, _ = make_conn(hub, "mobile")
    hub._connections[DEVICE] = [phone]

    # No agent online: nothing happens, no exception.
    await hub._handle_text(
        phone, json.dumps({"type": "data", "payload": {"n": "n", "c": "c"}})
    )
    # Other devices never receive anything.
    other_agent, _ = make_conn(hub, "agent", device_id="device-0002")
    hub._connections["device-0002"] = [other_agent]

    for text in (
        "not-json",
        "[]",
        json.dumps({"type": "data", "payload": {"n": 5, "c": "c"}}),
        json.dumps({"type": "auth", "role": "agent"}),
        "x" * (MAX_WS_MESSAGE_BYTES + 1),
    ):
        await hub._handle_text(phone, text)

    assert phone.queue.empty()
    assert other_agent.queue.empty()
    assert hub._connections["device-0002"] == [other_agent]


def test_binary_rules_agent_to_mobile_only():
    hub = Hub()
    agent, _ = make_conn(hub, "agent")
    phone, _ = make_conn(hub, "mobile")
    hub._connections[DEVICE] = [agent, phone]

    frame = b"\x00" * 12 + b"tag"
    hub._handle_binary(agent, frame)
    assert drain_bytes(phone) == [frame]
    assert agent.queue.empty()

    # Binary from a phone is ignored.
    hub._handle_binary(phone, b"from-phone")
    assert agent.queue.empty() and phone.queue.empty()

    # Oversized binary frames from the agent are rejected.
    hub._handle_binary(agent, b"\x00" * (MAX_WS_MESSAGE_BYTES + 1))
    assert phone.queue.empty()

    # Exactly 4 MiB is still accepted.
    big = b"\x00" * MAX_WS_MESSAGE_BYTES
    hub._handle_binary(agent, big)
    assert drain_bytes(phone) == [big]


# --------------------------------------------------------------- queue policy


def test_binary_frames_evict_oldest_when_outbound_queue_is_full():
    hub = Hub()
    phone, _ = make_conn(hub, "mobile")
    results = [hub.enqueue_frame(phone, bytes([i])) for i in range(OUTBOUND_QUEUE_MAXSIZE + 5)]
    assert results.count(True) == OUTBOUND_QUEUE_MAXSIZE + 5
    assert results.count(False) == 0
    assert phone.dropped_frames == 5
    assert phone.queue.qsize() == OUTBOUND_QUEUE_MAXSIZE
    # The oldest frames were evicted; the newest ones (and freshest frame) are kept.
    kept = drain_bytes(phone)
    assert kept == [bytes([i]) for i in range(5, OUTBOUND_QUEUE_MAXSIZE + 5)]
    assert kept[-1] == bytes([OUTBOUND_QUEUE_MAXSIZE + 4])


async def test_text_enqueue_waits_for_room_instead_of_dropping():
    hub = Hub()
    phone, _ = make_conn(hub, "mobile")
    for i in range(OUTBOUND_QUEUE_MAXSIZE):
        assert hub.enqueue_frame(phone, bytes([i]))

    task = asyncio.create_task(hub.enqueue_text(phone, '{"type":"presence"}'))
    await asyncio.sleep(0)
    assert not task.done()  # queue is full: reliable enqueue waits
    # Binary enqueue never blocks: it evicts the oldest binary frame instead.
    assert hub.enqueue_frame(phone, b"fresh") is True
    assert phone.dropped_frames == 1

    phone.queue.get_nowait()
    assert await asyncio.wait_for(task, 1.0) is True
    assert phone.queue.qsize() == OUTBOUND_QUEUE_MAXSIZE
    items = []
    while not phone.queue.empty():
        items.append(phone.queue.get_nowait())
    # The waiting text frame took the freed slot behind the remaining frames.
    assert len(items) == OUTBOUND_QUEUE_MAXSIZE
    assert all(item.kind == "bytes" for item in items[:-1])
    assert items[-1].kind == "text" and items[-1].data == '{"type":"presence"}'
    assert any(item.kind == "bytes" and item.data == b"fresh" for item in items)


async def test_counts_and_forward_frame_skip_offline_devices():
    hub = Hub()
    agent, _ = make_conn(hub, "agent")
    phone_a, _ = make_conn(hub, "mobile")
    phone_b, _ = make_conn(hub, "mobile")
    hub._connections[DEVICE] = [agent, phone_a, phone_b]

    assert hub.counts(DEVICE) == (True, 2)
    assert hub.counts("device-other") == (False, 0)

    frame = b"frame-bytes"
    assert hub.forward_frame_to_phones(DEVICE, frame) == 2
    assert hub.forward_frame_to_phones("device-other", frame) == 0
    assert drain_bytes(phone_a) == [frame]
    assert drain_bytes(phone_b) == [frame]


async def test_writer_loop_sends_queued_frames_in_order():
    hub = Hub()
    phone, ws = make_conn(hub, "mobile")
    hub._connections[DEVICE] = [phone]
    hub.start_writer(phone)
    try:
        assert await hub.enqueue_text(phone, '{"type":"presence","agentOnline":true,"phonesOnline":0}')
        assert hub.enqueue_frame(phone, b"bin-1")
        assert hub.enqueue_frame(phone, b"bin-2")
        for _ in range(50):
            if len(ws.sent_bytes) == 2 and len(ws.sent_text) == 1:
                break
            await asyncio.sleep(0.01)
        assert ws.sent_text == ['{"type":"presence","agentOnline":true,"phonesOnline":0}']
        assert ws.sent_bytes == [b"bin-1", b"bin-2"]
    finally:
        await hub.leave(phone)
    assert hub.counts(DEVICE) == (False, 0)
    assert phone.writer_task is None
