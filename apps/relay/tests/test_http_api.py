"""HTTP API tests (protocol §1)."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest

from helpers import (
    DEVICE_ID,
    DEVICE_ID_2,
    DEVICE_TOKEN,
    DEVICE_TOKEN_2,
    PAIR_ID,
    PAIR_ID_2,
    PROOF,
    PROOF_2,
    bearer,
    claim_pairing,
    create_pairing,
    provision_device,
    register_device,
    revoke_phones,
    set_pairing_expiry,
    sha256_hex,
)

SECURITY_HEADER_EXPECTATIONS = {
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "x-frame-options": "DENY",
    "permissions-policy": "camera=(self)",
}


def now_ms() -> int:
    return int(time.time() * 1000)


def assert_error_shape(response, status: int, error: str) -> dict:
    assert response.status_code == status, response.text
    body = response.json()
    assert body["ok"] is False
    assert body["error"] == error
    assert set(body) <= {"ok", "error", "message"}
    return body


# --------------------------------------------------------------------- health


def test_health_exact_body_and_security_headers(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"ok": True, "service": "exity-relay", "version": "1.0.0"}
    assert response.headers["content-type"].startswith("application/json")
    for header, expected in SECURITY_HEADER_EXPECTATIONS.items():
        assert response.headers[header] == expected
    csp = response.headers["content-security-policy"]
    assert "default-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "connect-src 'self' ws: wss:" in csp


def test_api_docs_and_openapi_are_disabled(client):
    # OpenAPI schema is not generated at all.
    openapi = client.get("/openapi.json")
    assert openapi.status_code == 404
    assert openapi.json() == {"ok": False, "error": "not_found"}
    # /docs and /redoc are not FastAPI doc pages: they fall through to the PWA
    # catch-all (the SPA index here, or the "not built" hint without a build).
    for path in ("/docs", "/redoc"):
        response = client.get(path)
        assert "swagger" not in response.text.lower()
        assert "redoc" not in response.text.lower()
        assert 'id="root"' in response.text or "not built" in response.text


# ------------------------------------------------------------------- register


def test_register_is_idempotent_and_updates_name(client, db_path: Path):
    first = register_device(client, name="Old name")
    assert first.status_code == 200
    assert first.json() == {"ok": True, "deviceId": DEVICE_ID, "name": "Old name"}

    second = register_device(client, name="New name")
    assert second.status_code == 200
    assert second.json() == {"ok": True, "deviceId": DEVICE_ID, "name": "New name"}

    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute(
            "SELECT device_id, token_hash, name FROM devices WHERE device_id = ?", (DEVICE_ID,)
        ).fetchall()
    finally:
        conn.close()
    assert rows == [(DEVICE_ID, sha256_hex(DEVICE_TOKEN), "New name")]


def test_register_conflict_on_different_token(client):
    assert register_device(client, name="PC").status_code == 200
    response = register_device(client, token="different-token-0000000000000001", name="PC")
    body = assert_error_shape(response, 409, "device_conflict")
    assert "message" in body
    # The original token still authenticates, the conflicting one does not.
    assert create_pairing(client, token=DEVICE_TOKEN).status_code == 201
    assert create_pairing(client, token="different-token-0000000000000001").status_code == 401
    # And the conflicting attempt did not overwrite the registered name.
    conn = sqlite3.connect(str(client.app.state.settings.db_file))
    try:
        name = conn.execute(
            "SELECT name FROM devices WHERE device_id = ?", (DEVICE_ID,)
        ).fetchone()[0]
    finally:
        conn.close()
    assert name == "PC"


def test_register_refuses_token_already_owned_by_another_device(client):
    assert register_device(client, device_id=DEVICE_ID, name="PC").status_code == 200
    response = register_device(client, device_id=DEVICE_ID_2, token=DEVICE_TOKEN, name="Other PC")
    assert_error_shape(response, 409, "device_conflict")


@pytest.mark.parametrize(
    "payload",
    [
        {"deviceId": "short", "token": DEVICE_TOKEN, "name": "PC"},
        {"deviceId": "bad id with spaces", "token": DEVICE_TOKEN, "name": "PC"},
        {"deviceId": "x" * 65, "token": DEVICE_TOKEN, "name": "PC"},
        {"deviceId": DEVICE_ID, "token": "too-short", "name": "PC"},
        {"deviceId": DEVICE_ID, "token": "bad token with spaces 0000", "name": "PC"},
        {"deviceId": DEVICE_ID, "token": "t" * 257, "name": "PC"},
        {"deviceId": DEVICE_ID, "token": DEVICE_TOKEN, "name": ""},
        {"deviceId": DEVICE_ID, "token": DEVICE_TOKEN, "name": "   "},
        {"deviceId": DEVICE_ID, "token": DEVICE_TOKEN, "name": "n" * 65},
        {"deviceId": DEVICE_ID, "token": DEVICE_TOKEN},
        {"deviceId": DEVICE_ID, "name": "PC"},
    ],
)
def test_register_validation_errors_use_error_shape_without_echoing_values(client, payload):
    response = client.post("/api/devices/register", json=payload)
    body = assert_error_shape(response, 422, "validation_error")
    assert "message" in body
    # Submitted secrets/values must never be echoed back in the error message.
    for value in payload.values():
        if isinstance(value, str) and len(value) >= 8:
            assert value not in body["message"]


def test_register_rejects_non_object_body(client):
    response = client.post("/api/devices/register", content=b"[1,2,3]", headers={"Content-Type": "application/json"})
    assert_error_shape(response, 422, "validation_error")
    response = client.post("/api/devices/register", content=b"{not json", headers={"Content-Type": "application/json"})
    assert_error_shape(response, 422, "validation_error")


def test_name_is_trimmed(client):
    response = register_device(client, name="  My PC  ")
    assert response.status_code == 200
    assert response.json()["name"] == "My PC"


# -------------------------------------------------------------------- pairing


def test_pairing_create_requires_valid_device_bearer(client):
    assert register_device(client).status_code == 200
    body = {"pairId": PAIR_ID, "proof": PROOF}
    path = f"/api/devices/{DEVICE_ID}/pairing"

    assert_error_shape(client.post(path, json=body), 401, "unauthorized")
    assert_error_shape(
        client.post(path, json=body, headers={"Authorization": "Basic abc"}), 401, "unauthorized"
    )
    assert_error_shape(
        client.post(path, json=body, headers={"Authorization": "Bearer"}), 401, "unauthorized"
    )
    assert_error_shape(
        client.post(path, json=body, headers=bearer("unknown-token-0000000000000000000")),
        401,
        "unauthorized",
    )

    # A valid token of another device must not create pairings for this device.
    assert register_device(
        client, device_id=DEVICE_ID_2, token=DEVICE_TOKEN_2, name="Other PC"
    ).status_code == 200
    assert_error_shape(
        client.post(path, json=body, headers=bearer(DEVICE_TOKEN_2)), 403, "forbidden"
    )
    # ... and the wrong deviceId path with DEVICE_TOKEN is also forbidden.
    assert_error_shape(
        client.post(
            f"/api/devices/{DEVICE_ID_2}/pairing", json=body, headers=bearer(DEVICE_TOKEN)
        ),
        403,
        "forbidden",
    )


@pytest.mark.parametrize(
    ("ttl_seconds", "expected_ttl"),
    [
        (None, 600),
        (300, 300),
        (120, 120),
        (1800, 1800),
        (1, 120),
        (-500, 120),
        (0, 120),
        (99999, 1800),
    ],
)
def test_pairing_create_ttl_defaults_and_clamping(client, ttl_seconds, expected_ttl):
    assert register_device(client).status_code == 200
    before = now_ms()
    response = create_pairing(client, ttl_seconds=ttl_seconds)
    after = now_ms()
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["ok"] is True
    assert body["pairId"] == PAIR_ID
    assert set(body) == {"ok", "pairId", "expiresAt"}
    assert isinstance(body["expiresAt"], int)
    assert before + expected_ttl * 1000 <= body["expiresAt"] <= after + expected_ttl * 1000


@pytest.mark.parametrize(
    "payload",
    [
        {"pairId": "short", "proof": PROOF},
        {"pairId": "bad pair id!!", "proof": PROOF},
        {"pairId": PAIR_ID, "proof": "short"},
        {"pairId": PAIR_ID, "proof": "p" * 129},
        {"pairId": PAIR_ID, "proof": PROOF, "ttlSeconds": "not-a-number"},
        {"pairId": PAIR_ID, "proof": PROOF, "ttlSeconds": [600]},
        {"pairId": PAIR_ID},
        {"proof": PROOF},
    ],
)
def test_pairing_create_validation_errors(client, payload):
    assert register_device(client).status_code == 200
    response = client.post(
        f"/api/devices/{DEVICE_ID}/pairing", json=payload, headers=bearer(DEVICE_TOKEN)
    )
    body = assert_error_shape(response, 422, "validation_error")
    if isinstance(payload.get("proof"), str) and len(payload["proof"]) >= 16:
        assert payload["proof"] not in body.get("message", "")


def test_pairing_create_is_idempotent_for_same_pair_and_conflicts_otherwise(client):
    assert register_device(client).status_code == 200
    assert register_device(
        client, device_id=DEVICE_ID_2, token=DEVICE_TOKEN_2, name="Other PC"
    ).status_code == 200

    first = create_pairing(client, ttl_seconds=300)
    assert first.status_code == 201
    again = create_pairing(client, ttl_seconds=300)
    assert again.status_code == 201
    assert again.json()["expiresAt"] >= first.json()["expiresAt"]

    # Same pairId with a different proof is a conflict.
    conflict = create_pairing(client, proof=PROOF_2)
    assert_error_shape(conflict, 409, "pairing_conflict")
    # Same pairId from another device is a conflict too.
    conflict = create_pairing(
        client, device_id=DEVICE_ID_2, token=DEVICE_TOKEN_2, proof=PROOF
    )
    assert_error_shape(conflict, 409, "pairing_conflict")


def test_pairing_stores_only_hashes(client, db_path: Path):
    assert register_device(client).status_code == 200
    assert create_pairing(client).status_code == 201
    assert claim_pairing(client).status_code == 200

    conn = sqlite3.connect(str(db_path))
    try:
        pairing = conn.execute(
            "SELECT device_id, proof_hash FROM pairings WHERE pair_id = ?", (PAIR_ID,)
        ).fetchone()
        device_hash = conn.execute(
            "SELECT token_hash FROM devices WHERE device_id = ?", (DEVICE_ID,)
        ).fetchone()[0]
        phone_hash = conn.execute("SELECT token_hash FROM phones").fetchone()[0]
    finally:
        conn.close()

    assert pairing == (DEVICE_ID, sha256_hex(PROOF))
    assert device_hash == sha256_hex(DEVICE_TOKEN)
    assert len(phone_hash) == 64
    assert phone_hash != sha256_hex(DEVICE_TOKEN)


# ---------------------------------------------------------------------- claim


def test_claim_returns_phone_credentials(client):
    assert register_device(client, name="Workstation").status_code == 200
    assert create_pairing(client).status_code == 201

    response = claim_pairing(client)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["ok"] is True
    assert set(body) == {"ok", "phoneToken", "phoneId", "deviceId", "deviceName"}
    assert body["deviceId"] == DEVICE_ID
    assert body["deviceName"] == "Workstation"
    assert 16 <= len(body["phoneToken"]) <= 256
    assert body["phoneId"].startswith("ph_")


def test_claim_reuse_before_expiry_and_404_after(client, db_path: Path):
    assert register_device(client).status_code == 200
    assert create_pairing(client).status_code == 201

    first = claim_pairing(client).json()
    second = claim_pairing(client).json()
    assert first["ok"] and second["ok"]
    assert first["phoneToken"] != second["phoneToken"]
    assert first["phoneId"] != second["phoneId"]

    # Expire the pairing directly in the database.
    set_pairing_expiry(db_path, PAIR_ID, now_ms() - 1)
    expired = claim_pairing(client)
    assert expired.status_code == 404
    assert expired.json() == {"ok": False, "error": "pairing_invalid"}

    # Same answer for an unknown pairing.
    unknown = claim_pairing(client, pair_id=PAIR_ID_2, proof=PROOF_2)
    assert unknown.status_code == 404
    assert unknown.json() == {"ok": False, "error": "pairing_invalid"}


def test_claim_just_before_expiry_still_works(client, db_path: Path):
    assert register_device(client).status_code == 200
    assert create_pairing(client).status_code == 201
    set_pairing_expiry(db_path, PAIR_ID, now_ms() + 60_000)
    assert claim_pairing(client).status_code == 200


def test_claim_wrong_proof_is_pairing_invalid(client):
    assert register_device(client).status_code == 200
    assert create_pairing(client).status_code == 201

    wrong_proof = claim_pairing(client, proof=PROOF_2)
    assert wrong_proof.status_code == 404
    assert wrong_proof.json() == {"ok": False, "error": "pairing_invalid"}

    wrong_pair = claim_pairing(client, pair_id=PAIR_ID_2, proof=PROOF)
    assert wrong_pair.status_code == 404
    assert wrong_pair.json() == {"ok": False, "error": "pairing_invalid"}

    # The pairing is still usable with the right proof.
    assert claim_pairing(client).status_code == 200


@pytest.mark.parametrize(
    "payload",
    [
        {"pairId": "short", "proof": PROOF},
        {"pairId": PAIR_ID, "proof": "short"},
        {"pairId": PAIR_ID},
        {"proof": PROOF},
        {},
    ],
)
def test_claim_validation_errors(client, payload):
    response = client.post("/api/pairing/claim", json=payload)
    assert_error_shape(response, 422, "validation_error")


# --------------------------------------------------------------------- revoke


def test_revoke_requires_device_bearer(client):
    assert register_device(client).status_code == 200
    assert register_device(
        client, device_id=DEVICE_ID_2, token=DEVICE_TOKEN_2, name="Other PC"
    ).status_code == 200
    assert_error_shape(client.delete(f"/api/devices/{DEVICE_ID}/phones"), 401, "unauthorized")
    assert_error_shape(
        client.delete(f"/api/devices/{DEVICE_ID}/phones", headers=bearer(DEVICE_TOKEN_2)),
        403,
        "forbidden",
    )


def test_revoke_invalidates_all_phone_tokens_of_device_only(client, db_path: Path):
    assert register_device(client).status_code == 200
    assert register_device(
        client, device_id=DEVICE_ID_2, token=DEVICE_TOKEN_2, name="Other PC"
    ).status_code == 200
    assert create_pairing(client).status_code == 201
    assert create_pairing(
        client, device_id=DEVICE_ID_2, token=DEVICE_TOKEN_2, pair_id=PAIR_ID_2, proof=PROOF_2
    ).status_code == 201

    first_phone = claim_pairing(client).json()
    second_phone = claim_pairing(client).json()
    other_phone = claim_pairing(client, pair_id=PAIR_ID_2, proof=PROOF_2).json()

    response = revoke_phones(client)
    assert response.status_code == 200, response.text
    assert response.json() == {"ok": True, "revoked": 2}

    conn = sqlite3.connect(str(db_path))
    try:
        remaining = conn.execute("SELECT device_id, token_hash FROM phones").fetchall()
    finally:
        conn.close()
    assert remaining == [(DEVICE_ID_2, sha256_hex(other_phone["phoneToken"]))]
    assert sha256_hex(first_phone["phoneToken"]) not in {row[1] for row in remaining}
    assert sha256_hex(second_phone["phoneToken"]) not in {row[1] for row in remaining}

    # Revoking again is a no-op; the pairing itself remains valid until expiry.
    assert revoke_phones(client).json() == {"ok": True, "revoked": 0}
    assert claim_pairing(client).status_code == 200


# ------------------------------------------------------------ error formatting


def test_unknown_api_route_and_method_errors_use_protocol_shape(client):
    body = assert_error_shape(client.get("/api/unknown"), 404, "not_found")
    assert "message" not in body
    assert_error_shape(client.post("/api/health"), 405, "method_not_allowed")
    assert_error_shape(client.get("/ws"), 404, "not_found")
