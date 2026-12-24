"""Тесты локальной панели: токен, статика, привязка телефона по QR, настройки, аудит."""
from __future__ import annotations

import asyncio
import json
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from exity_agent.local_ui import LocalPanelServer
from exity_agent.runtime import AgentRuntime

from test_runtime import DummyTools, FakeCapture, FakeInputs, FakeOrchestrator, FakeRelay, make_runtime


def _parts(url: str) -> tuple[str, str]:
    parsed = urlparse(url)
    token = parse_qs(parsed.query)["token"][0]
    return f"http://127.0.0.1:{parsed.port}", token


@pytest.mark.asyncio
async def test_local_panel_end_to_end(tmp_path, monkeypatch):
    runtime, relay, capture, inputs, orch = make_runtime(tmp_path, monkeypatch)
    await runtime.start()
    panel = LocalPanelServer(runtime, port=0)
    url = panel.start()
    base, token = _parts(url)
    headers = {"X-Exity-Token": token}
    try:
        async with httpx.AsyncClient(base_url=base, timeout=10.0) as client:
            r = await client.get("/")
            assert r.status_code == 401

            r = await client.get(f"/?token={token}")
            assert r.status_code == 200 and "text/html" in r.headers["content-type"]
            assert "Подготовить привязку телефона по QR-коду" in r.text
            assert "Content-Security-Policy" in r.headers
            assert 'src="/assets/panel.js"' in r.text and "<script>" not in r.text

            for path, ctype in (("/assets/panel.css", "text/css"), ("/assets/panel.js", "application/javascript"), ("/assets/favicon.svg", "image/svg+xml")):
                r = await client.get(path)
                assert r.status_code == 200 and ctype in r.headers["content-type"]
            assert "Подготовить привязку телефона по QR-коду" in (await client.get("/assets/panel.js")).text

            r = await client.get("/api/state")
            assert r.status_code == 401
            r = await client.get("/api/state", headers={"X-Exity-Token": "wrong"})
            assert r.status_code == 401
            r = await client.get("/api/state", headers=headers)
            assert r.status_code == 200
            state = r.json()
            assert state["remoteEnabled"] is True and state["phonesOnline"] == 0
            assert state["relay"]["connected"] is True
            assert state["ai"]["configured"] is False
            assert state["pairing"] == {"active": False}
            assert token not in json.dumps(state) and runtime.config.device_token not in json.dumps(state)

            r = await client.post("/api/pairing/start", headers=headers, json={})
            assert r.status_code == 200
            data = r.json()
            assert data["ok"] is True and data["url"].startswith("http://192.168.1.50:8787/#pair=")
            assert data["qrDataUrl"].startswith("data:image/png;base64,")
            assert data["expiresAt"] > 0 and relay.pairing_args is not None
            r = await client.get("/api/state", headers=headers)
            pairing = r.json()["pairing"]
            assert pairing["active"] is True and pairing["url"] == data["url"] and pairing["qrDataUrl"] == data["qrDataUrl"]

            # Настройки DeepSeek и рабочей папки
            ws2 = tmp_path / "ws2"
            ws2.mkdir()
            r = await client.post("/api/settings", headers=headers, json={
                "deepseekApiKey": "sk-local-panel-secret-1", "deepseekModel": "deepseek-chat", "workspaceDir": str(ws2),
            })
            assert r.status_code == 200 and r.json()["ai"]["configured"] is True
            r = await client.get("/api/state", headers=headers)
            state = r.json()
            assert state["ai"]["configured"] is True and state["ai"]["workspace"] == str(ws2.resolve())
            assert "sk-local-panel-secret-1" not in json.dumps(state)
            # Смена настроек не сбрасывает активную привязку
            assert state["pairing"]["active"] is True and state["pairing"]["url"] == data["url"]
            # Удаление сохранённого ключа пустой строкой невозможно
            r = await client.post("/api/settings", headers=headers, json={"deepseekApiKey": ""})
            assert r.status_code == 200 and runtime.config.api_key() == "sk-local-panel-secret-1"
            r = await client.post("/api/settings", headers=headers, json={"workspaceDir": str(tmp_path / "nope")})
            assert r.status_code == 400 and r.json()["ok"] is False
            r = await client.post("/api/settings", headers=headers, json={"deepseekApiKey": "bad key"})
            assert r.status_code == 400

            # Выключение удалённого доступа
            r = await client.post("/api/remote/toggle", headers=headers, json={"enabled": False})
            assert r.status_code == 200 and r.json()["remoteEnabled"] is False
            assert runtime.config.remote_enabled is False
            await runtime._handle_relay_message({"type": "presence", "agentOnline": True, "phonesOnline": 1})
            await runtime._handle_client_message({"t": "input", "kind": "move_rel", "dx": 1, "dy": 1})
            assert inputs.calls == []
            r = await client.post("/api/remote/toggle", headers=headers, json={"enabled": "yes"})
            assert r.status_code == 400
            r = await client.post("/api/remote/toggle", headers=headers, json={"enabled": True})
            assert r.status_code == 200 and r.json()["remoteEnabled"] is True

            # Отзыв телефонов
            relay.revoked = 2
            r = await client.post("/api/phones/revoke", headers=headers, json={})
            assert r.status_code == 200 and r.json() == {"ok": True, "revoked": 2}
            assert relay.revoke_calls == 1

            # Аудит
            r = await client.get("/api/audit?limit=50", headers=headers)
            assert r.status_code == 200
            entries = r.json()["entries"]
            kinds = [e["kind"] for e in entries]
            assert "pairing_prepared" in kinds and "settings_updated" in kinds and "remote_access" in kinds and "phones_revoked" in kinds
            for e in entries:
                assert "sk-local-panel-secret-1" not in json.dumps(e, ensure_ascii=False)

            # Ошибки маршрутов
            assert (await client.get("/api/unknown", headers=headers)).status_code == 404
            assert (await client.post("/api/unknown", headers=headers, json={})).status_code == 404
            assert (await client.post("/api/pairing/start", json={})).status_code == 401
            assert (await client.post("/api/pairing/start", headers=headers, content=b"{bad", )).status_code == 400
    finally:
        panel.stop()
        await runtime.stop()


@pytest.mark.asyncio
async def test_local_panel_pairing_error_is_reported(tmp_path, monkeypatch):
    runtime, relay, capture, inputs, orch = make_runtime(tmp_path, monkeypatch)
    await runtime.start()
    from exity_agent.relay_client import RelayError
    relay.pairing_error = RelayError("Relay недоступен по адресу http://192.168.1.50:8787")
    panel = LocalPanelServer(runtime, port=0)
    url = panel.start()
    base, token = _parts(url)
    try:
        async with httpx.AsyncClient(base_url=base, timeout=10.0) as client:
            r = await client.post("/api/pairing/start", headers={"X-Exity-Token": token}, json={})
            assert r.status_code == 502
            body = r.json()
            assert body["ok"] is False and "Relay недоступен" in body["error"]
    finally:
        panel.stop()
        await runtime.stop()
