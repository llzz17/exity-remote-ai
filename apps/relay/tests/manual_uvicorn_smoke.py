"""Manual end-to-end smoke check against a REAL uvicorn relay process.

Not collected by pytest (the file name does not start with ``test_``). It
complements the TestClient suite by exercising the actual uvicorn + websockets
transport (proxy headers, 4 MiB frame limit, server-initiated closes).

Usage (from the repository root, relay already running on 127.0.0.1:8799):

    .venv\\Scripts\\python.exe apps\\relay\\tests\\manual_uvicorn_smoke.py http://127.0.0.1:8799
"""

from __future__ import annotations

import asyncio
import json
import sys
import time

import httpx
import websockets


async def main(base_url: str) -> None:
    ws_url = base_url.replace("http://", "ws://").replace("https://", "wss://") + "/ws"
    device_id = "smoke-device-0001"
    device_token = "smoke-device-token-0000000000000001"
    pair_id = "smoke-pair-00000000000000000001"
    proof = "smoke-proof-000000000000000000000001"

    async with httpx.AsyncClient(base_url=base_url, timeout=10) as http:
        health = await http.get("/api/health")
        assert health.status_code == 200, health.text
        assert health.json() == {"ok": True, "service": "exity-relay", "version": "1.0.0"}
        assert health.headers["x-content-type-options"] == "nosniff"
        assert "content-security-policy" in health.headers
        print("health ok")

        root = await http.get("/")
        assert root.status_code == 200
        print("root ok:", root.headers["content-type"], "|", root.headers.get("cache-control"))

        reg = await http.post(
            "/api/devices/register",
            json={"deviceId": device_id, "token": device_token, "name": "Smoke PC"},
        )
        assert reg.status_code == 200, reg.text
        conflict = await http.post(
            "/api/devices/register",
            json={"deviceId": device_id, "token": "other-token-000000000000000000001", "name": "X"},
        )
        assert conflict.status_code == 409, conflict.text

        pairing = await http.post(
            f"/api/devices/{device_id}/pairing",
            json={"pairId": pair_id, "proof": proof, "ttlSeconds": 60},
            headers={"Authorization": f"Bearer {device_token}"},
        )
        assert pairing.status_code == 201, pairing.text
        ttl_ms = pairing.json()["expiresAt"]
        claim = await http.post("/api/pairing/claim", json={"pairId": pair_id, "proof": proof})
        assert claim.status_code == 200, claim.text
        phone_token = claim.json()["phoneToken"]
        assert claim.json()["deviceName"] == "Smoke PC"
        print("pairing + claim ok; expiresAt in", ttl_ms - int(time.time() * 1000), "ms (ttl clamped to 120s)")

    async with websockets.connect(ws_url, max_size=8 * 1024 * 1024) as agent:
        await agent.send(json.dumps({"type": "auth", "role": "agent", "deviceId": device_id, "token": device_token}))
        first = json.loads(await asyncio.wait_for(agent.recv(), 5))
        assert first["type"] == "auth_ok" and first["agentOnline"] is True and first["phonesOnline"] == 0, first
        second = json.loads(await asyncio.wait_for(agent.recv(), 5))
        assert second == {"type": "presence", "agentOnline": True, "phonesOnline": 0}, second
        print("agent auth_ok:", first)

        async with websockets.connect(ws_url) as phone:
            await phone.send(json.dumps({"type": "auth", "role": "mobile", "deviceId": device_id, "token": phone_token}))
            phone_ok = json.loads(await asyncio.wait_for(phone.recv(), 5))
            assert phone_ok["type"] == "auth_ok" and phone_ok["phonesOnline"] == 1, phone_ok
            assert json.loads(await asyncio.wait_for(phone.recv(), 5)) == {"type": "presence", "agentOnline": True, "phonesOnline": 1}
            assert json.loads(await asyncio.wait_for(agent.recv(), 5)) == {"type": "presence", "agentOnline": True, "phonesOnline": 1}

            # mobile -> agent (spoofed from is replaced)
            await phone.send(json.dumps({"type": "data", "from": "agent", "payload": {"n": "bm9uY2U", "c": "Y2lwaGVy"}}))
            fwd = json.loads(await asyncio.wait_for(agent.recv(), 5))
            assert fwd == {"type": "data", "from": "mobile", "payload": {"n": "bm9uY2U", "c": "Y2lwaGVy"}}, fwd
            # agent -> mobile
            await agent.send(json.dumps({"type": "data", "payload": {"n": "bg", "c": "Yw"}}))
            fwd = json.loads(await asyncio.wait_for(phone.recv(), 5))
            assert fwd == {"type": "data", "from": "agent", "payload": {"n": "bg", "c": "Yw"}}, fwd
            # binary agent -> mobile (real frame size ~150 KiB)
            frame = b"\x01" * 12 + b"\x02" * 150_000
            await agent.send(frame)
            assert await asyncio.wait_for(phone.recv(), 5) == frame
            # binary from mobile is ignored
            await phone.send(b"ignored")
            await phone.send(json.dumps({"type": "data", "payload": {"n": "after", "c": "binary"}}))
            fwd = json.loads(await asyncio.wait_for(agent.recv(), 5))
            assert fwd["payload"]["n"] == "after", fwd
            print("data + binary forwarding ok")

            # Revoke from HTTP while sockets are open: phone must be closed (4403).
            async with httpx.AsyncClient(base_url=base_url, timeout=10) as http:
                revoked = await http.delete(
                    f"/api/devices/{device_id}/phones",
                    headers={"Authorization": f"Bearer {device_token}"},
                )
                assert revoked.status_code == 200 and revoked.json() == {"ok": True, "revoked": 1}, revoked.text
            assert json.loads(await asyncio.wait_for(agent.recv(), 5)) == {"type": "presence", "agentOnline": True, "phonesOnline": 0}
            try:
                await asyncio.wait_for(phone.recv(), 5)
                raise AssertionError("phone socket should have been closed")
            except websockets.exceptions.ConnectionClosed as exc:
                assert exc.rcvd is not None and exc.rcvd.code == 4403, exc
                print("revoke closed phone socket with code 4403")

    # Wrong token on a fresh connection -> auth_error + close 4401.
    async with websockets.connect(ws_url) as bad:
        await bad.send(json.dumps({"type": "auth", "role": "agent", "deviceId": device_id, "token": "wrong-token-0000000000000000001"}))
        assert json.loads(await asyncio.wait_for(bad.recv(), 5)) == {"type": "auth_error", "error": "unauthorized"}
        try:
            await asyncio.wait_for(bad.recv(), 5)
            raise AssertionError("bad socket should have been closed")
        except websockets.exceptions.ConnectionClosed as exc:
            assert exc.rcvd is not None and exc.rcvd.code == 4401, exc
            print("bad auth closed with code 4401")

    print("SMOKE OK")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8799"))
