"""24/7 Cloud Scheduled Tasks Engine for Wann Relay Server.

Runs inside the FastAPI Relay Server so scheduled AI prompts, research monitors,
and reminders execute autonomously in the cloud even when the user's Windows
laptop is powered off. When the mobile app connects (or is online), results are
pushed immediately via `proactive.alert` WebSocket envelopes and stored in SQLite.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import sqlite3
from typing import Any, Literal
import urllib.error
import urllib.request
import uuid

from app.models import (
    AlertSeverity,
    CommandExecutePayload,
    MessageType,
    ProactiveAlertPayload,
    RequestedBy,
    SenderRole,
    build_envelope,
    utc_now_iso,
)

CadenceType = Literal["once", "daily", "weekly", "interval"]

# Default local timezone offset (WITA / UTC+8 Banjarmasin)
DEFAULT_TZ_OFFSET_HOURS = 8

CLOUD_WORKSPACE_SYSTEM_PROMPT = (
    "Kamu adalah Wann AI Cloud Scheduler — asisten AI multimodal interaktif yang berjalan 24/7 di cloud "
    "walaupun komputer/laptop pengguna sedang mati. Berikan jawaban terstruktur, ringkas, akurat, dalam "
    "bahasa Indonesia (mata uang IDR, satuan metrik, konteks lokal Indonesia). Jangan mengarang fakta; "
    "jika memakai pencarian web, sajikan ringkasan poin penting dan sumbernya secara jelas."
)


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _compute_next_run_iso(
    *,
    cadence: str,
    time_of_day: str = "07:00",
    interval_minutes: int = 60,
    run_at_iso: str | None = None,
    tz_offset_hours: int = DEFAULT_TZ_OFFSET_HOURS,
    from_dt: datetime | None = None,
) -> str:
    """Compute the next UTC ISO-8601 execution timestamp for a schedule."""
    now = from_dt or _now_utc()
    tz = timezone(timedelta(hours=tz_offset_hours))
    now_local = now.astimezone(tz)

    if cadence == "once":
        if run_at_iso:
            try:
                parsed = datetime.fromisoformat(run_at_iso.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=tz)
                return parsed.astimezone(timezone.utc).isoformat()
            except ValueError:
                pass
        # Fallback: today/tomorrow at time_of_day
        h, m = _parse_hhmm(time_of_day)
        target_local = now_local.replace(hour=h, minute=m, second=0, microsecond=0)
        if target_local <= now_local + timedelta(seconds=10):
            target_local += timedelta(days=1)
        return target_local.astimezone(timezone.utc).isoformat()

    if cadence == "interval":
        mins = max(5, min(int(interval_minutes or 60), 10080))
        return (now + timedelta(minutes=mins)).isoformat()

    h, m = _parse_hhmm(time_of_day)
    target_local = now_local.replace(hour=h, minute=m, second=0, microsecond=0)
    if target_local <= now_local + timedelta(seconds=15):
        if cadence == "weekly":
            target_local += timedelta(days=7)
        else:
            target_local += timedelta(days=1)
    return target_local.astimezone(timezone.utc).isoformat()


def _parse_hhmm(raw: str) -> tuple[int, int]:
    try:
        parts = (raw or "07:00").strip().split(":")
        h = max(0, min(23, int(parts[0])))
        m = max(0, min(59, int(parts[1]) if len(parts) > 1 else 0))
        return h, m
    except Exception:
        return 7, 0


def _call_gemini_cloud_sync(
    *,
    api_key: str,
    prompt: str,
    title: str,
    connectors: list[str],
    model: str = "gemini-2.5-flash",
) -> str:
    """Call Gemini REST API directly from the cloud relay server (stdlib urllib)."""
    if not api_key:
        return (
            f"[Pengingat Terjadwal: {title}]\n"
            f"Tugas '{title}' dieksekusi di Cloud Relay saat laptop mati.\n"
            "Tip: Atur GEMINI_API_KEY di relay-server/.env (atau isi API key saat membuat jadwal) "
            "agar Wann Cloud dapat meriset & menyusun jawaban AI secara otomatis."
        )

    endpoint = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:generateContent?key={api_key}"
    )
    payload: dict[str, Any] = {
        "systemInstruction": {
            "parts": [{"text": CLOUD_WORKSPACE_SYSTEM_PROMPT}],
        },
        "contents": [
            {
                "role": "user",
                "parts": [
                    {
                        "text": (
                            f"[TUGAS TERJADWAL CLOUD: {title}]\n"
                            f"Konektor aktif: {', '.join(connectors) if connectors else 'cloud_ai'}\n"
                            f"Instruksi pengguna:\n{prompt}"
                        )
                    }
                ],
            }
        ],
        "generationConfig": {"temperature": 0.3},
    }
    if "web_search" in {c.lower() for c in connectors}:
        payload["tools"] = [{"google_search": {}}]

    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=40) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw)
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:300]
        return f"Gagal memanggil Gemini Cloud (HTTP {exc.code}): {err_body}"
    except Exception as exc:
        return f"Gagal memanggil Gemini Cloud: {exc}"

    candidates = data.get("candidates") or []
    if not candidates:
        return "Gemini Cloud tidak mengembalikan teks jawaban."
    parts = ((candidates[0].get("content") or {}).get("parts")) or []
    texts = [str(p.get("text") or "").strip() for p in parts if p.get("text")]
    return "\n".join(t for t in texts if t) or "Tugas selesai dijalankan di Cloud."


class CloudSchedulerService:
    """SQLite-backed 24/7 Cloud Scheduler integrated into Wann Relay Server."""

    def __init__(
        self,
        *,
        db_path: str,
        ws_manager: Any,
        logger: logging.Logger,
    ) -> None:
        self._db_path = Path(db_path)
        self._ws_manager = ws_manager
        self._logger = logger
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._default_gemini_key = (
            os.getenv("GEMINI_API_KEY") or os.getenv("WANN_CLOUD_GEMINI_KEY") or ""
        ).strip()
        self._default_gemini_model = (
            os.getenv("WANN_CLOUD_GEMINI_MODEL") or "gemini-2.5-flash"
        ).strip()

    def _connect(self) -> sqlite3.Connection:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self._db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def initialize_sync(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS cloud_schedules (
                    id TEXT PRIMARY KEY,
                    device_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    prompt TEXT NOT NULL,
                    cadence TEXT NOT NULL DEFAULT 'daily',
                    time_of_day TEXT NOT NULL DEFAULT '07:00',
                    interval_minutes INTEGER NOT NULL DEFAULT 60,
                    run_at_iso TEXT,
                    connectors_json TEXT NOT NULL DEFAULT '["web_search"]',
                    execution_mode TEXT NOT NULL DEFAULT 'cloud_auto',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    api_key TEXT DEFAULT '',
                    last_run_at TEXT,
                    next_run_at TEXT NOT NULL,
                    last_status TEXT DEFAULT 'scheduled',
                    last_result TEXT DEFAULT '',
                    run_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_sched_device ON cloud_schedules(device_id)"
            )
            conn.commit()

    async def start(self) -> None:
        await asyncio.to_thread(self.initialize_sync)
        self._stop_event.clear()
        self._task = asyncio.create_task(self._runner_loop(), name="wann-cloud-scheduler")
        self._logger.info("Cloud Scheduler 24/7 aktif (db=%s)", self._db_path)

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        try:
            connectors = json.loads(row["connectors_json"] or "[]")
        except Exception:
            connectors = []
        return {
            "id": row["id"],
            "device_id": row["device_id"],
            "title": row["title"],
            "prompt": row["prompt"],
            "cadence": row["cadence"],
            "time_of_day": row["time_of_day"],
            "interval_minutes": int(row["interval_minutes"] or 60),
            "run_at_iso": row["run_at_iso"],
            "connectors": connectors if isinstance(connectors, list) else [],
            "execution_mode": row["execution_mode"] or "cloud_auto",
            "enabled": bool(row["enabled"]),
            "has_api_key": bool((row["api_key"] or "").strip()),
            "last_run_at": row["last_run_at"],
            "next_run_at": row["next_run_at"],
            "last_status": row["last_status"] or "scheduled",
            "last_result": row["last_result"] or "",
            "run_count": int(row["run_count"] or 0),
            "created_at": row["created_at"],
        }

    async def list_schedules(self, device_id: str) -> list[dict[str, Any]]:
        def _query() -> list[dict[str, Any]]:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM cloud_schedules WHERE device_id = ? ORDER BY created_at DESC",
                    (device_id,),
                ).fetchall()
                return [self._row_to_dict(r) for r in rows]

        return await asyncio.to_thread(_query)

    async def create_schedule(
        self,
        *,
        device_id: str,
        title: str,
        prompt: str,
        cadence: str = "daily",
        time_of_day: str = "07:00",
        interval_minutes: int = 60,
        run_at_iso: str | None = None,
        connectors: list[str] | None = None,
        execution_mode: str = "cloud_auto",
        api_key: str = "",
    ) -> dict[str, Any]:
        sched_id = f"sch_{uuid.uuid4().hex[:10]}"
        now_iso = utc_now_iso()
        next_run = _compute_next_run_iso(
            cadence=cadence,
            time_of_day=time_of_day,
            interval_minutes=interval_minutes,
            run_at_iso=run_at_iso,
        )
        conn_list = connectors if connectors is not None else ["web_search"]

        def _insert() -> dict[str, Any]:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO cloud_schedules (
                        id, device_id, title, prompt, cadence, time_of_day,
                        interval_minutes, run_at_iso, connectors_json, execution_mode,
                        enabled, api_key, next_run_at, last_status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, 'scheduled', ?)
                    """,
                    (
                        sched_id,
                        device_id,
                        title.strip()[:120] or "Tugas Terjadwal",
                        prompt.strip(),
                        cadence,
                        time_of_day or "07:00",
                        max(5, int(interval_minutes or 60)),
                        run_at_iso,
                        json.dumps(conn_list, ensure_ascii=False),
                        execution_mode or "cloud_auto",
                        (api_key or "").strip(),
                        next_run,
                        now_iso,
                    ),
                )
                conn.commit()
                row = conn.execute(
                    "SELECT * FROM cloud_schedules WHERE id = ?",
                    (sched_id,),
                ).fetchone()
                return self._row_to_dict(row)

        return await asyncio.to_thread(_insert)

    async def update_schedule(
        self,
        *,
        device_id: str,
        schedule_id: str,
        updates: dict[str, Any],
    ) -> dict[str, Any] | None:
        def _update() -> dict[str, Any] | None:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM cloud_schedules WHERE id = ? AND device_id = ?",
                    (schedule_id, device_id),
                ).fetchone()
                if row is None:
                    return None
                title = str(updates.get("title", row["title"])).strip()[:120]
                prompt = str(updates.get("prompt", row["prompt"])).strip()
                cadence = str(updates.get("cadence", row["cadence"]))
                time_of_day = str(updates.get("time_of_day", row["time_of_day"]))
                interval_minutes = max(
                    5, int(updates.get("interval_minutes", row["interval_minutes"]) or 60)
                )
                enabled = 1 if updates.get("enabled", bool(row["enabled"])) else 0
                connectors_json = (
                    json.dumps(updates["connectors"], ensure_ascii=False)
                    if "connectors" in updates and isinstance(updates["connectors"], list)
                    else row["connectors_json"]
                )
                recompute_next = any(
                    k in updates for k in ("cadence", "time_of_day", "interval_minutes", "run_at_iso")
                ) or (enabled == 1 and not bool(row["enabled"]))
                next_run_at = (
                    _compute_next_run_iso(
                        cadence=cadence,
                        time_of_day=time_of_day,
                        interval_minutes=interval_minutes,
                        run_at_iso=updates.get("run_at_iso", row["run_at_iso"]),
                    )
                    if recompute_next
                    else row["next_run_at"]
                )
                conn.execute(
                    """
                    UPDATE cloud_schedules
                    SET title = ?, prompt = ?, cadence = ?, time_of_day = ?,
                        interval_minutes = ?, connectors_json = ?, enabled = ?, next_run_at = ?
                    WHERE id = ? AND device_id = ?
                    """,
                    (
                        title,
                        prompt,
                        cadence,
                        time_of_day,
                        interval_minutes,
                        connectors_json,
                        enabled,
                        next_run_at,
                        schedule_id,
                        device_id,
                    ),
                )
                conn.commit()
                updated = conn.execute(
                    "SELECT * FROM cloud_schedules WHERE id = ?",
                    (schedule_id,),
                ).fetchone()
                return self._row_to_dict(updated) if updated else None

        return await asyncio.to_thread(_update)

    async def delete_schedule(self, *, device_id: str, schedule_id: str) -> bool:
        def _delete() -> bool:
            with self._connect() as conn:
                cur = conn.execute(
                    "DELETE FROM cloud_schedules WHERE id = ? AND device_id = ?",
                    (schedule_id, device_id),
                )
                conn.commit()
                return cur.rowcount > 0

        return await asyncio.to_thread(_delete)

    async def run_schedule_now(
        self, *, device_id: str, schedule_id: str
    ) -> dict[str, Any] | None:
        def _fetch() -> dict[str, Any] | None:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM cloud_schedules WHERE id = ? AND device_id = ?",
                    (schedule_id, device_id),
                ).fetchone()
                if row is None:
                    return None
                item = self._row_to_dict(row)
                item["_raw_api_key"] = row["api_key"] or ""
                return item

        item = await asyncio.to_thread(_fetch)
        if item is None:
            return None
        return await self._execute_item(item, advance_schedule=False)

    async def _runner_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                due_items = await asyncio.to_thread(self._fetch_due_items_sync)
                for item in due_items:
                    try:
                        await self._execute_item(item, advance_schedule=True)
                    except Exception as exc:
                        self._logger.warning("Gagal menjalankan jadwal cloud %s: %s", item.get("id"), exc)
            except Exception as exc:
                self._logger.warning("Cloud scheduler tick error: %s", exc)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=20.0)
            except asyncio.TimeoutError:
                continue

    def _fetch_due_items_sync(self) -> list[dict[str, Any]]:
        now_iso = _now_utc().isoformat()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM cloud_schedules
                WHERE enabled = 1 AND next_run_at <= ?
                ORDER BY next_run_at ASC
                LIMIT 10
                """,
                (now_iso,),
            ).fetchall()
            out = []
            for r in rows:
                d = self._row_to_dict(r)
                d["_raw_api_key"] = r["api_key"] or ""
                out.append(d)
            return out

    async def _execute_item(
        self,
        item: dict[str, Any],
        *,
        advance_schedule: bool,
    ) -> dict[str, Any]:
        device_id = item["device_id"]
        sched_id = item["id"]
        title = item["title"]
        prompt = item["prompt"]
        connectors = item.get("connectors") or []
        execution_mode = item.get("execution_mode") or "cloud_auto"

        now_iso = utc_now_iso()
        agent_online = self._ws_manager.is_agent_online(device_id)
        needs_laptop = execution_mode == "laptop_preferred" or any(
            c in {"lomba_autopilot", "browser_bridge", "laptop_control"} for c in connectors
        )

        if agent_online and needs_laptop:
            # Dispatch straight to live Laptop Agent!
            cmd_env = build_envelope(
                msg_type=MessageType.COMMAND_EXECUTE,
                sender=SenderRole.RELAY,
                device_id=device_id,
                payload=CommandExecutePayload(
                    tool="ai_chat",
                    arguments={
                        "prompt": f"[Tugas Terjadwal: {title}] {prompt}",
                        "connectors": connectors,
                    },
                    requested_by=RequestedBy.AI_CHAT,
                    voice_verified=False,
                ),
            )
            sent = await self._ws_manager.send_to_agent(device_id, cmd_env)
            if sent:
                result_text = (
                    f"Dikirim ke Laptop Agent (online) pada {now_iso} untuk dieksekusi dengan tool lokal."
                )
                status_label = "dispatched_to_laptop"
            else:
                api_key = (item.get("_raw_api_key") or self._default_gemini_key).strip()
                result_text = await asyncio.to_thread(
                    _call_gemini_cloud_sync,
                    api_key=api_key,
                    prompt=prompt,
                    title=title,
                    connectors=connectors,
                    model=self._default_gemini_model,
                )
                status_label = "cloud_done"
        else:
            # Execute directly in Cloud Relay — works 24/7 even when laptop is powered OFF!
            api_key = (item.get("_raw_api_key") or self._default_gemini_key).strip()
            result_text = await asyncio.to_thread(
                _call_gemini_cloud_sync,
                api_key=api_key,
                prompt=prompt,
                title=title,
                connectors=connectors,
                model=self._default_gemini_model,
            )
            status_label = "cloud_done"

        next_enabled = 1 if item["enabled"] else 0
        next_run_at = item["next_run_at"]
        if advance_schedule:
            if item["cadence"] == "once":
                next_enabled = 0
            else:
                next_run_at = _compute_next_run_iso(
                    cadence=item["cadence"],
                    time_of_day=item["time_of_day"],
                    interval_minutes=item["interval_minutes"],
                    from_dt=_now_utc(),
                )

        def _save_result() -> dict[str, Any]:
            with self._connect() as conn:
                conn.execute(
                    """
                    UPDATE cloud_schedules
                    SET last_run_at = ?, next_run_at = ?, last_status = ?,
                        last_result = ?, run_count = run_count + 1, enabled = ?
                    WHERE id = ?
                    """,
                    (
                        now_iso,
                        next_run_at,
                        status_label,
                        result_text[:4000],
                        next_enabled,
                        sched_id,
                    ),
                )
                conn.commit()
                row = conn.execute(
                    "SELECT * FROM cloud_schedules WHERE id = ?",
                    (sched_id,),
                ).fetchone()
                return self._row_to_dict(row)

        updated = await asyncio.to_thread(_save_result)

        # Push proactive alert to connected Mobile App so user sees the result live!
        alert_env = build_envelope(
            msg_type=MessageType.PROACTIVE_ALERT,
            sender=SenderRole.RELAY,
            device_id=device_id,
            payload=ProactiveAlertPayload(
                alert_id=f"sched_{sched_id}_{int(datetime.now().timestamp())}",
                severity=AlertSeverity.INFO,
                title=f"⏰ Jadwal Cloud: {title}",
                body=result_text[:900],
            ),
        )
        await self._ws_manager.send_to_mobile(device_id, alert_env)
        return updated
