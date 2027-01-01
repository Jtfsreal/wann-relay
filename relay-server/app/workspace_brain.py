"""WannFlow Workspace Brain — Cloud Memory, Claude-style Projects, and Custom /Skills.

Supports fast local SQLite storage with optional automatic Supabase REST sync
(tables: wann_memories, wann_projects, wann_skills) so it works immediately
out-of-the-box without requiring manual DB setup while scaling to 24/7 cloud sync.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any

_DB_PATH = Path(os.getenv("WANN_BRAIN_DB_PATH") or "/tmp/wann_workspace_brain.db")

_STARTER_SKILLS = [
    {
        "slug": "ringkas",
        "title": "Ringkas Cepat",
        "description": "Ubah teks panjang jadi poin inti yang padat & mudah dipindai",
        "instructions": (
            "Ringkas materi dari pengguna secara padat, terstruktur, dan langsung ke inti. "
            "Gunakan maksimal 5 poin utama, sorot angka/fakta penting, dan akhiri dengan 1 kalimat kesimpulan actionable."
        ),
    },
    {
        "slug": "esai",
        "title": "Penulis Esai Kompetisi",
        "description": "Susun kerangka atau paragraf esai ilmiah tajam dengan alur argumentasi kuat",
        "instructions": (
            "Bertindak sebagai mentor & penulis esai nasional. Tulis dengan bahasa Indonesia baku yang mengalir, "
            "argumentasi berbasis data/mekanisme konkret, tanpa klise AI, dan struktur tesis-argumen-solusi yang tajam."
        ),
    },
    {
        "slug": "koding",
        "title": "Senior Engineer",
        "description": "Tulis, debug, atau refactor kode bersih siap pakai tanpa basa-basi",
        "instructions": (
            "Bertindak sebagai Senior Software Engineer. Berikan kode yang bersih, lengkap, aman dari edge-case, "
            "dan jelaskan secara ringkas alasan teknis atau cara menjalankannya."
        ),
    },
]

_REMEMBER_RE = re.compile(
    r"(?i)^(?:tolong\s+)?(?:ingat(?:\s+ya)?|simpan\s+ke\s+memori|catat\s+di\s+memori|jangan\s+lupa)\s*[:,-]?\s*(.{6,260})$"
)


def _conn() -> sqlite3.Connection:
    _DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(_DB_PATH))
    con.row_factory = sqlite3.Row
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS wann_memories (
            id TEXT PRIMARY KEY,
            device_id TEXT NOT NULL,
            content TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT 'general',
            created_at INTEGER NOT NULL
        )
        """
    )
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS wann_projects (
            id TEXT PRIMARY KEY,
            device_id TEXT NOT NULL,
            name TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            instructions TEXT NOT NULL DEFAULT '',
            files_json TEXT NOT NULL DEFAULT '[]',
            memory_notes TEXT NOT NULL DEFAULT '',
            updated_at INTEGER NOT NULL
        )
        """
    )
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS wann_skills (
            id TEXT PRIMARY KEY,
            device_id TEXT NOT NULL,
            slug TEXT NOT NULL,
            title TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            instructions TEXT NOT NULL,
            updated_at INTEGER NOT NULL
        )
        """
    )
    con.commit()
    return con


def _supabase_creds() -> tuple[str, str]:
    url = (os.getenv("SUPABASE_URL") or "").strip().rstrip("/")
    key = (
        os.getenv("SUPABASE_SERVICE_ROLE_KEY")
        or os.getenv("SUPABASE_ANON_KEY")
        or ""
    ).strip()
    return url, key


def _sb_upsert(table: str, row: dict[str, Any]) -> None:
    url, key = _supabase_creds()
    if not url or not key:
        return
    try:
        req = urllib.request.Request(
            f"{url}/rest/v1/{table}",
            data=json.dumps(row).encode("utf-8"),
            headers={
                "apikey": key,
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
                "Prefer": "resolution=merge-duplicates,return=minimal",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5):
            pass
    except Exception:
        pass


def _sb_delete(table: str, row_id: str) -> None:
    url, key = _supabase_creds()
    if not url or not key:
        return
    try:
        req = urllib.request.Request(
            f"{url}/rest/v1/{table}?id=eq.{row_id}",
            headers={"apikey": key, "Authorization": f"Bearer {key}"},
            method="DELETE",
        )
        with urllib.request.urlopen(req, timeout=5):
            pass
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Cloud Memories
# ---------------------------------------------------------------------------


def list_memories(device_id: str) -> list[dict[str, Any]]:
    with _conn() as con:
        rows = con.execute(
            "SELECT id, content, category, created_at FROM wann_memories WHERE device_id = ? ORDER BY created_at DESC LIMIT 60",
            (device_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def add_memory(device_id: str, content: str, category: str = "general") -> dict[str, Any]:
    clean = content.strip()[:400]
    row = {
        "id": uuid.uuid4().hex[:12],
        "device_id": device_id,
        "content": clean,
        "category": (category or "general").strip()[:32],
        "created_at": int(time.time()),
    }
    with _conn() as con:
        con.execute(
            "INSERT OR REPLACE INTO wann_memories (id, device_id, content, category, created_at) VALUES (?, ?, ?, ?, ?)",
            (row["id"], row["device_id"], row["content"], row["category"], row["created_at"]),
        )
    _sb_upsert("wann_memories", row)
    return row


def delete_memory(device_id: str, memory_id: str) -> bool:
    with _conn() as con:
        cur = con.execute(
            "DELETE FROM wann_memories WHERE device_id = ? AND id = ?",
            (device_id, memory_id),
        )
    _sb_delete("wann_memories", memory_id)
    return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Claude-style Projects
# ---------------------------------------------------------------------------


def list_projects(device_id: str) -> list[dict[str, Any]]:
    with _conn() as con:
        rows = con.execute(
            "SELECT id, name, description, instructions, files_json, memory_notes, updated_at FROM wann_projects WHERE device_id = ? ORDER BY updated_at DESC LIMIT 40",
            (device_id,),
        ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        try:
            d["files"] = json.loads(d.pop("files_json") or "[]")
        except Exception:
            d["files"] = []
        out.append(d)
    return out


def upsert_project(device_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    pid = str(payload.get("id") or "").strip() or uuid.uuid4().hex[:12]
    name = str(payload.get("name") or "Proyek Baru").strip()[:80]
    description = str(payload.get("description") or "").strip()[:300]
    instructions = str(payload.get("instructions") or "").strip()[:4000]
    memory_notes = str(payload.get("memory_notes") or "").strip()[:3000]
    raw_files = payload.get("files")
    files = raw_files if isinstance(raw_files, list) else []
    files_json = json.dumps(files[:15], ensure_ascii=False)
    now = int(time.time())
    with _conn() as con:
        con.execute(
            """
            INSERT OR REPLACE INTO wann_projects
            (id, device_id, name, description, instructions, files_json, memory_notes, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (pid, device_id, name, description, instructions, files_json, memory_notes, now),
        )
    row = {
        "id": pid,
        "device_id": device_id,
        "name": name,
        "description": description,
        "instructions": instructions,
        "files_json": files_json,
        "memory_notes": memory_notes,
        "updated_at": now,
    }
    _sb_upsert("wann_projects", row)
    return {**row, "files": files[:15]}


def delete_project(device_id: str, project_id: str) -> bool:
    with _conn() as con:
        cur = con.execute(
            "DELETE FROM wann_projects WHERE device_id = ? AND id = ?",
            (device_id, project_id),
        )
    _sb_delete("wann_projects", project_id)
    return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Custom Slash Skills (/nama_skill)
# ---------------------------------------------------------------------------


def _ensure_starter_skills(device_id: str) -> None:
    with _conn() as con:
        cnt = con.execute(
            "SELECT COUNT(1) FROM wann_skills WHERE device_id = ?",
            (device_id,),
        ).fetchone()[0]
        if cnt == 0:
            now = int(time.time())
            for s in _STARTER_SKILLS:
                con.execute(
                    """
                    INSERT INTO wann_skills (id, device_id, slug, title, description, instructions, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (uuid.uuid4().hex[:12], device_id, s["slug"], s["title"], s["description"], s["instructions"], now),
                )


def list_skills(device_id: str) -> list[dict[str, Any]]:
    _ensure_starter_skills(device_id)
    with _conn() as con:
        rows = con.execute(
            "SELECT id, slug, title, description, instructions, updated_at FROM wann_skills WHERE device_id = ? ORDER BY slug ASC LIMIT 50",
            (device_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def upsert_skill(device_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    sid = str(payload.get("id") or "").strip() or uuid.uuid4().hex[:12]
    raw_slug = str(payload.get("slug") or payload.get("title") or "skill").strip().lower()
    slug = re.sub(r"[^a-z0-9_-]+", "_", raw_slug).strip("_")[:32] or "skill"
    title = str(payload.get("title") or slug).strip()[:80]
    description = str(payload.get("description") or "").strip()[:200]
    instructions = str(payload.get("instructions") or "").strip()[:6000]
    now = int(time.time())
    with _conn() as con:
        con.execute(
            """
            INSERT OR REPLACE INTO wann_skills
            (id, device_id, slug, title, description, instructions, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (sid, device_id, slug, title, description, instructions, now),
        )
    row = {
        "id": sid,
        "device_id": device_id,
        "slug": slug,
        "title": title,
        "description": description,
        "instructions": instructions,
        "updated_at": now,
    }
    _sb_upsert("wann_skills", row)
    return row


def delete_skill(device_id: str, skill_id: str) -> bool:
    with _conn() as con:
        cur = con.execute(
            "DELETE FROM wann_skills WHERE device_id = ? AND id = ?",
            (device_id, skill_id),
        )
    _sb_delete("wann_skills", skill_id)
    return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Prompt Context Injection (Memory + Project + /Skill)
# ---------------------------------------------------------------------------


def build_brain_context(
    *,
    device_id: str,
    prompt: str,
    memory_enabled: bool = True,
    client_memories: list[str] | None = None,
    client_project: dict[str, Any] | None = None,
    client_skills: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Resolve active /skill command, project instructions/files, and memories."""
    sections: list[str] = []
    thinking_notes: list[str] = []
    clean_prompt = prompt.strip()
    saved_memory_text = ""

    # 1. Explicit "ingat ya ..." auto-save to Cloud Memory
    if memory_enabled:
        m = _REMEMBER_RE.match(clean_prompt)
        if m:
            fact = m.group(1).strip()
            add_memory(device_id, fact, category="user_explicit")
            saved_memory_text = fact
            thinking_notes.append("MEMORY: Menyimpan fakta baru ke Memori Cloud")

    # 2. Detect /slug slash-skill invocation
    all_skills = list(client_skills or []) + list_skills(device_id)
    skill_map: dict[str, dict[str, Any]] = {}
    for sk in all_skills:
        sl = str(sk.get("slug") or "").strip().lower()
        if sl and sl not in skill_map:
            skill_map[sl] = sk

    slash_match = re.match(r"^/([a-zA-Z0-9_-]{2,32})(?:\s+([\s\S]*))?$", clean_prompt)
    matched_skill: dict[str, Any] | None = None
    if slash_match:
        slug = slash_match.group(1).lower()
        rest = (slash_match.group(2) or "").strip()
        if slug in skill_map:
            matched_skill = skill_map[slug]
            if rest:
                clean_prompt = rest
            sections.append(
                f"=== ACTIVE CUSTOM SKILL: /{slug} ({matched_skill.get('title', slug)}) ===\n"
                f"{matched_skill.get('instructions', '')}"
            )
            thinking_notes.append(f"SKILL: Menjalankan custom skill /{slug}")

    # 3. Project context (Claude-style Instructions + Files + Project Memory)
    if isinstance(client_project, dict) and client_project.get("name"):
        p_lines = [f"=== ACTIVE PROJECT: {client_project.get('name')} ==="]
        if client_project.get("description"):
            p_lines.append(f"Deskripsi: {client_project['description']}")
        if client_project.get("instructions"):
            p_lines.append(f"Instruksi Khusus Proyek:\n{client_project['instructions']}")
        if client_project.get("memory_notes"):
            p_lines.append(f"Memori Proyek:\n{client_project['memory_notes']}")
        p_files = client_project.get("files")
        if isinstance(p_files, list) and p_files:
            p_lines.append("File Referensi Proyek:")
            for f in p_files[:6]:
                if isinstance(f, dict):
                    fname = str(f.get("name") or "file")
                    fcontent = str(f.get("content") or "")[:1500]
                    p_lines.append(f"- [{fname}]: {fcontent}")
        sections.append("\n".join(p_lines))
        thinking_notes.append(f"PROJECT: Memuat konteks proyek '{client_project.get('name')}'")

    # 4. Global Cloud Memories
    if memory_enabled:
        mem_texts: list[str] = []
        seen: set[str] = set()
        for item in (client_memories or []):
            t = str(item).strip()
            if t and t.lower() not in seen:
                seen.add(t.lower())
                mem_texts.append(t)
        for row in list_memories(device_id):
            t = str(row.get("content") or "").strip()
            if t and t.lower() not in seen:
                seen.add(t.lower())
                mem_texts.append(t)
        if mem_texts:
            sections.append(
                "=== MEMORI PENGGUNA (INGAT & GUNAKAN SECARA NATURAL) ===\n"
                + "\n".join(f"- {m}" for m in mem_texts[:25])
            )

    return {
        "clean_prompt": clean_prompt,
        "extra_context": "\n\n".join(sections),
        "thinking_notes": thinking_notes,
        "matched_skill": matched_skill.get("slug") if matched_skill else "",
        "saved_memory": saved_memory_text,
    }
