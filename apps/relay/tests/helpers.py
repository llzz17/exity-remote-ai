"""Shared helpers for relay tests (plain functions, no fixtures)."""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path
from typing import Any

DEVICE_ID = "device-0001"
DEVICE_ID_2 = "device-0002"
DEVICE_TOKEN = "device-token-AAAA-0000000000000001"
DEVICE_TOKEN_2 = "device-token-BBBB-0000000000000002"
PHONE_DEVICE_NAME = "Test PC"
PAIR_ID = "pair-00000000000000000001"
PAIR_ID_2 = "pair-00000000000000000002"
PROOF = "proof-00000000000000000000000000000001"
PROOF_2 = "proof-00000000000000000000000000000002"


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def register_device(
    client: Any,
    device_id: str = DEVICE_ID,
    token: str = DEVICE_TOKEN,
    name: str = PHONE_DEVICE_NAME,
) -> Any:
    return client.post(
        "/api/devices/register", json={"deviceId": device_id, "token": token, "name": name}
    )


def create_pairing(
    client: Any,
    device_id: str = DEVICE_ID,
    token: str = DEVICE_TOKEN,
    pair_id: str = PAIR_ID,
    proof: str = PROOF,
    ttl_seconds: int | None = None,
) -> Any:
    body: dict[str, Any] = {"pairId": pair_id, "proof": proof}
    if ttl_seconds is not None:
        body["ttlSeconds"] = ttl_seconds
    return client.post(
        f"/api/devices/{device_id}/pairing", json=body, headers=bearer(token)
    )


def claim_pairing(client: Any, pair_id: str = PAIR_ID, proof: str = PROOF) -> Any:
    return client.post("/api/pairing/claim", json={"pairId": pair_id, "proof": proof})


def revoke_phones(
    client: Any, device_id: str = DEVICE_ID, token: str = DEVICE_TOKEN
) -> Any:
    return client.delete(f"/api/devices/{device_id}/phones", headers=bearer(token))


def provision_device(
    client: Any,
    device_id: str = DEVICE_ID,
    token: str = DEVICE_TOKEN,
    name: str = PHONE_DEVICE_NAME,
    pair_id: str = PAIR_ID,
    proof: str = PROOF,
) -> dict[str, Any]:
    """Register a device, create a pairing and claim one phone token."""
    response = register_device(client, device_id=device_id, token=token, name=name)
    assert response.status_code == 200, response.text
    response = create_pairing(
        client, device_id=device_id, token=token, pair_id=pair_id, proof=proof
    )
    assert response.status_code == 201, response.text
    response = claim_pairing(client, pair_id=pair_id, proof=proof)
    assert response.status_code == 200, response.text
    claimed = response.json()
    return {
        "deviceId": device_id,
        "deviceToken": token,
        "deviceName": name,
        "pairId": pair_id,
        "proof": proof,
        "phoneToken": claimed["phoneToken"],
        "phoneId": claimed["phoneId"],
    }


def add_phone(client: Any, device_id: str, pair_id: str, proof: str) -> dict[str, Any]:
    """Claim one more phone token from an existing valid pairing."""
    response = claim_pairing(client, pair_id=pair_id, proof=proof)
    assert response.status_code == 200, response.text
    data = response.json()
    return {"phoneToken": data["phoneToken"], "phoneId": data["phoneId"]}


def set_pairing_expiry(db_path: str | Path, pair_id: str, expires_at: int) -> None:
    """Directly rewrite a pairing's expiry to test time-dependent behaviour."""
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "UPDATE pairings SET expires_at = ? WHERE pair_id = ?", (expires_at, pair_id)
        )
        conn.commit()
    finally:
        conn.close()


def auth_frame(role: str, device_id: str, token: str) -> dict[str, Any]:
    return {"type": "auth", "role": role, "deviceId": device_id, "token": token}


def presence(agent_online: bool, phones_online: int) -> dict[str, Any]:
    return {"type": "presence", "agentOnline": agent_online, "phonesOnline": phones_online}
