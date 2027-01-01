"""HTTP Request/Response models and re-exported shared JSON Protocol v1.0 schemas."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# Ensure monorepo root (`wann-jarvis/`) is importable regardless of working directory
_MONOREPO_ROOT = Path(__file__).resolve().parents[2]
if str(_MONOREPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_MONOREPO_ROOT))

from shared.protocol.schema import (  # noqa: E402
    PAYLOAD_MODEL_REGISTRY,
    PROTOCOL_VERSION,
    SENSITIVE_PAYLOAD_KEYS,
    AgentStatusPayload,
    AlertSeverity,
    ApprovalMethod,
    ApprovalRequestPayload,
    ApprovalResponsePayload,
    BasePayload,
    CommandExecutePayload,
    CommandResultPayload,
    CommandStatus,
    ErrorCode,
    InputEventKind,
    InputEventPayload,
    MessageType,
    PayloadModel,
    ProactiveAlertPayload,
    ProtocolEnvelope,
    RequestedBy,
    SenderRole,
    StepProgressPayload,
    SystemErrorPayload,
    SystemHeartbeatPayload,
    TelemetryUpdatePayload,
    WebRTCAnswerPayload,
    WebRTCIceCandidatePayload,
    WebRTCOfferPayload,
    WorkflowStep,
    WorkflowStepStatus,
    build_envelope,
    contains_sensitive_payload,
    utc_now_iso,
)


class StrictModel(BaseModel):
    """Base model forbidding unexpected fields at REST API boundaries."""

    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------------
# Device Pairing Models
# ---------------------------------------------------------------------------


class PairInitRequest(StrictModel):
    """Request body sent by Laptop Agent to initiate QR pairing."""

    hostname: str = Field(..., min_length=1, max_length=255, examples=["ASUS-WIN11"])
    os: str = Field(..., min_length=1, max_length=128, examples=["Windows 11"])


class QRPayloadData(StrictModel):
    """Structured content serialized inside `qr_payload`."""

    relay_url: str
    pair_code: str
    pair_secret: str


class PairInitResponse(StrictModel):
    """Response returned to Laptop Agent containing QR pairing credentials."""

    pair_code: str = Field(..., min_length=6, max_length=6)
    pair_secret: str = Field(..., min_length=64, max_length=64)
    agent_claim_token: str
    qr_payload: str = Field(..., description="JSON string encoding relay_url, pair_code, pair_secret")
    expires_in: int
    expires_at: str


class PairClaimRequest(StrictModel):
    """Request body sent by Mobile App after scanning the Laptop QR code."""

    pair_code: str = Field(..., min_length=6, max_length=6)
    pair_secret: str = Field(..., min_length=64, max_length=64)
    mobile_name: str = Field(..., min_length=1, max_length=255, examples=["Pixel 9 Pro"])


class PairClaimResponse(StrictModel):
    """Permanent device identifier and HS256 JWT credentials issued upon QR claim."""

    device_id: str
    mobile_token: str
    agent_token: str


class PairPollResponse(StrictModel):
    """Polling response for Laptop Agent waiting for Mobile QR scan completion."""

    status: Literal["pending", "claimed"]
    device_id: str | None = None
    agent_token: str | None = None
    mobile_name: str | None = None


# ---------------------------------------------------------------------------
# Auth Revocation (Panic Kill Switch) & Health Models
# ---------------------------------------------------------------------------


class RevokeRequest(StrictModel):
    """Optional JSON payload for `POST /api/v1/auth/revoke` (Panic Kill Switch)."""

    jti: str | None = Field(
        default=None,
        description="Specific JTI to revoke; defaults to revoking the paired mobile JTI",
    )
    revoke_all: bool = Field(
        default=False,
        description="When true, revokes both mobile and agent tokens for the device",
    )
    reason: str = Field(default="panic_kill_switch", min_length=1, max_length=255)


class RevokeResponse(StrictModel):
    """Confirmation of revoked token JTIs and forcefully terminated WS sessions."""

    status: Literal["revoked"] = "revoked"
    revoked_jtis: list[str]
    disconnected_sessions: int


class ConnectionCounts(StrictModel):
    """Aggregated WebSocket connection metrics without exposing device_ids."""

    agents: int
    mobiles: int
    total: int


class HealthResponse(StrictModel):
    """Public health-check response."""

    status: Literal["ok"] = "ok"
    version: str
    protocol_version: str = PROTOCOL_VERSION
    uptime_seconds: float
    connections: ConnectionCounts


__all__ = [
    "PAYLOAD_MODEL_REGISTRY",
    "PROTOCOL_VERSION",
    "SENSITIVE_PAYLOAD_KEYS",
    "AgentStatusPayload",
    "AlertSeverity",
    "ApprovalMethod",
    "ApprovalRequestPayload",
    "ApprovalResponsePayload",
    "BasePayload",
    "CommandExecutePayload",
    "CommandResultPayload",
    "CommandStatus",
    "ConnectionCounts",
    "ErrorCode",
    "HealthResponse",
    "InputEventKind",
    "InputEventPayload",
    "MessageType",
    "PairClaimRequest",
    "PairClaimResponse",
    "PairInitRequest",
    "PairInitResponse",
    "PairPollResponse",
    "PayloadModel",
    "ProactiveAlertPayload",
    "ProtocolEnvelope",
    "QRPayloadData",
    "RequestedBy",
    "RevokeRequest",
    "RevokeResponse",
    "SenderRole",
    "StepProgressPayload",
    "SystemErrorPayload",
    "SystemHeartbeatPayload",
    "TelemetryUpdatePayload",
    "WebRTCAnswerPayload",
    "WebRTCIceCandidatePayload",
    "WebRTCOfferPayload",
    "WorkflowStep",
    "WorkflowStepStatus",
    "build_envelope",
    "contains_sensitive_payload",
    "utc_now_iso",
]
