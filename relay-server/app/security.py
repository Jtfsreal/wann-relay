"""Cryptographic primitives, JWT HS256 handling, revocation cache, and log privacy."""

from __future__ import annotations

import hmac
import logging
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

import jwt
from jwt import InvalidTokenError

from app.config import Settings
from app.models import ProtocolEnvelope

# Unambiguous uppercase alphanumeric alphabet (6 chars -> >1 billion combinations)
_PAIR_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"

_QUERY_TOKEN_RE = re.compile(r"(token=)[^&\s\"']+", re.IGNORECASE)
_BEARER_TOKEN_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)
_SENSITIVE_JSON_FIELD_RE = re.compile(
    r'("(?:type_text|image_b64|code_snippet|pair_secret|agent_claim_token|mobile_token|agent_token)"\s*:\s*)"[^"]*"',
    re.IGNORECASE,
)


class TokenVerificationError(Exception):
    """Raised when a JWT fails signature, expiry, claim, or revocation checks."""


@dataclass(frozen=True, slots=True)
class TokenClaims:
    """Verified JWT claims identifying a paired device endpoint."""

    sub: Literal["mobile", "agent"]
    device_id: str
    jti: str
    iat: int
    exp: int


def generate_pair_code(length: int = 6) -> str:
    """Generate a cryptographically random 6-character uppercase alphanumeric code."""
    return "".join(secrets.choice(_PAIR_CODE_ALPHABET) for _ in range(length))


def generate_pair_secret() -> str:
    """Generate a cryptographically random 32-byte hex secret (64 hex chars)."""
    return secrets.token_hex(32)


def generate_agent_claim_token() -> str:
    """Generate a temporary URL-safe secret token for Laptop Agent polling."""
    return secrets.token_urlsafe(32)


def generate_device_id() -> str:
    """Generate a permanent unique device_id for a newly paired Laptop + Mobile pair."""
    return f"dev_{uuid.uuid4().hex}"


def constant_time_equals(left: str, right: str) -> bool:
    """Compare two secret strings in constant time to prevent timing side-channels."""
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def create_jwt_token(
    *,
    sub: Literal["mobile", "agent"],
    device_id: str,
    settings: Settings,
    jti: str | None = None,
) -> tuple[str, str]:
    """Mint a signed HS256 JWT containing `sub`, `device_id`, and `jti`.

    Returns:
        Tuple of `(encoded_jwt, token_jti)`.
    """
    token_jti = jti or str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    expire_days = (
        settings.jwt_mobile_expire_days if sub == "mobile" else settings.jwt_agent_expire_days
    )
    exp = now + timedelta(days=expire_days)

    payload = {
        "sub": sub,
        "device_id": device_id,
        "jti": token_jti,
        "iss": settings.jwt_issuer,
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    encoded = jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)
    return encoded, token_jti


def verify_jwt_token(
    token: str,
    *,
    settings: Settings,
    revocation_registry: RevocationRegistry | None = None,
    expected_sub: Literal["mobile", "agent"] | None = None,
) -> TokenClaims:
    """Verify an HS256 JWT signature, issuer, expiration, role, and revocation status."""
    if not token or not token.strip():
        raise TokenVerificationError("Missing authentication token.")

    try:
        decoded = jwt.decode(
            token.strip(),
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
            issuer=settings.jwt_issuer,
            options={"require": ["sub", "device_id", "jti", "iat", "exp", "iss"]},
        )
    except InvalidTokenError as exc:
        raise TokenVerificationError("Invalid or expired JWT token.") from exc

    sub = decoded.get("sub")
    if sub not in ("mobile", "agent"):
        raise TokenVerificationError("Invalid token subject role.")

    if expected_sub is not None and sub != expected_sub:
        raise TokenVerificationError(f"Token role '{sub}' is not permitted on this endpoint.")

    device_id = decoded.get("device_id")
    jti = decoded.get("jti")
    if not isinstance(device_id, str) or not device_id:
        raise TokenVerificationError("Invalid device_id claim in token.")
    if not isinstance(jti, str) or not jti:
        raise TokenVerificationError("Invalid jti claim in token.")

    if revocation_registry is not None and revocation_registry.is_revoked(jti):
        raise TokenVerificationError("Token has been revoked.")

    return TokenClaims(
        sub=sub,
        device_id=device_id,
        jti=jti,
        iat=int(decoded["iat"]),
        exp=int(decoded["exp"]),
    )


class RevocationRegistry:
    """O(1) in-memory token revocation registry synchronized with SQLite."""

    def __init__(self) -> None:
        self._revoked_jtis: set[str] = set()

    def load_initial(self, jtis: list[str] | set[str]) -> None:
        """Seed registry at application startup from persistent storage."""
        self._revoked_jtis.update(jtis)

    def revoke(self, jti: str) -> None:
        """Mark a token JTI as permanently revoked."""
        if jti:
            self._revoked_jtis.add(jti)

    def revoke_many(self, jtis: list[str]) -> None:
        """Mark multiple token JTIs as permanently revoked."""
        for jti in jtis:
            self.revoke(jti)

    def is_revoked(self, jti: str) -> bool:
        """Return True if the JTI has been revoked."""
        return jti in self._revoked_jtis


def redact_sensitive_text(message: str) -> str:
    """Strip tokens, secrets, typed text, and base64 images from log strings."""
    redacted = _QUERY_TOKEN_RE.sub(r"\1[REDACTED]", message)
    redacted = _BEARER_TOKEN_RE.sub(r"\1[REDACTED]", redacted)
    redacted = _SENSITIVE_JSON_FIELD_RE.sub(r'\1"[REDACTED]"', redacted)
    return redacted


def format_envelope_log_meta(envelope: ProtocolEnvelope) -> str:
    """Produce a safe metadata-only log summary without printing payload contents."""
    return (
        f"msg_id={envelope.id} type={envelope.type.value} "
        f"sender={envelope.sender.value}"
    )


class PrivacyRedactingFilter(logging.Filter):
    """Logging filter that guarantees tokens and sensitive payloads never hit stdout."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_sensitive_text(record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(
                    redact_sensitive_text(arg) if isinstance(arg, str) else arg
                    for arg in record.args
                )
            elif isinstance(record.args, dict):
                record.args = {
                    k: (redact_sensitive_text(v) if isinstance(v, str) else v)
                    for k, v in record.args.items()
                }
        return True


def configure_privacy_logger(level: str = "INFO") -> logging.Logger:
    """Configure the Wann Relay logger with mandatory sensitive-data redaction."""
    logger = logging.getLogger("wann.relay")
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    if not any(isinstance(f, PrivacyRedactingFilter) for f in logger.filters):
        logger.addFilter(PrivacyRedactingFilter())

    # Attach privacy filter to uvicorn.access if present so `?token=` never leaks in access logs
    uvicorn_access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, PrivacyRedactingFilter) for f in uvicorn_access.filters):
        uvicorn_access.addFilter(PrivacyRedactingFilter())

    return logger
