#!/usr/bin/env python3
"""Development-only mock of relay + Windows agent for the EXITY mobile PWA.

This is NOT part of the product. It exists so the PWA can be exercised
end-to-end (pairing, encrypted WS, screen stream, input, AI chat with
streaming + tool activity + approval + screenshot, files) without the real
Python agent/relay. It serves `dist/` on the same origin and speaks the
protocol from docs/PROTOCOL.md §1-§5.

Run:  python scripts/dev_mock_relay.py [--port 8765] [--dist dist]
Then open the printed pairing URL (http://127.0.0.1:<port>/#pair=...).

Requires: fastapi, uvicorn, cryptography, Pillow (all in the project venv).
"""
import argparse
import asyncio
import base64
import io
import json
import os
import secrets
import sys
import time
from typing import Any

import uvicorn
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageDraw

# Note: no `from __future__ import annotations` here — FastAPI must see real
# types (Request, WebSocket) at runtime, otherwise it treats them as query params.

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DEVICE_ID = "dev_mock_0001"
DEVICE_NAME = "DESKTOP-MOCK"
PAIR_ID = secrets.token_hex(8)
PAIR_SECRET = base64.urlsafe_b64encode(secrets.token_bytes(16)).rstrip(b"=").decode()
KEY = secrets.token_bytes(32)
PHONE_TOKEN = "phone_token_" + secrets.token_urlsafe(24)

REMOTE_ENABLED = True
AI_CONFIGURED = True
AI_MODEL = "deepseek-chat"
WORKSPACE = r"C:\Users\Mock\Documents\Exity AI Projects"


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64u(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def now_ms() -> int:
    return int(time.time() * 1000)


def json_aad() -> bytes:
    return f"exity-remote-ai/json/v1/{DEVICE_ID}".encode()


def frame_aad() -> bytes:
    return f"exity-remote-ai/frame/v1/{DEVICE_ID}".encode()


def encrypt_json(obj: Any) -> dict[str, str]:
    nonce = secrets.token_bytes(12)
    ct = AESGCM(KEY).encrypt(nonce, json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8"), json_aad())
    return {"n": b64u(nonce), "c": b64u(ct)}


def decrypt_json(envelope: dict[str, str]) -> Any:
    nonce = unb64u(envelope["n"])
    return json.loads(AESGCM(KEY).decrypt(nonce, unb64u(envelope["c"]), json_aad()).decode("utf-8"))


def encrypt_frame(header: dict[str, Any], jpeg: bytes) -> bytes:
    hb = json.dumps(header, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    plain = len(hb).to_bytes(4, "big") + hb + jpeg
    nonce = secrets.token_bytes(12)
    return nonce + AESGCM(KEY).encrypt(nonce, plain, frame_aad())


PAIR_CODE = b64u(
    json.dumps(
        {"v": 1, "d": DEVICE_ID, "p": PAIR_ID, "s": PAIR_SECRET, "k": b64u(KEY), "n": DEVICE_NAME},
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
)


# ----------------------------- mock screen -----------------------------


def make_screen(seq: int) -> tuple[bytes, dict[str, Any]]:
    """A 960x540 fake desktop with a moving cursor node; JPEG quality 58."""
    w, h = 960, 540
    img = Image.new("RGB", (w, h), "#0b0e12")
    d = ImageDraw.Draw(img)
    # wallpaper glow bands
    for i in range(0, h, 4):
        c = int(10 + 16 * (1 - abs(i - h * 0.45) / (h * 0.55)))
        d.rectangle([0, i, w, i + 4], fill=(c, c + 2, c + 4 + (i % 7)))
    d.rectangle([0, 0, w, 34], fill=(16, 19, 24))
    d.text((14, 10), "EXITY MOCK DESKTOP  -  Desktop (demo stream, 960x540)", fill=(200, 255, 61))
    # fake windows
    d.rounded_rectangle([70, 80, 560, 430], radius=14, fill=(18, 22, 28), outline=(60, 70, 80), width=2)
    d.rectangle([70, 80, 560, 112], fill=(28, 34, 42))
    d.text((88, 90), "powershell.exe", fill=(220, 230, 235))
    lines = [
        "PS C:\\Users\\Mock\\Projects> npm run build",
        "> exity@1.0.0 build",
        "> tsc --noEmit && vite build",
        "vite v6 building for production...",
        "✓ built in 4.20s",
        "PS C:\\Users\\Mock\\Projects> _",
    ]
    for i, line in enumerate(lines):
        d.text((92, 134 + i * 26), line, fill=(150, 210, 170) if i < 2 else (210, 220, 225))
    d.rounded_rectangle([610, 120, 900, 360], radius=14, fill=(22, 20, 30), outline=(90, 70, 140), width=2)
    d.rectangle([610, 120, 900, 152], fill=(38, 32, 56))
    d.text((628, 130), "AI Assistant", fill=(200, 200, 255))
    d.text((630, 172), "Чем займёмся?", fill=(240, 245, 248))
    d.text((630, 200), "AI выполняет задачу", fill=(120, 220, 255))
    d.text((630, 228), "на вашем компьютере", fill=(150, 160, 170))
    # fake taskbar
    d.rectangle([0, h - 38, w, h], fill=(14, 17, 21))
    for i in range(5):
        d.rounded_rectangle([16 + i * 44, h - 32, 48 + i * 44, h - 6], radius=6, fill=(36, 42, 50))
    # cursor movement
    cx = 0.5 + 0.36 * (0.5 + 0.5 * (seq % 120) / 120) * (1 if (seq // 120) % 2 == 0 else -1)
    cy = 0.5 + 0.3 * (0.5 - 0.5 * (seq % 90) / 90)
    cx = max(0.02, min(0.98, cx))
    x, y = int(cx * w), int(cy * h)
    d.polygon([(x, y), (x + 18, y + 12), (x + 8, y + 14), (x + 12, y + 24)], fill=(200, 255, 61), outline=(10, 12, 10))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=58)
    header = {
        "t": "frame",
        "seq": seq,
        "ts": now_ms(),
        "w": w,
        "h": h,
        "q": 58,
        "fps": 14.0,
        "cursor": {"x": round(cx, 4), "y": round(cy, 4), "visible": True},
        "screen": {"width": 1920, "height": 1080},
    }
    return buf.getvalue(), header


SHOT_JPEG, _ = make_screen(42)
SHOT_B64 = base64.b64encode(SHOT_JPEG).decode()


# ----------------------------- mock filesystem -----------------------------

BASE_DIRS: dict[str, list[dict[str, Any]]] = {
    "": [
        {"name": "Проекты", "type": "dir", "size": 0},
        {"name": "Заметки", "type": "dir", "size": 0},
        {"name": "README.md", "type": "file", "size": 2140},
        {"name": "index.html", "type": "file", "size": 5321},
        {"name": "план.txt", "type": "file", "size": 812},
        {"name": "screenshot.jpg", "type": "file", "size": 48213},
        {"name": "archive.zip", "type": "file", "size": 1048576},
    ],
    "c:\\": [
        {"name": "Users", "type": "dir", "size": 0},
        {"name": "Windows", "type": "dir", "size": 0},
        {"name": "Program Files", "type": "dir", "size": 0},
    ],
    "c:\\users": [{"name": "Mock", "type": "dir", "size": 0}],
    "c:\\users\\mock": [
        {"name": "Documents", "type": "dir", "size": 0},
        {"name": "Desktop", "type": "dir", "size": 0},
        {"name": "Downloads", "type": "dir", "size": 0},
    ],
    "c:\\users\\mock\\documents": [{"name": "Exity AI Projects", "type": "dir", "size": 0}],
    "c:\\users\\mock\\documents\\exity ai projects\\проекты": [
        {"name": "site", "type": "dir", "size": 0},
        {"name": "bot.py", "type": "file", "size": 4210},
    ],
    "c:\\users\\mock\\documents\\exity ai projects\\заметки": [
        {"name": "идеи.md", "type": "file", "size": 640},
    ],
}

ROOTS = [
    {"name": "C:", "path": "C:\\"},
    {"name": "Домашняя папка", "path": "C:\\Users\\Mock"},
    {"name": "Рабочая папка AI", "path": WORKSPACE},
]

EXT_MIME = {
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".html": "text/html",
    ".py": "text/x-python",
    ".json": "application/json",
    ".jpg": "image/jpeg",
    ".png": "image/png",
    ".zip": "application/zip",
}


def norm_path(path: str | None) -> str:
    return (path or "").replace("/", "\\").rstrip("\\").lower()


def key_for(path: str | None) -> str:
    if not path:
        return ""
    p = norm_path(path)
    if p == norm_path(WORKSPACE):
        return ""
    return p


def parent_of(path: str) -> str | None:
    p = path.replace("/", "\\").rstrip("\\")
    if len(p) <= 3 and p.endswith(":") or (len(p) == 3 and p[1:] == ":\\"):
        return None
    idx = p.rfind("\\")
    if idx <= 0:
        return None
    parent = p[:idx]
    if len(parent) == 2 and parent[1] == ":":
        return parent + "\\"
    return parent


def child_path(parent: str, name: str) -> str:
    p = parent or WORKSPACE
    return p + ("" if p.endswith("\\") else "\\") + name


def join_key(base: str, name: str) -> str:
    return (base + "\\" + name).lower() if base else name.lower()


# ------------------------------ server state ------------------------------


class Conn:
    def __init__(self, ws: Any) -> None:
        self.ws = ws
        self.streaming = False
        self.stream_task: asyncio.Task[None] | None = None
        self.seq = 0
        self.approvals: dict[str, asyncio.Future[bool]] = {}
        self.cancelled: set[str] = set()
        self.extra: dict[str, list[dict[str, Any]]] = {}
        self.removed: set[str] = set()
        self.renamed: dict[str, dict[str, Any]] = {}
        self.workspace = WORKSPACE
        self.ai_busy = False
        self.closed = False
        self.feedback_count = 0

    async def send(self, obj: dict[str, Any]) -> None:
        try:
            await self.ws.send_text(json.dumps({"type": "data", "from": "agent", "payload": encrypt_json(obj)}, ensure_ascii=False))
        except Exception:
            # Phone disconnected while a background task (AI flow / delete approval) was running.
            self.closed = True

    def roots(self) -> list[dict[str, str]]:
        return [ROOTS[0], ROOTS[1], {"name": "Рабочая папка AI", "path": self.workspace}]

    # ----------------------------- AI demo -----------------------------

    async def run_ai(self, request_id: str, text: str) -> None:
        self.ai_busy = True
        try:
            await self.send({"t": "chat_message", "requestId": request_id, "message": {"id": "m_" + secrets.token_hex(6), "role": "user", "content": text, "ts": now_ms()}})
            await self.send({"t": "ai_status", "requestId": request_id, "phase": "thinking", "label": "Думаю…"})
            chunks = ["Сейчас ", "посмотрю, ", "что происходит ", "в рабочей папке ", "на компьютере…\n\n"]
            for chunk in chunks:
                await asyncio.sleep(0.22)
                if request_id in self.cancelled:
                    await self.send({"t": "ai_done", "requestId": request_id, "ok": False, "cancelled": True})
                    return
                await self.send({"t": "ai_delta", "requestId": request_id, "text": chunk})
            await asyncio.sleep(0.35)

            call_id = "call_" + secrets.token_hex(4)
            tool = {"callId": call_id, "tool": "powershell", "label": "Команда PowerShell", "summary": "Get-ChildItem -Force"}
            await self.send({"t": "ai_tool_start", "requestId": request_id, **tool})
            await asyncio.sleep(0.7)
            await self.send({"t": "ai_tool_end", "requestId": request_id, **tool, "status": "done"})
            await self.send({"t": "ai_screenshot", "requestId": request_id, "callId": call_id, "mime": "image/jpeg", "data": SHOT_B64, "width": 960, "height": 540})

            # approval round-trip (high risk)
            apr_id = "apr_" + secrets.token_hex(6)
            fut: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
            self.approvals[apr_id] = fut
            await self.send(
                {
                    "t": "approval_request",
                    "id": apr_id,
                    "kind": "tool",
                    "title": "Запустить команду PowerShell?",
                    "detail": "Remove-Item .\\build -Recurse -Force\nМок-подтверждение: проверяем модальное окно на телефоне.",
                    "risk": "high",
                    "tool": "powershell",
                    "expiresAt": now_ms() + 120000,
                }
            )
            await self.send({"t": "ai_status", "requestId": request_id, "phase": "approval", "label": "Команда PowerShell"})
            try:
                approved = await asyncio.wait_for(asyncio.shield(fut), timeout=110)
            except asyncio.TimeoutError:
                approved = False
            self.approvals.pop(apr_id, None)
            if request_id in self.cancelled:
                await self.send({"t": "ai_done", "requestId": request_id, "ok": False, "cancelled": True})
                return

            await self.send({"t": "ai_status", "requestId": request_id, "phase": "finalizing", "label": "Формирую ответ…"})
            for chunk in ["Готово. ", "Собрал ", "отчёт ", "по папке."]:
                await asyncio.sleep(0.12)
                await self.send({"t": "ai_delta", "requestId": request_id, "text": chunk})
            await asyncio.sleep(0.2)

            content = (
                "## Готово\n\n"
                "Я посмотрел рабочую папку и выполнил команду.\n\n"
                f"**Решение по подтверждению:** {'разрешено ✅' if approved else 'отклонено ⛔'}\n\n"
                "Что нашёл:\n"
                "- папка `Проекты` — сайт и бот;\n"
                "- папка `Заметки` — файл `идеи.md`;\n"
                "- файл `README.md`.\n\n"
                "```powershell\nGet-ChildItem -Force | Select-Object Name, Length\n```\n\n"
                "| Файл | Размер |\n|---|---|\n| index.html | 5,2 КБ |\n| README.md | 2,1 КБ |\n\n"
                "> Это мок-ответ демонстрационного агента.\n\n"
                "Подробнее — [документация протокола](https://example.com/protocol)."
            )
            tools = [
                {**tool, "status": "done"},
                {"callId": call_id + "_s", "tool": "screenshot", "label": "Скриншот экрана", "summary": "960×540", "status": "done"},
                {"callId": call_id + "_d", "tool": "delete_path", "label": "Очистка папки build", "summary": "Remove-Item .\\build -Recurse -Force", "status": "done" if approved else "denied"},
            ]
            await self.send({"t": "chat_message", "requestId": request_id, "message": {"id": "m_" + secrets.token_hex(6), "role": "assistant", "content": content, "ts": now_ms(), "tools": tools}})
            await self.send({"t": "ai_done", "requestId": request_id, "ok": True})
        finally:
            self.ai_busy = False

    # ----------------------------- files demo -----------------------------

    async def handle_files(self, msg: dict[str, Any]) -> None:
        t = msg.get("t")
        rid = msg.get("requestId")
        if t == "files_list":
            raw = msg.get("path")
            if raw == "roots":
                target = "C:\\Users\\Mock"
            elif not raw:
                target = self.workspace
            else:
                target = raw
            key = key_for(target)
            display = self.workspace if not raw else target
            if raw == "roots":
                display = "C:\\Users\\Mock"
            if display.rstrip("\\").lower() == self.workspace.rstrip("\\").lower():
                display = self.workspace
            base = BASE_DIRS.get(key)
            if base is None:
                # unknown dir: empty (mock)
                base = []
            entries: list[dict[str, Any]] = []
            for index, e in enumerate(base):
                path = display + ("" if display.endswith("\\") else "\\") + e["name"]
                if path.lower() in self.removed:
                    continue
                entries.append(
                    {
                        "name": e["name"],
                        "path": path,
                        "type": e["type"],
                        "size": e["size"],
                        "modified": now_ms() - (index + 2) * 3600 * 1000 * 11,
                        **({"ext": os.path.splitext(e["name"])[1].lstrip(".").lower()} if e["type"] == "file" else {}),
                    }
                )
            entries.extend(e for e in self.extra.get(key, []))
            await self.send({"t": "files_list", "requestId": rid, "ok": True, "path": display, "parent": parent_of(display), "entries": entries, "roots": self.roots()})
        elif t == "files_preview":
            path = str(msg.get("path") or "")
            name = os.path.basename(path)
            ext = os.path.splitext(name)[1].lower()
            base = {"t": "files_preview", "requestId": rid, "ok": True, "path": path, "name": name, "size": 0, "modified": now_ms() - 3600 * 1000, "mime": EXT_MIME.get(ext, "application/octet-stream")}
            if ext in (".txt", ".md", ".html", ".py", ".json", ".log", ".js", ".ts", ".css"):
                sample = (
                    f"# {name}\n\nЭто демонстрационный файл мок-агента EXITY Remote AI.\n\n"
                    "Строка 1: проверка предпросмотра текста.\nСтрока 2: кириллица и символы — OK.\n"
                    "Строка 3: <script>alert('xss')</script> должен отображаться как текст.\n"
                    + "\n".join(f"Строка {i}: lorem ipsum dolor sit amet, consectetur adipiscing elit." for i in range(4, 60))
                )
                await self.send({**base, "kind": "text", "size": len(sample.encode()), "content": sample, "truncated": False})
            elif ext in (".jpg", ".jpeg", ".png", ".webp"):
                await self.send({**base, "kind": "image", "size": len(SHOT_JPEG), "dataUrl": "data:image/jpeg;base64," + SHOT_B64})
            else:
                await self.send({**base, "kind": "other", "message": "Предпросмотр этого типа файлов недоступен (мок)."})
        elif t == "files_mkdir":
            path = str(msg.get("path") or self.workspace)
            name = str(msg.get("name") or "Новая папка")
            key = key_for(path)
            self.extra.setdefault(key, []).append({"name": name, "path": path.rstrip("\\") + "\\" + name, "type": "dir", "size": 0, "modified": now_ms()})
            await self.send({"t": "files_op", "requestId": rid, "op": "mkdir", "ok": True, "path": path.rstrip("\\") + "\\" + name})
        elif t == "files_create":
            path = str(msg.get("path") or self.workspace)
            name = str(msg.get("name") or "новый.txt")
            key = key_for(path)
            self.extra.setdefault(key, []).append({"name": name, "path": path.rstrip("\\") + "\\" + name, "type": "file", "size": len(str(msg.get("content") or "").encode()), "modified": now_ms(), "ext": os.path.splitext(name)[1].lstrip(".").lower() or None})
            await self.send({"t": "files_op", "requestId": rid, "op": "create", "ok": True, "path": path.rstrip("\\") + "\\" + name})
        elif t == "files_rename":
            path = str(msg.get("path") or "")
            new_name = str(msg.get("newName") or "новое-имя")
            target = path.rsplit("\\", 1)[0] + "\\" + new_name
            self.renamed[path] = {"name": new_name, "path": target}
            if path in self.removed:
                pass
            self.removed.add(path)
            parent = path.rsplit("\\", 1)[0]
            key = key_for(parent)
            self.extra.setdefault(key, []).append({"name": new_name, "path": target, "type": "file", "size": 0, "modified": now_ms()})
            await self.send({"t": "files_op", "requestId": rid, "op": "rename", "ok": True, "path": target})
        elif t == "files_delete":
            path = str(msg.get("path") or "")
            aprob_id = "apr_" + secrets.token_hex(6)
            fut: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
            self.approvals[aprob_id] = fut
            await self.send(
                {
                    "t": "approval_request",
                    "id": aprob_id,
                    "kind": "file_delete",
                    "title": "Удалить файл?",
                    "detail": path,
                    "risk": "high",
                    "tool": "delete_path",
                    "contextId": rid,
                    "expiresAt": now_ms() + 110000,
                }
            )
            try:
                approved = await asyncio.wait_for(asyncio.shield(fut), timeout=100)
            except asyncio.TimeoutError:
                approved = False
            self.approvals.pop(aprob_id, None)
            if approved:
                self.removed.add(path.lower())
                await self.send({"t": "files_op", "requestId": rid, "op": "delete", "ok": True, "path": path})
            else:
                await self.send({"t": "files_op", "requestId": rid, "op": "delete", "ok": False, "denied": True, "error": "Удаление отклонено"})
        elif t == "files_search":
            query = str(msg.get("query") or "").strip().lower()
            root = str(msg.get("root") or self.workspace)
            candidates = [
                {"name": "README.md", "type": "file", "size": 2140},
                {"name": "index.html", "type": "file", "size": 5321},
                {"name": "план.txt", "type": "file", "size": 812},
                {"name": "bot.py", "type": "file", "size": 4210},
                {"name": "идеи.md", "type": "file", "size": 640},
                {"name": "Проекты", "type": "dir", "size": 0},
                {"name": "Заметки", "type": "dir", "size": 0},
            ]
            hits = []
            for index, c in enumerate(candidates):
                if query and query not in c["name"].lower():
                    continue
                hits.append({"name": c["name"], "path": root.rstrip("\\") + "\\" + c["name"], "type": c["type"], "size": c["size"], "modified": now_ms() - (index + 1) * 7200 * 1000, **({"ext": os.path.splitext(c["name"])[1].lstrip(".").lower()} if c["type"] == "file" else {})})
            await self.send({"t": "files_search", "requestId": rid, "ok": True, "root": root, "results": hits, "truncated": False})
        elif t == "files_set_workspace":
            self.workspace = str(msg.get("path") or self.workspace)
            await self.send({"t": "files_op", "requestId": rid, "op": "set_workspace", "ok": True, "path": self.workspace})
            await self.send_status()
        elif t == "files_reveal":
            await self.send({"t": "files_op", "requestId": rid, "op": "reveal", "ok": True, "path": str(msg.get("path") or "")})

    # ----------------------------- status & stream -----------------------------

    async def send_status(self) -> None:
        await self.send(
            {
                "t": "status",
                "remoteEnabled": REMOTE_ENABLED,
                "screen": {"width": 1920, "height": 1080},
                "ai": {"configured": AI_CONFIGURED, "model": AI_MODEL, "busy": self.ai_busy},
                "stream": {"active": self.streaming, "fps": 14, "width": 960, "height": 540, "quality": 58},
            }
        )

    async def send_hello(self) -> None:
        await self.send(
            {
                "t": "hello",
                "protocol": 1,
                "deviceId": DEVICE_ID,
                "deviceName": DEVICE_NAME,
                "version": "1.0.0-mock",
                "os": "Windows 11 (mock)",
                "screen": {"width": 1920, "height": 1080},
                "remoteEnabled": REMOTE_ENABLED,
                "ai": {"configured": AI_CONFIGURED, "model": AI_MODEL, "workspace": self.workspace},
                "stream": {"active": self.streaming},
            }
        )

    async def stream_loop(self) -> None:
        try:
            while self.streaming:
                self.seq += 1
                jpeg, header = make_screen(self.seq)
                await self.ws.send_bytes(encrypt_frame(header, jpeg))
                await asyncio.sleep(1 / 14)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # connection closed
            print("stream stopped:", exc)

    def start_stream(self, msg: dict[str, Any]) -> None:
        if self.streaming:
            return
        print(f"stream_start maxWidth={msg.get('maxWidth')} maxHeight={msg.get('maxHeight')} quality={msg.get('quality')} maxFps={msg.get('maxFps')}")
        self.streaming = True
        self.stream_task = asyncio.create_task(self.stream_loop())

    def stop_stream(self) -> None:
        if self.streaming:
            print("stream_stop")
        self.streaming = False
        if self.stream_task:
            self.stream_task.cancel()
            self.stream_task = None

    # ----------------------------- input log -----------------------------

    def log_input(self, msg: dict[str, Any]) -> None:
        kind = msg.get("kind")
        if kind in ("button", "key"):
            print(f"input: {kind} {msg.get('button', '')} {msg.get('action', '')} {msg.get('name', '')}")
        elif kind == "text":
            print(f"input: text {msg.get('text')!r}")
        elif kind in ("move_rel", "move_abs", "wheel"):
            pass  # high-frequency: keep the console quiet
        else:
            print("input:", msg)

    # ----------------------------- message router -----------------------------

    async def handle(self, msg: dict[str, Any]) -> None:
        t = msg.get("t")
        if t == "client_hello":
            print("client_hello from", msg.get("client"))
            await self.send_hello()
            await self.send_status()
            await self.send({"t": "chat_history", "messages": []})
        elif t == "ping":
            await self.send({"t": "pong", "ts": msg.get("ts"), "serverTs": now_ms()})
        elif t == "stream_start":
            self.start_stream(msg)
        elif t == "stream_stop":
            self.stop_stream()
        elif t == "stream_feedback":
            self.feedback_count += 1
            if self.feedback_count == 1 or self.feedback_count % 10 == 0:
                print(f"stream_feedback: {msg}")
        elif t == "input":
            self.log_input(msg)
        elif t == "ai_chat":
            rid = str(msg.get("requestId") or "")
            print("ai_chat:", repr(msg.get("text")))
            asyncio.create_task(self.run_ai(rid, str(msg.get("text") or "")))
        elif t == "ai_cancel":
            rid = msg.get("requestId")
            if rid:
                self.cancelled.add(str(rid))
            else:
                for a in list(self.approvals):
                    self.approvals[a].set_result(False)
            print("ai_cancel:", rid)
        elif t == "ai_clear":
            await self.send({"t": "chat_history", "messages": []})
        elif t == "approval_decision":
            apr = self.approvals.get(str(msg.get("id")))
            print(f"approval_decision: {msg.get('id')} approved={msg.get('approved')}")
            if apr and not apr.done():
                apr.set_result(bool(msg.get("approved")))
        elif t in ("files_list", "files_preview", "files_mkdir", "files_create", "files_rename", "files_delete", "files_search", "files_set_workspace", "files_reveal"):
            if t == "files_delete":
                asyncio.create_task(self.handle_files(msg))
            else:
                await self.handle_files(msg)
        else:
            print("unhandled message:", t)


# ------------------------------ HTTP + WS server (FastAPI) ------------------------------


def make_app(dist_dir: str) -> Any:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.post("/api/pairing/claim")
    async def claim(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except Exception:
            body = {}
        print("pairing claim:", body.get("pairId"), "proof_len=", len(str(body.get("proof") or "")))
        if body.get("pairId") != PAIR_ID:
            return JSONResponse({"ok": False, "error": "pairing_invalid"}, status_code=404)
        return JSONResponse(
            {"ok": True, "phoneToken": PHONE_TOKEN, "phoneId": "phone_mock_1", "deviceId": DEVICE_ID, "deviceName": DEVICE_NAME},
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/health")
    async def health() -> JSONResponse:
        return JSONResponse({"ok": True, "service": "exity-relay-mock", "version": "mock"})

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket) -> None:
        await ws.accept()
        try:
            raw = await asyncio.wait_for(ws.receive_text(), timeout=10)
            auth = json.loads(raw)
        except Exception:
            try:
                await ws.close(code=4401, reason="unauthorized")
            except Exception:
                pass
            return
        if (
            not isinstance(auth, dict)
            or auth.get("type") != "auth"
            or auth.get("role") != "mobile"
            or auth.get("deviceId") != DEVICE_ID
            or auth.get("token") != PHONE_TOKEN
        ):
            await ws.send_text(json.dumps({"type": "auth_error", "error": "unauthorized"}))
            await ws.close(code=4401, reason="unauthorized")
            return
        print("mobile connected, auth ok")
        await ws.send_text(
            json.dumps(
                {"type": "auth_ok", "role": "mobile", "deviceId": DEVICE_ID, "connectionId": "conn_mock", "agentOnline": True, "phonesOnline": 1}
            )
        )
        conn = Conn(ws)
        try:
            while True:
                raw = await ws.receive_text()
                try:
                    outer = json.loads(raw)
                except Exception:
                    continue
                if not isinstance(outer, dict):
                    continue
                # The phone never sends plaintext messages after auth; accept data envelopes only.
                if outer.get("type") != "data":
                    continue
                try:
                    msg = decrypt_json(outer.get("payload") or {})
                except Exception as exc:
                    print("decrypt failed:", type(exc).__name__, exc)
                    continue
                try:
                    await conn.handle(msg)
                except Exception as exc:
                    print("handler error:", type(exc).__name__, exc)
        except WebSocketDisconnect:
            pass
        except Exception as exc:
            print("ws loop ended:", type(exc).__name__, exc)
        finally:
            conn.stop_stream()
            for fut in conn.approvals.values():
                if not fut.done():
                    fut.set_result(False)
            print("mobile disconnected")

    # --- static PWA (registered after the API routes so they win) ---
    assets = os.path.join(dist_dir, "assets")
    if os.path.isdir(assets):
        app.mount("/assets", StaticFiles(directory=assets), name="assets")

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(os.path.join(dist_dir, "index.html"), media_type="text/html; charset=utf-8")

    @app.get("/sw.js")
    async def sw() -> FileResponse:
        return FileResponse(os.path.join(dist_dir, "sw.js"), media_type="application/javascript", headers={"Cache-Control": "no-cache"})

    @app.get("/manifest.webmanifest")
    async def manifest() -> FileResponse:
        return FileResponse(os.path.join(dist_dir, "manifest.webmanifest"), media_type="application/manifest+json")

    if os.path.isdir(dist_dir):
        app.mount("/", StaticFiles(directory=dist_dir, html=True), name="static")

    return app


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--dist", default=os.path.join(ROOT, "dist"))
    args = parser.parse_args()
    dist = os.path.abspath(args.dist)
    print("EXITY mock relay + agent (dev only)")
    print(f"serving: {dist}")
    print("open this pairing URL in the (mobile-sized) browser:")
    print(f"  http://127.0.0.1:{args.port}/#pair={PAIR_CODE}")
    print("Ctrl+C to stop", flush=True)
    uvicorn.run(make_app(dist), host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
