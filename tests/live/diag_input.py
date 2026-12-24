"""Диагностика потока ввода: подключается как второй «телефон» к запущенному агенту
и проверяет, двигает ли агент курсор по move_rel / move_abs."""
from __future__ import annotations

import asyncio
import base64
import ctypes
import json
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "apps" / "agent"))

import httpx
import websockets
from exity_agent.crypto import decrypt_json, encrypt_json, make_pairing_proof

AGENT_DATA = ROOT / ".local-data" / "agent"
cfg = json.loads((AGENT_DATA / "config.json").read_text(encoding="utf-8"))
PANEL = f"http://127.0.0.1:{cfg['local_ui_port']}"
RELAY_HTTP = (cfg.get("relay_http_url") or "http://127.0.0.1:8787").rstrip("/")
WS_URL = cfg.get("relay_url") or "ws://127.0.0.1:8787/ws"
KEY = base64.urlsafe_b64decode(cfg["e2e_key"] + "=" * (-len(cfg["e2e_key"]) % 4))
DEVICE = cfg["device_id"]
TOKEN = cfg["local_admin_token"]


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def cursor() -> tuple[int, int]:
    p = POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


async def main() -> int:
    print("cursor_before:", cursor())
    async with httpx.AsyncClient(timeout=10.0) as client:
        r = await client.post(PANEL + "/api/pairing/start", headers={"X-Exity-Token": TOKEN}, json={})
        data = r.json()
        if not data.get("ok"):
            print("pairing/start failed:", data)
            return 1
        frag = data["url"].split("#pair=", 1)[1]
        bundle = json.loads(base64.urlsafe_b64decode(frag + "=" * (-len(frag) % 4)))
        claim = await client.post(RELAY_HTTP + "/api/pairing/claim", json={"pairId": bundle["p"], "proof": make_pairing_proof(bundle["s"])})
        phone_token = claim.json()["phoneToken"]
    ws = await websockets.connect(WS_URL, max_size=4 * 1024 * 1024, open_timeout=10)
    try:
        await ws.send(json.dumps({"type": "auth", "role": "mobile", "deviceId": DEVICE, "token": phone_token}))
        print("auth:", await asyncio.wait_for(ws.recv(), 5))

        async def send(msg: dict) -> None:
            await ws.send(json.dumps({"type": "data", "payload": encrypt_json(KEY, DEVICE, msg)}))

        await send({"t": "client_hello", "protocol": 1, "client": "diag-input"})
        # consume hello/status/chat_history
        for _ in range(3):
            try:
                raw = await asyncio.wait_for(ws.recv(), 3)
                if isinstance(raw, str):
                    outer = json.loads(raw)
                    if outer.get("type") == "data":
                        inner = decrypt_json(KEY, DEVICE, outer["payload"])
                        print("recv:", inner.get("t"))
            except asyncio.TimeoutError:
                break
        before = cursor()
        await send({"t": "input", "kind": "move_rel", "dx": 0.05, "dy": 0.02})
        await asyncio.sleep(0.4)
        after_rel = cursor()
        print("move_rel 0.05,0.02 =>", before, "->", after_rel)
        await send({"t": "input", "kind": "move_abs", "x": 0.4, "y": 0.4})
        await asyncio.sleep(0.4)
        after_abs = cursor()
        print("move_abs 0.4,0.4 =>", after_abs)
        # restore original
        await send({"t": "input", "kind": "move_abs", "x": before[0] / 1920, "y": before[1] / 1080})
        await asyncio.sleep(0.2)
        print("cursor_restored:", cursor())
        return 0
    finally:
        await ws.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
