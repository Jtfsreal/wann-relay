"""Wann (Jarvis Edition) — Shared JSON WebSocket Protocol Schema v1.0.

Single source of truth for envelope validation and strict payload contracts
used across Relay Server (Tahap 1), Laptop Agent (Tahap 2), Mobile App (Tahap 3),
Live Screen / Remote Input (Tahap 5), and Browser Extension Bridge (Tahap 6).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializeAsAny,
    field_validator,
    model_validator,
)

PROTOCOL_VERSION: str = "1.0"

SENSITIVE_PAYLOAD_KEYS: frozenset[str] = frozenset(
    {
        "type_text",
        "image_b64",
        "code_snippet",
        "sdp",
        "candidate",
        "token",
        "mobile_token",
        "agent_token",
        "pair_secret",
        "agent_claim_token",
    }
)


def utc_now_iso() -> str:
    """Return current UTC timestamp formatted in strict ISO-8601 with 'Z' suffix."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class SenderRole(StrEnum):
    """Authorized sender roles in the Wann protocol."""

    MOBILE = "mobile"
    AGENT = "agent"
    RELAY = "relay"


class MessageType(StrEnum):
    """All supported message types in Wann JSON Protocol v1.0."""

    # 1. Connection & Status
    SYSTEM_HEARTBEAT = "system.heartbeat"
    SYSTEM_ERROR = "system.error"
    AGENT_STATUS = "agent.status"

    # 2. Command Execution & AI Tool Calling
    COMMAND_EXECUTE = "command.execute"
    COMMAND_RESULT = "command.result"

    # 3. Human-in-the-Loop Approval
    APPROVAL_REQUEST = "approval.request"
    APPROVAL_RESPONSE = "approval.response"

    # 4. Telemetry, Macro & Proactive Alerts
    TELEMETRY_UPDATE = "telemetry.update"
    STEP_PROGRESS = "step.progress"
    PROACTIVE_ALERT = "proactive.alert"

    # 5. Remote Input & WebRTC Live Screen Signaling
    INPUT_EVENT = "input.event"
    WEBRTC_OFFER = "webrtc.offer"
    WEBRTC_ANSWER = "webrtc.answer"
    WEBRTC_ICE_CANDIDATE = "webrtc.ice_candidate"


class ErrorCode(StrEnum):
    """Standardized machine-readable protocol error codes."""

    TARGET_OFFLINE = "TARGET_OFFLINE"
    INVALID_JSON = "INVALID_JSON"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    DEVICE_MISMATCH = "DEVICE_MISMATCH"
    INVALID_SENDER = "INVALID_SENDER"
    MESSAGE_TOO_LARGE = "MESSAGE_TOO_LARGE"
    UNAUTHORIZED = "UNAUTHORIZED"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class RequestedBy(StrEnum):
    """Origin surface on Mobile App that triggered a command."""

    UI = "ui"
    AI_CHAT = "ai_chat"
    AI_VOICE = "ai_voice"


class CommandStatus(StrEnum):
    """Execution status of a command returned by Laptop Agent."""

    OK = "ok"
    ERROR = "error"
    BLOCKED = "blocked"
    PENDING_APPROVAL = "pending_approval"


class ApprovalMethod(StrEnum):
    """User interaction method used to answer an approval prompt."""

    TAP = "tap"
    SLIDE = "slide"
    BIOMETRIC = "biometric"
    TIMEOUT = "timeout"


class WorkflowStepStatus(StrEnum):
    """Lifecycle status of an individual step in a multi-step macro/workflow."""

    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    ERROR = "error"


class AlertSeverity(StrEnum):
    """Severity level for proactive alerts pushed from Laptop Agent."""

    INFO = "info"
    WARN = "warn"
    DANGER = "danger"


class InputEventKind(StrEnum):
    """Remote mouse/keyboard input actions for Live Screen control."""

    MOUSE_MOVE = "mouse_move"
    MOUSE_CLICK = "mouse_click"
    MOUSE_SCROLL = "mouse_scroll"
    KEY_COMBO = "key_combo"
    TYPE_TEXT = "type_text"


class BasePayload(BaseModel):
    """Strict base model for all message payloads with dict-style read helpers."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    def __getitem__(self, item: str) -> Any:
        if item in self.__class__.model_fields:
            return getattr(self, item)
        raise KeyError(item)

    def get(self, item: str, default: Any = None) -> Any:
        if item in self.__class__.model_fields:
            return getattr(self, item)
        return default


# ---------------------------------------------------------------------------
# 1. Connection & Status Payloads
# ---------------------------------------------------------------------------


class SystemHeartbeatPayload(BasePayload):
    """Payload for `system.heartbeat` keepalive ping/pong frames."""

    ping_ts: str = Field(..., min_length=1, description="ISO-8601 UTC timestamp when ping was sent")
    pong_ts: str | None = Field(
        default=None,
        description="ISO-8601 UTC timestamp populated by responder on pong",
    )

    @field_validator("ping_ts")
    @classmethod
    def _validate_ping_iso(cls, value: str) -> str:
        _parse_iso_utc(value)
        return value

    @field_validator("pong_ts")
    @classmethod
    def _validate_pong_iso(cls, value: str | None) -> str | None:
        if value is not None:
            _parse_iso_utc(value)
        return value


class AgentStatusPayload(BasePayload):
    """Payload for `agent.status` real-time presence updates."""

    online: bool
    last_seen: str = Field(..., min_length=1, description="ISO-8601 UTC timestamp of last agent activity")
    hostname: str = Field(..., min_length=1, max_length=255)

    @field_validator("last_seen")
    @classmethod
    def _validate_last_seen_iso(cls, value: str) -> str:
        _parse_iso_utc(value)
        return value


class SystemErrorPayload(BasePayload):
    """Payload for `system.error` returned by Relay on routing or validation failures."""

    code: ErrorCode
    message: str = Field(..., min_length=1)
    ref_id: str | None = Field(default=None, description="ID of the offending or undeliverable message")
    details: dict[str, Any] | None = None


# ---------------------------------------------------------------------------
# 2. Command Execution & AI Tool Calling Payloads
# ---------------------------------------------------------------------------


class CommandExecutePayload(BasePayload):
    """Payload for `command.execute` sent from Mobile to Laptop Agent."""

    tool: str = Field(..., min_length=1, max_length=128)
    arguments: dict[str, Any] = Field(default_factory=dict)
    requested_by: RequestedBy
    voice_verified: bool


class CommandResultPayload(BasePayload):
    """Payload for `command.result` returned by Laptop Agent to Mobile."""

    command_id: str = Field(..., min_length=1, max_length=128)
    status: CommandStatus
    tier: int = Field(..., ge=0, le=3)
    message: str
    data: dict[str, Any] | None = None


# ---------------------------------------------------------------------------
# 3. Human-in-the-Loop Approval Payloads
# ---------------------------------------------------------------------------


class ApprovalRequestPayload(BasePayload):
    """Payload for `approval.request` sent by Laptop Agent for Tier 2/3 actions."""

    approval_id: str = Field(..., min_length=1, max_length=128)
    command_id: str = Field(..., min_length=1, max_length=128)
    tier: Literal[2, 3]
    summary: str = Field(..., min_length=1, max_length=500)
    command_preview: str = Field(..., min_length=1, max_length=4000)
    cwd: str | None = None
    code_snippet: str | None = None
    expires_in_sec: int = Field(default=60, ge=5, le=600)


class ApprovalResponsePayload(BasePayload):
    """Payload for `approval.response` sent by Mobile back to Laptop Agent."""

    approval_id: str = Field(..., min_length=1, max_length=128)
    approved: bool
    method: ApprovalMethod


# ---------------------------------------------------------------------------
# 4. Telemetry, Macro & Proactive Payloads
# ---------------------------------------------------------------------------


class TelemetryUpdatePayload(BasePayload):
    """Payload for `telemetry.update` periodic hardware/OS metrics from Laptop Agent."""

    battery: int = Field(..., ge=0, le=100)
    charging: bool
    cpu_percent: float = Field(..., ge=0.0, le=100.0)
    cpu_temp: float | None = None
    ram_used_gb: float = Field(..., ge=0.0)
    ram_total_gb: float = Field(..., gt=0.0)
    volume: int = Field(..., ge=0, le=100)
    muted: bool
    brightness: int = Field(..., ge=0, le=100)
    audio_output: str = Field(..., min_length=1, max_length=255)
    active_app: str = Field(..., max_length=512)
    guard_mode: bool
    laptop_locked: bool
    media_title: str = Field(default="", max_length=255)
    media_artist: str = Field(default="", max_length=255)
    media_status: str = Field(default="", max_length=32)


class WorkflowStep(BasePayload):
    """Single step item inside `step.progress`."""

    label: str = Field(..., min_length=1, max_length=255)
    status: WorkflowStepStatus


class StepProgressPayload(BasePayload):
    """Payload for `step.progress` multi-step workflow execution feedback."""

    workflow_id: str = Field(..., min_length=1, max_length=128)
    title: str = Field(..., min_length=1, max_length=255)
    steps: list[WorkflowStep] = Field(..., min_length=1)


class ProactiveAlertPayload(BasePayload):
    """Payload for `proactive.alert` autonomous warnings/suggestions from Laptop Agent."""

    alert_id: str = Field(..., min_length=1, max_length=128)
    severity: AlertSeverity
    title: str = Field(..., min_length=1, max_length=255)
    body: str = Field(..., min_length=1, max_length=4000)
    image_b64: str | None = None
    suggested_tool: str | None = None
    suggested_args: dict[str, Any] | None = None


# ---------------------------------------------------------------------------
# 5. Remote Input & WebRTC Live Screen Signaling Payloads
# ---------------------------------------------------------------------------


class InputEventPayload(BasePayload):
    """Payload for `input.event` low-latency mouse & keyboard remote control."""

    kind: InputEventKind
    data: dict[str, Any] = Field(default_factory=dict)


class WebRTCOfferPayload(BasePayload):
    """Payload for `webrtc.offer` SDP offer negotiation."""

    sdp: str = Field(..., min_length=1)
    sdp_type: Literal["offer"] = Field(default="offer", alias="type")


class WebRTCAnswerPayload(BasePayload):
    """Payload for `webrtc.answer` SDP answer negotiation."""

    sdp: str = Field(..., min_length=1)
    sdp_type: Literal["answer"] = Field(default="answer", alias="type")


class WebRTCIceCandidatePayload(BasePayload):
    """Payload for `webrtc.ice_candidate` trickle ICE candidate exchange."""

    candidate: str
    sdp_mid: str | None = None
    sdp_mline_index: int | None = Field(default=None, ge=0)


PayloadModel = (
    SystemHeartbeatPayload
    | SystemErrorPayload
    | AgentStatusPayload
    | CommandExecutePayload
    | CommandResultPayload
    | ApprovalRequestPayload
    | ApprovalResponsePayload
    | TelemetryUpdatePayload
    | StepProgressPayload
    | ProactiveAlertPayload
    | InputEventPayload
    | WebRTCOfferPayload
    | WebRTCAnswerPayload
    | WebRTCIceCandidatePayload
)

PAYLOAD_MODEL_REGISTRY: dict[MessageType, type[BasePayload]] = {
    MessageType.SYSTEM_HEARTBEAT: SystemHeartbeatPayload,
    MessageType.SYSTEM_ERROR: SystemErrorPayload,
    MessageType.AGENT_STATUS: AgentStatusPayload,
    MessageType.COMMAND_EXECUTE: CommandExecutePayload,
    MessageType.COMMAND_RESULT: CommandResultPayload,
    MessageType.APPROVAL_REQUEST: ApprovalRequestPayload,
    MessageType.APPROVAL_RESPONSE: ApprovalResponsePayload,
    MessageType.TELEMETRY_UPDATE: TelemetryUpdatePayload,
    MessageType.STEP_PROGRESS: StepProgressPayload,
    MessageType.PROACTIVE_ALERT: ProactiveAlertPayload,
    MessageType.INPUT_EVENT: InputEventPayload,
    MessageType.WEBRTC_OFFER: WebRTCOfferPayload,
    MessageType.WEBRTC_ANSWER: WebRTCAnswerPayload,
    MessageType.WEBRTC_ICE_CANDIDATE: WebRTCIceCandidatePayload,
}


def _parse_iso_utc(value: str) -> datetime:
    """Validate that a string is a valid ISO-8601 timestamp with timezone info."""
    normalized = value.replace("Z", "+00:00") if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError(f"Invalid ISO-8601 timestamp: {value!r}") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"Timestamp must include UTC/timezone offset: {value!r}")
    return parsed


class ProtocolEnvelope(BaseModel):
    """Standard Wann v1.0 WebSocket JSON Envelope."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    type: MessageType
    timestamp: str = Field(default_factory=utc_now_iso)
    sender: SenderRole
    device_id: str = Field(..., min_length=1, max_length=128)
    payload: SerializeAsAny[BasePayload]

    @model_validator(mode="before")
    @classmethod
    def _dispatch_typed_payload(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        raw_type = data.get("type")
        raw_payload = data.get("payload")
        try:
            msg_type = raw_type if isinstance(raw_type, MessageType) else MessageType(raw_type)
        except ValueError:
            return data

        expected_cls = PAYLOAD_MODEL_REGISTRY[msg_type]
        if isinstance(raw_payload, expected_cls):
            return data
        if isinstance(raw_payload, dict):
            updated = dict(data)
            updated["payload"] = expected_cls.model_validate(raw_payload)
            return updated
        if isinstance(raw_payload, BasePayload):
            raise ValueError(
                f"Payload type {type(raw_payload).__name__} does not match message type '{msg_type.value}'"
            )
        return data

    @field_validator("id")
    @classmethod
    def _validate_uuid(cls, value: str) -> str:
        try:
            parsed = uuid.UUID(value)
        except ValueError as exc:
            raise ValueError("Envelope 'id' must be a valid UUID string") from exc
        return str(parsed)

    @field_validator("timestamp")
    @classmethod
    def _validate_timestamp(cls, value: str) -> str:
        _parse_iso_utc(value)
        return value


def build_envelope(
    *,
    msg_type: MessageType,
    sender: SenderRole,
    device_id: str,
    payload: BasePayload | dict[str, Any],
    msg_id: str | None = None,
    timestamp: str | None = None,
) -> ProtocolEnvelope:
    """Construct and strictly validate a ProtocolEnvelope instance."""
    kwargs: dict[str, Any] = {
        "type": msg_type,
        "sender": sender,
        "device_id": device_id,
        "payload": payload,
    }
    if msg_id is not None:
        kwargs["id"] = msg_id
    if timestamp is not None:
        kwargs["timestamp"] = timestamp
    return ProtocolEnvelope(**kwargs)


def contains_sensitive_payload(envelope: ProtocolEnvelope) -> bool:
    """Return True if an envelope carries potentially sensitive user content."""
    if envelope.type in {
        MessageType.PROACTIVE_ALERT,
        MessageType.APPROVAL_REQUEST,
        MessageType.COMMAND_EXECUTE,
        MessageType.WEBRTC_OFFER,
        MessageType.WEBRTC_ANSWER,
        MessageType.WEBRTC_ICE_CANDIDATE,
    }:
        return True
    if envelope.type == MessageType.INPUT_EVENT and isinstance(envelope.payload, InputEventPayload):
        return envelope.payload.kind in {InputEventKind.TYPE_TEXT, InputEventKind.KEY_COMBO}
    return False
