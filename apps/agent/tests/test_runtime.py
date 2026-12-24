"""Интеграционные тесты рантайма агента с поддельными relay/capture/inputs/AI."""
from __future__ import annotations

import asyncio
import base64
import json
import time
from pathlib import Path

import pytest

from exity_agent.config import load_config
from exity_agent.crypto import (
    b64url_decode,
    b64url_encode,
    decrypt_frame,
    decrypt_json,
    encrypt_json,
    make_pairing_proof,
)
from exity_agent.errors import ActionError, PairingError
from exity_agent.runtime import AgentRuntime


class FakeRelay:
    def __init__(self) -> None:
        self.connected = True
        self.sent_json: list[dict] = []
        self.sent_bytes: list[bytes] = []
        self.last_error: str | None = None
        self.closed = False
        self.started = False
        self.pairing_args: tuple | None = None
        self.revoked = 0
        self.revoke_calls = 0
        self.pairing_error: Exception | None = None

    def start(self):
        self.started = True
        return None

    async def send_json(self, obj: dict) -> bool:
        self.sent_json.append(json.loads(json.dumps(obj)))
        return True

    async def send_bytes(self, data: bytes) -> bool:
        self.sent_bytes.append(data)
        return True

    async def close(self) -> None:
        self.closed = True
        self.connected = False

    async def ensure_registered(self) -> None:
        return None

    async def create_pairing(self, pair_id: str, proof: str, ttl_seconds: int = 600) -> dict:
        if self.pairing_error:
            raise self.pairing_error
        self.pairing_args = (pair_id, proof, ttl_seconds)
        return {"ok": True, "pairId": pair_id, "expiresAt": int(time.time() * 1000) + ttl_seconds * 1000}

    async def revoke_phones(self) -> int:
        self.revoke_calls += 1
        return self.revoked


class FakeCapture:
    def __init__(self) -> None:
        self.started = False
        self.settings = None
        self.quality = None
        self.stop_calls = 0
        self.start_calls = 0

    def screen_size(self):
        return (1920, 1080)

    def start(self, settings):
        self.started = True
        self.start_calls += 1
        self.settings = settings
        self.quality = settings.quality

    def update_settings(self, settings):
        self.settings = settings

    def set_quality(self, quality):
        self.quality = quality

    def stop(self, timeout: float = 3.0):
        self.started = False
        self.stop_calls += 1

    @property
    def is_running(self):
        return self.started


class FakeInputs:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def execute_input(self, msg: dict) -> bool:
        self.calls.append(msg)
        return True


class FakeOrchestrator:
    def __init__(self) -> None:
        self.busy = False
        self.started: list[tuple[str, str]] = []
        self.cancelled: list[str | None] = []
        self.cleared = 0
        self.closed = False
        self.history_list: list[dict] = []

    async def start_chat(self, request_id: str, text: str) -> None:
        self.started.append((request_id, text))
        self.busy = True

    async def cancel(self, request_id: str | None = None) -> None:
        self.cancelled.append(request_id)
        self.busy = False

    async def clear(self) -> None:
        self.cleared += 1
        self.history_list = []

    async def aclose(self) -> None:
        self.closed = True
        self.busy = False

    def history(self):
        return list(self.history_list)


class DummyTools:
    pass


def make_runtime(tmp_path: Path, monkeypatch) -> tuple[AgentRuntime, FakeRelay, FakeCapture, FakeInputs, FakeOrchestrator]:
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    cfg = load_config(tmp_path / "data")
    cfg.workspace_dir = str(tmp_path / "workspace")
    cfg.public_relay_url = "http://192.168.1.50:8787"
    cfg.save()
    relay = FakeRelay()
    capture = FakeCapture()
    inputs = FakeInputs()
    orchestrator = FakeOrchestrator()
    runtime = AgentRuntime(cfg, capture=capture, inputs=inputs, tools=DummyTools(), orchestrator=orchestrator, relay=relay)
    return runtime, relay, capture, inputs, orchestrator


def messages(runtime: AgentRuntime, relay: FakeRelay) -> list[dict]:
    result = []
    for item in relay.sent_json:
        if item.get("type") == "data":
            result.append(decrypt_json(runtime._key, runtime.config.device_id, item["payload"]))
    return result


async def phone_says(runtime: AgentRuntime, msg: dict) -> None:
    env = encrypt_json(runtime._key, runtime.config.device_id, msg)
    await runtime._handle_relay_message({"type": "data", "from": "mobile", "payload": env})


async def wait_until(predicate, timeout: float = 2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        await asyncio.sleep(0.02)
    raise AssertionError("Условие не выполнилось за отведённое время")


@pytest.mark.asyncio
async def test_hello_status_history_and_ping(tmp_path, monkeypatch):
    runtime, relay, capture, inputs, orch = make_runtime(tmp_path, monkeypatch)
    await runtime.start()
    try:
        orch.history_list = [{"id": "m_1", "role": "assistant", "content": "Привет", "ts": 1}]
        await runtime._handle_relay_message({"type": "presence", "agentOnline": True, "phonesOnline": 1})
        await phone_says(runtime, {"t": "client_hello", "protocol": 1, "client": "ios-pwa"})
        out = messages(runtime, relay)
        kinds = [m["t"] for m in out]
        assert kinds == ["hello", "status", "chat_history"]
        hello, status, history = out
        assert hello["deviceId"] == runtime.config.device_id
        assert hello["remoteEnabled"] is True and hello["protocol"] == 1
        assert hello["screen"] == {"width": 1920, "height": 1080}
        assert hello["ai"]["configured"] is False and hello["ai"]["workspace"] == str(runtime.files.workspace_dir)
        assert status["remoteEnabled"] is True and status["ai"]["busy"] is False
        assert history["messages"] == orch.history_list
        await phone_says(runtime, {"t": "ping", "ts": 12345})
        pong = [m for m in messages(runtime, relay) if m["t"] == "pong"][-1]
        assert pong["ts"] == 12345 and isinstance(pong["serverTs"], int)
    finally:
        await runtime.stop()
    assert orch.closed and relay.closed


@pytest.mark.asyncio
async def test_input_is_dispatched_only_when_remote_enabled(tmp_path, monkeypatch):
    runtime, relay, capture, inputs, orch = make_runtime(tmp_path, monkeypatch)
    await runtime.start()
    try:
        await runtime._handle_relay_message({"type": "presence", "agentOnline": True, "phonesOnline": 1})
        await phone_says(runtime, {"t": "input", "kind": "move_rel", "dx": 0.1, "dy": 0.2})
        assert inputs.calls == [{"t": "input", "kind": "move_rel", "dx": 0.1, "dy": 0.2}]
        assert await runtime.set_remote_enabled(False, source="test") is False
        assert runtime.config.remote_enabled is False
        await phone_says(runtime, {"t": "input", "kind": "button", "button": "left", "action": "click"})
        await phone_says(runtime, {"t": "ai_chat", "requestId": "req-1", "text": "привет"})
        await phone_says(runtime, {"t": "files_list", "requestId": "req-2"})
        assert len(inputs.calls) == 1
        assert orch.started == []
        all_out = messages(runtime, relay)
        assert any(m["t"] == "status" and m["remoteEnabled"] is False for m in all_out)
        errors = [m for m in all_out if m["t"] == "error" and m["code"] == "remote_disabled"]
        assert {e["requestId"] for e in errors} == {"req-1", "req-2"}
        # Включение обратно: снова работает и статус уходит телефону
        assert await runtime.set_remote_enabled(True, source="test") is True
        await phone_says(runtime, {"t": "input", "kind": "text", "text": "ok"})
        assert len(inputs.calls) == 2
        statuses = [m for m in messages(runtime, relay) if m["t"] == "status"]
        assert statuses[-1]["remoteEnabled"] is True
        assert json.loads(runtime.config.config_path.read_text(encoding="utf-8"))["remote_enabled"] is True
    finally:
        await runtime.stop()


@pytest.mark.asyncio
async def test_stream_start_frames_quality_adaptation_and_stop(tmp_path, monkeypatch):
    runtime, relay, capture, inputs, orch = make_runtime(tmp_path, monkeypatch)
    await runtime.start()
    try:
        await runtime._handle_relay_message({"type": "presence", "agentOnline": True, "phonesOnline": 1})
        await phone_says(runtime, {"t": "stream_start", "maxWidth": 5000, "maxHeight": 100, "quality": 120, "maxFps": 100})
        assert capture.started and runtime._stream_active
        assert capture.settings.max_width == 1920 and capture.settings.max_height == 240
        assert capture.settings.max_fps == 30.0 and capture.settings.quality == 72
        header = {"t": "frame", "seq": 1, "ts": int(time.time() * 1000), "w": 640, "h": 360, "q": 72, "fps": 14.0,
                  "cursor": {"x": 0.5, "y": 0.5, "visible": True}, "screen": {"width": 1920, "height": 1080}}
        runtime._set_latest_frame(header, b"\xff\xd8fakejpeg\xff\xd9")
        await wait_until(lambda: len(relay.sent_bytes) >= 1)
        parsed_header, data = decrypt_frame(runtime._key, runtime.config.device_id, relay.sent_bytes[-1])
        assert parsed_header == header and data == b"\xff\xd8fakejpeg\xff\xd9"
        # Адаптивное снижение качества
        await phone_says(runtime, {"t": "stream_feedback", "recvFps": 1.0, "rttMs": 500, "targetFps": 20})
        assert capture.quality == 64 and runtime._current_quality == 64
        await phone_says(runtime, {"t": "stream_feedback", "recvFps": 0.5})
        assert capture.quality == 56
        # Не поднимаем выше базового качества
        runtime._last_quality_change = 0.0
        await phone_says(runtime, {"t": "stream_feedback", "recvFps": 50, "rttMs": 10})
        assert capture.quality <= 72
        # Кадры не отправляются после остановки
        await phone_says(runtime, {"t": "stream_stop"})
        assert not runtime._stream_active and not capture.started
        sent_count = len(relay.sent_bytes)
        runtime._set_latest_frame(header, b"late")
        await asyncio.sleep(0.1)
        assert len(relay.sent_bytes) == sent_count
        assert messages(runtime, relay)[-1]["t"] == "status"
    finally:
        await runtime.stop()


@pytest.mark.asyncio
async def test_files_operations_with_delete_approval(tmp_path, monkeypatch):
    runtime, relay, capture, inputs, orch = make_runtime(tmp_path, monkeypatch)
    await runtime.start()
    try:
        await runtime._handle_relay_message({"type": "presence", "agentOnline": True, "phonesOnline": 1})
        ws = runtime.files.workspace_dir
        (ws / "hello.txt").write_text("Привет", encoding="utf-8")
        await phone_says(runtime, {"t": "files_list", "requestId": "r-list", "path": ""})
        await wait_until(lambda: any(m.get("requestId") == "r-list" and m["t"] == "files_list" for m in messages(runtime, relay)))
        listing = [m for m in messages(runtime, relay) if m.get("requestId") == "r-list"][-1]
        assert listing["ok"] is True and listing["path"] == str(ws)
        assert [e["name"] for e in listing["entries"]] == ["hello.txt"]
        assert len(listing["roots"]) >= 2

        await phone_says(runtime, {"t": "files_create", "requestId": "r-create", "path": str(ws), "name": "new.txt", "content": "abc"})
        await wait_until(lambda: any(m.get("requestId") == "r-create" and m["t"] == "files_op" for m in messages(runtime, relay)))
        assert (ws / "new.txt").read_text(encoding="utf-8") == "abc"
        await phone_says(runtime, {"t": "files_rename", "requestId": "r-ren", "path": str(ws / "new.txt"), "newName": "renamed.txt"})
        await wait_until(lambda: any(m.get("requestId") == "r-ren" and m["t"] == "files_op" for m in messages(runtime, relay)))
        assert (ws / "renamed.txt").exists() and not (ws / "new.txt").exists()
        await phone_says(runtime, {"t": "files_preview", "requestId": "r-prev", "path": str(ws / "renamed.txt")})
        await wait_until(lambda: any(m.get("requestId") == "r-prev" and m["t"] == "files_preview" for m in messages(runtime, relay)))
        preview = [m for m in messages(runtime, relay) if m.get("requestId") == "r-prev"][-1]
        assert preview["ok"] is True and preview["kind"] == "text" and preview["content"] == "abc"
        await phone_says(runtime, {"t": "files_search", "requestId": "r-search", "root": str(ws), "query": "hello"})
        await wait_until(lambda: any(m.get("requestId") == "r-search" and m["t"] == "files_search" for m in messages(runtime, relay)))
        search = [m for m in messages(runtime, relay) if m.get("requestId") == "r-search"][-1]
        assert search["ok"] is True and len(search["results"]) == 1

        # Ошибка: попытка прочитать служебную папку агента
        await phone_says(runtime, {"t": "files_list", "requestId": "r-service", "path": str(runtime.config.data_dir)})
        await wait_until(lambda: any(m.get("requestId") == "r-service" and m["t"] == "files_list" for m in messages(runtime, relay)))
        service = [m for m in messages(runtime, relay) if m.get("requestId") == "r-service"][-1]
        assert service["ok"] is False and "служебной" in service["error"]

        # Удаление: запрос подтверждения → разрешение
        await phone_says(runtime, {"t": "files_delete", "requestId": "r-del", "path": str(ws / "hello.txt")})
        await wait_until(lambda: any(m["t"] == "approval_request" and m.get("contextId") == "r-del" for m in messages(runtime, relay)))
        approval = [m for m in messages(runtime, relay) if m["t"] == "approval_request"][-1]
        assert approval["kind"] == "file_delete" and "hello.txt" in approval["detail"]
        assert (ws / "hello.txt").exists()  # до решения ничего не удалено
        await phone_says(runtime, {"t": "approval_decision", "id": approval["id"], "approved": True})
        await wait_until(lambda: any(m.get("requestId") == "r-del" and m["t"] == "files_op" for m in messages(runtime, relay)))
        deleted = [m for m in messages(runtime, relay) if m.get("requestId") == "r-del"][-1]
        assert deleted["ok"] is True and deleted["op"] == "delete" and not (ws / "hello.txt").exists()

        # Удаление: отказ
        (ws / "keep.txt").write_text("keep", encoding="utf-8")
        await phone_says(runtime, {"t": "files_delete", "requestId": "r-del2", "path": str(ws / "keep.txt")})
        await wait_until(lambda: any(m["t"] == "approval_request" and m.get("contextId") == "r-del2" for m in messages(runtime, relay)))
        approval2 = [m for m in messages(runtime, relay) if m["t"] == "approval_request"][-1]
        await phone_says(runtime, {"t": "approval_decision", "id": approval2["id"], "approved": False})
        await wait_until(lambda: any(m.get("requestId") == "r-del2" and m["t"] == "files_op" for m in messages(runtime, relay)))
        denied = [m for m in messages(runtime, relay) if m.get("requestId") == "r-del2"][-1]
        assert denied["ok"] is False and denied.get("denied") is True and (ws / "keep.txt").exists()

        # Защищённый путь: папка данных агента и корень диска
        await phone_says(runtime, {"t": "files_delete", "requestId": "r-bad", "path": str(runtime.config.data_dir)})
        await wait_until(lambda: any(m.get("requestId") == "r-bad" and m["t"] == "files_op" for m in messages(runtime, relay)))
        bad = [m for m in messages(runtime, relay) if m.get("requestId") == "r-bad"][-1]
        assert bad["ok"] is False and "запрещён" in bad["error"]

        # Рабочая папка AI
        ws2 = tmp_path / "ws2"
        ws2.mkdir()
        await phone_says(runtime, {"t": "files_set_workspace", "requestId": "r-ws", "path": str(ws2)})
        await wait_until(lambda: any(m.get("requestId") == "r-ws" and m["t"] == "files_op" for m in messages(runtime, relay)))
        ws_resp = [m for m in messages(runtime, relay) if m.get("requestId") == "r-ws"][-1]
        assert ws_resp["ok"] is True and runtime.files.workspace_dir == ws2.resolve()
        assert json.loads(runtime.config.config_path.read_text(encoding="utf-8"))["workspace_dir"] == str(ws2.resolve())
    finally:
        await runtime.stop()


@pytest.mark.asyncio
async def test_tool_approval_roundtrip_and_unavailable(tmp_path, monkeypatch):
    runtime, relay, capture, inputs, orch = make_runtime(tmp_path, monkeypatch)
    await runtime.start()
    try:
        info = {"kind": "tool", "title": "AI просит выполнить команду", "detail": "Remove-Item x", "risk": "high",
                "tool": "powershell", "argsPreview": "Remove-Item x"}
        # Телефон не в сети → отказ без approval_request
        assert await runtime._request_tool_approval(info) is False
        assert not any(m["t"] == "approval_request" for m in messages(runtime, relay))

        await runtime._handle_relay_message({"type": "presence", "agentOnline": True, "phonesOnline": 1})
        task = asyncio.create_task(runtime._request_tool_approval(info))
        await wait_until(lambda: any(m["t"] == "approval_request" for m in messages(runtime, relay)))
        approval = [m for m in messages(runtime, relay) if m["t"] == "approval_request"][-1]
        assert approval["tool"] == "powershell" and approval["title"] == info["title"]
        await phone_says(runtime, {"t": "approval_decision", "id": approval["id"], "approved": True})
        assert await asyncio.wait_for(task, 1) is True

        task2 = asyncio.create_task(runtime._request_tool_approval(info))
        await wait_until(lambda: sum(1 for m in messages(runtime, relay) if m["t"] == "approval_request") >= 2)
        approval2 = [m for m in messages(runtime, relay) if m["t"] == "approval_request"][-1]
        await phone_says(runtime, {"t": "approval_decision", "id": approval2["id"], "approved": False})
        assert await asyncio.wait_for(task2, 1) is False

        # Отключение телефона отклоняет ожидающее подтверждение и отменяет AI
        orch.busy = True
        task3 = asyncio.create_task(runtime._request_tool_approval(info))
        await wait_until(lambda: sum(1 for m in messages(runtime, relay) if m["t"] == "approval_request") >= 3)
        await runtime._handle_relay_message({"type": "presence", "agentOnline": True, "phonesOnline": 0})
        assert await asyncio.wait_for(task3, 1) is False
        assert orch.cancelled and runtime._phones_online == 0
        assert runtime.approvals.pending_count == 0
    finally:
        await runtime.stop()


@pytest.mark.asyncio
async def test_ai_message_routing_and_audit(tmp_path, monkeypatch):
    runtime, relay, capture, inputs, orch = make_runtime(tmp_path, monkeypatch)
    await runtime.start()
    try:
        await runtime._handle_relay_message({"type": "presence", "agentOnline": True, "phonesOnline": 1})
        await phone_says(runtime, {"t": "ai_chat", "requestId": "r1", "text": "  Создай файл  "})
        # Очистку/обрезку текста выполняет сам AIOrchestrator; рантайм передаёт текст как есть.
        assert orch.started == [("r1", "  Создай файл  ")]
        await phone_says(runtime, {"t": "ai_chat", "text": "без id"})
        errs = [m for m in messages(runtime, relay) if m["t"] == "ai_error"]
        assert errs and errs[-1]["code"] == "bad_request"
        await phone_says(runtime, {"t": "ai_cancel", "requestId": "r1"})
        assert orch.cancelled == ["r1"] and orch.busy is False
        await phone_says(runtime, {"t": "ai_clear"})
        assert orch.cleared == 1

        await runtime._ai_emit({"t": "ai_tool_end", "requestId": "r1", "callId": "c1", "tool": "powershell",
                                "label": "Команда PowerShell", "summary": "npm run build", "status": "done"})
        forwarded = messages(runtime, relay)[-1]
        assert forwarded["t"] == "ai_tool_end" and forwarded["summary"] == "npm run build"
        entries = runtime.audit_entries(20)
        assert any(e["kind"] == "ai_tool" and "npm run build" in e["summary"] for e in entries)
        await asyncio.sleep(0.2)
        # После ai_done не проверяем здесь; статус отправляется по расписанию
    finally:
        await runtime.stop()
    assert orch.closed


@pytest.mark.asyncio
async def test_prepare_pairing_url_qr_and_state(tmp_path, monkeypatch):
    runtime, relay, capture, inputs, orch = make_runtime(tmp_path, monkeypatch)
    await runtime.start()
    try:
        result = await runtime.prepare_pairing()
        assert result["ok"] is True
        assert relay.pairing_args is not None
        pair_id, proof, ttl = relay.pairing_args
        assert ttl == 600 and len(pair_id) == 32
        assert result["url"].startswith("http://192.168.1.50:8787/#pair=")
        fragment = result["url"].split("#pair=", 1)[1]
        payload = json.loads(b64url_decode(fragment))
        assert payload["v"] == 1 and payload["d"] == runtime.config.device_id and payload["p"] == pair_id
        assert payload["k"] == runtime.config.e2e_key and payload["n"] == runtime.config.device_name
        assert make_pairing_proof(payload["s"]) == proof
        assert result["qrDataUrl"].startswith("data:image/png;base64,")
        png = base64.b64decode(result["qrDataUrl"].split(",", 1)[1])
        assert png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 500
        assert "HTTPS" in result["warning"]

        state = await runtime.local_state()
        assert state["pairing"]["active"] is True and state["pairing"]["url"] == result["url"]
        assert state["pairing"]["qrDataUrl"] == result["qrDataUrl"]
        assert "deviceToken" not in json.dumps(state) and runtime.config.device_token not in json.dumps(state)
        assert runtime.config.e2e_key not in json.dumps(state)

        # HTTPS-адрес — без предупреждения; localhost — с предупреждением
        runtime.config.public_relay_url = "https://relay.example.com"
        result2 = await runtime.prepare_pairing()
        assert "warning" not in result2 and result2["url"].startswith("https://relay.example.com/#pair=")
        runtime.config.public_relay_url = "http://127.0.0.1:8787"
        result3 = await runtime.prepare_pairing()
        assert "localhost" in result3["warning"]
        runtime.config.public_relay_url = "ftp://bad"
        with pytest.raises(PairingError):
            await runtime.prepare_pairing()
        runtime.config.public_relay_url = "http://192.168.1.50:8787"
        from exity_agent.relay_client import RelayError
        relay.pairing_error = RelayError("Relay недоступен")
        with pytest.raises(PairingError):
            await runtime.prepare_pairing()
    finally:
        await runtime.stop()


@pytest.mark.asyncio
async def test_settings_update_and_secret_storage(tmp_path, monkeypatch):
    runtime, relay, capture, inputs, orch = make_runtime(tmp_path, monkeypatch)
    await runtime.start()
    try:
        ws2 = tmp_path / "new-workspace"
        ws2.mkdir()
        result = await runtime.update_settings({
            "deepseekApiKey": "sk-test-secret-abcdef", "deepseekModel": "deepseek-reasoner", "workspaceDir": str(ws2),
        })
        assert result["ok"] is True and result["ai"] == {"configured": True, "model": "deepseek-reasoner"}
        assert runtime.config.api_key() == "sk-test-secret-abcdef"
        raw = runtime.config.config_path.read_text(encoding="utf-8")
        assert "sk-test-secret-abcdef" not in raw
        assert json.loads(raw)["deepseek_model"] == "deepseek-reasoner"
        assert runtime.files.workspace_dir == ws2.resolve()
        assert json.loads(raw)["workspace_dir"] == str(ws2.resolve())
        state = await runtime.local_state()
        assert state["ai"]["configured"] is True and state["ai"]["model"] == "deepseek-reasoner"
        assert "sk-test-secret-abcdef" not in json.dumps(state)
        # Пустой ключ не затирает сохранённый
        await runtime.update_settings({"deepseekApiKey": "", "deepseekModel": "deepseek-chat"})
        assert runtime.config.api_key() == "sk-test-secret-abcdef"
        assert runtime.config.deepseek_model == "deepseek-chat"
        with pytest.raises(ActionError):
            await runtime.update_settings({"deepseekApiKey": "bad key with spaces"})
        with pytest.raises(ActionError):
            await runtime.update_settings({"workspaceDir": str(tmp_path / "missing-dir")})
        audit_text = runtime.config.audit_path.read_text(encoding="utf-8")
        assert "sk-test-secret-abcdef" not in audit_text
        assert "api_key" in audit_text
        # revoke
        relay.revoked = 3
        assert await runtime.revoke_phones() == 3 and relay.revoke_calls == 1
    finally:
        await runtime.stop()


@pytest.mark.asyncio
async def test_relay_disconnect_resets_stream_and_approvals(tmp_path, monkeypatch):
    runtime, relay, capture, inputs, orch = make_runtime(tmp_path, monkeypatch)
    await runtime.start()
    try:
        await runtime._handle_relay_message({"type": "presence", "agentOnline": True, "phonesOnline": 1})
        await phone_says(runtime, {"t": "stream_start", "maxWidth": 800, "maxHeight": 600})
        assert runtime._stream_active and capture.started
        orch.busy = True
        task = asyncio.create_task(runtime.approvals.request(kind="tool", title="T", detail="d"))
        await asyncio.sleep(0.02)
        relay.connected = False
        await runtime._on_relay_state(False, "relay down")
        assert await asyncio.wait_for(task, 1) is False
        assert runtime._stream_active is False and not capture.started
        assert orch.cancelled and runtime._phones_online == 0
        assert runtime._approval_available() is False
    finally:
        await runtime.stop()
