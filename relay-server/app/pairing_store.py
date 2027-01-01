"""Ephemeral QR pairing session store (TTL 120s), rate limiter, and SQLite persistence."""

from __future__ import annotations

import asyncio
import json
import math
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import aiosqlite

from app.config import Settings
from app.models import (
    PairClaimResponse,
    PairInitResponse,
    PairPollResponse,
    QRPayloadData,
    utc_now_iso,
)
from app.security import (
    RevocationRegistry,
    TokenClaims,
    constant_time_equals,
    create_jwt_token,
    generate_agent_claim_token,
    generate_device_id,
    generate_pair_code,
    generate_pair_secret,
)


class PairingError(Exception):
    """Domain exception for pairing lifecycle errors with an associated HTTP status."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


class RateLimitExceededError(PairingError):
    """Raised when an IP exceeds the maximum allowed failed pairing claims per window."""

    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__(
            status_code=429,
            code="RATE_LIMIT_EXCEEDED",
            message="Too many failed pairing attempts. Please wait before trying again.",
        )
        self.retry_after_seconds = max(1, retry_after_seconds)


@dataclass(slots=True)
class PairingSession:
    """In-memory ephemeral pairing session valid for `pair_ttl_seconds` (120s)."""

    pair_code: str
    pair_secret: str
    agent_claim_token: str
    hostname: str
    os_name: str
    created_mono: float
    expires_mono: float
    expires_at_iso: str
    claimed: bool = False
    poll_delivered: bool = False
    device_id: str | None = None
    mobile_name: str | None = None
    agent_token: str | None = None


@dataclass(frozen=True, slots=True)
class PairedDeviceRecord:
    """Persistent paired device record stored in SQLite (`paired_devices`)."""

    device_id: str
    hostname: str
    os_name: str
    mobile_name: str
    agent_jti: str
    mobile_jti: str
    paired_at: str
    last_seen_at: str
    is_revoked: bool
    revoked_at: str | None


class ClaimFailureRateLimiter:
    """Sliding-window rate limiter capping failed `/api/v1/pair/claim` attempts per IP."""

    def __init__(self, *, max_failures: int = 5, window_seconds: int = 60) -> None:
        self._max_failures = max_failures
        self._window_seconds = float(window_seconds)
        self._failures_by_ip: dict[str, deque[float]] = {}

    def _prune(self, ip: str, now_mono: float) -> deque[float]:
        bucket = self._failures_by_ip.get(ip)
        if bucket is None:
            return deque()
        cutoff = now_mono - self._window_seconds
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if not bucket:
            self._failures_by_ip.pop(ip, None)
        return bucket

    def check_allowed(self, ip: str) -> None:
        """Raise RateLimitExceededError if `ip` already hit max failures in current window."""
        now_mono = time.monotonic()
        bucket = self._prune(ip, now_mono)
        if len(bucket) >= self._max_failures:
            oldest = bucket[0]
            retry_after = math.ceil((oldest + self._window_seconds) - now_mono)
            raise RateLimitExceededError(retry_after_seconds=retry_after)

    def record_failure(self, ip: str) -> None:
        """Record a failed claim attempt for `ip`."""
        now_mono = time.monotonic()
        bucket = self._prune(ip, now_mono)
        if ip not in self._failures_by_ip:
            self._failures_by_ip[ip] = bucket
        bucket.append(now_mono)


class PairingStore:
    """Manages QR pairing sessions (120s TTL) and SQLite persistence for paired devices."""

    def __init__(self, settings: Settings, revocation_registry: RevocationRegistry) -> None:
        self._settings = settings
        self._revocations = revocation_registry
        self._sessions: dict[str, PairingSession] = {}
        self._lock = asyncio.Lock()
        self._db: aiosqlite.Connection | None = None
        self.claim_rate_limiter = ClaimFailureRateLimiter(
            max_failures=settings.claim_rate_limit_max_failures,
            window_seconds=settings.claim_rate_limit_window_seconds,
        )

    async def initialize(self) -> None:
        """Open SQLite connection, create tables, and hydrate revoked JTI registry."""
        db_path = Path(self._settings.sqlite_db_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)

        self._db = await aiosqlite.connect(str(db_path))
        self._db.row_factory = aiosqlite.Row
        await self._db.execute("PRAGMA journal_mode=WAL;")
        await self._db.execute("PRAGMA foreign_keys=ON;")
        await self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS paired_devices (
                device_id TEXT PRIMARY KEY,
                hostname TEXT NOT NULL,
                os_name TEXT NOT NULL,
                mobile_name TEXT NOT NULL,
                agent_jti TEXT NOT NULL,
                mobile_jti TEXT NOT NULL,
                paired_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                is_revoked INTEGER NOT NULL DEFAULT 0,
                revoked_at TEXT
            );
            """
        )
        await self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS revoked_tokens (
                jti TEXT PRIMARY KEY,
                device_id TEXT NOT NULL,
                revoked_at TEXT NOT NULL,
                reason TEXT NOT NULL
            );
            """
        )
        await self._db.commit()

        async with self._db.execute("SELECT jti FROM revoked_tokens;") as cursor:
            rows = await cursor.fetchall()
            self._revocations.load_initial([str(row["jti"]) for row in rows])

    async def close(self) -> None:
        """Close the underlying SQLite database connection."""
        if self._db is not None:
            await self._db.close()
            self._db = None

    def _require_db(self) -> aiosqlite.Connection:
        if self._db is None:
            raise RuntimeError("PairingStore database has not been initialized.")
        return self._db

    def _purge_expired_unlocked(self, now_mono: float) -> None:
        expired_codes = [
            code for code, sess in self._sessions.items() if now_mono > sess.expires_mono
        ]
        for code in expired_codes:
            self._sessions.pop(code, None)

    async def init_pairing(self, *, hostname: str, os_name: str) -> PairInitResponse:
        """Create a new 120-second single-use QR pairing session for a Laptop Agent."""
        async with self._lock:
            now_mono = time.monotonic()
            self._purge_expired_unlocked(now_mono)

            pair_code = generate_pair_code(6)
            while pair_code in self._sessions:
                pair_code = generate_pair_code(6)

            pair_secret = generate_pair_secret()
            agent_claim_token = generate_agent_claim_token()

            ttl = self._settings.pair_ttl_seconds
            expires_at_dt = datetime.now(timezone.utc) + timedelta(seconds=ttl)
            expires_at_iso = (
                expires_at_dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")
            )

            qr_data = QRPayloadData(
                relay_url=self._settings.relay_public_url,
                pair_code=pair_code,
                pair_secret=pair_secret,
            )
            qr_payload_str = json.dumps(qr_data.model_dump(), separators=(",", ":"))

            self._sessions[pair_code] = PairingSession(
                pair_code=pair_code,
                pair_secret=pair_secret,
                agent_claim_token=agent_claim_token,
                hostname=hostname.strip(),
                os_name=os_name.strip(),
                created_mono=now_mono,
                expires_mono=now_mono + float(ttl),
                expires_at_iso=expires_at_iso,
            )

            return PairInitResponse(
                pair_code=pair_code,
                pair_secret=pair_secret,
                agent_claim_token=agent_claim_token,
                qr_payload=qr_payload_str,
                expires_in=ttl,
                expires_at=expires_at_iso,
            )

    async def claim_pairing(
        self,
        *,
        pair_code: str,
        pair_secret: str,
        mobile_name: str,
        client_ip: str,
    ) -> PairClaimResponse:
        """Validate and consume a QR pairing code, persisting paired device and issuing JWTs."""
        normalized_code = pair_code.strip().upper()

        async with self._lock:
            self.claim_rate_limiter.check_allowed(client_ip)

            now_mono = time.monotonic()
            session = self._sessions.get(normalized_code)

            if session is None:
                self.claim_rate_limiter.record_failure(client_ip)
                raise PairingError(
                    status_code=404,
                    code="PAIR_CODE_NOT_FOUND",
                    message="Invalid or expired pairing code.",
                )

            if now_mono > session.expires_mono:
                self._sessions.pop(normalized_code, None)
                self.claim_rate_limiter.record_failure(client_ip)
                raise PairingError(
                    status_code=410,
                    code="PAIR_CODE_EXPIRED",
                    message="Pairing code has expired.",
                )

            if session.claimed:
                self.claim_rate_limiter.record_failure(client_ip)
                raise PairingError(
                    status_code=409,
                    code="PAIR_CODE_ALREADY_USED",
                    message="Pairing code has already been claimed and cannot be reused.",
                )

            if not constant_time_equals(session.pair_secret, pair_secret.strip()):
                self.claim_rate_limiter.record_failure(client_ip)
                raise PairingError(
                    status_code=401,
                    code="INVALID_PAIR_SECRET",
                    message="Pairing secret verification failed.",
                )

            # Burn pairing code immediately (single-use enforcement)
            session.claimed = True

            device_id = generate_device_id()
            mobile_token, mobile_jti = create_jwt_token(
                sub="mobile",
                device_id=device_id,
                settings=self._settings,
            )
            agent_token, agent_jti = create_jwt_token(
                sub="agent",
                device_id=device_id,
                settings=self._settings,
            )
            now_iso = utc_now_iso()

            db = self._require_db()
            await db.execute(
                """
                INSERT INTO paired_devices (
                    device_id, hostname, os_name, mobile_name,
                    agent_jti, mobile_jti, paired_at, last_seen_at, is_revoked
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0);
                """,
                (
                    device_id,
                    session.hostname,
                    session.os_name,
                    mobile_name.strip(),
                    agent_jti,
                    mobile_jti,
                    now_iso,
                    now_iso,
                ),
            )
            await db.commit()

            session.device_id = device_id
            session.mobile_name = mobile_name.strip()
            session.agent_token = agent_token

            return PairClaimResponse(
                device_id=device_id,
                mobile_token=mobile_token,
                agent_token=agent_token,
            )

    async def poll_pairing(
        self,
        *,
        pair_code: str,
        agent_claim_token: str,
    ) -> PairPollResponse:
        """Allow Laptop Agent to poll for its permanent `agent_token` using `agent_claim_token`."""
        normalized_code = pair_code.strip().upper()
        if not agent_claim_token or not agent_claim_token.strip():
            raise PairingError(
                status_code=401,
                code="MISSING_CLAIM_TOKEN",
                message="Agent claim token is required.",
            )

        async with self._lock:
            now_mono = time.monotonic()
            session = self._sessions.get(normalized_code)

            if session is None:
                raise PairingError(
                    status_code=404,
                    code="PAIR_CODE_NOT_FOUND",
                    message="Pairing session not found or expired.",
                )

            if now_mono > session.expires_mono and not session.claimed:
                self._sessions.pop(normalized_code, None)
                raise PairingError(
                    status_code=410,
                    code="PAIR_CODE_EXPIRED",
                    message="Pairing session expired before being claimed.",
                )

            if not constant_time_equals(session.agent_claim_token, agent_claim_token.strip()):
                raise PairingError(
                    status_code=403,
                    code="INVALID_CLAIM_TOKEN",
                    message="Invalid agent claim token.",
                )

            if not session.claimed:
                return PairPollResponse(status="pending")

            if session.poll_delivered or session.agent_token is None:
                raise PairingError(
                    status_code=410,
                    code="TOKEN_ALREADY_RETRIEVED",
                    message="Agent token has already been retrieved.",
                )

            delivered_token = session.agent_token
            session.agent_token = None
            session.poll_delivered = True

            return PairPollResponse(
                status="claimed",
                device_id=session.device_id,
                agent_token=delivered_token,
                mobile_name=session.mobile_name,
            )

    async def get_device(self, device_id: str) -> PairedDeviceRecord | None:
        """Fetch a paired device record by `device_id`."""
        db = self._require_db()
        async with db.execute(
            "SELECT * FROM paired_devices WHERE device_id = ?;",
            (device_id,),
        ) as cursor:
            row = await cursor.fetchone()
            if row is None:
                return None
            return PairedDeviceRecord(
                device_id=str(row["device_id"]),
                hostname=str(row["hostname"]),
                os_name=str(row["os_name"]),
                mobile_name=str(row["mobile_name"]),
                agent_jti=str(row["agent_jti"]),
                mobile_jti=str(row["mobile_jti"]),
                paired_at=str(row["paired_at"]),
                last_seen_at=str(row["last_seen_at"]),
                is_revoked=bool(row["is_revoked"]),
                revoked_at=str(row["revoked_at"]) if row["revoked_at"] is not None else None,
            )

    async def touch_last_seen(self, device_id: str, timestamp_iso: str | None = None) -> str:
        """Update `last_seen_at` for a device when its Agent connects, heartbeats, or disconnects."""
        ts = timestamp_iso or utc_now_iso()
        db = self._require_db()
        await db.execute(
            "UPDATE paired_devices SET last_seen_at = ? WHERE device_id = ?;",
            (ts, device_id),
        )
        await db.commit()
        return ts

    async def revoke_device_tokens(
        self,
        *,
        caller_claims: TokenClaims,
        explicit_jti: str | None = None,
        revoke_all: bool = False,
        reason: str = "panic_kill_switch",
    ) -> list[str]:
        """Execute Panic Kill Switch: revoke mobile session JTI (or all JTIs) for the device."""
        db = self._require_db()
        device = await self.get_device(caller_claims.device_id)
        if device is None:
            raise PairingError(
                status_code=404,
                code="DEVICE_NOT_FOUND",
                message="Paired device record not found.",
            )

        jtis_to_revoke: list[str] = []

        # Always revoke the paired mobile JTI on Panic Kill Switch
        jtis_to_revoke.append(device.mobile_jti)

        if caller_claims.sub == "mobile" and caller_claims.jti not in jtis_to_revoke:
            jtis_to_revoke.append(caller_claims.jti)

        if explicit_jti is not None:
            if explicit_jti not in (device.mobile_jti, device.agent_jti):
                raise PairingError(
                    status_code=403,
                    code="FOREIGN_TOKEN_JTI",
                    message="Cannot revoke a token JTI belonging to another device.",
                )
            if explicit_jti not in jtis_to_revoke:
                jtis_to_revoke.append(explicit_jti)

        if revoke_all and device.agent_jti not in jtis_to_revoke:
            jtis_to_revoke.append(device.agent_jti)

        now_iso = utc_now_iso()
        for jti in jtis_to_revoke:
            await db.execute(
                """
                INSERT OR IGNORE INTO revoked_tokens (jti, device_id, revoked_at, reason)
                VALUES (?, ?, ?, ?);
                """,
                (jti, device.device_id, now_iso, reason),
            )

        if revoke_all:
            await db.execute(
                "UPDATE paired_devices SET is_revoked = 1, revoked_at = ? WHERE device_id = ?;",
                (now_iso, device.device_id),
            )

        await db.commit()
        self._revocations.revoke_many(jtis_to_revoke)
        return jtis_to_revoke
