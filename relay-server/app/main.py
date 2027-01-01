"""FastAPI entrypoint, lifespan management, REST pairing/revocation routes, and WS endpoints."""

from __future__ import annotations

import hashlib
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import anyio
from fastapi import (
    Body,
    FastAPI,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from app.config import Settings, get_settings
from app.models import (
    PROTOCOL_VERSION,
    HealthResponse,
    PairClaimRequest,
    PairClaimResponse,
    PairInitRequest,
    PairInitResponse,
    PairPollResponse,
    RevokeRequest,
    RevokeResponse,
)
from app.pairing_store import PairedDeviceRecord, PairingError, PairingStore, RateLimitExceededError
from app.security import (
    RevocationRegistry,
    TokenClaims,
    TokenVerificationError,
    configure_privacy_logger,
    create_jwt_token,
    generate_device_id,
    verify_jwt_token,
)
from app.cloud_ai_router import run_cloud_smart_chat
from app.cloud_scheduler import CloudSchedulerService
from app.supabase_sync import SupabaseSyncClient
from app.ws_manager import ConnectionManager

WS_CLOSE_UNAUTHORIZED = 4001
WS_CLOSE_REVOKED = 4003


def _extract_bearer_token(authorization: str | None) -> str | None:
    """Parse `<token>` out of an `Authorization: Bearer <token>` header."""
    if not authorization:
        return None
    parts = authorization.strip().split(" ", 1)
    if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
        return parts[1].strip()
    return None


def _resolve_client_ip(request: Request, *, trust_proxy_headers: bool) -> str:
    """Determine client IP address for rate limiting without blind XFF spoofing."""
    if trust_proxy_headers:
        forwarded_for = request.headers.get("x-forwarded-for")
        if forwarded_for:
            first_hop = forwarded_for.split(",")[0].strip()
            if first_hop:
                return first_hop
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def create_app(custom_settings: Settings | None = None) -> FastAPI:
    """Application factory creating an isolated Wann Relay FastAPI instance."""
    settings = custom_settings or get_settings()
    logger = configure_privacy_logger(settings.log_level)

    revocation_registry = RevocationRegistry()
    pairing_store = PairingStore(settings=settings, revocation_registry=revocation_registry)
    ws_manager = ConnectionManager(
        pairing_store=pairing_store,
        max_message_bytes=settings.ws_max_message_bytes,
        logger=logger,
    )
    schedules_db = str(Path(settings.sqlite_db_path).with_name("cloud_schedules.db"))
    cloud_scheduler = CloudSchedulerService(
        db_path=schedules_db,
        ws_manager=ws_manager,
        logger=logger,
    )
    supabase_sync = SupabaseSyncClient(logger=logger)

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        application.state.started_mono = time.monotonic()
        application.state.settings = settings
        application.state.revocation_registry = revocation_registry
        application.state.pairing_store = pairing_store
        application.state.ws_manager = ws_manager
        application.state.cloud_scheduler = cloud_scheduler
        application.state.supabase_sync = supabase_sync

        await pairing_store.initialize()
        await supabase_sync.start()
        await cloud_scheduler.start()
        logger.info("Wann Relay Server v%s started (protocol v%s)", settings.app_version, PROTOCOL_VERSION)
        try:
            yield
        finally:
            with anyio.CancelScope(shield=True):
                await cloud_scheduler.stop()
                await supabase_sync.stop()
                await ws_manager.shutdown()
                await pairing_store.close()
            logger.info("Wann Relay Server stopped cleanly")

    application = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description=(
            "Zero-trust WebSocket Relay & QR Device Pairing server for Wann (Jarvis Edition)."
        ),
        lifespan=lifespan,
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Agent-Claim-Token"],
    )

    @application.middleware("http")
    async def _security_headers_middleware(request: Request, call_next) -> Response:  # type: ignore[no-untyped-def]
        response: Response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @application.exception_handler(RateLimitExceededError)
    async def _rate_limit_handler(_request: Request, exc: RateLimitExceededError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.message, "code": exc.code},
            headers={"Retry-After": str(exc.retry_after_seconds)},
        )

    @application.exception_handler(PairingError)
    async def _pairing_error_handler(_request: Request, exc: PairingError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.message, "code": exc.code},
        )

    # -----------------------------------------------------------------------
    # Health Endpoint
    # -----------------------------------------------------------------------

    @application.get("/health", response_model=HealthResponse, tags=["system"])
    async def get_health(request: Request) -> HealthResponse:
        """Return server health and active WebSocket counts without exposing device_ids."""
        started_mono: float = getattr(request.app.state, "started_mono", time.monotonic())
        uptime = round(max(0.0, time.monotonic() - started_mono), 3)
        return HealthResponse(
            status="ok",
            version=settings.app_version,
            protocol_version=PROTOCOL_VERSION,
            uptime_seconds=uptime,
            connections=ws_manager.get_counts(),
        )

    # -----------------------------------------------------------------------
    # Self-Hosted & Cloud OTA Auto-Update Endpoints (APK + Supabase Storage)
    # -----------------------------------------------------------------------
    _apk_hash_cache: dict[str, tuple[int, int, str]] = {}
    _ota_dir = Path("/data/ota") if Path("/data").exists() else Path("./data/ota")
    _ota_apk_path = _ota_dir / "wann-jarvis-latest.apk"
    _ota_meta_path = _ota_dir / "version.json"
    _ota_bucket = "wann-releases"

    def _supabase_ota_creds() -> tuple[str, str]:
        import os as _os
        url = (_os.getenv("SUPABASE_URL") or "").strip().rstrip("/")
        key = (
            _os.getenv("SUPABASE_SERVICE_ROLE_KEY")
            or _os.getenv("SUPABASE_SECRET_KEY")
            or _os.getenv("SUPABASE_KEY")
            or ""
        ).strip()
        return url, key

    def _supabase_ota_upload_sync(apk_bytes: bytes, meta: dict) -> bool:
        import json as _json
        import urllib.error as _uerr
        import urllib.request as _ureq

        sb_url, sb_key = _supabase_ota_creds()
        if not sb_url or not sb_key:
            return False
        headers_base = {"apikey": sb_key, "Authorization": f"Bearer {sb_key}"}
        # Ensure public bucket exists (ignore 409/400 already exists)
        try:
            req_b = _ureq.Request(
                f"{sb_url}/storage/v1/bucket",
                data=_json.dumps({"id": _ota_bucket, "name": _ota_bucket, "public": True}).encode("utf-8"),
                headers={**headers_base, "Content-Type": "application/json"},
                method="POST",
            )
            with _ureq.urlopen(req_b, timeout=15):
                pass
        except Exception:
            pass
        # Upload APK binary (upsert)
        try:
            req_apk = _ureq.Request(
                f"{sb_url}/storage/v1/object/{_ota_bucket}/wann-jarvis-latest.apk",
                data=apk_bytes,
                headers={
                    **headers_base,
                    "Content-Type": "application/vnd.android.package-archive",
                    "x-upsert": "true",
                },
                method="POST",
            )
            with _ureq.urlopen(req_apk, timeout=120):
                pass
            req_meta = _ureq.Request(
                f"{sb_url}/storage/v1/object/{_ota_bucket}/version.json",
                data=_json.dumps(meta).encode("utf-8"),
                headers={
                    **headers_base,
                    "Content-Type": "application/json",
                    "x-upsert": "true",
                },
                method="POST",
            )
            with _ureq.urlopen(req_meta, timeout=20):
                pass
            return True
        except Exception:
            return False

    def _supabase_ota_fetch_meta_sync() -> dict | None:
        import json as _json
        import urllib.request as _ureq

        sb_url, _ = _supabase_ota_creds()
        if not sb_url:
            return None
        try:
            req = _ureq.Request(
                f"{sb_url}/storage/v1/object/public/{_ota_bucket}/version.json?t={int(time.time())}",
                method="GET",
            )
            with _ureq.urlopen(req, timeout=10) as resp:
                data = _json.loads(resp.read().decode("utf-8", errors="replace"))
            return data if isinstance(data, dict) and data.get("available") else None
        except Exception:
            return None

    def _supabase_ota_download_apk_sync(dest: Path) -> bool:
        import urllib.request as _ureq

        sb_url, _ = _supabase_ota_creds()
        if not sb_url:
            return False
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            req = _ureq.Request(
                f"{sb_url}/storage/v1/object/public/{_ota_bucket}/wann-jarvis-latest.apk",
                method="GET",
            )
            with _ureq.urlopen(req, timeout=120) as resp, dest.open("wb") as out:
                while True:
                    chunk = resp.read(1024 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
            return dest.is_file() and dest.stat().st_size > 100_000
        except Exception:
            return False

    def _resolve_latest_apk_path() -> Path:
        if _ota_apk_path.is_file() and _ota_apk_path.stat().st_size > 100_000:
            return _ota_apk_path
        repo_root = Path(__file__).resolve().parents[2]
        apk_dir = repo_root / "mobile-app" / "build" / "app" / "outputs" / "flutter-apk"
        arm64_apk = apk_dir / "app-arm64-v8a-release.apk"
        fat_apk = apk_dir / "app-release.apk"
        candidates = [p for p in (arm64_apk, fat_apk) if p.is_file()]
        if not candidates:
            return _ota_apk_path
        candidates.sort(key=lambda p: (p.stat().st_mtime_ns, p == arm64_apk), reverse=True)
        return candidates[0]

    @application.post("/api/v1/app/upload", tags=["ota"])
    async def upload_latest_apk(
        request: Request,
        authorization: str | None = Header(default=None),
    ) -> JSONResponse:
        """Upload newly built APK from laptop so mobile app can OTA-update 1-tap from Cloud."""
        import json as _json

        _require_mobile_claims(authorization)
        apk_bytes = await request.body()
        if len(apk_bytes) < 100_000:
            raise HTTPException(status_code=400, detail="File APK tidak valid atau terlalu kecil.")
        digest = hashlib.sha256(apk_bytes).hexdigest()
        now_ts = int(time.time())
        meta = {
            "available": True,
            "sha256": digest,
            "size_bytes": len(apk_bytes),
            "updated_at": now_ts,
            "download_url": "/api/v1/app/latest.apk",
        }
        _ota_dir.mkdir(parents=True, exist_ok=True)
        _ota_apk_path.write_bytes(apk_bytes)
        _ota_meta_path.write_text(_json.dumps(meta), encoding="utf-8")
        _apk_hash_cache["apk"] = (_ota_apk_path.stat().st_mtime_ns, len(apk_bytes), digest)
        synced_cloud = await anyio.to_thread.run_sync(_supabase_ota_upload_sync, apk_bytes, meta)
        return JSONResponse({**meta, "supabase_storage_synced": synced_cloud})

    @application.get("/api/v1/app/version", tags=["ota"])
    async def get_app_version() -> JSONResponse:
        apk_path = _resolve_latest_apk_path()
        if apk_path.is_file():
            stat = apk_path.stat()
            cached = _apk_hash_cache.get("apk")
            if cached and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
                digest = cached[2]
            else:
                h = hashlib.sha256()
                with apk_path.open("rb") as f:
                    for chunk in iter(lambda: f.read(1024 * 1024), b""):
                        h.update(chunk)
                digest = h.hexdigest()
                _apk_hash_cache["apk"] = (stat.st_mtime_ns, stat.st_size, digest)
            return JSONResponse(
                {
                    "available": True,
                    "sha256": digest,
                    "size_bytes": stat.st_size,
                    "updated_at": int(stat.st_mtime),
                    "download_url": "/api/v1/app/latest.apk",
                }
            )
        sb_meta = await anyio.to_thread.run_sync(_supabase_ota_fetch_meta_sync)
        if sb_meta:
            return JSONResponse(sb_meta)
        return JSONResponse({"available": False, "sha256": "", "size_bytes": 0})

    @application.get("/api/v1/app/latest.apk", tags=["ota"])
    async def download_latest_apk() -> FileResponse:
        apk_path = _resolve_latest_apk_path()
        if not apk_path.is_file():
            ok = await anyio.to_thread.run_sync(_supabase_ota_download_apk_sync, _ota_apk_path)
            if ok:
                apk_path = _ota_apk_path
        if not apk_path.is_file():
            raise HTTPException(status_code=404, detail="APK release belum tersedia di cloud.")
        return FileResponse(
            path=str(apk_path),
            media_type="application/vnd.android.package-archive",
            filename="wann-jarvis-latest.apk",
        )

    # -----------------------------------------------------------------------
    # QR Device Pairing Endpoints
    # -----------------------------------------------------------------------

    @application.post("/api/v1/pair/init", response_model=PairInitResponse, tags=["pairing"])
    async def pair_init(payload: PairInitRequest) -> PairInitResponse:
        """Initialize a 120-second single-use QR pairing session for Laptop Agent."""
        return await pairing_store.init_pairing(
            hostname=payload.hostname,
            os_name=payload.os,
        )

    @application.post("/api/v1/pair/claim", response_model=PairClaimResponse, tags=["pairing"])
    async def pair_claim(payload: PairClaimRequest, request: Request) -> PairClaimResponse:
        """Claim a QR pairing session from Mobile App (rate-limited to 5 failures/min/IP)."""
        client_ip = _resolve_client_ip(
            request,
            trust_proxy_headers=settings.trust_proxy_headers,
        )
        return await pairing_store.claim_pairing(
            pair_code=payload.pair_code,
            pair_secret=payload.pair_secret,
            mobile_name=payload.mobile_name,
            client_ip=client_ip,
        )

    @application.get(
        "/api/v1/pair/poll/{pair_code}",
        response_model=PairPollResponse,
        tags=["pairing"],
    )
    async def pair_poll(
        pair_code: str,
        authorization: str | None = Header(default=None),
        x_agent_claim_token: str | None = Header(default=None),
        agent_claim_token: str | None = Query(default=None),
    ) -> PairPollResponse:
        """Poll pairing status from Laptop Agent using its temporary `agent_claim_token`."""
        resolved_claim_token = (
            _extract_bearer_token(authorization)
            or x_agent_claim_token
            or agent_claim_token
            or ""
        )
        return await pairing_store.poll_pairing(
            pair_code=pair_code,
            agent_claim_token=resolved_claim_token,
        )

    # -----------------------------------------------------------------------
    # Panic Kill Switch (Token Revocation)
    # -----------------------------------------------------------------------

    @application.post("/api/v1/auth/revoke", response_model=RevokeResponse, tags=["auth"])
    async def revoke_session(
        authorization: str | None = Header(default=None),
        body: RevokeRequest | None = Body(default=None),
    ) -> RevokeResponse:
        """Panic Kill Switch: revoke mobile JTI/session and sever live WS with code 4003."""
        raw_token = _extract_bearer_token(authorization)
        if not raw_token:
            raise HTTPException(
                status_code=401,
                detail="Missing Bearer token in Authorization header.",
            )

        try:
            claims = verify_jwt_token(
                raw_token,
                settings=settings,
                revocation_registry=revocation_registry,
            )
        except TokenVerificationError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc

        revoke_req = body or RevokeRequest()
        revoked_jtis = await pairing_store.revoke_device_tokens(
            caller_claims=claims,
            explicit_jti=revoke_req.jti,
            revoke_all=revoke_req.revoke_all,
            reason=revoke_req.reason,
        )
        disconnected = await ws_manager.disconnect_by_jtis(
            set(revoked_jtis),
            close_code=WS_CLOSE_REVOKED,
            reason="Session revoked via Panic Kill Switch",
        )
        return RevokeResponse(
            status="revoked",
            revoked_jtis=revoked_jtis,
            disconnected_sessions=disconnected,
        )

    # -----------------------------------------------------------------------
    # 24/7 Cloud Scheduled Tasks (Executes in Cloud even when Laptop is OFF)
    # -----------------------------------------------------------------------

    def _require_mobile_claims(authorization: str | None) -> TokenClaims:
        raw_token = _extract_bearer_token(authorization)
        if not raw_token:
            raise HTTPException(status_code=401, detail="Missing Bearer token.")
        try:
            return verify_jwt_token(
                raw_token,
                settings=settings,
                revocation_registry=revocation_registry,
            )
        except TokenVerificationError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc

    @application.get("/api/v1/schedules", tags=["schedules"])
    async def list_cloud_schedules(
        authorization: str | None = Header(default=None),
    ) -> JSONResponse:
        claims = _require_mobile_claims(authorization)
        items = await cloud_scheduler.list_schedules(claims.device_id)
        return JSONResponse({"schedules": items})

    @application.post("/api/v1/schedules", tags=["schedules"])
    async def create_cloud_schedule(
        authorization: str | None = Header(default=None),
        body: dict = Body(...),
    ) -> JSONResponse:
        claims = _require_mobile_claims(authorization)
        prompt = str(body.get("prompt") or "").strip()
        if not prompt:
            raise HTTPException(status_code=400, detail="Prompt tugas terjadwal wajib diisi.")
        title = str(body.get("title") or prompt[:52]).strip()
        cadence = str(body.get("cadence") or "daily").strip().lower()
        if cadence not in {"once", "daily", "weekly", "interval"}:
            cadence = "daily"
        connectors = body.get("connectors")
        if not isinstance(connectors, list):
            connectors = ["web_search"]
        item = await cloud_scheduler.create_schedule(
            device_id=claims.device_id,
            title=title,
            prompt=prompt,
            cadence=cadence,
            time_of_day=str(body.get("time_of_day") or "07:00"),
            interval_minutes=int(body.get("interval_minutes") or 60),
            run_at_iso=body.get("run_at_iso"),
            connectors=[str(c) for c in connectors if c],
            execution_mode=str(body.get("execution_mode") or "cloud_auto"),
            api_key=str(body.get("api_key") or ""),
        )
        await supabase_sync.upsert_schedule(item)
        return JSONResponse({"schedule": item}, status_code=201)

    @application.patch("/api/v1/schedules/{schedule_id}", tags=["schedules"])
    async def update_cloud_schedule(
        schedule_id: str,
        authorization: str | None = Header(default=None),
        body: dict = Body(...),
    ) -> JSONResponse:
        claims = _require_mobile_claims(authorization)
        updated = await cloud_scheduler.update_schedule(
            device_id=claims.device_id,
            schedule_id=schedule_id,
            updates=body,
        )
        if updated is None:
            raise HTTPException(status_code=404, detail="Jadwal tidak ditemukan.")
        await supabase_sync.upsert_schedule(updated)
        return JSONResponse({"schedule": updated})

    @application.delete("/api/v1/schedules/{schedule_id}", tags=["schedules"])
    async def delete_cloud_schedule(
        schedule_id: str,
        authorization: str | None = Header(default=None),
    ) -> JSONResponse:
        claims = _require_mobile_claims(authorization)
        deleted = await cloud_scheduler.delete_schedule(
            device_id=claims.device_id,
            schedule_id=schedule_id,
        )
        if not deleted:
            raise HTTPException(status_code=404, detail="Jadwal tidak ditemukan.")
        await supabase_sync.delete_schedule(schedule_id)
        return JSONResponse({"deleted": True, "id": schedule_id})

    @application.post("/api/v1/schedules/{schedule_id}/run-now", tags=["schedules"])
    async def run_cloud_schedule_now(
        schedule_id: str,
        authorization: str | None = Header(default=None),
    ) -> JSONResponse:
        claims = _require_mobile_claims(authorization)
        updated = await cloud_scheduler.run_schedule_now(
            device_id=claims.device_id,
            schedule_id=schedule_id,
        )
        if updated is None:
            raise HTTPException(status_code=404, detail="Jadwal tidak ditemukan.")
        await supabase_sync.upsert_schedule(updated)
        return JSONResponse({"schedule": updated})

    # -----------------------------------------------------------------------
    # Standalone Cloud-Hybrid Session (No Laptop / PowerShell Required)
    # -----------------------------------------------------------------------

    @application.post("/api/v1/cloud/session", tags=["cloud_ai"])
    async def create_cloud_session(
        body: dict | None = Body(default=None),
    ) -> JSONResponse:
        """Issue a signed mobile JWT for 24/7 Cloud-Hybrid mode without Laptop Agent."""
        req_device = str((body or {}).get("device_id") or "").strip()
        device_id = req_device if req_device.startswith("cloud_") else f"cloud_{generate_device_id()}"
        token, _jti = create_jwt_token(
            sub="mobile",
            device_id=device_id,
            settings=settings,
        )
        return JSONResponse(
            {
                "ok": True,
                "device_id": device_id,
                "mobile_token": token,
                "mode": "cloud_hybrid",
            }
        )

    # -----------------------------------------------------------------------
    # Cloud-First Hybrid Chat with Smart Model Router (0% Laptop CPU/RAM)
    # -----------------------------------------------------------------------

    @application.post("/api/v1/cloud/chat", tags=["cloud_ai"])
    async def cloud_smart_chat(
        authorization: str | None = Header(default=None),
        body: dict = Body(...),
    ) -> JSONResponse:
        claims = _require_mobile_claims(authorization)
        prompt = str(body.get("prompt") or "").strip()
        if not prompt:
            raise HTTPException(status_code=400, detail="Prompt tidak boleh kosong.")
        raw_history = body.get("history")
        history = raw_history if isinstance(raw_history, list) else []
        raw_connectors = body.get("connectors")
        connectors = [str(c) for c in raw_connectors if c] if isinstance(raw_connectors, list) else ["web_search"]
        raw_keys = body.get("api_keys")
        api_keys = [str(k) for k in raw_keys if k] if isinstance(raw_keys, list) else []

        from app.workspace_brain import build_brain_context

        memory_enabled = bool(body.get("memory_enabled", True))
        raw_mems = body.get("memories")
        client_memories = [str(m) for m in raw_mems if m] if isinstance(raw_mems, list) else []
        client_project = body.get("project") if isinstance(body.get("project"), dict) else None
        raw_skills = body.get("skills")
        client_skills = [s for s in raw_skills if isinstance(s, dict)] if isinstance(raw_skills, list) else []

        brain = build_brain_context(
            device_id=claims.device_id,
            prompt=prompt,
            memory_enabled=memory_enabled,
            client_memories=client_memories,
            client_project=client_project,
            client_skills=client_skills,
        )
        base_gem = str(body.get("custom_gem") or "").strip()
        combined_gem = "\n\n".join(x for x in [base_gem, brain["extra_context"]] if x).strip()

        result = await run_cloud_smart_chat(
            prompt=brain["clean_prompt"] or prompt,
            history=history,
            connectors=connectors,
            persona=str(body.get("persona") or "jarvis"),
            custom_gem=combined_gem,
            api_keys=api_keys,
        )
        if brain["thinking_notes"]:
            existing_steps = result.get("thinking_steps")
            if isinstance(existing_steps, list):
                result["thinking_steps"] = list(brain["thinking_notes"]) + existing_steps
            else:
                result["thinking_steps"] = list(brain["thinking_notes"])
        if brain["matched_skill"]:
            result["matched_skill"] = brain["matched_skill"]
        if brain["saved_memory"]:
            result["saved_memory"] = brain["saved_memory"]

        if result.get("ok") and not result.get("requires_local") and result.get("reply"):
            await supabase_sync.record_chat_turn(
                device_id=claims.device_id,
                user_prompt=prompt,
                assistant_reply=str(result["reply"]),
                routed_tier=str(result.get("tier") or "fast"),
                model_used=str(result.get("model") or ""),
            )
        return JSONResponse(result)

    @application.get("/api/v1/cloud/brain", tags=["cloud_ai"])
    async def get_workspace_brain(authorization: str | None = Header(default=None)) -> JSONResponse:
        claims = _require_mobile_claims(authorization)
        from app.workspace_brain import list_memories, list_projects, list_skills

        return JSONResponse({
            "ok": True,
            "memories": list_memories(claims.device_id),
            "projects": list_projects(claims.device_id),
            "skills": list_skills(claims.device_id),
        })

    @application.post("/api/v1/cloud/memories", tags=["cloud_ai"])
    async def create_cloud_memory(
        authorization: str | None = Header(default=None),
        body: dict = Body(...),
    ) -> JSONResponse:
        claims = _require_mobile_claims(authorization)
        from app.workspace_brain import add_memory

        content = str(body.get("content") or "").strip()
        if not content:
            raise HTTPException(status_code=400, detail="Isi memori tidak boleh kosong.")
        item = add_memory(claims.device_id, content, category=str(body.get("category") or "general"))
        return JSONResponse({"ok": True, "memory": item})

    @application.delete("/api/v1/cloud/memories/{memory_id}", tags=["cloud_ai"])
    async def remove_cloud_memory(
        memory_id: str,
        authorization: str | None = Header(default=None),
    ) -> JSONResponse:
        claims = _require_mobile_claims(authorization)
        from app.workspace_brain import delete_memory

        return JSONResponse({"ok": delete_memory(claims.device_id, memory_id)})

    @application.post("/api/v1/cloud/projects", tags=["cloud_ai"])
    async def save_cloud_project(
        authorization: str | None = Header(default=None),
        body: dict = Body(...),
    ) -> JSONResponse:
        claims = _require_mobile_claims(authorization)
        from app.workspace_brain import upsert_project

        project = upsert_project(claims.device_id, body)
        return JSONResponse({"ok": True, "project": project})

    @application.delete("/api/v1/cloud/projects/{project_id}", tags=["cloud_ai"])
    async def remove_cloud_project(
        project_id: str,
        authorization: str | None = Header(default=None),
    ) -> JSONResponse:
        claims = _require_mobile_claims(authorization)
        from app.workspace_brain import delete_project

        return JSONResponse({"ok": delete_project(claims.device_id, project_id)})

    @application.post("/api/v1/cloud/skills", tags=["cloud_ai"])
    async def save_cloud_skill(
        authorization: str | None = Header(default=None),
        body: dict = Body(...),
    ) -> JSONResponse:
        claims = _require_mobile_claims(authorization)
        from app.workspace_brain import upsert_skill

        skill = upsert_skill(claims.device_id, body)
        return JSONResponse({"ok": True, "skill": skill})

    @application.delete("/api/v1/cloud/skills/{skill_id}", tags=["cloud_ai"])
    async def remove_cloud_skill(
        skill_id: str,
        authorization: str | None = Header(default=None),
    ) -> JSONResponse:
        claims = _require_mobile_claims(authorization)
        from app.workspace_brain import delete_skill

        return JSONResponse({"ok": delete_skill(claims.device_id, skill_id)})

    @application.get("/api/v1/cloud/router-health", tags=["cloud_ai"])
    async def get_cloud_router_health(
        authorization: str | None = Header(default=None),
    ) -> JSONResponse:
        _require_mobile_claims(authorization)
        from app.cloud_ai_router import get_router_health

        return JSONResponse(get_router_health())

    @application.post("/api/v1/cloud/router-mode", tags=["cloud_ai"])
    async def update_cloud_router_mode(
        authorization: str | None = Header(default=None),
        body: dict = Body(...),
    ) -> JSONResponse:
        _require_mobile_claims(authorization)
        from app.cloud_ai_router import get_router_health, set_router_mode

        mode = str(body.get("mode") or "auto").strip().lower()
        applied = set_router_mode(mode)
        health = get_router_health()
        health["applied_mode"] = applied
        return JSONResponse(health)

    @application.post("/api/v1/cloud/video", tags=["cloud_ai"])
    async def generate_cloud_video(
        authorization: str | None = Header(default=None),
        body: dict = Body(...),
    ) -> JSONResponse:
        """Cloud Text-to-Video hook via optional HF_API_TOKEN (Hugging Face Inference)."""
        import base64 as _b64
        import urllib.error as _uerr
        import urllib.request as _ureq

        _require_mobile_claims(authorization)
        prompt = str(body.get("prompt") or "").strip()
        if not prompt:
            raise HTTPException(status_code=400, detail="Prompt video tidak boleh kosong.")

        hf_token = (os.getenv("HF_API_TOKEN") or os.getenv("HUGGINGFACE_API_KEY") or "").strip()
        if not hf_token:
            return JSONResponse({
                "ok": False,
                "configured": False,
                "message": (
                    "Generator Video Cloud belum diaktifkan. Tambahkan variabel HF_API_TOKEN "
                    "(gratis dari huggingface.co/settings/tokens) di Railway Variables."
                ),
            })

        model_id = (os.getenv("HF_VIDEO_MODEL") or "Wan-AI/Wan2.1-T2V-1.3B").strip()
        url = f"https://router.huggingface.co/hf-inference/models/{model_id}"
        payload = json.dumps({"inputs": prompt[:400]}).encode("utf-8")

        def _invoke_hf_video() -> tuple[bytes | None, str]:
            req = _ureq.Request(
                url,
                data=payload,
                headers={
                    "Authorization": f"Bearer {hf_token}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            try:
                with _ureq.urlopen(req, timeout=90) as resp:
                    ctype = (resp.headers.get("Content-Type") or "").lower()
                    data = resp.read()
                    if "video" in ctype or data[:4] in (b"\x00\x00\x00\x18", b"\x00\x00\x00\x1c", b"\x00\x00\x00 "):
                        return data, ""
                    return None, data.decode("utf-8", errors="replace")[:260]
            except _uerr.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")[:220]
                return None, f"HTTP {exc.code}: {detail}"
            except Exception as exc:
                return None, str(exc)

        video_bytes, err = await asyncio.to_thread(_invoke_hf_video)
        if not video_bytes:
            return JSONResponse({
                "ok": False,
                "configured": True,
                "model": model_id,
                "message": f"Render video sedang antre atau gagal ({err}). Coba lagi beberapa detik.",
            })

        return JSONResponse({
            "ok": True,
            "configured": True,
            "model": model_id,
            "mime_type": "video/mp4",
            "video_base64": _b64.b64encode(video_bytes).decode("ascii"),
            "size_bytes": len(video_bytes),
        })

    @application.get("/api/v1/cloud/docs/{doc_id}/download", tags=["cloud_ai"])
    async def download_cloud_document(doc_id: str):
        """Serve a cloud-generated .pdf or .docx document for mobile download."""
        from app.cloud_doc_generator import resolve_cloud_document

        resolved = resolve_cloud_document(doc_id)
        if not resolved:
            raise HTTPException(status_code=404, detail="Dokumen tidak ditemukan atau sudah kedaluwarsa.")
        file_path, filename, media_type = resolved
        return FileResponse(
            path=str(file_path),
            filename=filename,
            media_type=media_type,
        )

    @application.post("/api/v1/cloud/tts", tags=["cloud_ai"])
    async def synthesize_cloud_tts(request: Request):
        """Synthesize natural neural voice MP3 (ElevenLabs if keyed, else free Microsoft Edge Neural TTS)."""
        import re as _re
        import urllib.request as _ureq
        from fastapi.responses import Response

        try:
            body = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="Payload JSON tidak valid.")
        raw_text = str(body.get("text") or "").strip()
        if not raw_text:
            raise HTTPException(status_code=400, detail="Teks TTS kosong.")

        # Strip markdown, code blocks, LaTeX commands, and URLs for natural speech
        clean = _re.sub(r"```[\s\S]*?```", " kode program ", raw_text)
        clean = _re.sub(r"\$\$[\s\S]*?\$\$", " rumus matematika ", clean)
        clean = _re.sub(r"\$[^$\n]{1,120}\$", " rumus ", clean)
        clean = _re.sub(r"https?://\S+", " tautan ", clean)
        clean = _re.sub(r"[*_`#>\[\]|~]", " ", clean)
        clean = _re.sub(r"\s+", " ", clean).strip()[:1200]
        if not clean:
            raise HTTPException(status_code=400, detail="Tidak ada teks yang bisa dibacakan.")

        voice = str(body.get("voice") or os.getenv("WANN_TTS_VOICE") or "id-ID-ArdiNeural").strip()
        rate = str(body.get("rate") or "+4%").strip()

        # 1. Optional ElevenLabs boost if user sets ELEVENLABS_API_KEY (2x credit-saving eleven_flash_v2_5)
        el_key = (os.getenv("ELEVENLABS_API_KEY") or "").strip()
        if el_key:
            el_model = (os.getenv("ELEVENLABS_MODEL_ID") or "eleven_flash_v2_5").strip()
            primary_voice = (os.getenv("ELEVENLABS_VOICE_ID") or "pNInz6obpgDQGcFmaJgB").strip()
            # If a community voice is blocked on Free plan, auto-fallback to built-in male voice Adam
            voice_candidates = [primary_voice]
            if primary_voice != "pNInz6obpgDQGcFmaJgB":
                voice_candidates.append("pNInz6obpgDQGcFmaJgB")
            payload = json.dumps({
                "text": clean[:800],
                "model_id": el_model,
                "voice_settings": {"stability": 0.48, "similarity_boost": 0.78},
            }).encode("utf-8")
            for el_voice in voice_candidates:
                try:
                    req = _ureq.Request(
                        f"https://api.elevenlabs.io/v1/text-to-speech/{el_voice}",
                        data=payload,
                        headers={
                            "xi-api-key": el_key,
                            "Content-Type": "application/json",
                            "Accept": "audio/mpeg",
                        },
                        method="POST",
                    )
                    def _call_el(r=_ureq.Request) -> bytes:
                        with _ureq.urlopen(req, timeout=14) as resp:
                            return resp.read()
                    audio_bytes = await asyncio.to_thread(_call_el)
                    if audio_bytes and len(audio_bytes) > 512:
                        return Response(content=audio_bytes, media_type="audio/mpeg")
                except Exception:
                    continue

        # 2. Default: Free Microsoft Azure Neural Voice via edge-tts (natural, near-ElevenLabs, 0% GPU)
        try:
            import edge_tts

            comm = edge_tts.Communicate(clean, voice=voice, rate=rate)
            chunks: list[bytes] = []
            async for chunk in comm.stream():
                if chunk.get("type") == "audio" and chunk.get("data"):
                    chunks.append(chunk["data"])
            mp3_bytes = b"".join(chunks)
            if not mp3_bytes:
                raise RuntimeError("Empty audio stream")
            return Response(content=mp3_bytes, media_type="audio/mpeg")
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Gagal membuat audio neural TTS: {exc}")

    # -----------------------------------------------------------------------
    # WebSocket Relay Endpoints
    # -----------------------------------------------------------------------

    async def _authenticate_ws_handshake(
        websocket: WebSocket,
        *,
        token: str | None,
        expected_sub: Literal["mobile", "agent"],
    ) -> tuple[TokenClaims, PairedDeviceRecord] | None:
        """Strictly validate JWT, revocation state, and SQLite device record before accepting WS."""
        if not token:
            await websocket.close(code=WS_CLOSE_UNAUTHORIZED, reason="Missing token query parameter")
            return None

        try:
            claims = verify_jwt_token(
                token,
                settings=settings,
                revocation_registry=revocation_registry,
                expected_sub=expected_sub,
            )
        except TokenVerificationError:
            await websocket.close(code=WS_CLOSE_UNAUTHORIZED, reason="Invalid or revoked token")
            return None

        device = await pairing_store.get_device(claims.device_id)
        if device is None or device.is_revoked:
            await websocket.close(code=WS_CLOSE_UNAUTHORIZED, reason="Device unknown or revoked")
            return None

        expected_jti = device.mobile_jti if expected_sub == "mobile" else device.agent_jti
        if claims.jti != expected_jti:
            await websocket.close(code=WS_CLOSE_UNAUTHORIZED, reason="Superseded token JTI")
            return None

        return claims, device

    @application.websocket("/ws/agent")
    async def ws_agent_endpoint(
        websocket: WebSocket,
        token: str | None = Query(default=None),
    ) -> None:
        """Isolated WebSocket relay endpoint for Laptop Agent (`/ws/agent?token=...`)."""
        auth_result = await _authenticate_ws_handshake(
            websocket,
            token=token,
            expected_sub="agent",
        )
        if auth_result is None:
            return

        claims, device = auth_result
        session = await ws_manager.connect_agent(
            websocket=websocket,
            device_id=claims.device_id,
            jti=claims.jti,
            hostname=device.hostname,
        )
        try:
            while True:
                raw_text = await websocket.receive_text()
                await ws_manager.handle_raw_message(session, raw_text)
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            await ws_manager.disconnect_agent(session)

    @application.websocket("/ws/mobile")
    async def ws_mobile_endpoint(
        websocket: WebSocket,
        token: str | None = Query(default=None),
    ) -> None:
        """Isolated WebSocket relay endpoint for Mobile App (`/ws/mobile?token=...`)."""
        auth_result = await _authenticate_ws_handshake(
            websocket,
            token=token,
            expected_sub="mobile",
        )
        if auth_result is None:
            return

        claims, device = auth_result
        session = await ws_manager.connect_mobile(
            websocket=websocket,
            device_id=claims.device_id,
            jti=claims.jti,
            hostname=device.hostname,
        )
        try:
            while True:
                raw_text = await websocket.receive_text()
                await ws_manager.handle_raw_message(session, raw_text)
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            await ws_manager.disconnect_mobile(session)

    # -----------------------------------------------------------------------
    # Binary WebSocket MJPEG Live Screen Push (Zero Base64 / Zero Polling RTT)
    # -----------------------------------------------------------------------
    stream_viewers: dict[str, set[WebSocket]] = {}
    stream_agents: dict[str, WebSocket] = {}

    async def _notify_stream_agent(device_id: str, signal: str) -> None:
        agent_ws = stream_agents.get(device_id)
        if agent_ws is None:
            return
        try:
            await agent_ws.send_text(signal)
        except Exception:
            if stream_agents.get(device_id) is agent_ws:
                stream_agents.pop(device_id, None)

    @application.websocket("/ws/stream/agent")
    async def ws_stream_agent_endpoint(
        websocket: WebSocket,
        token: str | None = Query(default=None),
    ) -> None:
        """Dedicated binary JPEG push socket from Laptop Agent."""
        auth_result = await _authenticate_ws_handshake(
            websocket,
            token=token,
            expected_sub="agent",
        )
        if auth_result is None:
            return

        claims, _device = auth_result
        device_id = claims.device_id
        await websocket.accept()
        stream_agents[device_id] = websocket
        if stream_viewers.get(device_id):
            await _notify_stream_agent(device_id, "start")
        try:
            while True:
                frame = await websocket.receive_bytes()
                viewers = stream_viewers.get(device_id)
                if not viewers:
                    continue
                dead: list[WebSocket] = []
                for viewer in list(viewers):
                    try:
                        await viewer.send_bytes(frame)
                    except Exception:
                        dead.append(viewer)
                for viewer in dead:
                    viewers.discard(viewer)
                if not viewers:
                    await _notify_stream_agent(device_id, "stop")
        except WebSocketDisconnect:
            pass
        except Exception:
            pass
        finally:
            if stream_agents.get(device_id) is websocket:
                stream_agents.pop(device_id, None)

    @application.websocket("/ws/stream/mobile")
    async def ws_stream_mobile_endpoint(
        websocket: WebSocket,
        token: str | None = Query(default=None),
    ) -> None:
        """Dedicated binary JPEG push socket to Mobile App viewer."""
        auth_result = await _authenticate_ws_handshake(
            websocket,
            token=token,
            expected_sub="mobile",
        )
        if auth_result is None:
            return

        claims, _device = auth_result
        device_id = claims.device_id
        await websocket.accept()
        viewers = stream_viewers.setdefault(device_id, set())
        was_empty = len(viewers) == 0
        viewers.add(websocket)
        if was_empty:
            await _notify_stream_agent(device_id, "start")
        try:
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            pass
        except Exception:
            pass
        finally:
            viewers.discard(websocket)
            if not viewers:
                stream_viewers.pop(device_id, None)
                await _notify_stream_agent(device_id, "stop")

    # -----------------------------------------------------------------------
    # Binary WebSocket MJPEG Laptop Camera Push (30 FPS Realtime, Zero Polling)
    # -----------------------------------------------------------------------
    camera_viewers: dict[str, set[WebSocket]] = {}
    camera_agents: dict[str, WebSocket] = {}

    async def _notify_camera_agent(device_id: str, signal: str) -> None:
        agent_ws = camera_agents.get(device_id)
        if agent_ws is None:
            return
        try:
            await agent_ws.send_text(signal)
        except Exception:
            if camera_agents.get(device_id) is agent_ws:
                camera_agents.pop(device_id, None)

    @application.websocket("/ws/camera/agent")
    async def ws_camera_agent_endpoint(
        websocket: WebSocket,
        token: str | None = Query(default=None),
    ) -> None:
        """Dedicated binary JPEG push socket from Laptop Agent webcam."""
        auth_result = await _authenticate_ws_handshake(
            websocket,
            token=token,
            expected_sub="agent",
        )
        if auth_result is None:
            return

        claims, _device = auth_result
        device_id = claims.device_id
        await websocket.accept()
        camera_agents[device_id] = websocket
        if camera_viewers.get(device_id):
            await _notify_camera_agent(device_id, "start")
        try:
            while True:
                frame = await websocket.receive_bytes()
                viewers = camera_viewers.get(device_id)
                if not viewers:
                    await _notify_camera_agent(device_id, "stop")
                    continue
                dead: list[WebSocket] = []
                for viewer in list(viewers):
                    try:
                        await viewer.send_bytes(frame)
                    except Exception:
                        dead.append(viewer)
                for viewer in dead:
                    viewers.discard(viewer)
                if not viewers:
                    await _notify_camera_agent(device_id, "stop")
        except WebSocketDisconnect:
            pass
        except Exception:
            pass
        finally:
            if camera_agents.get(device_id) is websocket:
                camera_agents.pop(device_id, None)

    @application.websocket("/ws/camera/mobile")
    async def ws_camera_mobile_endpoint(
        websocket: WebSocket,
        token: str | None = Query(default=None),
    ) -> None:
        """Dedicated binary JPEG push socket to Mobile App webcam viewer."""
        auth_result = await _authenticate_ws_handshake(
            websocket,
            token=token,
            expected_sub="mobile",
        )
        if auth_result is None:
            return

        claims, _device = auth_result
        device_id = claims.device_id
        await websocket.accept()
        viewers = camera_viewers.setdefault(device_id, set())
        was_empty = len(viewers) == 0
        viewers.add(websocket)
        if was_empty:
            await _notify_camera_agent(device_id, "start")
        try:
            while True:
                msg = await websocket.receive_text()
                if msg.strip().lower() == "stop":
                    break
        except (WebSocketDisconnect, RuntimeError):
            pass
        except Exception:
            pass
        finally:
            viewers.discard(websocket)
            if not viewers:
                camera_viewers.pop(device_id, None)
                await _notify_camera_agent(device_id, "stop")

    return application


app = create_app()
