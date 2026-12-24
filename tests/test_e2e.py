"""Сквозной тест: реальный relay (uvicorn) ↔ реальный AgentRuntime ↔ мобильный клиент.

Проверяет фактический протокол: привязку по QR-фрагменту, E2E-шифрование,
бинарный кадр экрана, файловые операции, AI-цикл с подтверждением опасной
команды PowerShell и реальным её выполнением. DeepSeek заменён скриптованным
клиентом (сеть и API-ключ не требуются), экран — синтетическим JPEG.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import websockets
from PIL import Image

from exity_agent.config import load_config
from exity_agent.crypto import decrypt_frame, decrypt_json, encrypt_json, make_pairing_proof
from exity_agent.deepseek import LLMResponse, ToolCall
from exity_agent.runtime import AgentRuntime

ROOT = Path(__file__).resolve().parents[1]


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def wait_until(predicate, timeout: float = 10.0, message: str = "условие"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if asyncio.iscoroutine(value):
            value = await value
        if value:
            return value
        await asyncio.sleep(0.03)
    raise AssertionError(f"Не дождались: {message}")


class ScriptedDeepSeek:
    """Подменяет DeepSeekClient: отдаёт заранее заданные ответы и стримит content."""

    def __init__(self, scripts: list[LLMResponse]) -> None:
        self.scripts = scripts

    async def chat_stream(self, messages, tools=None, on_content=None, cancel_event=None):
        assert tools, "Оркестратор должен передавать определения инструментов"
        if not self.scripts:
            raise AssertionError("Скрипт ответов DeepSeek исчерпан")
        response = self.scripts.pop(0)
        if callable(response):
            response = response(messages)
        if on_content and response.content:
            text = response.content
            step = max(1, len(text) // 3)
            for i in range(0, len(text), step):
                if cancel_event is not None and cancel_event.is_set():
                    from exity_agent.deepseek import DeepSeekCancelled
                    raise DeepSeekCancelled()
                await on_content(text[i : i + step])
                await asyncio.sleep(0.005)
        return response

    async def aclose(self) -> None:
        return None


class FakeCapture:
    def __init__(self) -> None:
        self.on_frame = None
        self.settings = None
        self.started = False
        self.sent_frames = 0

    def screen_size(self):
        return (1920, 1080)

    def start(self, settings):
        self.settings = settings
        self.started = True
        self._emit_frame()

    def _emit_frame(self):
        image = Image.new("RGB", (640, 360), (12, 18, 24))
        for x in range(0, 640, 16):
            for y in range(0, 360, 16):
                if (x // 16 + y // 16) % 2 == 0:
                    image.putpixel((x, y), (200, 255, 61))
        import io
        buf = io.BytesIO()
        image.save(buf, format="JPEG", quality=60)
        header = {
            "t": "frame", "seq": 1, "ts": int(time.time() * 1000), "w": 640, "h": 360,
            "q": settings_quality(self), "fps": 14.0,
            "cursor": {"x": 0.5, "y": 0.5, "visible": True}, "screen": {"width": 1920, "height": 1080},
        }
        self.sent_frames += 1
        if self.on_frame:
            self.on_frame(header, buf.getvalue())

    def update_settings(self, settings):
        self.settings = settings

    def set_quality(self, quality):
        pass

    def stop(self, timeout: float = 3.0):
        self.started = False

    @property
    def is_running(self):
        return self.started


def settings_quality(capture: FakeCapture) -> int:
    return int(getattr(capture.settings, "quality", 58))


class FakeInputs:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def execute_input(self, msg: dict) -> bool:
        self.calls.append(msg)
        return True


class MobileSim:
    """Минимальный мобильный клиент по протоколу (аналог PWA)."""

    def __init__(self, ws, key: bytes, device_id: str) -> None:
        self.ws = ws
        self.key = key
        self.device_id = device_id

    async def send(self, msg: dict) -> None:
        payload = encrypt_json(self.key, self.device_id, msg)
        await self.ws.send(json.dumps({"type": "data", "payload": payload}))

    async def recv_inner(self, timeout: float = 8.0) -> dict:
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AssertionError("Таймаут ожидания сообщения от агента")
            raw = await asyncio.wait_for(self.ws.recv(), timeout=remaining)
            if isinstance(raw, (bytes, bytearray)):
                continue
            outer = json.loads(raw)
            if outer.get("type") == "data":
                return decrypt_json(self.key, self.device_id, outer["payload"])
            # auth_ok / presence / auth_error игнорируем в этом помощнике
            if outer.get("type") == "auth_error":
                raise AssertionError(f"auth_error: {outer}")

    async def recv_until(self, predicate, timeout: float = 10.0) -> list[dict]:
        collected: list[dict] = []
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            msg = await self.recv_inner(max(0.1, deadline - time.monotonic()))
            collected.append(msg)
            if predicate(msg):
                return collected
        raise AssertionError("Таймаут ожидания подходящего сообщения")

    async def recv_frame(self, timeout: float = 8.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            raw = await asyncio.wait_for(self.ws.recv(), timeout=max(0.1, deadline - time.monotonic()))
            if isinstance(raw, (bytes, bytearray)):
                return decrypt_frame(self.key, self.device_id, bytes(raw))
        raise AssertionError("Кадр не получен")


@pytest.mark.asyncio
async def test_full_stack_relay_agent_mobile(tmp_path, monkeypatch):
    port = free_port()
    relay_data = tmp_path / "relay-data"
    relay_data.mkdir(parents=True, exist_ok=True)
    relay_env = os.environ.copy()
    relay_env.update({
        "EXITY_RELAY_DATA_DIR": str(relay_data),
        "EXITY_RELAY_STATIC_DIR": str(ROOT / "apps" / "mobile" / "dist"),
        "EXITY_RELAY_HOST": "127.0.0.1",
        "EXITY_RELAY_PORT": str(port),
    })
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    relay_proc = subprocess.Popen(
        [sys.executable, "-m", "exity_relay"], cwd=str(ROOT), env=relay_env,
        stdout=open(relay_data / "relay.out.log", "wb"), stderr=open(relay_data / "relay.err.log", "wb"),
        creationflags=creationflags,
    )
    runtime: AgentRuntime | None = None
    ws = None
    try:
        base = f"http://127.0.0.1:{port}"
        async with httpx.AsyncClient(timeout=5.0) as client:
            async def relay_ready():
                try:
                    r = await client.get(base + "/api/health")
                    return r.status_code == 200 and r.json().get("ok") is True
                except Exception:
                    return False
            await wait_until(relay_ready, timeout=20, message="relay /api/health")
            # PWA реально отдаётся relay
            index = await client.get(base + "/")
            assert index.status_code == 200 and ("<div id=\"root\">" in index.text or "exity" in index.text.lower())

            # ---- конфигурация агента и запуск --------------------------------
            cfg = load_config(tmp_path / "agent-data")
            cfg.workspace_dir = str(tmp_path / "workspace")
            cfg.relay_url = f"ws://127.0.0.1:{port}/ws"
            cfg.relay_http_url = base
            cfg.public_relay_url = base
            cfg.save()
            monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-e2e-fake-key")

            scripts: list[Any] = [
                LLMResponse(content="Привет! Я на связи и готов помочь.", tool_calls=[]),
                lambda messages: LLMResponse(
                    content="",
                    tool_calls=[ToolCall(
                        id="call_rm_1", name="powershell",
                        arguments=json.dumps({
                            "command": f"Remove-Item -LiteralPath '{victim}' -Force",
                            "timeout_seconds": 30,
                        }),
                    )],
                ),
                LLMResponse(content="Файл удалён. Готово.", tool_calls=[]),
            ]
            victim = str(tmp_path / "workspace" / "victim.txt")
            capture = FakeCapture()
            inputs = FakeInputs()
            runtime = AgentRuntime(
                cfg, capture=capture, inputs=inputs, ai_client_factory=lambda **kw: ScriptedDeepSeek(scripts),
            )
            capture.on_frame = runtime._on_frame_thread
            Path(cfg.workspace_dir).mkdir(parents=True, exist_ok=True)
            Path(victim).write_text("delete me", encoding="utf-8")
            await runtime.start()
            await wait_until(lambda: runtime.relay.connected, timeout=15, message="агент подключился к relay")

            # ---- привязка телефона по QR-фрагменту ----------------------------
            pairing = await runtime.prepare_pairing()
            assert pairing["ok"] is True and pairing["qrDataUrl"].startswith("data:image/png;base64,")
            fragment = pairing["url"].split("#pair=", 1)[1]
            bundle = json.loads(base64.urlsafe_b64decode(fragment + "=" * (-len(fragment) % 4)))
            assert bundle["d"] == cfg.device_id and bundle["k"] == cfg.e2e_key
            proof = make_pairing_proof(bundle["s"])
            claim = await client.post(base + "/api/pairing/claim", json={"pairId": bundle["p"], "proof": proof})
            assert claim.status_code == 200, claim.text
            claim_data = claim.json()
            phone_token = claim_data["phoneToken"]
            assert claim_data["deviceId"] == cfg.device_id
            # Повторный claim по тому же QR до истечения срока (нужно для установки PWA на iOS)
            claim2 = await client.post(base + "/api/pairing/claim", json={"pairId": bundle["p"], "proof": proof})
            assert claim2.status_code == 200 and claim2.json()["phoneToken"] != phone_token

            # ---- подключение «телефона» --------------------------------------
            ws = await websockets.connect(
                f"ws://127.0.0.1:{port}/ws", max_size=4 * 1024 * 1024, open_timeout=10,
            )
            await ws.send(json.dumps({"type": "auth", "role": "mobile", "deviceId": cfg.device_id, "token": phone_token}))
            auth = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
            assert auth["type"] == "auth_ok" and auth["phonesOnline"] == 1
            sim = MobileSim(ws, cfg.e2e_key_bytes, cfg.device_id)
            await sim.send({"t": "client_hello", "protocol": 1, "client": "pytest-iphone-sim"})
            initial = await sim.recv_until(lambda m: m["t"] == "chat_history", timeout=8)
            kinds = [m["t"] for m in initial]
            assert "hello" in kinds and "status" in kinds and kinds[-1] == "chat_history"
            hello = next(m for m in initial if m["t"] == "hello")
            assert hello["remoteEnabled"] is True and hello["ai"]["configured"] is True
            assert hello["ai"]["workspace"] == str(runtime.files.workspace_dir)
            await wait_until(lambda: runtime._phones_online == 1, timeout=5, message="presence агента")

            # ---- экран: stream_start → бинарный E2E-кадр ---------------------
            await sim.send({"t": "stream_start", "requestId": "s1", "maxWidth": 960, "maxHeight": 540, "quality": 58, "maxFps": 14})
            header, jpeg = await sim.recv_frame(timeout=8)
            assert header["t"] == "frame" and header["w"] == 640 and header["h"] == 360
            assert header["cursor"] == {"x": 0.5, "y": 0.5, "visible": True}
            assert jpeg[:2] == b"\xff\xd8" and jpeg[-2:] == b"\xff\xd9"
            assert capture.sent_frames >= 1
            await sim.send({"t": "stream_stop"})
            await wait_until(lambda: runtime._stream_active is False, timeout=5, message="остановка потока")

            # ---- ввод --------------------------------------------------------
            await sim.send({"t": "input", "kind": "move_rel", "dx": 0.1, "dy": -0.05})
            await wait_until(lambda: len(inputs.calls) == 1, timeout=3)
            assert inputs.calls[0]["kind"] == "move_rel"

            # ---- файлы -------------------------------------------------------
            await sim.send({"t": "files_list", "requestId": "fl-1", "path": ""})
            msgs = await sim.recv_until(lambda m: m.get("t") == "files_list" and m.get("requestId") == "fl-1")
            listing = msgs[-1]
            assert listing["ok"] is True and listing["path"] == str(runtime.files.workspace_dir)
            assert any(e["name"] == "victim.txt" for e in listing["entries"])
            await sim.send({"t": "files_create", "requestId": "fc-1", "path": str(runtime.files.workspace_dir), "name": "from-phone.txt", "content": "hello from iPhone"})
            msgs = await sim.recv_until(lambda m: m.get("t") == "files_op" and m.get("requestId") == "fc-1")
            assert msgs[-1]["ok"] is True
            assert (Path(runtime.files.workspace_dir) / "from-phone.txt").read_text(encoding="utf-8") == "hello from iPhone"
            await sim.send({"t": "files_preview", "requestId": "fp-1", "path": str(Path(runtime.files.workspace_dir) / "from-phone.txt")})
            msgs = await sim.recv_until(lambda m: m.get("t") == "files_preview" and m.get("requestId") == "fp-1")
            assert msgs[-1]["ok"] is True and msgs[-1]["content"] == "hello from iPhone"

            # ---- AI: простой ответ со стримингом -----------------------------
            await sim.send({"t": "ai_chat", "requestId": "ai-1", "text": "Привет"})
            msgs = await sim.recv_until(lambda m: m.get("t") == "ai_done" and m.get("requestId") == "ai-1", timeout=10)
            event_types = [m["t"] for m in msgs]
            assert "ai_delta" in event_types and "ai_done" in event_types
            assert msgs[-1]["ok"] is True
            assistant = [m for m in msgs if m["t"] == "chat_message" and m["message"]["role"] == "assistant"]
            assert assistant and assistant[-1]["message"]["content"] == "Привет! Я на связи и готов помочь."
            user_echo = [m for m in msgs if m["t"] == "chat_message" and m["message"]["role"] == "user"]
            assert user_echo and user_echo[0]["message"]["content"] == "Привет"
            assert Path(victim).exists()  # ещё ничего не удаляли

            # ---- AI: опасная команда → подтверждение на телефоне → выполнение -
            await sim.send({"t": "ai_chat", "requestId": "ai-2", "text": "Удали victim.txt"})
            collected: list[dict] = []
            approval = None
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                msg = await sim.recv_inner(timeout=10)
                collected.append(msg)
                if msg.get("t") == "approval_request":
                    approval = msg
                    break
            assert approval is not None, f"Нет approval_request; события: {[m['t'] for m in collected]}"
            assert approval["kind"] == "tool" and approval["tool"] == "powershell"
            assert "Remove-Item" in approval["detail"] and approval["risk"] == "high"
            assert Path(victim).exists(), "Файл не должен удаляться до подтверждения!"
            assert any(m.get("t") == "ai_tool_start" and m.get("tool") == "powershell" for m in collected)
            await sim.send({"t": "approval_decision", "id": approval["id"], "approved": True})
            msgs = await sim.recv_until(lambda m: m.get("t") == "ai_done" and m.get("requestId") == "ai-2", timeout=15)
            collected.extend(msgs)
            tool_end = [m for m in collected if m.get("t") == "ai_tool_end"]
            assert tool_end and tool_end[-1]["status"] == "done" and tool_end[-1]["tool"] == "powershell"
            final_assistant = [m for m in collected if m.get("t") == "chat_message" and m["message"]["role"] == "assistant"]
            assert final_assistant and final_assistant[-1]["message"]["content"] == "Файл удалён. Готово."
            assert final_assistant[-1]["message"].get("tools") and final_assistant[-1]["message"]["tools"][0]["status"] == "done"
            assert not Path(victim).exists(), "Команда Remove-Item должна была выполниться после подтверждения"
            assert collected[-1]["ok"] is True

            # ---- журнал аудита и история чата --------------------------------
            entries = runtime.audit_entries(100)
            kinds = {e["kind"] for e in entries}
            assert {"pairing_prepared", "ai_tool", "approval_requested", "approval_decision"} <= kinds
            history = runtime.orchestrator.history()
            assert len(history) == 4  # 2 вопроса + 2 ответа
            assert history[-1]["role"] == "assistant" and history[-1]["content"] == "Файл удалён. Готово."
            # секреты не попали в аудит/историю
            audit_text = cfg.audit_path.read_text(encoding="utf-8")
            assert cfg.device_token not in audit_text and cfg.e2e_key not in audit_text and phone_token not in audit_text
            assert "sk-e2e-fake-key" not in audit_text
    finally:
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass
        if runtime is not None:
            await runtime.stop()
        relay_proc.terminate()
        try:
            relay_proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            relay_proc.kill()
