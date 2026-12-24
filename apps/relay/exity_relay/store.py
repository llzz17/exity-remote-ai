"""SQLite storage for devices, pairing sessions and phone tokens.

Design notes
------------
* stdlib ``sqlite3`` only; WAL journal so readers never block the (single)
  writer.
* Every call opens its own short-lived connection. That keeps the store safe
  to call from FastAPI's threadpool, from ``asyncio.to_thread`` and from tests
  using multiple threads, without sharing connection state.
* Multi-statement operations run inside ``BEGIN IMMEDIATE`` transactions, so
  concurrent pairing claims are serialised by SQLite itself (plus a generous
  ``busy_timeout``).
* Only SHA-256 hashes are stored: ``devices.token_hash``,
  ``pairings.proof_hash``, ``phones.token_hash``. Plaintext tokens never touch
  the database.
"""

from __future__ import annotations

import hmac
import secrets
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from .security import generate_token, hash_token

SCHEMA_VERSION = 1
BUSY_TIMEOUT_SECONDS = 10.0

_SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
    device_id  TEXT PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    name       TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    last_seen  INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS pairings (
    pair_id    TEXT PRIMARY KEY,
    device_id  TEXT NOT NULL,
    proof_hash TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pairings_device ON pairings(device_id);
CREATE INDEX IF NOT EXISTS idx_pairings_expires ON pairings(expires_at);

CREATE TABLE IF NOT EXISTS phones (
    phone_id   TEXT PRIMARY KEY,
    device_id  TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    created_at INTEGER NOT NULL,
    last_seen  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_phones_device ON phones(device_id);
"""


def current_time_ms() -> int:
    """Current wall-clock time as epoch milliseconds."""
    return int(time.time() * 1000)


def _resolve_now(now_ms: int | None) -> int:
    return current_time_ms() if now_ms is None else int(now_ms)


@dataclass(frozen=True)
class DeviceRecord:
    device_id: str
    name: str


@dataclass(frozen=True)
class PhoneRecord:
    phone_id: str
    device_id: str
    device_name: str


@dataclass(frozen=True)
class ClaimedPhone:
    phone_token: str
    phone_id: str
    device_id: str
    device_name: str


class StoreError(Exception):
    """Base class for storage-level errors."""


class DeviceConflictError(StoreError):
    """``deviceId`` (or its token) is already taken by different credentials."""


class UnknownDeviceError(StoreError):
    """The referenced device does not exist."""


class PairingConflictError(StoreError):
    """``pairId`` already exists for a different device or proof."""


class RelayStore:
    """Thread-safe SQLite-backed store (see module docstring)."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path).expanduser().resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._closed = False
        self._init_schema()

    # ------------------------------------------------------------------ setup

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            self.db_path,
            timeout=BUSY_TIMEOUT_SECONDS,
            isolation_level=None,  # autocommit; transactions are explicit
        )
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout = {int(BUSY_TIMEOUT_SECONDS * 1000)}")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _init_schema(self) -> None:
        conn = sqlite3.connect(self.db_path, timeout=BUSY_TIMEOUT_SECONDS, isolation_level=None)
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            conn.executescript(_SCHEMA)
        finally:
            conn.close()

    @contextmanager
    def _write_tx(self) -> Iterator[sqlite3.Connection]:
        """Run a block inside ``BEGIN IMMEDIATE`` (write lock acquired up front)."""
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
            else:
                conn.execute("COMMIT")
        finally:
            conn.close()

    def close(self) -> None:
        """Flush the WAL into the main database file and mark the store closed.

        Connections are per call, so there is nothing else to release.
        """
        if self._closed:
            return
        self._closed = True
        try:
            conn = sqlite3.connect(self.db_path, timeout=BUSY_TIMEOUT_SECONDS, isolation_level=None)
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                conn.close()
        except sqlite3.Error:
            # Closing is best-effort; SQLite recovers the WAL on next open.
            pass

    # ----------------------------------------------------------------- devices

    def register_device(
        self,
        device_id: str,
        token_hash: str,
        name: str,
        *,
        now_ms: int | None = None,
    ) -> tuple[bool, str]:
        """Register or refresh a device.

        Returns ``(created, name)``. Re-registering an existing ``device_id``
        with the same token hash is idempotent and updates ``name`` and
        ``last_seen``. A different token for an existing ``device_id`` (or an
        existing token for a different ``device_id``) raises
        :class:`DeviceConflictError`.
        """
        now = _resolve_now(now_ms)
        with self._write_tx() as conn:
            row = conn.execute(
                "SELECT token_hash FROM devices WHERE device_id = ?", (device_id,)
            ).fetchone()
            if row is not None:
                if not hmac.compare_digest(str(row["token_hash"]), token_hash):
                    raise DeviceConflictError(device_id)
                conn.execute(
                    "UPDATE devices SET name = ?, last_seen = ? WHERE device_id = ?",
                    (name, now, device_id),
                )
                return False, name

            other = conn.execute(
                "SELECT device_id FROM devices WHERE token_hash = ?", (token_hash,)
            ).fetchone()
            if other is not None:
                # The token already belongs to another device: refuse rather
                # than letting one token authenticate two deviceIds.
                raise DeviceConflictError(device_id)

            conn.execute(
                "INSERT INTO devices (device_id, token_hash, name, created_at, last_seen) "
                "VALUES (?, ?, ?, ?, ?)",
                (device_id, token_hash, name, now, now),
            )
            return True, name

    def find_device_by_token(
        self,
        token_hash: str,
        *,
        now_ms: int | None = None,
        touch: bool = True,
    ) -> DeviceRecord | None:
        """Return the device owning ``token_hash`` (and refresh ``last_seen``)."""
        now = _resolve_now(now_ms)
        with self._write_tx() as conn:
            row = conn.execute(
                "SELECT device_id, name FROM devices WHERE token_hash = ?", (token_hash,)
            ).fetchone()
            if row is None:
                return None
            if touch:
                conn.execute(
                    "UPDATE devices SET last_seen = ? WHERE device_id = ?",
                    (now, row["device_id"]),
                )
            return DeviceRecord(device_id=str(row["device_id"]), name=str(row["name"]))

    def verify_device(
        self,
        device_id: str,
        token_hash: str,
        *,
        now_ms: int | None = None,
    ) -> bool:
        """Constant-time check of a device token; refreshes ``last_seen`` on success."""
        now = _resolve_now(now_ms)
        with self._write_tx() as conn:
            row = conn.execute(
                "SELECT token_hash FROM devices WHERE device_id = ?", (device_id,)
            ).fetchone()
            if row is None or not hmac.compare_digest(str(row["token_hash"]), token_hash):
                return False
            conn.execute(
                "UPDATE devices SET last_seen = ? WHERE device_id = ?", (now, device_id)
            )
            return True

    # ---------------------------------------------------------------- pairings

    def create_pairing(
        self,
        device_id: str,
        pair_id: str,
        proof_hash: str,
        ttl_seconds: int,
        *,
        now_ms: int | None = None,
    ) -> int:
        """Create (or idempotently refresh) a pairing; returns ``expires_at`` in ms.

        Retrying with the same ``pairId``, device and proof refreshes the
        expiry. Expired pairings are pruned opportunistically. A ``pairId``
        already owned by another device/proof raises :class:`PairingConflictError`.
        """
        now = _resolve_now(now_ms)
        expires_at = now + max(0, int(ttl_seconds)) * 1000
        with self._write_tx() as conn:
            device = conn.execute(
                "SELECT 1 FROM devices WHERE device_id = ?", (device_id,)
            ).fetchone()
            if device is None:
                raise UnknownDeviceError(device_id)

            existing = conn.execute(
                "SELECT device_id, proof_hash FROM pairings WHERE pair_id = ?", (pair_id,)
            ).fetchone()
            if existing is not None:
                same_owner = str(existing["device_id"]) == device_id
                same_proof = hmac.compare_digest(str(existing["proof_hash"]), proof_hash)
                if not (same_owner and same_proof):
                    raise PairingConflictError(pair_id)
                conn.execute(
                    "UPDATE pairings SET expires_at = ?, created_at = ? WHERE pair_id = ?",
                    (expires_at, now, pair_id),
                )
                return expires_at

            conn.execute("DELETE FROM pairings WHERE expires_at <= ?", (now,))
            conn.execute(
                "INSERT INTO pairings (pair_id, device_id, proof_hash, expires_at, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (pair_id, device_id, proof_hash, expires_at, now),
            )
            return expires_at

    def claim_pairing(
        self,
        pair_id: str,
        proof_hash: str,
        *,
        now_ms: int | None = None,
    ) -> ClaimedPhone | None:
        """Atomically exchange a valid ``(pairId, proof)`` for a new phone token.

        The pairing stays reusable until ``expires_at`` (``now >= expires_at``
        is expired). Each successful claim inserts a new ``phones`` row. Returns
        ``None`` for an unknown, expired or mismatching pairing.
        """
        now = _resolve_now(now_ms)
        with self._write_tx() as conn:
            row = conn.execute(
                "SELECT p.device_id, p.proof_hash, p.expires_at, d.name AS device_name "
                "FROM pairings AS p JOIN devices AS d ON d.device_id = p.device_id "
                "WHERE p.pair_id = ?",
                (pair_id,),
            ).fetchone()
            if row is None:
                return None
            if int(row["expires_at"]) <= now:
                conn.execute("DELETE FROM pairings WHERE pair_id = ?", (pair_id,))
                return None
            if not hmac.compare_digest(str(row["proof_hash"]), proof_hash):
                return None

            device_id = str(row["device_id"])
            device_name = str(row["device_name"])
            for _ in range(3):
                phone_token = generate_token()
                phone_id = "ph_" + secrets.token_hex(12)
                try:
                    conn.execute(
                        "INSERT INTO phones (phone_id, device_id, token_hash, created_at, last_seen) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (phone_id, device_id, hash_token(phone_token), now, now),
                    )
                except sqlite3.IntegrityError:
                    # Token/ID collision: astronomically unlikely, try again.
                    continue
                return ClaimedPhone(
                    phone_token=phone_token,
                    phone_id=phone_id,
                    device_id=device_id,
                    device_name=device_name,
                )
            raise StoreError("could not allocate a unique phone token")

    # ------------------------------------------------------------------ phones

    def verify_phone(
        self,
        token_hash: str,
        *,
        now_ms: int | None = None,
    ) -> PhoneRecord | None:
        """Return the phone (and owning device) for a phone token hash."""
        now = _resolve_now(now_ms)
        with self._write_tx() as conn:
            row = conn.execute(
                "SELECT ph.phone_id, ph.device_id, d.name AS device_name "
                "FROM phones AS ph JOIN devices AS d ON d.device_id = ph.device_id "
                "WHERE ph.token_hash = ?",
                (token_hash,),
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE phones SET last_seen = ? WHERE phone_id = ?", (now, row["phone_id"])
            )
            return PhoneRecord(
                phone_id=str(row["phone_id"]),
                device_id=str(row["device_id"]),
                device_name=str(row["device_name"]),
            )

    def revoke_phones(self, device_id: str) -> int:
        """Delete every phone token of ``device_id``; returns the number removed."""
        with self._write_tx() as conn:
            cursor = conn.execute("DELETE FROM phones WHERE device_id = ?", (device_id,))
            return int(cursor.rowcount or 0)

    def count_phones(self, device_id: str) -> int:
        """Number of live phone tokens for a device (diagnostics/tests)."""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM phones WHERE device_id = ?", (device_id,)
            ).fetchone()
            return int(row["n"]) if row is not None else 0
        finally:
            conn.close()
