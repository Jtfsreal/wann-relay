"""WebSocket ConnectionManager enforcing strict device_id isolation and presence push."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Any, Literal

import anyio
from fastapi import WebSocket
from pydantic import ValidationError
from starlette.websockets import WebSocketState

from app.models import (
    AgentStatusPayload,
    ConnectionCounts,
    ErrorCode,
    MessageType,
    ProtocolEnvelope,
    SenderRole,
    SystemErrorPayload,
    SystemHeartbeatPayload,
    build_envelope,
    utc_now_iso,
)
from app.pairing_store import PairingStore
from app.security import format_envelope_log_meta


@dataclass(slots=True)
class ActiveSession:
    """Represents an authenticated live WebSocket session for a Mobile or Agent endpoint."""

    websocket: WebSocket
    device_id: str
    role: Literal["mobile", "agent"]
    jti: str
    hostname: str
    connected_at: str


class ConnectionManager:
    """Routes WebSocket envelopes strictly between Mobile and Agent sharing one `device_id`."""

    def __init__(
        self,
        *,
        pairing_store: PairingStore,
        max_message_bytes: int,
        logger: logging.Logger,
    ) -> None:
        self._pairing_store = pairing_store
        self._max_message_bytes = max_message_bytes
        self._logger = logger
        self._agents: dict[str, ActiveSession] = {}
        self._mobiles: dict[str, ActiveSession] = {}
        self._lock = asyncio.Lock()

    def get_counts(self) -> ConnectionCounts:
        """Return active WebSocket counts without exposing any `device_id`."""
        agents = len(self._agents)
        mobiles = len(self._mobiles)
        return ConnectionCounts(agents=agents, mobiles=mobiles, total=agents + mobiles)

    def is_agent_online(self, device_id: str) -> bool:
        """Return True when the Laptop Agent for `device_id` is currently connected."""
        return device_id in self._agents

    async def send_to_mobile(self, device_id: str, envelope: ProtocolEnvelope) -> bool:
        """Push a server-originated envelope directly to the connected Mobile peer."""
        async with self._lock:
            mobile_peer = self._mobiles.get(device_id)
        if mobile_peer is None:
            return False
        return await self._safe_send_envelope(mobile_peer.websocket, envelope)

    async def send_to_agent(self, device_id: str, envelope: ProtocolEnvelope) -> bool:
        """Push a server-originated envelope directly to the connected Laptop Agent."""
        async with self._lock:
            agent_peer = self._agents.get(device_id)
        if agent_peer is None:
            return False
        return await self._safe_send_envelope(agent_peer.websocket, envelope)

    async def connect_agent(
        self,
        *,
        websocket: WebSocket,
        device_id: str,
        jti: str,
        hostname: str,
    ) -> ActiveSession:
        """Accept Laptop Agent WebSocket, register session, and push `agent.status(online=True)`."""
        await websocket.accept()
        now_iso = utc_now_iso()
        new_session = ActiveSession(
            websocket=websocket,
            device_id=device_id,
            role="agent",
            jti=jti,
            hostname=hostname,
            connected_at=now_iso,
        )

        async with self._lock:
            superseded = self._agents.get(device_id)
            self._agents[device_id] = new_session
            mobile_peer = self._mobiles.get(device_id)

        if superseded is not None and superseded.websocket is not websocket:
            await self._safe_close(superseded.websocket, code=4000, reason="Superseded by new agent connection")

        await self._pairing_store.touch_last_seen(device_id, now_iso)
        self._logger.info("Agent WebSocket connected (role=agent)")

        if mobile_peer is not None:
            status_env = build_envelope(
                msg_type=MessageType.AGENT_STATUS,
                sender=SenderRole.RELAY,
                device_id=device_id,
                payload=AgentStatusPayload(
                    online=True,
                    last_seen=now_iso,
                    hostname=hostname,
                ),
            )
            await self._safe_send_envelope(mobile_peer.websocket, status_env)

        return new_session

    async def disconnect_agent(self, session: ActiveSession) -> None:
        """Unregister Laptop Agent session and push `agent.status(online=False)` to Mobile."""
        with anyio.CancelScope(shield=True):
            removed = False
            mobile_peer: ActiveSession | None = None

            async with self._lock:
                current = self._agents.get(session.device_id)
                if current is not None and current.websocket is session.websocket:
                    self._agents.pop(session.device_id, None)
                    removed = True
                    mobile_peer = self._mobiles.get(session.device_id)

            if not removed:
                return

            now_iso = await self._pairing_store.touch_last_seen(session.device_id)
            self._logger.info("Agent WebSocket disconnected (role=agent)")

            if mobile_peer is not None:
                status_env = build_envelope(
                    msg_type=MessageType.AGENT_STATUS,
                    sender=SenderRole.RELAY,
                    device_id=session.device_id,
                    payload=AgentStatusPayload(
                        online=False,
                        last_seen=now_iso,
                        hostname=session.hostname,
                    ),
                )
                await self._safe_send_envelope(mobile_peer.websocket, status_env)

    async def connect_mobile(
        self,
        *,
        websocket: WebSocket,
        device_id: str,
        jti: str,
        hostname: str,
    ) -> ActiveSession:
        """Accept Mobile App WebSocket and register isolated device routing session."""
        await websocket.accept()
        now_iso = utc_now_iso()
        new_session = ActiveSession(
            websocket=websocket,
            device_id=device_id,
            role="mobile",
            jti=jti,
            hostname=hostname,
            connected_at=now_iso,
        )

        async with self._lock:
            superseded = self._mobiles.get(device_id)
            self._mobiles[device_id] = new_session

        if superseded is not None and superseded.websocket is not websocket:
            await self._safe_close(superseded.websocket, code=4000, reason="Superseded by new mobile connection")

        self._logger.info("Mobile WebSocket connected (role=mobile)")
        return new_session

    async def disconnect_mobile(self, session: ActiveSession) -> None:
        """Unregister Mobile App WebSocket session if still active."""
        with anyio.CancelScope(shield=True):
            removed = False
            async with self._lock:
                current = self._mobiles.get(session.device_id)
                if current is not None and current.websocket is session.websocket:
                    self._mobiles.pop(session.device_id, None)
                    removed = True

            if removed:
                self._logger.info("Mobile WebSocket disconnected (role=mobile)")

    async def handle_raw_message(self, session: ActiveSession, raw_text: str) -> None:
        """Validate envelope, enforce strict device_id & role isolation, and route to peer."""
        if len(raw_text.encode("utf-8")) > self._max_message_bytes:
            await self._send_error(
                session=session,
                code=ErrorCode.MESSAGE_TOO_LARGE,
                message=f"Frame exceeds maximum allowed size of {self._max_message_bytes} bytes.",
            )
            return

        try:
            decoded: Any = json.loads(raw_text)
        except json.JSONDecodeError:
            await self._send_error(
                session=session,
                code=ErrorCode.INVALID_JSON,
                message="WebSocket message must be valid JSON.",
            )
            return

        if not isinstance(decoded, dict):
            await self._send_error(
                session=session,
                code=ErrorCode.INVALID_JSON,
                message="WebSocket JSON root must be an object.",
            )
            return

        raw_ref_id = decoded.get("id") if isinstance(decoded.get("id"), str) else None

        try:
            envelope = ProtocolEnvelope.model_validate(decoded)
        except ValidationError as exc:
            # Build safe field-path summary without echoing raw sensitive values
            failed_fields = [
                ".".join(str(part) for part in err.get("loc", ()))
                for err in exc.errors()
            ]
            await self._send_error(
                session=session,
                code=ErrorCode.VALIDATION_ERROR,
                message="Envelope or payload failed protocol v1.0 schema validation.",
                ref_id=raw_ref_id,
                details={"invalid_fields": failed_fields},
            )
            return

        # Strict isolation check 1: Envelope device_id MUST match JWT device_id
        if envelope.device_id != session.device_id:
            self._logger.warning(
                "Blocked cross-device routing attempt (%s)",
                format_envelope_log_meta(envelope),
            )
            await self._send_error(
                session=session,
                code=ErrorCode.DEVICE_MISMATCH,
                message="Envelope device_id does not match authenticated device session.",
                ref_id=envelope.id,
            )
            return

        # Strict isolation check 2: Envelope sender MUST match endpoint role
        expected_sender = SenderRole.MOBILE if session.role == "mobile" else SenderRole.AGENT
        if envelope.sender != expected_sender:
            self._logger.warning(
                "Blocked spoofed sender role (%s)",
                format_envelope_log_meta(envelope),
            )
            await self._send_error(
                session=session,
                code=ErrorCode.INVALID_SENDER,
                message=f"Authenticated '{session.role}' session cannot emit sender='{envelope.sender.value}'.",
                ref_id=envelope.id,
            )
            return

        # Relay-handled keepalive heartbeat
        if envelope.type == MessageType.SYSTEM_HEARTBEAT and isinstance(
            envelope.payload, SystemHeartbeatPayload
        ):
            now_iso = utc_now_iso()
            if session.role == "agent":
                await self._pairing_store.touch_last_seen(session.device_id, now_iso)
            pong_env = build_envelope(
                msg_type=MessageType.SYSTEM_HEARTBEAT,
                sender=SenderRole.RELAY,
                device_id=session.device_id,
                payload=SystemHeartbeatPayload(
                    ping_ts=envelope.payload.ping_ts,
                    pong_ts=now_iso,
                ),
            )
            await self._safe_send_envelope(session.websocket, pong_env)
            return

        # Log metadata ONLY — never log payload contents (type_text, image_b64, arguments, tokens)
        self._logger.debug("Routing envelope (%s)", format_envelope_log_meta(envelope))

        async with self._lock:
            if session.role == "mobile":
                target_peer = self._agents.get(session.device_id)
            else:
                target_peer = self._mobiles.get(session.device_id)

        if target_peer is None:
            target_role = "agent" if session.role == "mobile" else "mobile"
            details: dict[str, Any] = {"target_role": target_role, "online": False}
            if target_role == "agent":
                device_record = await self._pairing_store.get_device(session.device_id)
                if device_record is not None:
                    details["hostname"] = device_record.hostname
                    details["last_seen"] = device_record.last_seen_at

            await self._send_error(
                session=session,
                code=ErrorCode.TARGET_OFFLINE,
                message=f"Target {target_role} for this device is currently offline.",
                ref_id=envelope.id,
                details=details,
            )
            return

        delivered = await self._safe_send_envelope(target_peer.websocket, envelope)
        if not delivered:
            target_role = "agent" if session.role == "mobile" else "mobile"
            await self._send_error(
                session=session,
                code=ErrorCode.TARGET_OFFLINE,
                message=f"Target {target_role} disconnected while delivering message.",
                ref_id=envelope.id,
                details={"target_role": target_role, "online": False},
            )

    async def disconnect_by_jtis(
        self,
        revoked_jtis: set[str],
        *,
        close_code: int = 4003,
        reason: str = "Session revoked by Panic Kill Switch",
    ) -> int:
        """Immediately sever all active WebSockets matching `revoked_jtis` with code 4003."""
        sessions_to_close: list[ActiveSession] = []
        notify_mobiles_offline: list[tuple[ActiveSession, str]] = []

        async with self._lock:
            for dev_id, mob_sess in list(self._mobiles.items()):
                if mob_sess.jti in revoked_jtis:
                    self._mobiles.pop(dev_id, None)
                    sessions_to_close.append(mob_sess)

            for dev_id, agt_sess in list(self._agents.items()):
                if agt_sess.jti in revoked_jtis:
                    self._agents.pop(dev_id, None)
                    sessions_to_close.append(agt_sess)
                    surviving_mobile = self._mobiles.get(dev_id)
                    if surviving_mobile is not None:
                        notify_mobiles_offline.append((surviving_mobile, agt_sess.hostname))

        for sess in sessions_to_close:
            await self._safe_close(sess.websocket, code=close_code, reason=reason)

        now_iso = utc_now_iso()
        for mob_sess, hostname in notify_mobiles_offline:
            status_env = build_envelope(
                msg_type=MessageType.AGENT_STATUS,
                sender=SenderRole.RELAY,
                device_id=mob_sess.device_id,
                payload=AgentStatusPayload(
                    online=False,
                    last_seen=now_iso,
                    hostname=hostname,
                ),
            )
            await self._safe_send_envelope(mob_sess.websocket, status_env)

        if sessions_to_close:
            self._logger.warning(
                "Panic Kill Switch severed %d active WebSocket session(s) with code=%d",
                len(sessions_to_close),
                close_code,
            )

        return len(sessions_to_close)

    async def shutdown(self) -> None:
        """Gracefully close all active WebSockets during server shutdown."""
        async with self._lock:
            all_sessions = list(self._mobiles.values()) + list(self._agents.values())
            self._mobiles.clear()
            self._agents.clear()

        for sess in all_sessions:
            await self._safe_close(sess.websocket, code=1001, reason="Relay server shutting down")

    async def _send_error(
        self,
        *,
        session: ActiveSession,
        code: ErrorCode,
        message: str,
        ref_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        err_env = build_envelope(
            msg_type=MessageType.SYSTEM_ERROR,
            sender=SenderRole.RELAY,
            device_id=session.device_id,
            payload=SystemErrorPayload(
                code=code,
                message=message,
                ref_id=ref_id,
                details=details,
            ),
        )
        await self._safe_send_envelope(session.websocket, err_env)

    @staticmethod
    async def _safe_send_envelope(websocket: WebSocket, envelope: ProtocolEnvelope) -> bool:
        if websocket.client_state != WebSocketState.CONNECTED:
            return False
        try:
            await websocket.send_json(envelope.model_dump(mode="json", by_alias=True))
            return True
        except Exception:
            return False

    @staticmethod
    async def _safe_close(websocket: WebSocket, *, code: int, reason: str) -> None:
        try:
            if websocket.client_state != WebSocketState.DISCONNECTED:
                await websocket.close(code=code, reason=reason)
        except Exception:
            return
