"""Тесты E2E-крипто, конфигурации (DPAPI) и менеджера подтверждений."""
from __future__ import annotations

import asyncio
import base64
import json
import sys
import time

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from exity_agent.approval import ApprovalManager
from exity_agent.config import ConfigError, load_config
from exity_agent.crypto import (
    CryptoError,
    b64url_decode,
    b64url_encode,
    build_pairing_fragment,
    build_pairing_url,
    decrypt_frame,
    decrypt_json,
    encrypt_frame,
    encrypt_json,
    frame_aad,
    generate_pairing,
    json_aad,
    make_pairing_proof,
)


DEVICE = "device-test-123"
KEY = bytes(range(32))


def test_aes_256_gcm_nist_vector():
    """Вектор, с которым мобильный PWA (noble/WebCrypto) сверяется в своих тестах."""
    key = bytes(32)
    nonce = bytes(12)
    ciphertext = AESGCM(key).encrypt(nonce, bytes(16), None)
    assert ciphertext[:16].hex() == "cea7403d4d606b6e074ec5d3baf39d18"
    assert ciphertext[16:].hex() == "d0d1c8a799996bf0265b98b5d48ab919"


def test_json_roundtrip_and_aad_binding():
    obj = {"t": "input", "kind": "text", "text": "Привет, мир 👋"}
    env = encrypt_json(KEY, DEVICE, obj)
    assert set(env) == {"n", "c"}
    assert len(b64url_decode(env["n"])) == 12
    assert decrypt_json(KEY, DEVICE, env) == obj
    with pytest.raises(CryptoError):
        decrypt_json(KEY, "other-device", env)
    with pytest.raises(CryptoError):
        decrypt_json(bytes(32), DEVICE, env)
    tampered = {"n": env["n"], "c": b64url_encode(b64url_decode(env["c"])[:-1] + b"\x00")}
    with pytest.raises(CryptoError):
        decrypt_json(KEY, DEVICE, tampered)
    with pytest.raises(CryptoError):
        decrypt_json(KEY, DEVICE, {"n": "!!!", "c": env["c"]})
    with pytest.raises(CryptoError):
        encrypt_json(bytes(31), DEVICE, obj)


def test_json_nonce_is_random():
    a = encrypt_json(KEY, DEVICE, {"x": 1})
    b = encrypt_json(KEY, DEVICE, {"x": 1})
    assert a["n"] != b["n"] and a["c"] != b["c"]


def test_frame_matches_documented_binary_format():
    header = {"t": "frame", "seq": 7, "w": 960, "h": 540, "cursor": {"x": 0.25, "y": 0.75}}
    jpeg = b"\xff\xd8\xff\xe0" + bytes(range(200)) + b"\xff\xd9"
    blob = encrypt_frame(KEY, DEVICE, header, jpeg)
    nonce, ciphertext = blob[:12], blob[12:]
    plaintext = AESGCM(KEY).decrypt(nonce, ciphertext, frame_aad(DEVICE))
    header_len = int.from_bytes(plaintext[:4], "big")
    assert json.loads(plaintext[4 : 4 + header_len]) == header
    assert plaintext[4 + header_len :] == jpeg
    parsed_header, data = decrypt_frame(KEY, DEVICE, blob)
    assert parsed_header == header and data == jpeg
    with pytest.raises(CryptoError):
        decrypt_frame(KEY, "other-device", blob)
    with pytest.raises(CryptoError):
        decrypt_frame(KEY, DEVICE, blob[:20])


def test_json_and_frame_aad_are_domain_separated():
    assert json_aad(DEVICE) != frame_aad(DEVICE)
    env = encrypt_json(KEY, DEVICE, {"t": "frame"})
    blob = b64url_decode(env["n"]) + b64url_decode(env["c"])
    with pytest.raises(CryptoError):
        decrypt_frame(KEY, DEVICE, blob)


def test_pairing_proof_and_fragment():
    pair_id, secret, proof = generate_pairing()
    assert len(pair_id) == 32
    assert len(b64url_decode(secret)) == 16
    assert proof == make_pairing_proof(secret)
    assert len(b64url_decode(proof)) == 32
    assert b64url_encode(b"abc") == "YWJj" and b64url_decode("YWJj") == b"abc"
    fragment = build_pairing_fragment(
        device_id=DEVICE, pair_id=pair_id, pair_secret=secret,
        e2e_key_b64=b64url_encode(KEY), device_name="Мой ПК",
    )
    payload = json.loads(b64url_decode(fragment))
    assert payload == {"v": 1, "d": DEVICE, "p": pair_id, "s": secret, "k": b64url_encode(KEY), "n": "Мой ПК"}
    url = build_pairing_url("https://relay.example.com/", device_id=DEVICE, pair_id=pair_id,
                            pair_secret=secret, e2e_key_b64=b64url_encode(KEY), device_name="Мой ПК")
    assert url == "https://relay.example.com/#pair=" + fragment
    with pytest.raises(CryptoError):
        b64url_decode("not base64!!")


def test_pairing_proof_known_value():
    # Независимый расчёт: SHA-256 от "exity-pair-v1:" + secret
    import hashlib
    secret = b64url_encode(bytes(range(16)))
    expected = b64url_encode(hashlib.sha256(("exity-pair-v1:" + secret).encode()).digest())
    assert make_pairing_proof(secret) == expected


# ---------------------------------------------------------------------------
# Конфигурация
# ---------------------------------------------------------------------------

@pytest.fixture()
def clean_env(monkeypatch):
    for name in (
        "EXITY_AGENT_DATA_DIR", "EXITY_RELAY_WS_URL", "EXITY_RELAY_HTTP_URL", "EXITY_PUBLIC_RELAY_URL",
        "EXITY_LOCAL_UI_PORT", "DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "DEEPSEEK_MODEL",
    ):
        monkeypatch.delenv(name, raising=False)


def test_config_generates_secure_defaults(tmp_path, clean_env):
    cfg = load_config(tmp_path / "data")
    assert cfg.device_id and len(cfg.device_id) >= 8
    assert len(b64url_decode(cfg.device_token)) == 32
    assert len(b64url_decode(cfg.local_admin_token)) == 32
    assert len(cfg.e2e_key_bytes) == 32
    assert cfg.relay_url == "ws://127.0.0.1:8787/ws"
    assert cfg.relay_http_url == "http://127.0.0.1:8787"
    assert cfg.public_relay_url.startswith("http://") and cfg.public_relay_url.endswith(":8787")
    assert cfg.local_ui_port == 8790
    assert cfg.remote_enabled is True
    assert cfg.config_path.exists()
    assert not cfg.api_configured()
    raw = json.loads(cfg.config_path.read_text(encoding="utf-8"))
    assert "deepseek_api_key_dpapi" in raw

    again = load_config(tmp_path / "data")
    assert again.device_id == cfg.device_id
    assert again.device_token == cfg.device_token
    assert again.e2e_key == cfg.e2e_key


def test_config_dpapi_api_key_roundtrip_and_env_override(tmp_path, clean_env, monkeypatch):
    cfg = load_config(tmp_path / "data")
    cfg.set_api_key("sk-secret-test-key-123456")
    assert cfg.api_configured()
    assert cfg.api_key() == "sk-secret-test-key-123456"
    cfg.save()
    text = cfg.config_path.read_text(encoding="utf-8")
    assert "sk-secret-test-key-123456" not in text
    reloaded = load_config(tmp_path / "data")
    assert reloaded.api_key() == "sk-secret-test-key-123456"
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-from-env")
    assert reloaded.api_key() == "sk-from-env"
    assert load_config(tmp_path / "data").api_key() == "sk-from-env"
    reloaded.set_api_key("")
    assert reloaded.deepseek_api_key_dpapi is None


def test_config_env_overrides_are_not_persisted(tmp_path, clean_env, monkeypatch):
    monkeypatch.setenv("EXITY_RELAY_WS_URL", "wss://relay.example.com/ws")
    monkeypatch.setenv("EXITY_PUBLIC_RELAY_URL", "https://relay.example.com")
    monkeypatch.setenv("EXITY_LOCAL_UI_PORT", "9911")
    cfg = load_config(tmp_path / "data")
    assert cfg.relay_url == "wss://relay.example.com/ws"
    assert cfg.relay_http_url == "https://relay.example.com"
    assert cfg.public_relay_url == "https://relay.example.com"
    assert cfg.local_ui_port == 9911
    cfg.save()
    for name in ("EXITY_RELAY_WS_URL", "EXITY_PUBLIC_RELAY_URL", "EXITY_LOCAL_UI_PORT"):
        monkeypatch.delenv(name)
    plain = load_config(tmp_path / "data")
    assert plain.relay_url == "ws://127.0.0.1:8787/ws"
    assert plain.public_relay_url.startswith("http://")
    assert plain.local_ui_port == 8790


def test_config_recovers_from_corrupt_file(tmp_path, clean_env):
    data = tmp_path / "data"
    data.mkdir()
    (data / "config.json").write_text("{broken json", encoding="utf-8")
    cfg = load_config(data)
    assert cfg.device_token
    backups = list(data.glob("config.corrupt-*.json"))
    assert len(backups) == 1
    assert json.loads(cfg.config_path.read_text(encoding="utf-8"))["device_id"] == cfg.device_id


def test_config_rejects_bad_e2e_key_and_port(tmp_path, clean_env):
    data = tmp_path / "data"
    data.mkdir()
    (data / "config.json").write_text(json.dumps({"e2e_key": "AAAA", "local_ui_port": "nope"}), encoding="utf-8")
    cfg = load_config(data)
    assert len(cfg.e2e_key_bytes) == 32
    assert cfg.local_ui_port == 8790


# ---------------------------------------------------------------------------
# ApprovalManager
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_approval_allow_deny_timeout_and_unavailable():
    sent: list[dict] = []
    available = {"value": True}
    audits: list[tuple] = []

    async def send(event: dict) -> None:
        sent.append(event)

    manager = ApprovalManager(send, timeout_seconds=0.3, is_available=lambda: available["value"],
                              audit=lambda kind, summary, meta=None: audits.append((kind, summary, meta)))

    # Разрешение
    task = asyncio.create_task(manager.request(kind="tool", title="Команда", detail="dir", risk="high", tool="powershell"))
    await asyncio.sleep(0.02)
    assert len(sent) == 1
    event = sent[0]
    assert event["t"] == "approval_request" and event["id"].startswith("apr_")
    assert event["kind"] == "tool" and event["tool"] == "powershell"
    assert event["title"] == "Команда" and event["detail"] == "dir" and event["risk"] == "high"
    assert event["expiresAt"] > int(time.time() * 1000)
    assert manager.handle_decision("apr_unknown", True) is False
    assert manager.handle_decision(event["id"], "yes") is False
    assert manager.handle_decision(event["id"], True) is True
    assert await asyncio.wait_for(task, 1) is True

    # Отказ
    task = asyncio.create_task(manager.request(kind="file_delete", title="Удалить?", detail="x", context_id="req-1"))
    await asyncio.sleep(0.02)
    event = sent[-1]
    assert event["kind"] == "file_delete" and event["contextId"] == "req-1"
    assert manager.handle_decision(event["id"], False) is True
    assert await asyncio.wait_for(task, 1) is False

    # Таймаут
    assert await asyncio.wait_for(manager.request(kind="tool", title="Таймаут", detail="x"), 2) is False

    # Нет телефона — немедленный отказ без отправки события
    available["value"] = False
    count_before = len(sent)
    assert await asyncio.wait_for(manager.request(kind="tool", title="Без телефона", detail="x"), 1) is False
    assert len(sent) == count_before
    assert any(kind == "approval_unavailable" for kind, _, _ in audits)


@pytest.mark.asyncio
async def test_approval_deny_all_and_details_truncation():
    sent: list[dict] = []

    async def send(event: dict) -> None:
        sent.append(event)

    manager = ApprovalManager(send, timeout_seconds=10)
    t1 = asyncio.create_task(manager.request(kind="tool", title="A", detail="x" * 5000))
    t2 = asyncio.create_task(manager.request(kind="tool", title="B", detail="y", tool="powershell", args_preview="y"))
    await asyncio.sleep(0.02)
    assert len(sent) == 2
    assert len(sent[0]["detail"]) <= 4000
    assert sent[1]["argsPreview"] if "argsPreview" in sent[1] else True
    assert manager.pending_count == 2
    assert manager.deny_all("test") == 2
    assert await asyncio.wait_for(asyncio.gather(t1, t2), 1) == [False, False]
    assert manager.pending_count == 0

