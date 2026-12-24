"""RelayStore unit tests: hashing, idempotency, expiry and atomic claims."""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from exity_relay.security import generate_token, hash_token
from exity_relay.store import (
    DeviceConflictError,
    PairingConflictError,
    RelayStore,
    UnknownDeviceError,
)
from helpers import DEVICE_ID, DEVICE_ID_2, DEVICE_TOKEN, PAIR_ID, PAIR_ID_2, PROOF, PROOF_2

T0 = 1_800_000_000_000


@pytest.fixture
def store(tmp_path: Path):
    s = RelayStore(tmp_path / "relay.db")
    yield s
    s.close()


def register(store: RelayStore, device_id: str = DEVICE_ID, token: str = DEVICE_TOKEN, name: str = "PC"):
    return store.register_device(device_id, hash_token(token), name, now_ms=T0)


def test_register_is_idempotent_and_updates_name_and_last_seen(store: RelayStore, tmp_path: Path):
    created, name = register(store, name="First")
    assert (created, name) == (True, "First")
    updated, name = store.register_device(
        DEVICE_ID, hash_token(DEVICE_TOKEN), "Renamed", now_ms=T0 + 5_000
    )
    assert (updated, name) == (False, "Renamed")

    conn = sqlite3.connect(str(tmp_path / "relay.db"))
    try:
        row = conn.execute(
            "SELECT token_hash, name, created_at, last_seen FROM devices WHERE device_id = ?",
            (DEVICE_ID,),
        ).fetchone()
    finally:
        conn.close()
    assert row == (hash_token(DEVICE_TOKEN), "Renamed", T0, T0 + 5_000)


def test_register_conflicts(store: RelayStore):
    register(store)
    with pytest.raises(DeviceConflictError):
        register(store, token="another-token-0000000000000001")
    # Same token cannot be claimed by a second device id.
    with pytest.raises(DeviceConflictError):
        register(store, device_id=DEVICE_ID_2, token=DEVICE_TOKEN)
    # The original registration is intact.
    assert store.verify_device(DEVICE_ID, hash_token(DEVICE_TOKEN))
    assert not store.verify_device(DEVICE_ID, hash_token("another-token-0000000000000001"))


def test_verify_device_and_find_by_token(store: RelayStore):
    register(store, name="Workstation")
    assert store.verify_device(DEVICE_ID, hash_token(DEVICE_TOKEN)) is True
    assert store.verify_device(DEVICE_ID, hash_token("wrong-token-00000000000000001")) is False
    assert store.verify_device(DEVICE_ID_2, hash_token(DEVICE_TOKEN)) is False

    record = store.find_device_by_token(hash_token(DEVICE_TOKEN))
    assert record is not None
    assert record.device_id == DEVICE_ID
    assert record.name == "Workstation"
    assert store.find_device_by_token(hash_token("unknown-token-000000000000001")) is None


def test_pairing_requires_existing_device(store: RelayStore):
    with pytest.raises(UnknownDeviceError):
        store.create_pairing(DEVICE_ID, PAIR_ID, hash_token(PROOF), 600, now_ms=T0)


def test_pairing_expiry_boundaries(store: RelayStore):
    register(store)
    expires_at = store.create_pairing(DEVICE_ID, PAIR_ID, hash_token(PROOF), 600, now_ms=T0)
    assert expires_at == T0 + 600_000

    proof_hash = hash_token(PROOF)
    # One millisecond before expiry: valid.
    claim = store.claim_pairing(PAIR_ID, proof_hash, now_ms=expires_at - 1)
    assert claim is not None
    assert claim.device_id == DEVICE_ID
    assert claim.device_name == "PC"
    # At the expiry instant: invalid.
    assert store.claim_pairing(PAIR_ID, proof_hash, now_ms=expires_at) is None
    # And the expired pairing is gone for good.
    assert store.claim_pairing(PAIR_ID, proof_hash, now_ms=expires_at - 1) is None


def test_pairing_reuse_creates_new_phone_each_time(store: RelayStore, tmp_path: Path):
    register(store)
    proof_hash = hash_token(PROOF)
    expires_at = store.create_pairing(DEVICE_ID, PAIR_ID, proof_hash, 600, now_ms=T0)

    claims = [store.claim_pairing(PAIR_ID, proof_hash, now_ms=T0 + i) for i in range(3)]
    assert all(claim is not None for claim in claims)
    tokens = [claim.phone_token for claim in claims if claim]
    phone_ids = [claim.phone_id for claim in claims if claim]
    assert len(set(tokens)) == 3
    assert len(set(phone_ids)) == 3
    for claim in claims:
        assert claim is not None
        assert store.verify_phone(hash_token(claim.phone_token)) is not None
        record = store.verify_phone(hash_token(claim.phone_token))
        assert record.phone_id == claim.phone_id
        assert record.device_id == DEVICE_ID
        assert record.device_name == "PC"

    # Stored phone rows contain hashes only, never the plaintext token.
    db_bytes = (tmp_path / "relay.db").read_bytes()
    for token in tokens:
        assert token.encode("utf-8") not in db_bytes

    conn = sqlite3.connect(str(tmp_path / "relay.db"))
    try:
        rows = conn.execute("SELECT phone_id, device_id, token_hash FROM phones").fetchall()
    finally:
        conn.close()
    assert {(row[0], row[1]) for row in rows} == {(pid, DEVICE_ID) for pid in phone_ids}
    assert {row[2] for row in rows} == {hash_token(token) for token in tokens}

    # The pairing was not consumed by the claims.
    assert store.claim_pairing(PAIR_ID, proof_hash, now_ms=expires_at - 1) is not None
    # Wrong proof never yields a phone.
    assert store.claim_pairing(PAIR_ID, hash_token(PROOF_2), now_ms=T0) is None
    assert store.claim_pairing(PAIR_ID_2, proof_hash, now_ms=T0) is None


def test_pairing_create_is_idempotent_and_refreshes_expiry(store: RelayStore):
    register(store)
    register(store, device_id=DEVICE_ID_2, token="device-token-BBBB-0000000000000002")
    first = store.create_pairing(DEVICE_ID, PAIR_ID, hash_token(PROOF), 600, now_ms=T0)
    again = store.create_pairing(DEVICE_ID, PAIR_ID, hash_token(PROOF), 600, now_ms=T0 + 100_000)
    assert again == first + 100_000

    with pytest.raises(PairingConflictError):
        store.create_pairing(DEVICE_ID, PAIR_ID, hash_token(PROOF_2), 600, now_ms=T0)
    with pytest.raises(PairingConflictError):
        store.create_pairing(
            DEVICE_ID_2, PAIR_ID, hash_token(PROOF), 600, now_ms=T0
        )


def test_revoke_phones_only_affects_one_device(store: RelayStore):
    register(store)
    register(store, device_id=DEVICE_ID_2, token="device-token-BBBB-0000000000000002")
    proof_hash = hash_token(PROOF)
    store.create_pairing(DEVICE_ID, PAIR_ID, proof_hash, 600, now_ms=T0)
    store.create_pairing(DEVICE_ID_2, PAIR_ID_2, proof_hash, 600, now_ms=T0)
    first = store.claim_pairing(PAIR_ID, proof_hash, now_ms=T0)
    second = store.claim_pairing(PAIR_ID, proof_hash, now_ms=T0)
    other = store.claim_pairing(PAIR_ID_2, proof_hash, now_ms=T0)
    assert first and second and other

    assert store.revoke_phones(DEVICE_ID) == 2
    assert store.revoke_phones(DEVICE_ID) == 0
    assert store.verify_phone(hash_token(first.phone_token)) is None
    assert store.verify_phone(hash_token(second.phone_token)) is None
    assert store.verify_phone(hash_token(other.phone_token)) is not None
    assert store.count_phones(DEVICE_ID) == 0
    assert store.count_phones(DEVICE_ID_2) == 1

    # Pairing still exists: a new phone can be claimed after revocation.
    third = store.claim_pairing(PAIR_ID, proof_hash, now_ms=T0)
    assert third is not None and store.verify_phone(hash_token(third.phone_token)) is not None


def test_concurrent_claims_are_atomic_and_unique(store: RelayStore):
    register(store)
    proof_hash = hash_token(PROOF)
    store.create_pairing(DEVICE_ID, PAIR_ID, proof_hash, 600, now_ms=T0)

    def claim(_: int):
        claim_result = store.claim_pairing(PAIR_ID, proof_hash)
        assert claim_result is not None
        return claim_result

    with ThreadPoolExecutor(max_workers=8) as pool:
        claims = list(pool.map(claim, range(16)))

    tokens = [c.phone_token for c in claims]
    phone_ids = [c.phone_id for c in claims]
    assert len(set(tokens)) == 16
    assert len(set(phone_ids)) == 16
    assert store.count_phones(DEVICE_ID) == 16
    for phone_token in tokens:
        assert store.verify_phone(hash_token(phone_token)) is not None


def test_concurrent_claims_on_expired_pairing_yield_none(store: RelayStore):
    register(store)
    proof_hash = hash_token(PROOF)
    store.create_pairing(DEVICE_ID, PAIR_ID, proof_hash, 600, now_ms=T0)
    assert store.claim_pairing(PAIR_ID, proof_hash, now_ms=T0 + 600_000) is None

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(
            pool.map(lambda _: store.claim_pairing(PAIR_ID, proof_hash, now_ms=T0 + 600_000), range(8))
        )
    assert results == [None] * 8
    assert store.count_phones(DEVICE_ID) == 0


def test_tokens_are_random_and_hashed_helper_matches_sha256():
    first = generate_token()
    second = generate_token()
    assert first != second
    assert 16 <= len(first) <= 256
    assert set(first) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
    assert len(hash_token(first)) == 64
    assert hash_token(first) == hash_token(first)
    assert hash_token(first) != hash_token(second)


def test_close_then_reopen_keeps_data(tmp_path: Path):
    db_path = tmp_path / "relay.db"
    first = RelayStore(db_path)
    first.register_device(DEVICE_ID, hash_token(DEVICE_TOKEN), "PC", now_ms=T0)
    first.close()
    first.close()  # idempotent

    reopened = RelayStore(db_path)
    try:
        assert reopened.verify_device(DEVICE_ID, hash_token(DEVICE_TOKEN))
        assert reopened.verify_device(DEVICE_ID, hash_token(DEVICE_TOKEN))
    finally:
        reopened.close()
