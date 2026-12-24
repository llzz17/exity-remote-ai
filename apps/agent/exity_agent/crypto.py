"""Сквозное шифрование EXITY REMOTE AI (AES-256-GCM) и привязка устройств.

Формат полностью соответствует docs/PROTOCOL.md §3–§4 и мобильному PWA.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

JSON_AAD_PREFIX = "exity-remote-ai/json/v1/"
FRAME_AAD_PREFIX = "exity-remote-ai/frame/v1/"
PAIRING_PROOF_PREFIX = "exity-pair-v1:"
NONCE_SIZE = 12
KEY_SIZE = 32
MAX_FRAME_HEADER = 64 * 1024
_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]*$")


class CryptoError(ValueError):
    """Ошибка шифрования/расшифровки/формата E2E-данных."""


def b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(text: str) -> bytes:
    if not isinstance(text, str) or not _B64URL_RE.match(text):
        raise CryptoError("Некорректная base64url-строка")
    padded = text + "=" * (-len(text) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii"))
    except Exception as exc:  # pragma: no cover - защита от экзотических входов
        raise CryptoError("Некорректная base64url-строка") from exc


def validate_key(key: bytes) -> bytes:
    if not isinstance(key, (bytes, bytearray)) or len(key) != KEY_SIZE:
        raise CryptoError("E2E-ключ должен быть длиной 32 байта")
    return bytes(key)


def json_aad(device_id: str) -> bytes:
    return (JSON_AAD_PREFIX + device_id).encode("utf-8")


def frame_aad(device_id: str) -> bytes:
    return (FRAME_AAD_PREFIX + device_id).encode("utf-8")


def encrypt_json(key: bytes, device_id: str, obj: Any) -> dict[str, str]:
    key = validate_key(key)
    try:
        plaintext = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise CryptoError("Сообщение не сериализуется в JSON") from exc
    nonce = os.urandom(NONCE_SIZE)
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, json_aad(device_id))
    return {"n": b64url_encode(nonce), "c": b64url_encode(ciphertext)}


def decrypt_json(key: bytes, device_id: str, payload: Any) -> dict[str, Any]:
    key = validate_key(key)
    if not isinstance(payload, dict):
        raise CryptoError("E2E-конверт должен быть объектом")
    nonce_b64 = payload.get("n")
    ciphertext_b64 = payload.get("c")
    if not isinstance(nonce_b64, str) or not isinstance(ciphertext_b64, str):
        raise CryptoError("E2E-конверт не содержит n/c")
    nonce = b64url_decode(nonce_b64)
    ciphertext = b64url_decode(ciphertext_b64)
    if len(nonce) != NONCE_SIZE or len(ciphertext) < 16:
        raise CryptoError("Некорректный размер nonce/ciphertext")
    try:
        plaintext = AESGCM(key).decrypt(nonce, ciphertext, json_aad(device_id))
    except InvalidTag as exc:
        raise CryptoError("Не удалось расшифровать сообщение (неверный ключ или повреждённые данные)") from exc
    try:
        obj = json.loads(plaintext.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CryptoError("Расшифрованное сообщение не является JSON") from exc
    if not isinstance(obj, dict):
        raise CryptoError("Расшифрованное сообщение должно быть объектом")
    return obj


def encrypt_frame(key: bytes, device_id: str, header: dict[str, Any], data: bytes) -> bytes:
    """Бинарный кадр: nonce(12) || AES-GCM(headerLen(4 BE) || headerJSON || data)."""
    key = validate_key(key)
    header_json = json.dumps(header, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(header_json) > MAX_FRAME_HEADER:
        raise CryptoError("Заголовок кадра слишком большой")
    plaintext = len(header_json).to_bytes(4, "big") + header_json + bytes(data)
    nonce = os.urandom(NONCE_SIZE)
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, frame_aad(device_id))
    return nonce + ciphertext


def decrypt_frame(key: bytes, device_id: str, blob: bytes) -> tuple[dict[str, Any], bytes]:
    key = validate_key(key)
    if not isinstance(blob, (bytes, bytearray)) or len(blob) < NONCE_SIZE + 16 + 4:
        raise CryptoError("Слишком короткий кадр")
    nonce = bytes(blob[:NONCE_SIZE])
    ciphertext = bytes(blob[NONCE_SIZE:])
    try:
        plaintext = AESGCM(key).decrypt(nonce, ciphertext, frame_aad(device_id))
    except InvalidTag as exc:
        raise CryptoError("Не удалось расшифровать кадр") from exc
    header_len = int.from_bytes(plaintext[:4], "big")
    if header_len <= 0 or header_len > MAX_FRAME_HEADER or 4 + header_len > len(plaintext):
        raise CryptoError("Некорректная длина заголовка кадра")
    try:
        header = json.loads(plaintext[4 : 4 + header_len].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CryptoError("Заголовок кадра не является JSON") from exc
    if not isinstance(header, dict):
        raise CryptoError("Заголовок кадра должен быть объектом")
    return header, plaintext[4 + header_len :]


def make_pairing_proof(pair_secret_b64: str) -> str:
    """proof = base64url(SHA-256("exity-pair-v1:" + pairSecret))."""
    digest = hashlib.sha256((PAIRING_PROOF_PREFIX + pair_secret_b64).encode("utf-8")).digest()
    return b64url_encode(digest)


def generate_pairing() -> tuple[str, str, str]:
    """Возвращает (pair_id, pair_secret_b64, proof)."""
    pair_id = secrets.token_hex(16)
    pair_secret = b64url_encode(os.urandom(16))
    return pair_id, pair_secret, make_pairing_proof(pair_secret)


def build_pairing_fragment(
    *,
    device_id: str,
    pair_id: str,
    pair_secret: str,
    e2e_key_b64: str,
    device_name: str,
) -> str:
    payload = {
        "v": 1,
        "d": device_id,
        "p": pair_id,
        "s": pair_secret,
        "k": e2e_key_b64,
        "n": device_name,
    }
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return b64url_encode(raw)


def build_pairing_url(
    public_relay_url: str,
    *,
    device_id: str,
    pair_id: str,
    pair_secret: str,
    e2e_key_b64: str,
    device_name: str,
) -> str:
    base = public_relay_url.strip().rstrip("/")
    fragment = build_pairing_fragment(
        device_id=device_id,
        pair_id=pair_id,
        pair_secret=pair_secret,
        e2e_key_b64=e2e_key_b64,
        device_name=device_name,
    )
    return f"{base}/#pair={fragment}"

