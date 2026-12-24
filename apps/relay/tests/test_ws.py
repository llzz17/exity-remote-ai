"""WebSocket relay tests (protocol §2)."""

from __future__ import annotations

import json

import pytest
from starlette.websockets import WebSocketDisconnect

from helpers import (
    DEVICE_ID,
    DEVICE_ID_2,
    DEVICE_TOKEN,
    DEVICE_TOKEN_2,
    PAIR_ID,
    PAIR_ID_2,
    PROOF,
    PROOF_2,
    add_phone,
    auth_frame,
    presence,
    provision_device,
    revoke_phones,
)

AUTH_OK_KEYS = {"type", "role", "deviceId", "connectionId", "agentOnline", "phonesOnline"}
MB = 1024 * 1024


def handshake_agent(ws, device_id: str = DEVICE_ID, token: str = DEVICE_TOKEN) -> dict:
    ws.send_json(auth_frame("agent", device_id, token))
    reply = ws.receive_json()
    assert reply["type"] == "auth_ok", reply
    return reply


def handshake_phone(ws, token: str, device_id: str = DEVICE_ID) -> dict:
    ws.send_json(auth_frame("mobile", device_id, token))
    reply = ws.receive_json()
    assert reply["type"] == "auth_ok", reply
    return reply


def expect_unauthorized(client, first_message) -> None:
    """Connect, send ``first_message`` and expect auth_error + close 4401."""
    with client.websocket_connect("/ws") as ws:
        if isinstance(first_message, bytes):
            ws.send_bytes(first_message)
        elif isinstance(first_message, str):
            ws.send_text(first_message)
        else:
            ws.send_json(first_message)
        assert ws.receive_json() == {"type": "auth_error", "error": "unauthorized"}
        with pytest.raises(WebSocketDisconnect) as excinfo:
            ws.receive_json()
        assert excinfo.value.code == 4401


# ------------------------------------------------------------------ auth


def test_ws_auth_failures_send_auth_error_and_close_4401(client):
    ctx = provision_device(client)
    other = provision_device(
        client,
        device_id=DEVICE_ID_2,
        token=DEVICE_TOKEN_2,
        name="Other PC",
        pair_id=PAIR_ID_2,
        proof=PROOF_2,
    )

    cases = [
        # wrong / unknown token
        {"type": "auth", "role": "agent", "deviceId": DEVICE_ID, "token": "wrong-token-000000000000000001"},
        {"type": "auth", "role": "mobile", "deviceId": DEVICE_ID, "token": "wrong-token-000000000000000001"},
        # role / credential confusion
        {"type": "auth", "role": "agent", "deviceId": DEVICE_ID, "token": ctx["phoneToken"]},
        {"type": "auth", "role": "mobile", "deviceId": DEVICE_ID, "token": DEVICE_TOKEN},
        # wrong device binding
        {"type": "auth", "role": "agent", "deviceId": DEVICE_ID_2, "token": DEVICE_TOKEN},
        {"type": "auth", "role": "mobile", "deviceId": DEVICE_ID, "token": other["phoneToken"]},
        {"type": "auth", "role": "mobile", "deviceId": DEVICE_ID_2, "token": ctx["phoneToken"]},
        # malformed auth payloads
        {"type": "auth", "role": "admin", "deviceId": DEVICE_ID, "token": DEVICE_TOKEN},
        {"type": "auth", "role": "agent", "deviceId": DEVICE_ID},
        {"type": "auth", "role": "agent", "deviceId": DEVICE_ID, "token": "short"},
        {"type": "auth", "role": "agent", "token": DEVICE_TOKEN},
        # not an auth frame at all
        {"type": "data", "payload": {"n": "bg", "c": "Yw"}},
        {},
    ]
    for case in cases:
        expect_unauthorized(client, case)

    # Malformed JSON / empty text / binary first frame are rejected the same way.
    expect_unauthorized(client, '{"type": "auth", "role": "agent"')
    expect_unauthorized(client, "")
    expect_unauthorized(client, b"\x00" * 32)
    expect_unauthorized(client, b"not json")


def test_ws_auth_ok_fields_and_presence_on_join_and_leave(client):
    ctx = provision_device(client)
    with client.websocket_connect("/ws") as agent:
        ok = handshake_agent(agent)
        assert set(ok) == AUTH_OK_KEYS
        assert ok["role"] == "agent"
        assert ok["deviceId"] == DEVICE_ID
        assert isinstance(ok["connectionId"], str) and len(ok["connectionId"]) >= 8
        assert ok["agentOnline"] is True
        assert ok["phonesOnline"] == 0
        assert agent.receive_json() == presence(True, 0)

        with client.websocket_connect("/ws") as phone:
            phone_ok = handshake_phone(phone, ctx["phoneToken"])
            assert set(phone_ok) == AUTH_OK_KEYS
            assert phone_ok["role"] == "mobile"
            assert phone_ok["deviceId"] == DEVICE_ID
            assert phone_ok["connectionId"] != ok["connectionId"]
            assert phone_ok["agentOnline"] is True
            assert phone_ok["phonesOnline"] == 1
            # Both roles are told about the join.
            assert phone.receive_json() == presence(True, 1)
            assert agent.receive_json() == presence(True, 1)
        # Phone disconnected: agent is told about the leave.
        assert agent.receive_json() == presence(True, 0)


def test_ws_phone_can_connect_before_agent_and_presence_follows(client):
    ctx = provision_device(client)
    with client.websocket_connect("/ws") as phone:
        ok = handshake_phone(phone, ctx["phoneToken"])
        assert ok["agentOnline"] is False
        assert ok["phonesOnline"] == 1
        assert phone.receive_json() == presence(False, 1)

        # No agent yet: data from the phone is silently dropped, not an error.
        phone.send_json({"type": "data", "payload": {"n": "bg", "c": "Yw"}})

        with client.websocket_connect("/ws") as agent:
            agent_ok = handshake_agent(agent)
            assert agent_ok["agentOnline"] is True
            assert agent_ok["phonesOnline"] == 1
            assert agent.receive_json() == presence(True, 1)
            assert phone.receive_json() == presence(True, 1)

            agent.send_json({"type": "data", "payload": {"n": "bg", "c": "Yw"}})
            assert phone.receive_json() == {
                "type": "data",
                "from": "agent",
                "payload": {"n": "bg", "c": "Yw"},
            }
        # Agent left.
        assert phone.receive_json() == presence(False, 1)


# --------------------------------------------------------------- forwarding


def test_data_forwarding_adds_server_side_from_and_strips_client_fields(client):
    ctx = provision_device(client)
    with client.websocket_connect("/ws") as agent:
        handshake_agent(agent)
        assert agent.receive_json() == presence(True, 0)
        with client.websocket_connect("/ws") as phone:
            handshake_phone(phone, ctx["phoneToken"])
            assert phone.receive_json() == presence(True, 1)
            assert agent.receive_json() == presence(True, 1)

            # mobile -> agent with spoofed "from" and extra fields everywhere
            phone.send_json(
                {
                    "type": "data",
                    "from": "agent",
                    "to": "somebody",
                    "id": 123,
                    "payload": {"n": "bm9uY2U", "c": "Y2lwaGVy", "from": "agent", "extra": True},
                }
            )
            assert agent.receive_json() == {
                "type": "data",
                "from": "mobile",
                "payload": {"n": "bm9uY2U", "c": "Y2lwaGVy"},
            }

            # agent -> mobile with a spoofed "from" too
            agent.send_json(
                {
                    "type": "data",
                    "from": "mobile",
                    "payload": {"n": "bg", "c": "Yw"},
                }
            )
            assert phone.receive_json() == {
                "type": "data",
                "from": "agent",
                "payload": {"n": "bg", "c": "Yw"},
            }

            # Raw frame from the server has the exact protocol key order:
            # {"type":"data","from":"mobile","payload":{"n":...,"c":...}}
            phone.send_json({"type": "data", "payload": {"n": "a", "c": "b"}})
            raw = agent.receive_text()
            assert raw == '{"type":"data","from":"mobile","payload":{"n":"a","c":"b"}}'


def test_data_is_delivered_to_every_phone_from_agent_and_single_agent_from_phone(client):
    ctx = provision_device(client)
    second = add_phone(client, DEVICE_ID, PAIR_ID, PROOF)
    with client.websocket_connect("/ws") as agent:
        handshake_agent(agent)
        assert agent.receive_json() == presence(True, 0)
        with client.websocket_connect("/ws") as phone_a, client.websocket_connect("/ws") as phone_b:
            handshake_phone(phone_a, ctx["phoneToken"])
            assert phone_a.receive_json() == presence(True, 1)
            assert agent.receive_json() == presence(True, 1)
            handshake_phone(phone_b, second["phoneToken"])
            assert phone_b.receive_json() == presence(True, 2)
            assert agent.receive_json() == presence(True, 2)
            assert phone_a.receive_json() == presence(True, 2)

            agent.send_json({"type": "data", "payload": {"n": "bg", "c": "Yw"}})
            expected = {"type": "data", "from": "agent", "payload": {"n": "bg", "c": "Yw"}}
            assert phone_a.receive_json() == expected
            assert phone_b.receive_json() == expected

            # A phone's data goes to the agent only (the other phone sees nothing).
            phone_a.send_json({"type": "data", "payload": {"n": "n1", "c": "c1"}})
            assert agent.receive_json() == {
                "type": "data",
                "from": "mobile",
                "payload": {"n": "n1", "c": "c1"},
            }
            phone_b.send_json({"type": "data", "payload": {"n": "n2", "c": "c2"}})
            assert agent.receive_json() == {
                "type": "data",
                "from": "mobile",
                "payload": {"n": "n2", "c": "c2"},
            }
        # The phones close one after another (phone_b first, then phone_a).
        assert agent.receive_json() == presence(True, 1)
        assert agent.receive_json() == presence(True, 0)


def test_malformed_and_oversized_data_frames_are_ignored(client):
    ctx = provision_device(client)
    with client.websocket_connect("/ws") as agent, client.websocket_connect("/ws") as phone:
        handshake_agent(agent)
        assert agent.receive_json() == presence(True, 0)
        handshake_phone(phone, ctx["phoneToken"])
        assert phone.receive_json() == presence(True, 1)
        assert agent.receive_json() == presence(True, 1)

        bad_texts = [
            "not json at all",
            "[]",
            '"just a string"',
            json.dumps({"type": "data"}),
            json.dumps({"type": "data", "payload": "nope"}),
            json.dumps({"type": "data", "payload": {"n": 123, "c": "Yw"}}),
            json.dumps({"type": "data", "payload": {"n": "bg", "c": 5}}),
            json.dumps({"type": "data", "payload": {"n": "bg"}}),
            json.dumps({"type": "data", "payload": {"n": "", "c": "Yw"}}),
            json.dumps({"type": "data", "payload": {"n": "bg", "c": ""}}),
            json.dumps({"type": "data", "payload": {"n": "x" * 1025, "c": "Yw"}}),
            # c length cap: 2,000,000 chars allowed, more is rejected.
            json.dumps({"type": "data", "payload": {"n": "bg", "c": "c" * 2_000_001}}),
            json.dumps({"type": "unknown", "payload": {"n": "bg", "c": "Yw"}}),
            # A second "auth" frame on an authenticated socket is ignored.
            json.dumps(auth_frame("agent", DEVICE_ID, DEVICE_TOKEN)),
            # Oversized text frame (> 4 MiB).
            "x" * (4 * MB + 1),
        ]
        for text in bad_texts:
            phone.send_text(text)

        # A valid frame right after must be the first thing the agent sees.
        phone.send_json({"type": "data", "payload": {"n": "valid-nonce", "c": "valid-cipher"}})
        assert agent.receive_json() == {
            "type": "data",
            "from": "mobile",
            "payload": {"n": "valid-nonce", "c": "valid-cipher"},
        }


def test_payload_at_ciphertext_cap_is_accepted(client):
    ctx = provision_device(client)
    with client.websocket_connect("/ws") as agent, client.websocket_connect("/ws") as phone:
        handshake_agent(agent)
        assert agent.receive_json() == presence(True, 0)
        handshake_phone(phone, ctx["phoneToken"])
        assert phone.receive_json() == presence(True, 1)
        assert agent.receive_json() == presence(True, 1)

        ciphertext = "c" * 2_000_000
        phone.send_json({"type": "data", "payload": {"n": "bg", "c": ciphertext}})
        forwarded = agent.receive_json()
        assert forwarded["from"] == "mobile"
        assert forwarded["payload"]["c"] == ciphertext


# ------------------------------------------------------------------- binary


def test_binary_frames_forwarded_agent_to_all_phones_and_mobile_binary_ignored(client):
    ctx = provision_device(client)
    second = add_phone(client, DEVICE_ID, PAIR_ID, PROOF)
    with client.websocket_connect("/ws") as agent:
        handshake_agent(agent)
        assert agent.receive_json() == presence(True, 0)
        with client.websocket_connect("/ws") as phone_a, client.websocket_connect("/ws") as phone_b:
            handshake_phone(phone_a, ctx["phoneToken"])
            assert phone_a.receive_json() == presence(True, 1)
            assert agent.receive_json() == presence(True, 1)
            handshake_phone(phone_b, second["phoneToken"])
            assert phone_b.receive_json() == presence(True, 2)
            assert agent.receive_json() == presence(True, 2)
            assert phone_a.receive_json() == presence(True, 2)

            frame = bytes(range(12)) + b"ciphertext-and-tag"
            agent.send_bytes(frame)
            assert phone_a.receive_bytes() == frame
            assert phone_b.receive_bytes() == frame

            # Binary from a phone is ignored. The agent's next message is the
            # JSON frame sent after it (i.e. the binary never reached it).
            phone_a.send_bytes(b"binary-from-mobile")
            phone_a.send_json({"type": "data", "payload": {"n": "bg", "c": "Yw"}})
            assert agent.receive_json() == {
                "type": "data",
                "from": "mobile",
                "payload": {"n": "bg", "c": "Yw"},
            }

            # And phones are not sent their own/other phones' binary frames:
            # the next thing phone_b receives is the agent's JSON data.
            agent.send_json({"type": "data", "payload": {"n": "after", "c": "binary"}})
            assert phone_a.receive_json() == {
                "type": "data",
                "from": "agent",
                "payload": {"n": "after", "c": "binary"},
            }
            assert phone_b.receive_json() == {
                "type": "data",
                "from": "agent",
                "payload": {"n": "after", "c": "binary"},
            }


def test_oversized_binary_frame_from_agent_is_rejected(client):
    ctx = provision_device(client)
    with client.websocket_connect("/ws") as agent, client.websocket_connect("/ws") as phone:
        handshake_agent(agent)
        assert agent.receive_json() == presence(True, 0)
        handshake_phone(phone, ctx["phoneToken"])
        assert phone.receive_json() == presence(True, 1)
        assert agent.receive_json() == presence(True, 1)

        agent.send_bytes(b"\x00" * (4 * MB + 1))
        good = b"\x01" * 12 + b"tag-tag-tag-tag-tag"
        agent.send_bytes(good)
        assert phone.receive_bytes() == good


# ---------------------------------------------------------------- replacement


def test_second_agent_replaces_first_agent_connection(client):
    ctx = provision_device(client)
    with client.websocket_connect("/ws") as agent1:
        handshake_agent(agent1)
        assert agent1.receive_json() == presence(True, 0)
        with client.websocket_connect("/ws") as phone:
            handshake_phone(phone, ctx["phoneToken"])
            assert phone.receive_json() == presence(True, 1)
            assert agent1.receive_json() == presence(True, 1)

            with client.websocket_connect("/ws") as agent2:
                ok2 = handshake_agent(agent2)
                assert ok2["role"] == "agent"
                assert ok2["agentOnline"] is True
                assert ok2["phonesOnline"] == 1
                # Presence after replacement is broadcast to the remaining connections.
                assert agent2.receive_json() == presence(True, 1)
                assert phone.receive_json() == presence(True, 1)

                # The displaced agent socket is closed with code 4001.
                with pytest.raises(WebSocketDisconnect) as excinfo:
                    agent1.receive_json()
                assert excinfo.value.code == 4001

                # Data now flows between the phone and the new agent.
                phone.send_json({"type": "data", "payload": {"n": "n-new", "c": "c-new"}})
                assert agent2.receive_json() == {
                    "type": "data",
                    "from": "mobile",
                    "payload": {"n": "n-new", "c": "c-new"},
                }
                agent2.send_json({"type": "data", "payload": {"n": "n-back", "c": "c-back"}})
                assert phone.receive_json() == {
                    "type": "data",
                    "from": "agent",
                    "payload": {"n": "n-back", "c": "c-back"},
                }
            # agent2 left while the phone stayed: presence drops to no agent.
            assert phone.receive_json() == presence(False, 1)


# ------------------------------------------------------------------- revoke


def test_revoke_closes_phone_sockets_and_invalidates_phone_tokens(client):
    ctx = provision_device(client)
    # A second phone token that is not connected stays valid until revoked.
    idle = add_phone(client, DEVICE_ID, PAIR_ID, PROOF)
    with client.websocket_connect("/ws") as agent:
        handshake_agent(agent)
        assert agent.receive_json() == presence(True, 0)
        with client.websocket_connect("/ws") as phone:
            handshake_phone(phone, ctx["phoneToken"])
            assert phone.receive_json() == presence(True, 1)
            assert agent.receive_json() == presence(True, 1)

            response = revoke_phones(client)
            assert response.status_code == 200
            assert response.json() == {"ok": True, "revoked": 2}

            # The connected phone is force-closed...
            with pytest.raises(WebSocketDisconnect) as excinfo:
                phone.receive_json()
            assert excinfo.value.code == 4403
            # ...and the agent is told that no phones are online anymore.
            assert agent.receive_json() == presence(True, 0)

        # Revoked phone tokens can no longer authenticate.
        expect_unauthorized(client, auth_frame("mobile", DEVICE_ID, ctx["phoneToken"]))
        expect_unauthorized(client, auth_frame("mobile", DEVICE_ID, idle["phoneToken"]))

        # The device token is unaffected: the agent session is still usable.
        with client.websocket_connect("/ws") as second_agent:
            # A second agent replaces the first one; that only works because
            # the device token was not revoked.
            ok = handshake_agent(second_agent)
            assert ok["agentOnline"] is True
            assert ok["phonesOnline"] == 0
        with pytest.raises(WebSocketDisconnect) as excinfo:
            agent.receive_json()
        assert excinfo.value.code == 4001


def test_revoked_phone_token_is_rejected_on_websocket(client):
    ctx = provision_device(client)
    assert revoke_phones(client).json() == {"ok": True, "revoked": 1}
    expect_unauthorized(client, auth_frame("mobile", DEVICE_ID, ctx["phoneToken"]))
    # Pairing is still usable until it expires: claim again -> new token works.
    from helpers import claim_pairing

    fresh = claim_pairing(client).json()
    with client.websocket_connect("/ws") as phone:
        ok = handshake_phone(phone, fresh["phoneToken"])
        assert ok["agentOnline"] is False
        assert ok["phonesOnline"] == 1
