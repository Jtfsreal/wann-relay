"""Wave 4 Curated Productivity & Essential Daily-Life Plugins.

Workspace/Productivity (Key-based, auto-active when env vars set):
- Notion Search (`NOTION_API_KEY`)
- Todoist Tasks (`TODOIST_API_KEY`)
- Trello Boards (`TRELLO_API_KEY` + `TRELLO_TOKEN`)
- Resend Email (`RESEND_API_KEY` + `RESEND_FROM`)

Curated Essential Daily-Life:
- Zero-Key: Open Food Facts, DictionaryAPI.dev, Wayback Machine, Gutendex, Open Trivia DB, USGS Earthquake, Google Books (key optional)
- Key-Based: RajaOngkir Starter (`RAJAONGKIR_API_KEY`), OpenRouteService (`ORS_API_KEY`)
"""

from __future__ import annotations

import html as html_lib
import json
import os
import re
from typing import Any
import urllib.parse
import urllib.request

_NOTION_RE = re.compile(r"(?i)\b(notion|catatan\s+notion|cari\s+di\s+notion)\b")
_TODOIST_RE = re.compile(r"(?i)\b(todoist|daftar\s+todoist|tambah\s+todoist)\b")
_TRELLO_RE = re.compile(r"(?i)\b(trello|board\s+trello|kartu\s+trello)\b")
_RESEND_RE = re.compile(r"(?i)\b(kirim\s+email\s+ke|send\s+email\s+to)\s+([A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,})")
_FOOD_RE = re.compile(r"(?i)\b(kalori|nutrisi|gizi|nutri-?score|open\s*food\s*facts|kandungan\s+makanan)\b")
_DICT_RE = re.compile(r"(?i)\b(arti\s+kata\s+inggris|kamus\s+inggris|define|dictionary|pronunciation)\s+([A-Za-z\-]{2,32})")
_WAYBACK_RE = re.compile(r"(?i)\b(wayback|arsip\s+web|archive\.org|versi\s+lama\s+web)\b")
_GUTEN_RE = re.compile(r"(?i)\b(ebook\s+gratis|gutenberg|gutendex|buku\s+klasik)\b")
_TRIVIA_RE = re.compile(r"(?i)\b(soal\s+kuis|beri\s+kuis|trivia|tebak\s+pengetahuan|mode\s+kuis)\b")
_USGS_RE = re.compile(r"(?i)\b(gempa\s+dunia|gempa\s+global|usgs|gempa\s+internasional)\b")
_BOOKS_RE = re.compile(r"(?i)\b(cari\s+buku|info\s+buku|sinopsis\s+buku|isbn|google\s+books)\b")
_ONGKIR_RE = re.compile(r"(?i)\b(cek\s+ongkir|ongkos\s+kirim|rajaongkir)\b")
_ROUTE_RE = re.compile(
    r"(?i)\b(jarak\s+dari|rute\s+dari|berapa\s+km\s+dari)\s+([A-Za-z\s]{2,26}?)\s+(?:ke|menuju)\s+([A-Za-z\s]{2,26})"
)
_URL_RE = re.compile(r"https?://[^\s<>()\"']+", re.IGNORECASE)


def _get_json(url: str, *, headers: dict[str, str] | None = None, timeout: int = 9) -> Any:
    hdrs = {"User-Agent": "WannFlowCloud/2.0"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def fetch_notion_search_sync(prompt: str) -> str:
    token = (os.getenv("NOTION_API_KEY") or "").strip()
    if not token or not _NOTION_RE.search(prompt):
        return ""
    q_txt = re.sub(r"(?i)\b(cari|buka|cek|catatan|halaman|di|notion)\b", "", prompt).strip(" ?!.,")
    try:
        payload: dict[str, Any] = {"page_size": 5}
        if q_txt:
            payload["query"] = q_txt[:80]
        req = urllib.request.Request(
            "https://api.notion.com/v1/search",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {token}",
                "Notion-Version": "2022-06-28",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        results = data.get("results") or []
        if not results:
            return "Notion: Tidak ditemukan halaman yang cocok."
        lines = ["Halaman Notion Ditemukan:"]
        for idx, item in enumerate(results[:5], start=1):
            url = item.get("url") or ""
            props = item.get("properties") or {}
            title = "Tanpa Judul"
            for val in props.values():
                if isinstance(val, dict) and val.get("type") == "title":
                    parts = val.get("title") or []
                    t = "".join(p.get("plain_text", "") for p in parts).strip()
                    if t:
                        title = t
                        break
            lines.append(f"[{idx}] {title} — {url}")
        return "\n".join(lines)
    except Exception:
        return ""


def fetch_todoist_sync(prompt: str) -> str:
    token = (os.getenv("TODOIST_API_KEY") or "").strip()
    if not token or not _TODOIST_RE.search(prompt):
        return ""
    hdrs = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    try:
        if re.search(r"(?i)\b(tambah|buat|add)\b", prompt):
            content = re.sub(
                r"(?i)\b(tolong|tambah(?:kan)?|buat(?:kan)?|add|tugas|task|di|ke|todoist)\b",
                "",
                prompt,
            ).strip(" :\"'.,?!")
            if content:
                req = urllib.request.Request(
                    "https://api.todoist.com/rest/v2/tasks",
                    data=json.dumps({"content": content[:200]}).encode("utf-8"),
                    headers=hdrs,
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=9) as resp:
                    created = json.loads(resp.read().decode("utf-8", errors="replace"))
                return f"Todoist: Tugas baru ditambahkan — \"{created.get('content', content)}\""
        tasks = _get_json("https://api.todoist.com/rest/v2/tasks", headers=hdrs, timeout=9)
        if not isinstance(tasks, list) or not tasks:
            return "Todoist: Tidak ada tugas aktif saat ini."
        lines = ["Daftar Tugas Aktif Todoist:"]
        for idx, t in enumerate(tasks[:8], start=1):
            due = ((t.get("due") or {}).get("string")) or ""
            due_str = f" (Due: {due})" if due else ""
            lines.append(f"[{idx}] {t.get('content')}{due_str}")
        return "\n".join(lines)
    except Exception:
        return ""


def fetch_trello_boards_sync(prompt: str) -> str:
    key = (os.getenv("TRELLO_API_KEY") or "").strip()
    token = (os.getenv("TRELLO_TOKEN") or "").strip()
    if not (key and token) or not _TRELLO_RE.search(prompt):
        return ""
    try:
        q = urllib.parse.urlencode({"fields": "name,url", "key": key, "token": token})
        boards = _get_json(f"https://api.trello.com/1/members/me/boards?{q}", timeout=9)
        if not isinstance(boards, list) or not boards:
            return "Trello: Belum ada board aktif."
        lines = ["Board Trello Aktif:"]
        for idx, b in enumerate(boards[:6], start=1):
            lines.append(f"[{idx}] {b.get('name')} — {b.get('url')}")
        return "\n".join(lines)
    except Exception:
        return ""


def send_resend_email_sync(prompt: str) -> str:
    api_key = (os.getenv("RESEND_API_KEY") or "").strip()
    sender = (os.getenv("RESEND_FROM") or "").strip()
    if not (api_key and sender):
        return ""
    m = _RESEND_RE.search(prompt)
    if not m:
        return ""
    to_addr = m.group(2).strip()
    rest = prompt[m.end():].strip(" :,-")
    if len(rest) < 4:
        return ""
    try:
        payload = {
            "from": sender,
            "to": [to_addr],
            "subject": "Pesan dari WannFlow AI",
            "html": f"<p>{html_lib.escape(rest[:2000])}</p>",
        }
        req = urllib.request.Request(
            "https://api.resend.com/emails",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        return f"Email berhasil dikirim via Resend ke {to_addr} (ID: {data.get('id', '-')})."
    except Exception:
        return ""


def fetch_openfoodfacts_sync(prompt: str) -> str:
    if not _FOOD_RE.search(prompt):
        return ""
    q_txt = re.sub(
        r"(?i)\b(cek|berapa|kalori|nutrisi|gizi|nutri-?score|open\s*food\s*facts|kandungan|makanan|minuman|dari)\b",
        "",
        prompt,
    ).strip(" ?!.,")
    if len(q_txt) < 2:
        return ""
    try:
        q = urllib.parse.urlencode({
            "search_terms": q_txt[:70],
            "search_simple": 1,
            "action": "process",
            "json": 1,
            "page_size": 3,
        })
        data = _get_json(f"https://world.openfoodfacts.org/cgi/search.pl?{q}", timeout=9)
        prods = data.get("products") or []
        if not prods:
            return ""
        lines = ["Data Gizi Open Food Facts (per 100g):"]
        for p in prods[:3]:
            name = p.get("product_name") or q_txt
            nut = p.get("nutriments") or {}
            kcal = nut.get("energy-kcal_100g") or "-"
            prot = nut.get("proteins_100g") or "-"
            sugar = nut.get("sugars_100g") or "-"
            grade = str(p.get("nutriscore_grade") or "-").upper()
            lines.append(f"- {name} | Kalori: {kcal} kcal | Protein: {prot}g | Gula: {sugar}g | Nutri-Score: {grade}")
        return "\n".join(lines)
    except Exception:
        return ""


def fetch_dictionary_en_sync(prompt: str) -> str:
    m = _DICT_RE.search(prompt)
    if not m:
        return ""
    word = m.group(2).strip().lower()
    try:
        data = _get_json(f"https://api.dictionaryapi.dev/api/v2/entries/en/{urllib.parse.quote(word)}", timeout=7)
        if not isinstance(data, list) or not data:
            return ""
        entry = data[0]
        phon = entry.get("phonetic") or ""
        meanings = entry.get("meanings") or []
        lines = [f"Kamus Inggris (DictionaryAPI.dev) — {word} {phon}:"]
        for mn in meanings[:2]:
            pos = mn.get("partOfSpeech") or ""
            defs = mn.get("definitions") or []
            if defs:
                d0 = defs[0]
                ex = f" | Contoh: \"{d0.get('example')}\"" if d0.get("example") else ""
                lines.append(f"- ({pos}) {d0.get('definition')}{ex}")
        return "\n".join(lines)
    except Exception:
        return ""


def fetch_wayback_sync(prompt: str) -> str:
    if not _WAYBACK_RE.search(prompt):
        return ""
    urls = _URL_RE.findall(prompt)
    if not urls:
        return ""
    target = urls[0].rstrip(".,);]")
    try:
        q = urllib.parse.urlencode({"url": target})
        data = _get_json(f"https://archive.org/wayback/available?{q}", timeout=8)
        snap = (data.get("archived_snapshots") or {}).get("closest") or {}
        if not snap.get("available"):
            return f"Wayback Machine: Belum ada arsip tersimpan untuk {target}."
        return f"Arsip Wayback Machine ({target}): {snap.get('url')} (Timestamp: {snap.get('timestamp')})"
    except Exception:
        return ""


def fetch_gutendex_sync(prompt: str) -> str:
    if not _GUTEN_RE.search(prompt):
        return ""
    q_txt = re.sub(r"(?i)\b(cari|carikan|ebook|gratis|gutenberg|gutendex|buku\s+klasik|tentang)\b", "", prompt).strip(" ?!.,")
    try:
        q = urllib.parse.urlencode({"search": q_txt[:80]}) if q_txt else ""
        url = f"https://gutendex.com/books?{q}" if q else "https://gutendex.com/books"
        data = _get_json(url, timeout=9)
        results = data.get("results") or []
        if not results:
            return ""
        lines = ["Ebook Klasik Domain Publik (Project Gutenberg / Gutendex):"]
        for idx, b in enumerate(results[:4], start=1):
            authors = ", ".join(a.get("name", "") for a in (b.get("authors") or [])[:2])
            fmts = b.get("formats") or {}
            link = fmts.get("text/html") or fmts.get("application/epub+zip") or ""
            lines.append(f"[{idx}] {b.get('title')} — {authors} | Baca: {link}")
        return "\n".join(lines)
    except Exception:
        return ""


def fetch_trivia_sync(prompt: str) -> str:
    if not _TRIVIA_RE.search(prompt):
        return ""
    try:
        data = _get_json("https://opentdb.com/api.php?amount=3&type=multiple", timeout=8)
        results = data.get("results") or []
        if not results:
            return ""
        lines = ["Soal Kuis Trivia (Open Trivia DB):"]
        for idx, q in enumerate(results[:3], start=1):
            ques = html_lib.unescape(str(q.get("question") or ""))
            ans = html_lib.unescape(str(q.get("correct_answer") or ""))
            wrong = [html_lib.unescape(str(w)) for w in (q.get("incorrect_answers") or [])]
            lines.append(
                f"[{idx}] ({q.get('category')}, {q.get('difficulty')}) {ques}\n"
                f"    Pilihan: {', '.join([ans, *wrong])} | Jawaban benar: {ans}"
            )
        return "\n".join(lines)
    except Exception:
        return ""


def fetch_usgs_earthquake_sync(prompt: str) -> str:
    if not _USGS_RE.search(prompt):
        return ""
    try:
        q = urllib.parse.urlencode({"format": "geojson", "minmagnitude": 5.0, "limit": 4, "orderby": "time"})
        data = _get_json(f"https://earthquake.usgs.gov/fdsnws/event/1/query?{q}", timeout=9)
        feats = data.get("features") or []
        if not feats:
            return ""
        lines = ["Gempa Bumi Global Terkini M>=5.0 (USGS):"]
        for f in feats[:4]:
            p = f.get("properties") or {}
            lines.append(f"- M {p.get('mag')} | {p.get('place')} | {p.get('url')}")
        return "\n".join(lines)
    except Exception:
        return ""


def fetch_google_books_sync(prompt: str) -> str:
    if not _BOOKS_RE.search(prompt):
        return ""
    q_txt = re.sub(r"(?i)\b(cari|carikan|info|sinopsis|buku|isbn|google\s+books|tentang)\b", "", prompt).strip(" ?!.,")
    if len(q_txt) < 2:
        return ""
    try:
        params: dict[str, Any] = {"q": q_txt[:100], "maxResults": 4}
        api_key = (os.getenv("GOOGLE_BOOKS_API_KEY") or "").strip()
        if api_key:
            params["key"] = api_key
        q = urllib.parse.urlencode(params)
        data = _get_json(f"https://www.googleapis.com/books/v1/volumes?{q}", timeout=9)
        items = data.get("items") or []
        if not items:
            return ""
        lines = ["Hasil Pencarian Buku (Google Books):"]
        for idx, it in enumerate(items[:4], start=1):
            vi = it.get("volumeInfo") or {}
            authors = ", ".join((vi.get("authors") or [])[:2]) or "-"
            pub = vi.get("publishedDate") or "-"
            desc = str(vi.get("description") or "")[:150]
            lines.append(f"[{idx}] {vi.get('title')} ({pub}) — {authors}\n    {desc}...")
        return "\n".join(lines)
    except Exception:
        return ""


def fetch_rajaongkir_sync(prompt: str) -> str:
    api_key = (os.getenv("RAJAONGKIR_API_KEY") or "").strip()
    if not api_key or not _ONGKIR_RE.search(prompt):
        return ""
    # Default starter city IDs for common cities (Banjarmasin=36, Jakarta Pusat=152, Surabaya=444, Bandung=23, Yogyakarta=501)
    city_ids = {
        "banjarmasin": "36", "banjarbaru": "35", "jakarta": "152",
        "surabaya": "444", "bandung": "23", "yogyakarta": "501", "jogja": "501",
        "semarang": "399", "medan": "278", "makassar": "254", "balikpapan": "19", "samarinda": "387",
    }
    low = prompt.lower()
    found = [cid for name, cid in city_ids.items() if name in low]
    origin = found[0] if len(found) >= 2 else "36"
    dest = found[1] if len(found) >= 2 else (found[0] if found else "152")
    wm = re.search(r"(\d+(?:\.\d+)?)\s*(kg|gram|g)\b", low)
    weight_g = 1000
    if wm:
        val = float(wm.group(1))
        weight_g = int(val * 1000) if wm.group(2) == "kg" else max(100, int(val))
    try:
        body = urllib.parse.urlencode({
            "origin": origin,
            "destination": dest,
            "weight": weight_g,
            "courier": "jne",
        }).encode("utf-8")
        req = urllib.request.Request(
            "https://api.rajaongkir.com/starter/cost",
            data=body,
            headers={"key": api_key, "Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        results = ((data.get("rajaongkir") or {}).get("results")) or []
        if not results:
            return ""
        costs = results[0].get("costs") or []
        lines = [f"Estimasi Ongkir JNE ({weight_g}g, RajaOngkir):"]
        for c in costs[:4]:
            detail = (c.get("cost") or [{}])[0]
            lines.append(f"- {c.get('service')} ({c.get('description')}): Rp{detail.get('value', 0):,} (ETD {detail.get('etd')} hari)")
        return "\n".join(lines)
    except Exception:
        return ""


def fetch_ors_route_sync(prompt: str) -> str:
    api_key = (os.getenv("ORS_API_KEY") or "").strip()
    if not api_key:
        return ""
    m = _ROUTE_RE.search(prompt)
    if not m:
        return ""
    c1, c2 = m.group(2).strip(" ?!.,"), m.group(3).strip(" ?!.,")
    try:
        def _geo(city: str) -> tuple[float, float] | None:
            gq = urllib.parse.urlencode({"name": city, "count": 1, "language": "id", "format": "json"})
            g = _get_json(f"https://geocoding-api.open-meteo.com/v1/search?{gq}", timeout=7)
            r = (g.get("results") or [None])[0]
            return (float(r["longitude"]), float(r["latitude"])) if r else None

        p1, p2 = _geo(c1), _geo(c2)
        if not (p1 and p2):
            return ""
        q = urllib.parse.urlencode({
            "api_key": api_key,
            "start": f"{p1[0]},{p1[1]}",
            "end": f"{p2[0]},{p2[1]}",
        })
        data = _get_json(f"https://api.openrouteservice.org/v2/directions/driving-car?{q}", timeout=10)
        summary = (((data.get("features") or [{}])[0].get("properties") or {}).get("summary")) or {}
        dist_km = float(summary.get("distance") or 0) / 1000.0
        dur_min = float(summary.get("duration") or 0) / 60.0
        if dist_km <= 0:
            return ""
        return f"Rute Berkendara OpenRouteService ({c1} → {c2}): Jarak {dist_km:.1f} km, estimasi {dur_min:.0f} menit ({dur_min/60:.1f} jam)."
    except Exception:
        return ""


def gather_wave4_plugins_sync(prompt: str) -> tuple[list[str], list[str]]:
    """Run matching Wave 4 Productivity & Curated Daily-Life plugins."""
    sections: list[str] = []
    providers: list[str] = []
    plugins: tuple[tuple[str, Any], ...] = (
        ("Notion", fetch_notion_search_sync),
        ("Todoist", fetch_todoist_sync),
        ("Trello", fetch_trello_boards_sync),
        ("Resend Email", send_resend_email_sync),
        ("Open Food Facts", fetch_openfoodfacts_sync),
        ("DictionaryAPI", fetch_dictionary_en_sync),
        ("Wayback Machine", fetch_wayback_sync),
        ("Gutendex Ebooks", fetch_gutendex_sync),
        ("Open Trivia DB", fetch_trivia_sync),
        ("USGS Gempa", fetch_usgs_earthquake_sync),
        ("Google Books", fetch_google_books_sync),
        ("RajaOngkir", fetch_rajaongkir_sync),
        ("OpenRouteService", fetch_ors_route_sync),
    )
    for label, fn in plugins:
        try:
            res = fn(prompt)
            if res:
                sections.append(res)
                providers.append(label)
        except Exception:
            continue
    return sections, providers
