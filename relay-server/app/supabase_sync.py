"""Optional Supabase PostgreSQL + Realtime Sync Client for Wann Relay Server.

Activates automatically when `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY`
are set in environment variables. Mirrors Cloud Smart Chat messages and
24/7 Cloud Schedules into Supabase so:
1. Supabase Realtime broadcasts live updates across devices.
2. Chat history & schedules persist even on ephemeral free-tier Docker hosts.
3. Periodic writes/pings keep Supabase Free Tier awake (never auto-paused).
"""

from __future__ import annotations

import logging
import os
from typing import Any
import uuid

import httpx


class SupabaseSyncClient:
    """Zero-dependency async PostgREST client using `httpx`."""

    def __init__(self, *, logger: logging.Logger) -> None:
        self._logger = logger
        self._url = (os.getenv("SUPABASE_URL") or "").strip().rstrip("/")
        self._key = (
            os.getenv("SUPABASE_SERVICE_ROLE_KEY")
            or os.getenv("SUPABASE_SECRET_KEY")
            or os.getenv("SUPABASE_KEY")
            or ""
        ).strip()
        self._client: httpx.AsyncClient | None = None

    @property
    def enabled(self) -> bool:
        return bool(self._url and self._key)

    def _headers(self, *, prefer: str = "return=minimal") -> dict[str, str]:
        return {
            "apikey": self._key,
            "Authorization": f"Bearer {self._key}",
            "Content-Type": "application/json",
            "Prefer": prefer,
        }

    async def start(self) -> None:
        if not self.enabled:
            self._logger.info("Supabase Sync: nonaktif (SUPABASE_URL belum diset — memakai SQLite lokal)")
            return
        self._client = httpx.AsyncClient(timeout=10.0)
        self._logger.info("Supabase Sync + Realtime: AKTIF (%s)", self._url)

    async def stop(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def record_chat_turn(
        self,
        *,
        device_id: str,
        user_prompt: str,
        assistant_reply: str,
        routed_tier: str,
        model_used: str,
        session_id: str = "cloud_default",
    ) -> None:
        """Persist a Cloud Smart Chat user + assistant pair to `wann_chat_messages`."""
        if not self.enabled or self._client is None:
            return
        rows = [
            {
                "id": f"msg_{uuid.uuid4().hex[:14]}",
                "session_id": session_id,
                "device_id": device_id,
                "role": "user",
                "content": user_prompt[:4000],
                "routed_tier": routed_tier,
                "model_used": model_used,
                "execution_layer": "cloud",
            },
            {
                "id": f"msg_{uuid.uuid4().hex[:14]}",
                "session_id": session_id,
                "device_id": device_id,
                "role": "assistant",
                "content": assistant_reply[:8000],
                "routed_tier": routed_tier,
                "model_used": model_used,
                "execution_layer": "cloud",
            },
        ]
        try:
            await self._client.post(
                f"{self._url}/rest/v1/wann_chat_messages",
                headers=self._headers(),
                json=rows,
            )
        except Exception as exc:
            self._logger.warning("Supabase sync chat gagal (diabaikan): %s", exc)

    async def upsert_schedule(self, item: dict[str, Any]) -> None:
        """Upsert a 24/7 Cloud Schedule row into `wann_cloud_schedules`."""
        if not self.enabled or self._client is None:
            return
        payload = {
            "id": item["id"],
            "device_id": item["device_id"],
            "title": item["title"],
            "prompt": item["prompt"],
            "cadence": item.get("cadence", "daily"),
            "time_of_day": item.get("time_of_day", "07:00"),
            "interval_minutes": int(item.get("interval_minutes", 60)),
            "connectors": item.get("connectors", []),
            "enabled": bool(item.get("enabled", True)),
            "last_status": item.get("last_status", "scheduled"),
            "last_result": str(item.get("last_result") or "")[:4000],
            "run_count": int(item.get("run_count", 0)),
            "last_run_at": item.get("last_run_at"),
            "next_run_at": item.get("next_run_at"),
        }
        try:
            await self._client.post(
                f"{self._url}/rest/v1/wann_cloud_schedules",
                headers=self._headers(prefer="resolution=merge-duplicates,return=minimal"),
                json=payload,
            )
        except Exception as exc:
            self._logger.warning("Supabase upsert schedule gagal (diabaikan): %s", exc)

    async def delete_schedule(self, schedule_id: str) -> None:
        if not self.enabled or self._client is None:
            return
        try:
            await self._client.delete(
                f"{self._url}/rest/v1/wann_cloud_schedules",
                params={"id": f"eq.{schedule_id}"},
                headers=self._headers(),
            )
        except Exception as exc:
            self._logger.warning("Supabase delete schedule gagal (diabaikan): %s", exc)
