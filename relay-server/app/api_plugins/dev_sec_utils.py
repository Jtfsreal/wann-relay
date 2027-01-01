"""Wave 2 Zero-Key Coding, Security & Utility Plugins (Wandbox, StackOverflow, PyPI/NPM, HN, HIBP, DoH, CleanURI, TimeAPI)."""

from __future__ import annotations

import gzip
import hashlib
import json
import re
from typing import Any
import urllib.parse
import urllib.request

_RUN_CODE_RE = re.compile(
    r"(?i)\b(jalankan|eksekusi|run|test\s+kode|compile)\b.{0,30}(```|kode|code|python|javascript|cpp|c\+\+)"
)
_CODE_BLOCK_RE = re.compile(r"```([a-zA-Z0-9_+#-]*)\n([\s\S]+?)```")
_SO_RE = re.compile(r"(?i)\b(stackoverflow|stack\s*overflow|error\s+di|solusi\s+error|kenapa\s+error)\b")
_PKG_RE = re.compile(r"(?i)\b(versi\s+terbaru|cek\s+paket|package|library)\s+(pypi|pip|python|npm|node)\s+([A-Za-z0-9@/_.\-]+)")
_HN_RE = re.compile(r"(?i)\b(hacker\s*news|hackernews|tren\s+tech|berita\s+developer|tren\s+startup)\b")
_HIBP_RE = re.compile(r"(?i)\b(cek\s+password|password\s+bocor|pwned|hibp|kebocoran\s+password)\b")
_DNS_RE = re.compile(r"(?i)\b(cek\s+dns|dns\s+record|nslookup|mx\s+record|txt\s+record)\s+([a-zA-Z0-9.\-]+\.[a-zA-Z]{2,})")
_SHORTEN_RE = re.compile(r"(?i)\b(perpendek|pendekkan|shorten|short\s*link|short\s*url)\b")
_TIMEZONE_RE = re.compile(
    r"(?i)\b(jam\s+berapa\s+di|waktu\s+di|zona\s+waktu|konversi\s+jam)\s+([A-Za-z\s]{2,24})"
)
_URL_RE = re.compile(r"https?://[^\s<>()\"']+", re.IGNORECASE)


def _get_json(url: str, *, headers: dict[str, str] | None = None, timeout: int = 9) -> Any:
    hdrs = {"User-Agent": "WannFlowCloud/2.0", "Accept-Encoding": "gzip"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
        return json.loads(raw.decode("utf-8", errors="replace"))


def run_wandbox_code_sync(prompt: str) -> str:
    m = _CODE_BLOCK_RE.search(prompt)
    if not m or not _RUN_CODE_RE.search(prompt):
        return ""
    lang = (m.group(1) or "python").strip().lower()
    code = m.group(2).strip()
    if not code or len(code) > 4000:
        return ""
    compiler_map = {
        "py": "cpython-3.12.7",
        "python": "cpython-3.12.7",
        "js": "nodejs-20.17.0",
        "javascript": "nodejs-20.17.0",
        "node": "nodejs-20.17.0",
        "cpp": "gcc-head",
        "c++": "gcc-head",
        "c": "gcc-head-c",
        "go": "go-head",
        "rust": "rust-head",
    }
    compiler = compiler_map.get(lang, "cpython-3.12.7")
    try:
        payload = {"code": code, "compiler": compiler}
        req = urllib.request.Request(
            "https://wandbox.org/api/compile.json",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": "WannFlowCloud/2.0"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=14) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        status = data.get("status", "?")
        out = (data.get("program_output") or data.get("program_message") or "").strip()[:1200]
        err = (data.get("program_error") or data.get("compiler_error") or "").strip()[:800]
        lines = [f"Hasil Eksekusi Kode Nyata (Wandbox • {compiler}, exit={status}):"]
        if out:
            lines.append(f"STDOUT:\n{out}")
        if err:
            lines.append(f"STDERR:\n{err}")
        if not out and not err:
            lines.append("(Selesai tanpa output stdout/stderr)")
        return "\n".join(lines)
    except Exception:
        return ""


def fetch_stackoverflow_sync(prompt: str) -> str:
    if not _SO_RE.search(prompt):
        return ""
    q_txt = re.sub(r"(?i)\b(stackoverflow|stack\s*overflow|carikan|cari|solusi)\b", "", prompt).strip(" ?!.,")
    if len(q_txt) < 4:
        return ""
    try:
        q = urllib.parse.urlencode({
            "order": "desc",
            "sort": "relevance",
            "accepted": "True",
            "q": q_txt[:120],
            "site": "stackoverflow",
            "pagesize": 4,
        })
        data = _get_json(f"https://api.stackexchange.com/2.3/search/advanced?{q}", timeout=9)
        items = data.get("items") or []
        if not items:
            return ""
        lines = ["Diskusi Terverifikasi (StackOverflow):"]
        for idx, it in enumerate(items[:4], start=1):
            lines.append(
                f"[{idx}] {it.get('title')} (Skor: {it.get('score')}, Jawaban: {it.get('answer_count')}) — {it.get('link')}"
            )
        return "\n".join(lines)
    except Exception:
        return ""


def fetch_pkg_registry_sync(prompt: str) -> str:
    m = _PKG_RE.search(prompt)
    if not m:
        return ""
    eco = m.group(2).lower()
    pkg = m.group(3).strip(" .,?!")
    try:
        if eco in ("pypi", "pip", "python"):
            data = _get_json(f"https://pypi.org/pypi/{urllib.parse.quote(pkg)}/json", timeout=8)
            info = data.get("info") or {}
            return (
                f"Paket PyPI ({info.get('name', pkg)}):\n"
                f"- Versi Terbaru: {info.get('version')}\n"
                f"- Ringkasan: {info.get('summary')}\n"
                f"- Python: {info.get('requires_python') or '-'}"
            )
        else:
            data = _get_json(f"https://registry.npmjs.org/{urllib.parse.quote(pkg, safe='@/')}/latest", timeout=8)
            return (
                f"Paket NPM ({data.get('name', pkg)}):\n"
                f"- Versi Terbaru: {data.get('version')}\n"
                f"- Deskripsi: {data.get('description') or '-'}"
            )
    except Exception:
        return ""


def fetch_hackernews_top_sync(prompt: str) -> str:
    if not _HN_RE.search(prompt):
        return ""
    try:
        ids = _get_json("https://hacker-news.firebaseio.com/v0/topstories.json", timeout=7)
        if not isinstance(ids, list):
            return ""
        lines = ["Tren Teknologi & Startup (HackerNews Top 5):"]
        for idx, sid in enumerate(ids[:5], start=1):
            try:
                it = _get_json(f"https://hacker-news.firebaseio.com/v0/item/{sid}.json", timeout=5)
                if it and it.get("title"):
                    lines.append(
                        f"[{idx}] {it.get('title')} ({it.get('score', 0)} pts) — {it.get('url') or ''}"
                    )
            except Exception:
                continue
        return "\n".join(lines) if len(lines) > 1 else ""
    except Exception:
        return ""


def check_hibp_password_sync(prompt: str) -> str:
    if not _HIBP_RE.search(prompt):
        return ""
    qm = re.search(r'["“]([^"”]{3,64})["”]', prompt)
    if not qm:
        return ""
    pwd = qm.group(1)
    sha1 = hashlib.sha1(pwd.encode("utf-8")).hexdigest().upper()
    prefix, suffix = sha1[:5], sha1[5:]
    try:
        req = urllib.request.Request(
            f"https://api.pwnedpasswords.com/range/{prefix}",
            headers={"User-Agent": "WannFlowCloud/2.0"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            body = resp.read().decode("utf-8", errors="replace")
        count = 0
        for line in body.splitlines():
            parts = line.strip().split(":")
            if len(parts) == 2 and parts[0].upper() == suffix:
                count = int(parts[1])
                break
        if count > 0:
            return f"Hasil Cek Have I Been Pwned (k-anonymity aman): Password tersebut PERNAH BOCOR sebanyak {count:,} kali di database kebocoran data! Segera ganti dengan password unik."
        return "Hasil Cek Have I Been Pwned (k-anonymity aman): Password tersebut TIDAK ditemukan (0 kali) di database kebocoran publik."
    except Exception:
        return ""


def fetch_cloudflare_dns_sync(prompt: str) -> str:
    m = _DNS_RE.search(prompt)
    if not m:
        return ""
    domain = m.group(2).strip().lower()
    rtype = "MX" if "mx" in prompt.lower() else ("TXT" if "txt" in prompt.lower() else "A")
    try:
        q = urllib.parse.urlencode({"name": domain, "type": rtype})
        data = _get_json(
            f"https://cloudflare-dns.com/dns-query?{q}",
            headers={"Accept": "application/dns-json"},
            timeout=7,
        )
        ans = data.get("Answer") or []
        if not ans:
            return f"DNS {rtype} untuk {domain} (Cloudflare DoH): Tidak ada record ditemukan."
        vals = ", ".join(str(a.get("data")) for a in ans[:6])
        return f"DNS {rtype} untuk {domain} (Cloudflare DoH): {vals}"
    except Exception:
        return ""


def shorten_cleanuri_sync(prompt: str) -> str:
    if not _SHORTEN_RE.search(prompt):
        return ""
    urls = _URL_RE.findall(prompt)
    if not urls:
        return ""
    target = urls[0].rstrip(".,);]")
    try:
        body = urllib.parse.urlencode({"url": target}).encode("utf-8")
        req = urllib.request.Request(
            "https://cleanuri.com/api/v1/shorten",
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": "WannFlowCloud/2.0"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        short_url = data.get("result_url")
        if short_url:
            return f"Shortlink Instan (CleanURI): {short_url} (dari {target})"
        return ""
    except Exception:
        return ""


def fetch_timeapi_zone_sync(prompt: str) -> str:
    m = _TIMEZONE_RE.search(prompt)
    if not m:
        return ""
    place = m.group(2).strip(" ?!.,").lower()
    zone_map = {
        "tokyo": "Asia/Tokyo", "jepang": "Asia/Tokyo",
        "seoul": "Asia/Seoul", "korea": "Asia/Seoul",
        "singapura": "Asia/Singapore", "singapore": "Asia/Singapore",
        "london": "Europe/London", "inggris": "Europe/London",
        "paris": "Europe/Paris", "berlin": "Europe/Berlin",
        "new york": "America/New_York", "los angeles": "America/Los_Angeles",
        "mekkah": "Asia/Riyadh", "arab saudi": "Asia/Riyadh", "dubai": "Asia/Dubai",
        "sydney": "Australia/Sydney", "jakarta": "Asia/Jakarta", "bali": "Asia/Makassar",
    }
    tz = next((v for k, v in zone_map.items() if k in place), "")
    if not tz:
        return ""
    try:
        q = urllib.parse.urlencode({"timeZone": tz})
        data = _get_json(f"https://timeapi.io/api/time/current/zone?{q}", timeout=7)
        if not data.get("dateTime"):
            return ""
        return (
            f"Waktu Live TimeAPI.io ({tz}): {data.get('dayOfWeek')}, "
            f"{data.get('date')} pukul {data.get('time')} ({data.get('timeZone')})"
        )
    except Exception:
        return ""
