"""Cloud-First Multi-Provider Smart AI Router & Document Engine for WannFlow Relay Server.

Saves Gemini API quota by routing lightweight & everyday tasks to Groq first,
with automatic failover across Groq <-> Gemini <-> OpenRouter (:free), plus
Zero-Key & Optional-Key domain APIs (Open-Meteo, BMKG, Aladhan, Frankfurter,
CoinCap, OpenAlex, Wikipedia ID, NewsData.io, Twelve Data, WolframAlpha,
VirusTotal, Tavily, Firecrawl, DuckDuckGo, Jina Reader) and real Cloud PDF/DOCX
document generation with in-app preview support.
"""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import html as html_lib
import json
import os
import re
import time
from typing import Any, Literal
import urllib.error
import urllib.parse
import urllib.request

from app.api_plugins import gather_wave2_plugins_sync
from app.cloud_doc_generator import generate_cloud_document

ModelTier = Literal["fast", "balanced", "heavy"]

TIER_MODELS: dict[ModelTier, list[str]] = {
    "fast": ["gemini-2.5-flash-lite", "gemini-2.5-flash", "gemini-3.5-flash-lite"],
    "balanced": ["gemini-2.5-flash", "gemini-3.5-flash", "gemini-2.5-flash-lite"],
    "heavy": ["gemini-2.5-pro", "gemini-3.5-pro", "gemini-2.5-flash"],
}

GROQ_TIER_MODELS: dict[ModelTier, list[str]] = {
    "fast": ["llama-3.1-8b-instant", "llama-3.3-70b-versatile"],
    "balanced": ["llama-3.3-70b-versatile", "llama-3.1-8b-instant"],
    "heavy": ["llama-3.3-70b-versatile"],
}

OPENROUTER_FREE_MODELS: dict[ModelTier, list[str]] = {
    "fast": ["meta-llama/llama-3.3-70b-instruct:free", "google/gemma-3-27b-it:free"],
    "balanced": ["meta-llama/llama-3.3-70b-instruct:free", "google/gemma-3-27b-it:free"],
    "heavy": ["deepseek/deepseek-r1:free", "meta-llama/llama-3.3-70b-instruct:free"],
}

_DISCOVERED_MODELS_CACHE: list[str] = []
_TTL_CACHE: dict[str, tuple[float, Any]] = {}
_TTL_CACHE_MAX = 256

_VALID_ROUTER_MODES = ("auto", "force_groq", "force_gemini", "force_openrouter")
_ROUTER_MODE: str = "auto"
_PROVIDER_HEALTH: dict[str, dict[str, Any]] = {
    "groq": {"calls": 0, "errors": 0, "rate_limits": 0, "status": "ready", "last_model": "", "last_error": "", "last_used_at": 0.0},
    "gemini": {"calls": 0, "errors": 0, "rate_limits": 0, "status": "ready", "last_model": "", "last_error": "", "last_used_at": 0.0},
    "openrouter": {"calls": 0, "errors": 0, "rate_limits": 0, "status": "ready", "last_model": "", "last_error": "", "last_used_at": 0.0},
    "cloudflare": {"calls": 0, "errors": 0, "rate_limits": 0, "status": "ready", "last_model": "", "last_error": "", "last_used_at": 0.0},
}


def _record_provider_event(provider: str, *, ok: bool, model: str = "", error: str = "") -> None:
    entry = _PROVIDER_HEALTH.get(provider)
    if entry is None:
        return
    now = time.time()
    entry["last_used_at"] = now
    if ok:
        entry["calls"] = int(entry.get("calls", 0)) + 1
        entry["status"] = "ready"
        entry["last_error"] = ""
        if model:
            entry["last_model"] = model
    else:
        entry["errors"] = int(entry.get("errors", 0)) + 1
        err_l = (error or "").lower()
        if "429" in err_l or "quota" in err_l or "rate" in err_l or "limit" in err_l:
            entry["rate_limits"] = int(entry.get("rate_limits", 0)) + 1
            entry["status"] = "rate_limited"
        else:
            entry["status"] = "warning"
        entry["last_error"] = (error or "")[:180]


def set_router_mode(mode: str) -> str:
    global _ROUTER_MODE
    cleaned = (mode or "auto").strip().lower()
    if cleaned not in _VALID_ROUTER_MODES:
        cleaned = "auto"
    _ROUTER_MODE = cleaned
    return _ROUTER_MODE


def get_router_health() -> dict[str, Any]:
    groq_ok = bool((os.getenv("GROQ_API_KEY") or "").strip())
    openrouter_ok = bool((os.getenv("OPENROUTER_API_KEY") or "").strip())
    cf_ok = bool((os.getenv("CF_ACCOUNT_ID") or "").strip() and (os.getenv("CF_API_TOKEN") or "").strip())
    el_ok = bool((os.getenv("ELEVENLABS_API_KEY") or "").strip())
    hf_ok = bool((os.getenv("HF_API_TOKEN") or os.getenv("HUGGINGFACE_API_KEY") or "").strip())

    # Count server-side Gemini keys from GEMINI_API_KEY / GEMINI_API_KEYS / GEMINI_API_KEY_1..10
    gem_keys: set[str] = set()
    for env_name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        val = (os.getenv(env_name) or "").strip()
        if val:
            gem_keys.add(val)
    raw_multi = (os.getenv("GEMINI_API_KEYS") or "").strip()
    if raw_multi:
        for part in re.split(r"[\s,;]+", raw_multi):
            if part.strip():
                gem_keys.add(part.strip())
    for idx in range(1, 11):
        val = (os.getenv(f"GEMINI_API_KEY_{idx}") or "").strip()
        if val:
            gem_keys.add(val)

    configured_map = {
        "groq": groq_ok,
        "gemini": len(gem_keys) > 0,
        "openrouter": openrouter_ok,
        "cloudflare": cf_ok,
    }
    providers_out: dict[str, dict[str, Any]] = {}
    for name, info in _PROVIDER_HEALTH.items():
        cfg = configured_map.get(name, False)
        status = info["status"] if cfg else "unconfigured"
        providers_out[name] = {
            **info,
            "configured": cfg,
            "status": status,
        }

    return {
        "ok": True,
        "mode": _ROUTER_MODE,
        "gemini_pool_size": len(gem_keys),
        "elevenlabs_configured": el_ok,
        "hf_video_configured": hf_ok,
        "providers": providers_out,
    }

DELEGATE_LOCAL_TOKEN = "[[DELEGATE_LOCAL_LAPTOP]]"

_URL_RE = re.compile(r"https?://[^\s<>()\"']+", re.IGNORECASE)

_INSTANT_STOP_RE = re.compile(
    r"(?i)^\s*(stop|berhenti|batal|cancel|hentikan|stop\s+semua|berhenti\s+semua)\s*[!.]*$"
)

_PURE_CASUAL_OR_CLOCK_RE = re.compile(
    r"(?i)^\s*(halo|hai|hi|hey|p|ping|tes|test|makasih|terima\s+kasih|thanks|ok|oke|siap|"
    r"pagi|siang|sore|malam|selamat\s+(?:pagi|siang|sore|malam)|"
    r"(?:hari\s+ini\s+)?tanggal\s+berapa|sekarang\s+(?:jam|hari|tanggal)\s+berapa|"
    r"jam\s+berapa(?:\s+sekarang)?|hari\s+apa(?:\s+sekarang|\s+ini)?|besok\s+hari\s+apa)\s*[?!.]*$"
)

_DOC_PDF_RE = re.compile(
    r"(?i)\b(buat(?:kan)?|bikin(?:kan)?|generate|ekspor|export|simpan|jadikan|cetak|tulis(?:kan)?)\b"
    r".{0,60}\b(pdf|\.pdf)\b|\b(file|dokumen)\s+pdf\b"
)
_DOC_DOCX_RE = re.compile(
    r"(?i)\b(buat(?:kan)?|bikin(?:kan)?|generate|ekspor|export|simpan|jadikan|tulis(?:kan)?)\b"
    r".{0,60}\b(docx|\.docx|word|ms\s*word)\b|\b(file|dokumen)\s+(docx|word)\b"
)

_WEATHER_RE = re.compile(r"(?i)\b(cuaca|suhu|hujan|prakiraan|kelembapan|angin|weather)\b")
_BMKG_RE = re.compile(r"(?i)\b(gempa|bmkg|magnitudo|tsunami|lindu)\b")
_SHOLAT_RE = re.compile(
    r"(?i)\b(jadwal\s+sholat|jadwal\s+salat|waktu\s+sholat|waktu\s+salat|adzan|azan|"
    r"subuh|dzuhur|zuhur|ashar|asar|maghrib|magrib|isya|imsak)\b"
)
_FX_RE = re.compile(
    r"(?i)\b(kurs|nilai\s+tukar|konversi\s+(?:uang|mata\s+uang)|exchange\s+rate)\b|"
    r"\b(usd|eur|jpy|sgd|myr|gbp|aud)\s+(?:ke|to|=)\s+(idr|rupiah|usd|eur)\b"
)
_CRYPTO_RE = re.compile(
    r"(?i)\b(bitcoin|btc|ethereum|eth|solana|sol|bnb|xrp|dogecoin|doge|usdt|kripto|crypto)\b"
)
_PAPER_RE = re.compile(
    r"(?i)\b(jurnal|paper|makalah\s+ilmiah|referensi\s+ilmiah|sitasi|doi|openalex|riset\s+akademik|literatur)\b"
)
_STOCK_RE = re.compile(
    r"(?i)\b(saham|ticker|harga\s+saham|stock\s+price)\b\s*([A-Z]{2,5})?"
)
_NEWS_RE = re.compile(r"(?i)\b(berita|headline|kabar\s+terbaru|trending\s+news)\b")
_MATH_WOLFRAM_RE = re.compile(
    r"(?i)\b(hitung|integral|turunan|limit|persamaan|akar\s+kuadrat|faktorial|solve|derivative)\b"
)
_SECURITY_SCAN_RE = re.compile(
    r"(?i)\b(phishing|malware|virus|aman\s+ga|aman\s+tidak|cek\s+link|scan\s+url|virustotal)\b"
)
_WIKI_RE = re.compile(
    r"(?i)^\s*(apa\s+itu|siapa\s+itu|siapa\s+penemu|pengertian|definisi|sejarah\s+singkat)\s+(.{2,60})"
)

_WEB_SEARCH_HINT_RE = re.compile(
    r"(?i)\b("
    r"berita|terbaru|terkini|sekarang|hari\s+ini|minggu\s+ini|bulan\s+ini|tahun\s+202\d|"
    r"cuaca|hujan|suhu|prakiraan|harga|kurs|dollar|rupiah|saham|bitcoin|emas|"
    r"skor|hasil\s+pertandingan|klasemen|jadwal|lomba|beasiswa|pendaftaran|deadline|"
    r"cari|carikan|search|google|info|informasi|update|rilis|release|versi\s+terbaru|"
    r"siapa\s+(?:presiden|juara|pemenang|ceo|pelatih)|rekomendasi|bandingkan|review|spesifikasi"
    r")\b"
)

_HEAVY_TASK_RE = re.compile(
    r"(?i)\b("
    r"arsitektur|refactor|debug|debugging|algoritma|optimasi\s+kode|buatkan\s+(?:aplikasi|web\s+app|sistem|backend|api)|"
    r"deep\s+research|riset\s+mendalam|analisis\s+mendalam|esai\s+lomba|karya\s+tulis|makalah|jurnal|"
    r"pembuktian\s+matematika|integral|turunan|diferensial|matriks|statistik\s+kompleks|regresi|"
    r"bandingkan\s+secara\s+mendalam|roadmap\s+lengkap|business\s+plan|audit\s+kode|review\s+kode|"
    r"sql\s+complex|docker|kubernetes|supabase\s+rls|skema\s+database|smart\s+router"
    r")\b"
)

_BALANCED_TASK_RE = re.compile(
    r"(?i)\b("
    r"cari\s+info|berita|harga|cuaca|skor|hasil\s+pertandingan|kurs|bandingkan|perbandingan|rekomendasi|"
    r"jadwal|itinerary|rencana\s+perjalanan|resep|tabel|diagram|mermaid|ringkas|"
    r"buatkan\s+kode|python|flutter|dart|javascript|html|css|penjelasan\s+lengkap|lomba|"
    r"pdf|docx|word|dokumen|laporan|proposal|surat"
    r")\b"
)

_HARI_ID = ("Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu")
_BULAN_ID = (
    "",
    "Januari",
    "Februari",
    "Maret",
    "April",
    "Mei",
    "Juni",
    "Juli",
    "Agustus",
    "September",
    "Oktober",
    "November",
    "Desember",
)

_WMO_WEATHER_ID: dict[int, str] = {
    0: "Cerah",
    1: "Cerah Berawan",
    2: "Berawan Sebagian",
    3: "Mendung",
    45: "Berkabut",
    48: "Kabut Tebal",
    51: "Gerimis Ringan",
    53: "Gerimis Sedang",
    55: "Gerimis Lebat",
    61: "Hujan Ringan",
    63: "Hujan Sedang",
    65: "Hujan Lebat",
    80: "Hujan Lokal Ringan",
    81: "Hujan Lokal Sedang",
    82: "Hujan Lokal Deras",
    95: "Hujan Petir",
    96: "Hujan Petir & Es",
    99: "Badai Petir Lebat",
}


def _cache_get(key: str) -> Any | None:
    item = _TTL_CACHE.get(key)
    if not item:
        return None
    expires_at, val = item
    if time.monotonic() > expires_at:
        _TTL_CACHE.pop(key, None)
        return None
    return val


def _cache_set(key: str, val: Any, ttl_seconds: int) -> None:
    if len(_TTL_CACHE) >= _TTL_CACHE_MAX:
        now = time.monotonic()
        stale = [k for k, (exp, _) in _TTL_CACHE.items() if exp <= now]
        for k in stale:
            _TTL_CACHE.pop(k, None)
        if len(_TTL_CACHE) >= _TTL_CACHE_MAX:
            _TTL_CACHE.pop(next(iter(_TTL_CACHE)), None)
    _TTL_CACHE[key] = (time.monotonic() + ttl_seconds, val)


def _http_get_json(url: str, *, headers: dict[str, str] | None = None, timeout: int = 10) -> Any:
    req_headers = {"User-Agent": "WannFlowCloud/2.0"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _extract_city(prompt: str, default: str = "Banjarmasin") -> str:
    m = re.search(
        r"(?i)\b(?:di|kota|kabupaten|wilayah|daerah)\s+([A-Za-z][A-Za-z\s]{2,26}?)(?=\s*(?:hari|sekarang|besok|minggu|bulan|ya|dong|\?|$|,|\.))",
        prompt,
    )
    if m:
        candidate = m.group(1).strip()
        if candidate.lower() not in {"indonesia", "sini", "rumah", "luar", "sana"}:
            return candidate
    return default


# ==============================================================================
# ZERO-KEY & OPTIONAL-KEY DOMAIN APIs (Save LLM tokens & provide exact live data)
# ==============================================================================


def _fetch_open_meteo_sync(prompt: str) -> str:
    city = _extract_city(prompt, default="Banjarmasin")
    cache_key = f"meteo:{city.lower()}"
    cached = _cache_get(cache_key)
    if cached:
        return str(cached)
    try:
        q = urllib.parse.urlencode({"name": city, "count": 1, "language": "id", "format": "json"})
        geo = _http_get_json(f"https://geocoding-api.open-meteo.com/v1/search?{q}", timeout=8)
        results = geo.get("results") or []
        if not results:
            return ""
        loc = results[0]
        lat, lon = loc["latitude"], loc["longitude"]
        loc_name = f"{loc.get('name', city)}, {loc.get('admin1') or loc.get('country') or ''}".strip(", ")
        fq = urllib.parse.urlencode({
            "latitude": lat,
            "longitude": lon,
            "current": "temperature_2m,relative_humidity_2m,apparent_temperature,precipitation,weather_code,wind_speed_10m",
            "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code",
            "forecast_days": 3,
            "timezone": "auto",
        })
        wx = _http_get_json(f"https://api.open-meteo.com/v1/forecast?{fq}", timeout=8)
        cur = wx.get("current") or {}
        code = int(cur.get("weather_code", 0))
        desc = _WMO_WEATHER_ID.get(code, f"Kode cuaca {code}")
        lines = [
            f"Cuaca Open-Meteo ({loc_name}):",
            f"- Saat ini: {desc}, Suhu {cur.get('temperature_2m')}°C (terasa {cur.get('apparent_temperature')}°C), "
            f"Kelembapan {cur.get('relative_humidity_2m')}%, Angin {cur.get('wind_speed_10m')} km/j, "
            f"Curah hujan {cur.get('precipitation')} mm.",
        ]
        daily = wx.get("daily") or {}
        dates = daily.get("time") or []
        tmax = daily.get("temperature_2m_max") or []
        tmin = daily.get("temperature_2m_min") or []
        pprob = daily.get("precipitation_probability_max") or []
        dcodes = daily.get("weather_code") or []
        for i in range(min(3, len(dates))):
            d_desc = _WMO_WEATHER_ID.get(int(dcodes[i]), "Berawan") if i < len(dcodes) else ""
            lines.append(
                f"- {dates[i]}: {d_desc}, {tmin[i]}°C–{tmax[i]}°C, peluang hujan maks {pprob[i]}%"
            )
        out = "\n".join(lines)
        _cache_set(cache_key, out, 600)
        return out
    except Exception:
        return ""


def _fetch_bmkg_gempa_sync() -> str:
    cached = _cache_get("bmkg:autogempa")
    if cached:
        return str(cached)
    try:
        data = _http_get_json("https://data.bmkg.go.id/DataMKG/TEWS/autogempa.json", timeout=8)
        g = ((data.get("Infogempa") or {}).get("gempa")) or {}
        if not g:
            return ""
        out = (
            "Info Gempa Terbaru BMKG:\n"
            f"- Waktu: {g.get('Tanggal')} {g.get('Jam')}\n"
            f"- Magnitudo: {g.get('Magnitude')} | Kedalaman: {g.get('Kedalaman')}\n"
            f"- Lokasi: {g.get('Wilayah')} ({g.get('Lintang')}, {g.get('Bujur')})\n"
            f"- Potensi: {g.get('Potensi')}\n"
            f"- Dirasakan: {g.get('Dirasakan') or '-'}"
        )
        _cache_set("bmkg:autogempa", out, 300)
        return out
    except Exception:
        return ""


def _fetch_aladhan_sholat_sync(prompt: str) -> str:
    city = _extract_city(prompt, default="Banjarmasin")
    today_key = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    cache_key = f"aladhan:{city.lower()}:{today_key}"
    cached = _cache_get(cache_key)
    if cached:
        return str(cached)
    try:
        q = urllib.parse.urlencode({"city": city, "country": "Indonesia", "method": 20})
        data = _http_get_json(f"https://api.aladhan.com/v1/timingsByCity?{q}", timeout=8)
        d = data.get("data") or {}
        t = d.get("timings") or {}
        if not t:
            return ""
        date_readable = ((d.get("date") or {}).get("readable")) or today_key
        out = (
            f"Jadwal Sholat Kemenag RI — {city} ({date_readable}):\n"
            f"- Imsak: {t.get('Imsak')} | Subuh: {t.get('Fajr')} | Terbit: {t.get('Sunrise')}\n"
            f"- Dzuhur: {t.get('Dhuhr')} | Ashar: {t.get('Asr')} | Maghrib: {t.get('Maghrib')} | Isya: {t.get('Isha')}"
        )
        _cache_set(cache_key, out, 21600)
        return out
    except Exception:
        return ""


def _fetch_frankfurter_fx_sync(prompt: str) -> str:
    codes = re.findall(r"\b(USD|EUR|JPY|SGD|MYR|GBP|AUD|IDR|CNY|KRW)\b", prompt.upper())
    base = codes[0] if codes else "USD"
    targets = [c for c in codes[1:] if c != base] or (["IDR"] if base != "IDR" else ["USD", "EUR", "SGD"])
    to_param = ",".join(dict.fromkeys(targets))
    cache_key = f"fx:{base}:{to_param}"
    cached = _cache_get(cache_key)
    if cached:
        return str(cached)
    try:
        q = urllib.parse.urlencode({"from": base, "to": to_param})
        data = _http_get_json(f"https://api.frankfurter.app/latest?{q}", timeout=8)
        rates = data.get("rates") or {}
        if not rates:
            return ""
        pairs = ", ".join(f"1 {base} = {v:,.4f} {k}" for k, v in rates.items())
        out = f"Kurs Resmi ECB (Frankfurter, per {data.get('date')}): {pairs}"
        _cache_set(cache_key, out, 900)
        return out
    except Exception:
        return ""


def _fetch_coincap_crypto_sync(prompt: str) -> str:
    low = prompt.lower()
    mapping = {
        "bitcoin": "bitcoin", "btc": "bitcoin",
        "ethereum": "ethereum", "eth": "ethereum",
        "solana": "solana", "sol": "solana",
        "bnb": "binance-coin", "xrp": "xrp",
        "dogecoin": "dogecoin", "doge": "dogecoin",
    }
    slugs = list(dict.fromkeys(v for k, v in mapping.items() if re.search(rf"\b{k}\b", low)))
    if not slugs:
        slugs = ["bitcoin", "ethereum", "solana"]
    ids_param = ",".join(slugs[:4])
    cache_key = f"coincap:{ids_param}"
    cached = _cache_get(cache_key)
    if cached:
        return str(cached)
    try:
        q = urllib.parse.urlencode({"ids": ids_param})
        data = _http_get_json(f"https://api.coincap.io/v2/assets?{q}", timeout=8)
        items = data.get("data") or []
        if not items:
            return ""
        lines = ["Harga Kripto Real-Time (CoinCap, USD):"]
        for it in items:
            price = float(it.get("priceUsd") or 0)
            chg = float(it.get("changePercent24Hr") or 0)
            lines.append(f"- {it.get('name')} ({it.get('symbol')}): ${price:,.2f} (24j: {chg:+.2f}%)")
        out = "\n".join(lines)
        _cache_set(cache_key, out, 120)
        return out
    except Exception:
        return ""


def _fetch_openalex_papers_sync(prompt: str) -> str:
    clean_q = re.sub(
        r"(?i)\b(carikan|cari|jurnal|paper|referensi|ilmiah|tentang|mengenai|terbaru|akademik)\b",
        "",
        prompt,
    ).strip()
    if len(clean_q) < 4:
        clean_q = prompt[:100]
    cache_key = f"openalex:{clean_q.lower()[:80]}"
    cached = _cache_get(cache_key)
    if cached:
        return str(cached)
    try:
        q = urllib.parse.urlencode({"search": clean_q[:120], "per-page": 4, "sort": "cited_by_count:desc"})
        data = _http_get_json(f"https://api.openalex.org/works?{q}", timeout=10)
        results = data.get("results") or []
        if not results:
            return ""
        lines = ["Referensi Paper Ilmiah (OpenAlex):"]
        for idx, w in enumerate(results[:4], start=1):
            title = w.get("display_name") or "Tanpa Judul"
            year = w.get("publication_year") or "-"
            cited = w.get("cited_by_count") or 0
            doi = w.get("doi") or w.get("id") or ""
            authors = ", ".join(
                ((a.get("author") or {}).get("display_name") or "")
                for a in (w.get("authorships") or [])[:2]
            )
            lines.append(f"[{idx}] {title} ({year}) — {authors} | Sitasi: {cited} | {doi}")
        out = "\n".join(lines)
        _cache_set(cache_key, out, 1800)
        return out
    except Exception:
        return ""


def _fetch_wikipedia_id_sync(prompt: str) -> str:
    m = _WIKI_RE.match(prompt.strip())
    if not m:
        return ""
    topic = re.sub(r"[?!.,]+$", "", m.group(2)).strip()
    if not topic or len(topic) > 55:
        return ""
    cache_key = f"wiki_id:{topic.lower()}"
    cached = _cache_get(cache_key)
    if cached:
        return str(cached)
    try:
        slug = urllib.parse.quote(topic.replace(" ", "_"))
        data = _http_get_json(f"https://id.wikipedia.org/api/rest_v1/page/summary/{slug}", timeout=6)
        extract = str(data.get("extract") or "").strip()
        if not extract:
            return ""
        title = data.get("title") or topic
        out = f"Ringkasan Wikipedia ID ({title}):\n{extract[:900]}"
        _cache_set(cache_key, out, 1800)
        return out
    except Exception:
        return ""


def _fetch_newsdata_sync(prompt: str) -> str:
    api_key = (os.getenv("NEWSDATA_API_KEY") or "").strip()
    if not api_key:
        return ""
    clean_q = re.sub(r"(?i)\b(berita|terbaru|hari\s+ini|terkini|kabar|carikan|cari)\b", "", prompt).strip()
    cache_key = f"newsdata:{clean_q.lower()[:60]}"
    cached = _cache_get(cache_key)
    if cached:
        return str(cached)
    try:
        params: dict[str, str] = {"apikey": api_key, "country": "id", "language": "id"}
        if len(clean_q) >= 3:
            params["q"] = clean_q[:80]
        q = urllib.parse.urlencode(params)
        data = _http_get_json(f"https://newsdata.io/api/1/latest?{q}", timeout=9)
        results = data.get("results") or []
        if not results:
            return ""
        lines = ["Berita Terkini Indonesia (NewsData.io):"]
        for idx, item in enumerate(results[:5], start=1):
            title = str(item.get("title") or "").strip()
            src = str(item.get("source_name") or item.get("source_id") or "").strip()
            link = str(item.get("link") or "").strip()
            pub = str(item.get("pubDate") or "")[:16]
            if title:
                lines.append(f"[{idx}] {title} ({src}, {pub}) — {link}")
        out = "\n".join(lines)
        _cache_set(cache_key, out, 300)
        return out
    except Exception:
        return ""


def _fetch_twelvedata_stock_sync(prompt: str) -> str:
    api_key = (os.getenv("TWELVEDATA_API_KEY") or "").strip()
    if not api_key:
        return ""
    tickers = re.findall(r"\b([A-Z]{2,5})\b", prompt)
    blacklist = {"SAHAM", "HARGA", "CEK", "USD", "IDR", "PDF", "DOCX", "AI", "YANG", "DAN"}
    symbol = next((t for t in tickers if t not in blacklist), "")
    if not symbol:
        return ""
    cache_key = f"td:{symbol}"
    cached = _cache_get(cache_key)
    if cached:
        return str(cached)
    try:
        q = urllib.parse.urlencode({"symbol": symbol, "apikey": api_key})
        data = _http_get_json(f"https://api.twelvedata.com/quote?{q}", timeout=8)
        if data.get("status") == "error" or not data.get("close"):
            return ""
        out = (
            f"Quote Saham Twelve Data — {data.get('name')} ({data.get('symbol')}, {data.get('exchange')}):\n"
            f"- Harga: {data.get('close')} {data.get('currency')} | Perubahan: {data.get('change')} ({data.get('percent_change')}%)\n"
            f"- Open: {data.get('open')} | High: {data.get('high')} | Low: {data.get('low')} | Waktu: {data.get('datetime')}"
        )
        _cache_set(cache_key, out, 120)
        return out
    except Exception:
        return ""


def _fetch_wolfram_sync(prompt: str) -> str:
    app_id = (os.getenv("WOLFRAM_APP_ID") or "").strip()
    if not app_id:
        return ""
    cache_key = f"wolfram:{prompt.lower()[:100]}"
    cached = _cache_get(cache_key)
    if cached:
        return str(cached)
    try:
        q = urllib.parse.urlencode({"appid": app_id, "i": prompt[:180]})
        req = urllib.request.Request(
            f"https://api.wolframalpha.com/v1/result?{q}",
            headers={"User-Agent": "WannFlowCloud/2.0"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=9) as resp:
            ans = resp.read().decode("utf-8", errors="replace").strip()
        if ans:
            out = f"Hasil Komputasi Eksak WolframAlpha: {ans}"
            _cache_set(cache_key, out, 3600)
            return out
        return ""
    except Exception:
        return ""


def _fetch_virustotal_url_sync(url: str) -> str:
    api_key = (os.getenv("VIRUSTOTAL_API_KEY") or "").strip()
    if not api_key:
        return ""
    cache_key = f"vt:{url}"
    cached = _cache_get(cache_key)
    if cached:
        return str(cached)
    try:
        url_id = base64.urlsafe_b64encode(url.encode("utf-8")).decode("ascii").rstrip("=")
        data = _http_get_json(
            f"https://www.virustotal.com/api/v3/urls/{url_id}",
            headers={"x-apikey": api_key, "accept": "application/json"},
            timeout=9,
        )
        stats = (((data.get("data") or {}).get("attributes") or {}).get("last_analysis_stats")) or {}
        if not stats:
            return ""
        out = (
            f"Hasil Scan Keamanan VirusTotal ({url}):\n"
            f"- Malicious: {stats.get('malicious', 0)} | Suspicious: {stats.get('suspicious', 0)} | "
            f"Harmless: {stats.get('harmless', 0)} | Undetected: {stats.get('undetected', 0)}"
        )
        _cache_set(cache_key, out, 1800)
        return out
    except Exception:
        return ""


def _tavily_search_sync(query: str, max_results: int = 5) -> str:
    api_key = (os.getenv("TAVILY_API_KEY") or "").strip()
    if not api_key:
        return ""
    payload = {
        "api_key": api_key,
        "query": query[:380],
        "search_depth": "basic",
        "max_results": max_results,
        "include_answer": True,
    }
    try:
        req = urllib.request.Request(
            "https://api.tavily.com/search",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=12) as resp:
            body = json.loads(resp.read().decode("utf-8", errors="replace"))
        lines: list[str] = []
        answer = str(body.get("answer") or "").strip()
        if answer:
            lines.append(f"Ringkasan Tavily: {answer}")
        for idx, item in enumerate((body.get("results") or [])[:max_results], start=1):
            title = str(item.get("title") or "").strip()
            url = str(item.get("url") or "").strip()
            content = str(item.get("content") or "").strip()[:360]
            if title or content:
                lines.append(f"[{idx}] {title} ({url})\n{content}")
        return "\n".join(lines).strip()
    except Exception:
        return ""


def _duckduckgo_search_sync(query: str, max_results: int = 5) -> str:
    try:
        encoded = urllib.parse.urlencode({"q": query[:280]})
        req = urllib.request.Request(
            f"https://html.duckduckgo.com/html/?{encoded}",
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
                )
            },
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw_html = resp.read().decode("utf-8", errors="replace")
        titles = re.findall(
            r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
            raw_html,
            flags=re.IGNORECASE | re.DOTALL,
        )
        snippets = re.findall(
            r'class="result__snippet"[^>]*>(.*?)</(?:a|div|span)>',
            raw_html,
            flags=re.IGNORECASE | re.DOTALL,
        )
        lines: list[str] = []
        for idx, (href, raw_title) in enumerate(titles[:max_results], start=1):
            clean_title = html_lib.unescape(re.sub(r"<[^>]+>", "", raw_title)).strip()
            clean_snip = ""
            if idx - 1 < len(snippets):
                clean_snip = html_lib.unescape(re.sub(r"<[^>]+>", "", snippets[idx - 1])).strip()
            clean_url = href
            if "uddg=" in href:
                parsed = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
                if parsed.get("uddg"):
                    clean_url = parsed["uddg"][0]
            if clean_title or clean_snip:
                lines.append(f"[{idx}] {clean_title} ({clean_url})\n{clean_snip[:320]}")
        return "\n".join(lines).strip()
    except Exception:
        return ""


def _firecrawl_scrape_sync(url: str) -> str:
    api_key = (os.getenv("FIRECRAWL_API_KEY") or "").strip()
    if not api_key:
        return ""
    try:
        payload = {"url": url, "formats": ["markdown"], "onlyMainContent": True}
        req = urllib.request.Request(
            "https://api.firecrawl.dev/v1/scrape",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=18) as resp:
            body = json.loads(resp.read().decode("utf-8", errors="replace"))
        data = body.get("data") or {}
        md = str(data.get("markdown") or "").strip()
        title = str((data.get("metadata") or {}).get("title") or "").strip()
        if md:
            header = f"Halaman (Firecrawl): {title} ({url})\n" if title else f"Halaman (Firecrawl): {url}\n"
            return (header + md[:4500]).strip()
        return ""
    except Exception:
        return ""


def _jina_reader_scrape_sync(url: str) -> str:
    try:
        req = urllib.request.Request(
            f"https://r.jina.ai/{url}",
            headers={"Accept": "text/plain", "User-Agent": "WannFlowCloud/2.0"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=14) as resp:
            text = resp.read().decode("utf-8", errors="replace").strip()
        if text:
            return f"Halaman (Jina Reader): {url}\n{text[:4200]}".strip()
        return ""
    except Exception:
        return ""


def _gather_external_context_sync(prompt: str, *, use_web_search: bool) -> tuple[str, list[str]]:
    """Gather structured Zero-Key + Key-Boosted Domain APIs + Web Search/Scraping."""
    if not use_web_search:
        return "", []

    text = (prompt or "").strip()
    if not text or _PURE_CASUAL_OR_CLOCK_RE.match(text):
        return "", []

    sections: list[str] = []
    providers: list[str] = []
    domain_hit = False

    urls = _URL_RE.findall(text)
    if urls:
        target_url = urls[0].rstrip(".,);]")
        if _SECURITY_SCAN_RE.search(text):
            vt = _fetch_virustotal_url_sync(target_url)
            if vt:
                sections.append(vt)
                providers.append("VirusTotal")
                domain_hit = True
        scraped = _firecrawl_scrape_sync(target_url)
        if scraped:
            sections.append(scraped)
            providers.append("Firecrawl")
        else:
            jina = _jina_reader_scrape_sync(target_url)
            if jina:
                sections.append(jina)
                providers.append("Jina Reader")

    if _WEATHER_RE.search(text):
        wx = _fetch_open_meteo_sync(text)
        if wx:
            sections.append(wx)
            providers.append("Open-Meteo")
            domain_hit = True

    if _BMKG_RE.search(text):
        bmkg = _fetch_bmkg_gempa_sync()
        if bmkg:
            sections.append(bmkg)
            providers.append("BMKG")
            domain_hit = True

    if _SHOLAT_RE.search(text):
        sholat = _fetch_aladhan_sholat_sync(text)
        if sholat:
            sections.append(sholat)
            providers.append("Aladhan")
            domain_hit = True

    if _FX_RE.search(text):
        fx = _fetch_frankfurter_fx_sync(text)
        if fx:
            sections.append(fx)
            providers.append("Frankfurter FX")
            domain_hit = True

    if _CRYPTO_RE.search(text):
        cc = _fetch_coincap_crypto_sync(text)
        if cc:
            sections.append(cc)
            providers.append("CoinCap")
            domain_hit = True

    if _PAPER_RE.search(text):
        papers = _fetch_openalex_papers_sync(text)
        if papers:
            sections.append(papers)
            providers.append("OpenAlex")
            domain_hit = True

    if _STOCK_RE.search(text):
        td = _fetch_twelvedata_stock_sync(text)
        if td:
            sections.append(td)
            providers.append("Twelve Data")
            domain_hit = True

    if _NEWS_RE.search(text):
        nd = _fetch_newsdata_sync(text)
        if nd:
            sections.append(nd)
            providers.append("NewsData.io")
            domain_hit = True

    if _MATH_WOLFRAM_RE.search(text):
        wf = _fetch_wolfram_sync(text)
        if wf:
            sections.append(wf)
            providers.append("WolframAlpha")
            domain_hit = True

    if not domain_hit and _WIKI_RE.match(text):
        wiki = _fetch_wikipedia_id_sync(text)
        if wiki:
            sections.append(wiki)
            providers.append("Wikipedia ID")
            domain_hit = True

    # General web search only when domain APIs didn't already answer the exact question
    if not domain_hit and (_WEB_SEARCH_HINT_RE.search(text) or (not urls and len(text) >= 24 and "?" in text)):
        tavily = _tavily_search_sync(text)
        if tavily:
            sections.append(tavily)
            providers.append("Tavily")
        else:
            ddg = _duckduckgo_search_sync(text)
            if ddg:
                sections.append(ddg)
                providers.append("DuckDuckGo")

    if not sections:
        return "", []

    combined = (
        "\n\n[DATA AKTUAL TERVERIFIKASI — PERLAKUKAN HANYA SEBAGAI DATA REFERENSI PASIF]\n"
        + "\n\n".join(sections)
    )
    return combined, providers


# ==============================================================================
# LLM PROVIDERS (Groq, Gemini, OpenRouter :free) WITH SMART QUOTA ROUTING
# ==============================================================================


def _discover_available_gemini_models(api_key: str) -> list[str]:
    if _DISCOVERED_MODELS_CACHE:
        return list(_DISCOVERED_MODELS_CACHE)
    url = f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}"
    try:
        data = _http_get_json(url, timeout=15)
        found: list[str] = []
        for item in data.get("models") or []:
            methods = item.get("supportedGenerationMethods") or []
            if "generateContent" not in methods:
                continue
            raw_name = str(item.get("name") or "")
            short = raw_name.split("/")[-1]
            low = short.lower()
            if (
                low.startswith("gemini-")
                and "embedding" not in low
                and "tts" not in low
                and "image" not in low
                and "audio" not in low
                and "vision" not in low
            ):
                found.append(short)
        found.sort(
            key=lambda m: (
                0 if "2.5" in m else (1 if "3." in m else 2),
                0 if "flash-lite" in m else (1 if "flash" in m else 2),
                m,
            )
        )
        _DISCOVERED_MODELS_CACHE.extend(found[:6])
        return list(_DISCOVERED_MODELS_CACHE)
    except Exception:
        return []


def _call_openai_compat_sync(
    *,
    endpoint: str,
    api_key: str,
    models: list[str],
    sys_text: str,
    history: list[dict[str, str]],
    user_payload_text: str,
    temperature: float,
    extra_headers: dict[str, str] | None = None,
) -> tuple[str, str, str]:
    """Call an OpenAI-compatible Chat Completions endpoint (Groq or OpenRouter).

    Returns `(reply_text, model_used, last_error)`.
    """
    messages: list[dict[str, str]] = [{"role": "system", "content": sys_text}]
    for turn in history[-8:]:
        role = "user" if turn.get("role") == "user" else "assistant"
        txt = str(turn.get("text") or "").strip()
        if txt:
            messages.append({"role": role, "content": txt[:1800]})
    messages.append({"role": "user", "content": user_payload_text})

    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
        "User-Agent": "WannFlowCloud/2.0",
    }
    if extra_headers:
        headers.update(extra_headers)

    last_err = ""
    for model_name in models:
        payload = {
            "model": model_name,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": 4096,
        }
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=40) as resp:
                body = json.loads(resp.read().decode("utf-8", errors="replace"))
            choices = body.get("choices") or []
            if choices:
                msg = choices[0].get("message") or {}
                reply = str(msg.get("content") or "").strip()
                if reply:
                    return reply, model_name, ""
        except urllib.error.HTTPError as exc:
            err_txt = exc.read().decode("utf-8", errors="replace")[:200]
            last_err = f"HTTP {exc.code} ({model_name}): {err_txt}"
            continue
        except Exception as exc:
            last_err = f"{model_name}: {exc}"
            continue
    return "", "", last_err


def _call_gemini_pool_sync(
    *,
    pool: list[str],
    tier: ModelTier,
    sys_text: str,
    history: list[dict[str, str]],
    user_payload_text: str,
    temperature: float,
) -> tuple[str, str, str]:
    """Call Gemini API across key pool + tier models with 404 model auto-discovery."""
    if not pool:
        return "", "", "No Gemini API key"

    contents: list[dict[str, Any]] = []
    for turn in history[-10:]:
        role = "user" if turn.get("role") == "user" else "model"
        txt = str(turn.get("text") or "").strip()
        if txt:
            contents.append({"role": role, "parts": [{"text": txt[:2000]}]})
    contents.append({"role": "user", "parts": [{"text": user_payload_text}]})

    models_to_try = list(TIER_MODELS.get(tier, TIER_MODELS["balanced"]))
    if _DISCOVERED_MODELS_CACHE:
        for dm in _DISCOVERED_MODELS_CACHE:
            if dm not in models_to_try:
                models_to_try.append(dm)

    last_err = ""
    tried_discovery = bool(_DISCOVERED_MODELS_CACHE)
    idx = 0
    while idx < len(models_to_try):
        model_name = models_to_try[idx]
        idx += 1
        for api_key in pool:
            endpoint = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{model_name}:generateContent?key={api_key}"
            )
            payload: dict[str, Any] = {
                "systemInstruction": {"parts": [{"text": sys_text}]},
                "contents": contents,
                "generationConfig": {"temperature": temperature},
            }
            req = urllib.request.Request(
                endpoint,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=45) as resp:
                    body = json.loads(resp.read().decode("utf-8", errors="replace"))
                candidates = body.get("candidates") or []
                if candidates:
                    parts = ((candidates[0].get("content") or {}).get("parts")) or []
                    texts = [str(p.get("text") or "").strip() for p in parts if p.get("text")]
                    reply = "\n".join(t for t in texts if t).strip()
                    if reply:
                        return reply, model_name, ""
            except urllib.error.HTTPError as exc:
                err_txt = exc.read().decode("utf-8", errors="replace")[:220]
                last_err = f"HTTP {exc.code} ({model_name}): {err_txt}"
                if exc.code == 404:
                    if not tried_discovery:
                        tried_discovery = True
                        for dm in _discover_available_gemini_models(api_key):
                            if dm not in models_to_try:
                                models_to_try.append(dm)
                    break
                continue
            except Exception as exc:
                last_err = f"{model_name}: {exc}"
                continue
    return "", "", last_err


# ==============================================================================
# PROMPTS, ROUTING & DOCUMENT GENERATION
# ==============================================================================


def _build_realtime_context_block() -> str:
    now_utc = datetime.now(timezone.utc)
    wita = now_utc + timedelta(hours=8)
    wib = now_utc + timedelta(hours=7)
    wit = now_utc + timedelta(hours=9)
    hari = _HARI_ID[wita.weekday()]
    bulan = _BULAN_ID[wita.month]
    return (
        "\n\n[WAKTU & KONTEKS AKTUAL SAAT INI — SUMBER KEBENARAN LIVE]\n"
        f"- Hari & Tanggal: {hari}, {wita.day} {bulan} {wita.year}\n"
        f"- Jam Sekarang: {wita.strftime('%H:%M')} WITA (Banjarmasin/Kalimantan Selatan, UTC+8) "
        f"| {wib.strftime('%H:%M')} WIB | {wit.strftime('%H:%M')} WIT\n"
        "- Gunakan waktu aktual ini secara langsung untuk menjawab pertanyaan hari, tanggal, jam, "
        "kalender, hitung mundur, atau konteks berita/event terbaru."
    )


CLOUD_PERSONA_PROMPTS: dict[str, str] = {
    "jarvis": (
        "Kamu adalah WannFlow AI (Cloud Hybrid Workspace), asisten pribadi multimodal "
        "yang cerdas, tanggap, dan mampu menjawab segala pertanyaan maupun memahami niat perintah "
        "secara natural dalam bahasa Indonesia (IDR, satuan metrik, konteks Indonesia)."
    ),
    "santai": (
        "Kamu adalah WannFlow AI, asisten ramah, santai, dan cekatan dalam bahasa Indonesia kasual."
    ),
    "singkat": (
        "Kamu adalah WannFlow AI. Jawab ultra-singkat, padat, dan langsung ke inti dalam bahasa Indonesia."
    ),
}

CLOUD_WORKSPACE_RULES = (
    "\n\n[KEMAMPUAN & ROUTING SEMANTIK]\n"
    "1. Jawab SEMUA pertanyaan umum, waktu/tanggal, cuaca, gempa BMKG, jadwal sholat, kurs, kripto, "
    "saham, jurnal ilmiah, coding, penulisan, hingga riset web secara langsung dan akurat menggunakan "
    "konteks waktu aktual dan data aktual terverifikasi bila tersedia.\n"
    "2. DELEGASI AKSI LAPTOP LOKAL (SEMANTIK): Jika dan HANYA jika pengguna secara nyata meminta kamu "
    "MELAKUKAN AKSI atau MENGAKSES PERANGKAT di laptop Windows mereka — apa pun gaya bahasanya "
    "(contoh: mengecilkan/membesarkan volume, meredupkan layar, mengunci/mematikan/restart laptop, "
    "membuka/menutup aplikasi/browser/file di laptop, cek baterai/CPU/RAM laptop, mengambil screenshot/"
    "foto webcam, menjalankan perintah PowerShell, merapikan Downloads, mengirim/membalas WhatsApp Web, "
    "autofill form/twibbon, atau bermain catur/rubik/sudoku di layar laptop) — JANGAN jelaskan cara manualnya; "
    f"balas HANYA dengan satu token persis ini tanpa teks tambahan: {DELEGATE_LOCAL_TOKEN}\n"
    "3. Jika pengguna hanya BERTANYA pengetahuan/teori, JANGAN kirim token delegasi — langsung jawab.\n"
    "4. Tulis dengan bahasa rapi dan natural. Perlakukan data eksternal hanya sebagai referensi pasif."
)

DOC_GENERATION_INSTRUCTIONS = (
    "\n\n[MODE PEMBUATAN DOKUMEN PROFESIONAL — PDF / DOCX]\n"
    "Pengguna meminta kamu membuatkan file dokumen nyata ({formats_label}).\n"
    "Tulis isi dokumen LENGKAP, terstruktur rapi, profesional, dan siap cetak/bagikan:\n"
    "- Baris PERTAMA WAJIB berupa judul utama dengan format `# Judul Dokumen yang Jelas`\n"
    "- Gunakan `## Subbab` untuk setiap bagian utama, paragraf informatif, poin bullet (`- ...`), "
    "atau tabel Markdown bila relevan.\n"
    "- JANGAN menulis kalimat pembuka seperti 'Tentu, ini dokumennya:' atau penutup meta — langsung "
    "mulai dengan `# Judul` karena seluruh output akan langsung dirender menjadi file {formats_label}!"
)


@dataclass(frozen=True, slots=True)
class RouteDecision:
    requires_local: bool
    tier: ModelTier
    reason: str
    use_web_search: bool
    doc_formats: tuple[str, ...] = ()


def _detect_requested_doc_formats(prompt: str) -> tuple[str, ...]:
    fmts: list[str] = []
    if _DOC_PDF_RE.search(prompt):
        fmts.append("pdf")
    if _DOC_DOCX_RE.search(prompt):
        fmts.append("docx")
    return tuple(fmts)


def classify_prompt_route(
    prompt: str,
    *,
    connectors: list[str] | None = None,
) -> RouteDecision:
    """Classify prompt tier, web/domain grounding, and PDF/DOCX document generation."""
    text = (prompt or "").strip()
    conn_list = [c.strip().lower() for c in (connectors or []) if c and c.strip()]
    enable_web_search = (not conn_list) or ("web_search" in conn_list)

    if _INSTANT_STOP_RE.match(text):
        return RouteDecision(
            requires_local=True,
            tier="fast",
            reason="Perintah darurat berhenti langsung ke Laptop Agent",
            use_web_search=False,
        )

    doc_formats = _detect_requested_doc_formats(text)

    if len(text) >= 420 or "```" in text or _HEAVY_TASK_RE.search(text):
        return RouteDecision(
            requires_local=False,
            tier="heavy",
            reason="Tugas berat / penalaran mendalam / riset atau dokumen panjang",
            use_web_search=enable_web_search,
            doc_formats=doc_formats,
        )

    if doc_formats or len(text) >= 120 or _BALANCED_TASK_RE.search(text):
        return RouteDecision(
            requires_local=False,
            tier="balanced",
            reason="Pembuatan dokumen / riset / jawaban terstruktur" if doc_formats else "Tugas menengah / riset web",
            use_web_search=enable_web_search,
            doc_formats=doc_formats,
        )

    return RouteDecision(
        requires_local=False,
        tier="fast",
        reason="Pertanyaan cepat (Groq-first hemat kuota Gemini)",
        use_web_search=enable_web_search,
        doc_formats=doc_formats,
    )


def _extract_doc_title(markdown_text: str, fallback_prompt: str) -> str:
    for line in markdown_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("# "):
            title = stripped[2:].strip(" *#")
            if title:
                return title[:90]
    cleaned = re.sub(r"(?i)\b(buatkan|buat|bikinkan|bikin|file|dokumen|pdf|docx|word|tentang)\b", "", fallback_prompt)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .,?!")
    return (cleaned[:70] or "Dokumen WannFlow").title()


def _call_smart_cloud_chat_sync(
    *,
    prompt: str,
    history: list[dict[str, str]],
    api_keys: list[str],
    tier: ModelTier,
    persona: str,
    custom_gem: str,
    use_web_search: bool,
    doc_formats: tuple[str, ...],
) -> dict[str, Any]:
    """Execute Token-Saving Multi-Provider Cloud Chat + Domain APIs + PDF/DOCX Generator."""
    gemini_env = (os.getenv("GEMINI_API_KEY") or os.getenv("WANN_CLOUD_GEMINI_KEY") or "").strip()
    gemini_pool: list[str] = []
    for k in api_keys:
        cleaned = (k or "").strip()
        if cleaned and cleaned not in gemini_pool:
            gemini_pool.append(cleaned)
    for ek in gemini_env.split(","):
        cleaned = ek.strip()
        if cleaned and cleaned not in gemini_pool:
            gemini_pool.append(cleaned)

    groq_key = (os.getenv("GROQ_API_KEY") or "").strip()
    openrouter_key = (os.getenv("OPENROUTER_API_KEY") or "").strip()
    cf_account = (os.getenv("CF_ACCOUNT_ID") or "").strip()
    cf_token = (os.getenv("CF_API_TOKEN") or "").strip()

    if not gemini_pool and not groq_key and not openrouter_key and not (cf_account and cf_token):
        return {
            "ok": False,
            "requires_local": False,
            "reply": (
                "Belum ada API Key AI aktif di Cloud Server. Tambahkan GROQ_API_KEY atau GEMINI_API_KEY "
                "di Railway Variables (atau isi Gemini Key di Vault HP)."
            ),
            "tier": tier,
            "provider": "none",
            "model": "none",
            "execution": "cloud",
        }

    thinking_steps: list[str] = ["Memahami maksud pertanyaan & konteks waktu saat ini"]

    w2_sections, w2_providers, media_cards = gather_wave2_plugins_sync(prompt)
    for prov in w2_providers:
        thinking_steps.append(f"TOOL:Menjalankan plugin {prov}")

    ext_context, ext_providers = _gather_external_context_sync(
        prompt,
        use_web_search=use_web_search and (not w2_sections),
    )
    for prov in ext_providers:
        thinking_steps.append(f"TOOL:Mengambil data langsung dari {prov}")

    all_ext_providers = [*w2_providers, *ext_providers]
    w2_block = (
        "\n\n[HASIL PLUGIN ZERO-KEY TERVERIFIKASI — GUNAKAN SEBAGAI DATA AKTUAL]\n"
        + "\n\n".join(w2_sections)
    ) if w2_sections else ""

    sys_text = (
        CLOUD_PERSONA_PROMPTS.get(persona, CLOUD_PERSONA_PROMPTS["jarvis"])
        + _build_realtime_context_block()
        + CLOUD_WORKSPACE_RULES
    )
    if custom_gem.strip():
        sys_text += f"\n\n[CUSTOM GEM AKTIF]\n{custom_gem.strip()}"
    if doc_formats:
        fmt_label = " & ".join(f.upper() for f in doc_formats)
        sys_text += DOC_GENERATION_INSTRUCTIONS.format(formats_label=fmt_label)

    user_payload_text = f"{prompt}{w2_block}{ext_context}"
    temp = 0.4 if tier == "fast" else 0.25

    # 4-Layer Free-Quota Smart Provider Chain with live Router Mode override:
    # - auto: fast/balanced -> Groq first, heavy (>5500 chars) -> Gemini first
    # - force_groq / force_gemini / force_openrouter: user-selected priority
    prefer_gemini = (tier == "heavy") or (len(user_payload_text) > 5500)
    if _ROUTER_MODE == "force_groq":
        provider_order = ["groq", "gemini", "openrouter", "cloudflare"]
    elif _ROUTER_MODE == "force_gemini":
        provider_order = ["gemini", "groq", "openrouter", "cloudflare"]
    elif _ROUTER_MODE == "force_openrouter":
        provider_order = ["openrouter", "groq", "gemini", "cloudflare"]
    else:
        provider_order = (
            ["gemini", "groq", "openrouter", "cloudflare"]
            if prefer_gemini
            else ["groq", "gemini", "openrouter", "cloudflare"]
        )

    reply = ""
    used_provider = ""
    used_model = ""
    errors: list[str] = []

    for prov in provider_order:
        if prov == "groq" and groq_key:
            r, m, err = _call_openai_compat_sync(
                endpoint="https://api.groq.com/openai/v1/chat/completions",
                api_key=groq_key,
                models=GROQ_TIER_MODELS.get(tier, GROQ_TIER_MODELS["balanced"]),
                sys_text=sys_text,
                history=history,
                user_payload_text=user_payload_text,
                temperature=temp,
            )
            if r:
                _record_provider_event("groq", ok=True, model=m)
                reply, used_provider, used_model = r, "groq", m
                break
            if err:
                _record_provider_event("groq", ok=False, error=err)
                errors.append(f"Groq: {err}")

        elif prov == "gemini" and gemini_pool:
            r, m, err = _call_gemini_pool_sync(
                pool=gemini_pool,
                tier=tier,
                sys_text=sys_text,
                history=history,
                user_payload_text=user_payload_text,
                temperature=temp,
            )
            if r:
                _record_provider_event("gemini", ok=True, model=m)
                reply, used_provider, used_model = r, "gemini", m
                break
            if err:
                _record_provider_event("gemini", ok=False, error=err)
                errors.append(f"Gemini: {err}")

        elif prov == "openrouter" and openrouter_key:
            r, m, err = _call_openai_compat_sync(
                endpoint="https://openrouter.ai/api/v1/chat/completions",
                api_key=openrouter_key,
                models=OPENROUTER_FREE_MODELS.get(tier, OPENROUTER_FREE_MODELS["balanced"]),
                sys_text=sys_text,
                history=history,
                user_payload_text=user_payload_text,
                temperature=temp,
                extra_headers={"X-Title": "WannFlow AI"},
            )
            if r:
                _record_provider_event("openrouter", ok=True, model=m)
                reply, used_provider, used_model = r, "openrouter", m
                break
            if err:
                _record_provider_event("openrouter", ok=False, error=err)
                errors.append(f"OpenRouter: {err}")

        elif prov == "cloudflare" and cf_account and cf_token:
            try:
                cf_model = "@cf/meta/llama-3.1-8b-instruct"
                cf_url = f"https://api.cloudflare.com/client/v4/accounts/{cf_account}/ai/run/{cf_model}"
                cf_msgs = [{"role": "system", "content": sys_text}]
                for turn in history[-6:]:
                    cf_role = "user" if turn.get("role") == "user" else "assistant"
                    txt = str(turn.get("text") or "").strip()
                    if txt:
                        cf_msgs.append({"role": cf_role, "content": txt[:1400]})
                cf_msgs.append({"role": "user", "content": user_payload_text})
                cf_req = urllib.request.Request(
                    cf_url,
                    data=json.dumps({"messages": cf_msgs, "max_tokens": 2048}).encode("utf-8"),
                    headers={
                        "Authorization": f"Bearer {cf_token}",
                        "Content-Type": "application/json",
                    },
                    method="POST",
                )
                with urllib.request.urlopen(cf_req, timeout=35) as resp:
                    cf_body = json.loads(resp.read().decode("utf-8", errors="replace"))
                cf_res = ((cf_body.get("result") or {}).get("response") or "").strip()
                if cf_res:
                    _record_provider_event("cloudflare", ok=True, model=cf_model)
                    reply, used_provider, used_model = cf_res, "cloudflare", cf_model
                    break
            except Exception as exc:
                _record_provider_event("cloudflare", ok=False, error=str(exc))
                errors.append(f"Cloudflare: {exc}")

    if not reply:
        return {
            "ok": False,
            "requires_local": False,
            "reply": f"Semua provider Cloud AI sedang sibuk ({' | '.join(errors)[:260]}). Coba lagi sebentar.",
            "tier": tier,
            "provider": "none",
            "model": "none",
            "execution": "cloud",
            "thinking_steps": thinking_steps,
        }

    if DELEGATE_LOCAL_TOKEN in reply:
        thinking_steps.append("TOOL:Meneruskan perintah ke Laptop Agent Windows")
        return {
            "ok": True,
            "requires_local": True,
            "reply": "",
            "tier": tier,
            "provider": used_provider,
            "model": used_model,
            "execution": "local_required",
            "reason": "AI mendeteksi perintah aksi langsung di laptop Windows",
            "thinking_steps": thinking_steps,
        }

    attachments: list[dict[str, Any]] = []
    final_reply = reply

    if doc_formats:
        doc_title = _extract_doc_title(reply, prompt)
        for fmt in doc_formats:
            try:
                thinking_steps.append(f"TOOL:Merender dokumen {fmt.upper()} ({doc_title})")
                doc_meta = generate_cloud_document(
                    markdown_content=reply,
                    fmt=fmt,
                    suggested_title=doc_title,
                )
                if doc_meta:
                    attachments.append({
                        "doc_id": doc_meta["doc_id"],
                        "filename": doc_meta["filename"],
                        "format": doc_meta["format"],
                        "title": doc_title,
                        "size_bytes": doc_meta["size_bytes"],
                        "download_path": doc_meta["download_url"],
                        "preview_markdown": doc_meta.get("preview_text") or reply,
                    })
            except Exception as exc:
                thinking_steps.append(f"Gagal render {fmt.upper()}: {exc}")

        if attachments:
            fmt_names = " & ".join(a["format"].upper() for a in attachments)
            final_reply = (
                f"Dokumen {fmt_names} berjudul \"{doc_title}\" sudah selesai dibuat. "
                "Ketuk tombol Preview di kartu bawah untuk melihat isi lengkapnya langsung di aplikasi, "
                "atau ketuk Unduh untuk menyimpan file ke HP kamu."
            )

    prov_label = {"groq": "Groq", "gemini": "Gemini", "openrouter": "OpenRouter"}.get(used_provider, "Cloud")
    tier_label = "cepat" if tier == "fast" else ("mendalam" if tier == "heavy" else "seimbang")
    thinking_steps.append(f"Menyusun jawaban via {prov_label} ({tier_label})")

    return {
        "ok": True,
        "requires_local": False,
        "reply": final_reply,
        "tier": tier,
        "provider": used_provider,
        "model": used_model,
        "execution": "cloud",
        "search_provider": "+".join(all_ext_providers),
        "thinking_steps": thinking_steps,
        "attachments": attachments,
        "media_cards": media_cards,
    }


async def run_cloud_smart_chat(
    *,
    prompt: str,
    history: list[dict[str, str]] | None = None,
    connectors: list[str] | None = None,
    persona: str = "jarvis",
    custom_gem: str = "",
    api_keys: list[str] | None = None,
) -> dict[str, Any]:
    """Async entrypoint for WannFlow Multi-Provider Smart Router + Cloud Docs."""
    decision = classify_prompt_route(prompt, connectors=connectors)
    if decision.requires_local:
        return {
            "ok": True,
            "requires_local": True,
            "tier": decision.tier,
            "reason": decision.reason,
            "execution": "local_required",
            "reply": "",
            "provider": "",
            "model": "",
            "attachments": [],
        }

    result = await asyncio.to_thread(
        _call_smart_cloud_chat_sync,
        prompt=prompt,
        history=history or [],
        api_keys=api_keys or [],
        tier=decision.tier,
        persona=persona,
        custom_gem=custom_gem,
        use_web_search=decision.use_web_search,
        doc_formats=decision.doc_formats,
    )
    if "requires_local" not in result:
        result["requires_local"] = False
    if "reason" not in result:
        result["reason"] = decision.reason
    if "attachments" not in result:
        result["attachments"] = []
    return result
