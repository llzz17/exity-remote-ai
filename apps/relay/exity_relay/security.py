"""Token generation/hashing helpers.

Only SHA-256 hashes of tokens, pairing proofs and phone tokens are ever stored
by the relay; plaintext tokens exist only in memory while a request or a
WebSocket handshake is being processed.
"""

from __future__ import annotations

import hashlib
import secrets

TOKEN_BYTES = 32
"""Entropy of every bearer token issued or accepted by the relay (256 bits)."""


def generate_token() -> str:
    """Return a fresh random bearer token (base64url, 43 characters)."""
    return secrets.token_urlsafe(TOKEN_BYTES)


def hash_token(value: str) -> str:
    """Return the lowercase SHA-256 hex digest of ``value`` (UTF-8)."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def mask_id(value: str) -> str:
    """Return a truncated identifier that is safe to write to logs."""
    text = value or ""
    if not text:
        return "<empty>"
    if len(text) <= 8:
        return f"{text[:2]}…"
    return f"{text[:6]}…{text[-2:]}"
