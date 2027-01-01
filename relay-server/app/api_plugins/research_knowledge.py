"""Wave 2 Zero-Key Research, Academic, Quran, Holidays, AQI & Grammar Plugins."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import re
from typing import Any
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

_WORLD_BANK_RE = re.compile(
    r"(?i)\b(world\s*bank|bank\s*dunia|pdb|gdp|inflasi|populasi|pertumbuhan\s+ekonomi)\b"
)
_CROSSREF_RE = re.compile(r"(?i)\b(doi|crossref|sitasi|daftar\s+pustaka|bibtex|10\.\d{4,9}/)\b")
_ARXIV_RE = re.compile(r"(?i)\b(arxiv|preprint|paper\s+ai|paper\s+ml|riset\s+fisika|riset\s+komputer)\b")
_PUBCHEM_RE = re.compile(
    r"(?i)\b(pubchem|rumus\s+kimia|massa\s+molekul|senyawa|iupac|molekul)\b"
)
_QURAN_RE = re.compile(
    r"(?i)\b(quran|al-?qur'?an|ayat|surah|surat)\b.{0,30}\b(\d{1,3})\s*[:\-]\s*(\d{1,3})\b"
)
_HOLIDAY_RE = re.compile(r"(?i)\b(hari\s+libur|tanggal\s+merah|libur\s+nasional|cuti\s+bersama)\b")
_AQI_RE = re.compile(r"(?i)\b(aqi|kualitas\s+udara|polusi\s+udara|pm2\.?5|pm10|indeks\s+udara)\b")
_GRAMMAR_RE = re.compile(
    r"(?i)\b(cek\s+grammar|perbaiki\s+grammar|koreksi\s+grammar|grammar\s+check|cek\s+ejaan)\b"
)


def _get_json(url: str, timeout: int = 9) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": "WannFlowCloud/2.0"}, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def fetch_worldbank_sync(prompt: str) -> str:
    if not _WORLD_BANK_RE.search(prompt):
        return ""
    low = prompt.lower()
    if "inflasi" in low:
        ind, label = "FP.CPI.TOTL.ZG", "Inflasi Tahunan (%)"
    elif "populasi" in low or "penduduk" in low:
        ind, label = "SP.POP.TOTL", "Total Populasi"
    elif "pertumbuhan" in low:
        ind, label = "NY.GDP.MKTP.KD.ZG", "Pertumbuhan PDB (%)"
    else:
        ind, label = "NY.GDP.MKTP.CD", "PDB Nominal (USD)"

    country = "IDN"
    for kw, code in (
        ("amerika", "USA"), ("usa", "USA"), ("jepang", "JPN"),
        ("china", "CHN"), ("singapura", "SGP"), ("malaysia", "MYS"),
        ("inggris", "GBR"), ("jerman", "DEU"), ("india", "IND"),
    ):
        if kw in low:
            country = code
            break
    try:
        url = f"https://api.worldbank.org/v2/country/{country}/indicator/{ind}?format=json&mrv=5"
        data = _get_json(url, timeout=9)
        if not isinstance(data, list) or len(data) < 2 or not data[1]:
            return ""
        rows = [r for r in data[1] if r.get("value") is not None]
        if not rows:
            return ""
        cname = (rows[0].get("country") or {}).get("value") or country
        lines = [f"Data Resmi World Bank — {cname} ({label}):"]
        for r in rows[:5]:
            val = float(r["value"])
            fmt_val = f"${val:,.0f}" if "USD" in label else (f"{val:,.0f}" if "Populasi" in label else f"{val:.2f}%")
            lines.append(f"- {r.get('date')}: {fmt_val}")
        return "\n".join(lines)
    except Exception:
        return ""


def fetch_crossref_sync(prompt: str) -> str:
    if not _CROSSREF_RE.search(prompt):
        return ""
    doi_m = re.search(r"(10\.\d{4,9}/[^\s,;\"')]+)", prompt)
    try:
        if doi_m:
            doi = urllib.parse.quote(doi_m.group(1), safe="/")
            data = _get_json(f"https://api.crossref.org/works/{doi}", timeout=9)
            it = data.get("message") or {}
            items = [it] if it else []
        else:
            q_txt = re.sub(
                r"(?i)\b(carikan|cari|doi|crossref|sitasi|daftar\s+pustaka|bibtex|tentang)\b",
                "",
                prompt,
            ).strip(" ?!.,")
            q = urllib.parse.urlencode({"query": q_txt[:100], "rows": 4})
            data = _get_json(f"https://api.crossref.org/works?{q}", timeout=9)
            items = (data.get("message") or {}).get("items") or []
        if not items:
            return ""
        lines = ["Metadata Jurnal & DOI (Crossref):"]
        for idx, it in enumerate(items[:4], start=1):
            title = ((it.get("title") or ["Tanpa Judul"])[0])[:130]
            authors = ", ".join(
                f"{a.get('family', '')} {a.get('given', '')}".strip()
                for a in (it.get("author") or [])[:3]
            )
            year = ""
            parts = ((it.get("published") or it.get("created") or {}).get("date-parts")) or []
            if parts and parts[0]:
                year = str(parts[0][0])
            pub = it.get("publisher") or ""
            doi_str = it.get("DOI") or ""
            lines.append(f"[{idx}] {title} ({year}) — {authors} | {pub} | DOI: {doi_str}")
        return "\n".join(lines)
    except Exception:
        return ""


def fetch_arxiv_sync(prompt: str) -> str:
    if not _ARXIV_RE.search(prompt):
        return ""
    q_txt = re.sub(
        r"(?i)\b(carikan|cari|paper|arxiv|preprint|jurnal|riset|terbaru|tentang)\b",
        "",
        prompt,
    ).strip(" ?!.,")
    if len(q_txt) < 3:
        return ""
    try:
        q = urllib.parse.urlencode({
            "search_query": f"all:{q_txt[:100]}",
            "start": 0,
            "max_results": 4,
            "sortBy": "submittedDate",
            "sortOrder": "descending",
        })
        req = urllib.request.Request(
            f"https://export.arxiv.org/api/query?{q}",
            headers={"User-Agent": "WannFlowCloud/2.0"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            xml_text = resp.read().decode("utf-8", errors="replace")
        root = ET.fromstring(xml_text)
        ns = {"a": "http://www.w3.org/2005/Atom"}
        entries = root.findall("a:entry", ns)
        if not entries:
            return ""
        lines = ["Paper Terbaru arXiv:"]
        for idx, e in enumerate(entries[:4], start=1):
            title = re.sub(r"\s+", " ", (e.findtext("a:title", "", ns) or "")).strip()
            pub = (e.findtext("a:published", "", ns) or "")[:10]
            link = (e.findtext("a:id", "", ns) or "").strip()
            authors = ", ".join(
                (a.findtext("a:name", "", ns) or "") for a in e.findall("a:author", ns)[:2]
            )
            lines.append(f"[{idx}] {title} ({pub}) — {authors} | {link}")
        return "\n".join(lines)
    except Exception:
        return ""


def fetch_pubchem_sync(prompt: str) -> str:
    if not _PUBCHEM_RE.search(prompt):
        return ""
    m = re.search(
        r"(?i)\b(?:senyawa|molekul|rumus\s+kimia|pubchem|iupac|massa\s+molekul)\s+(?:dari\s+)?([A-Za-z0-9\-\s]{2,32})",
        prompt,
    )
    if not m:
        return ""
    name = m.group(1).strip(" ?!.,")
    # Quick Indonesian -> English chemical name map for common school compounds
    id_to_en = {
        "air": "water", "garam": "sodium chloride", "gula": "sucrose",
        "glukosa": "glucose", "kafein": "caffeine", "etanol": "ethanol",
        "asam sulfat": "sulfuric acid", "asam klorida": "hydrochloric acid",
        "karbon dioksida": "carbon dioxide", "amonia": "ammonia", "metana": "methane",
    }
    eng = id_to_en.get(name.lower(), name)
    try:
        enc = urllib.parse.quote(eng)
        url = (
            f"https://pubchem.ncbi.nlm.nih.gov/rest/pug/compound/name/{enc}/property/"
            "MolecularFormula,MolecularWeight,IUPACName/JSON"
        )
        data = _get_json(url, timeout=8)
        props = (data.get("PropertyTable") or {}).get("Properties") or []
        if not props:
            return ""
        p = props[0]
        return (
            f"Data Kimia PubChem ({eng}):\n"
            f"- Rumus Molekul: {p.get('MolecularFormula')}\n"
            f"- Massa Molekul: {p.get('MolecularWeight')} g/mol\n"
            f"- Nama IUPAC: {p.get('IUPACName')} (CID: {p.get('CID')})"
        )
    except Exception:
        return ""


def fetch_quran_ayah_sync(prompt: str) -> str:
    m = _QURAN_RE.search(prompt)
    if not m:
        return ""
    surah, ayah = m.group(2), m.group(3)
    try:
        url = f"https://api.alquran.cloud/v1/ayah/{surah}:{ayah}/editions/quran-uthmani,id.indonesian"
        data = _get_json(url, timeout=8)
        editions = data.get("data") or []
        if not isinstance(editions, list) or len(editions) < 2:
            return ""
        ar = editions[0]
        idn = editions[1]
        sname = (ar.get("surah") or {}).get("englishName") or f"Surah {surah}"
        return (
            f"Al-Qur'an — QS. {sname} ({surah}:{ayah}):\n"
            f"- Arab: {ar.get('text')}\n"
            f"- Terjemahan Indonesia: {idn.get('text')}"
        )
    except Exception:
        return ""


def fetch_holidays_sync(prompt: str) -> str:
    if not _HOLIDAY_RE.search(prompt):
        return ""
    ym = re.search(r"\b(202[4-9])\b", prompt)
    year = int(ym.group(1)) if ym else datetime.now(timezone.utc).year
    low = prompt.lower()
    cc = "ID"
    for kw, code in (("jepang", "JP"), ("singapura", "SG"), ("amerika", "US"), ("inggris", "GB")):
        if kw in low:
            cc = code
            break
    try:
        data = _get_json(f"https://date.nager.at/api/v3/PublicHolidays/{year}/{cc}", timeout=8)
        if not isinstance(data, list) or not data:
            return ""
        lines = [f"Daftar Hari Libur Nasional {cc} Tahun {year} (Nager.Date):"]
        for h in data[:16]:
            lines.append(f"- {h.get('date')}: {h.get('localName')} ({h.get('name')})")
        return "\n".join(lines)
    except Exception:
        return ""


def fetch_air_quality_sync(prompt: str) -> str:
    if not _AQI_RE.search(prompt):
        return ""
    city = "Banjarmasin"
    cm = re.search(r"(?i)\b(?:di|kota)\s+([A-Za-z][A-Za-z\s]{2,24}?)(?=\s*(?:hari|sekarang|\?|$|,|\.))", prompt)
    if cm:
        city = cm.group(1).strip()
    try:
        gq = urllib.parse.urlencode({"name": city, "count": 1, "language": "id", "format": "json"})
        geo = _get_json(f"https://geocoding-api.open-meteo.com/v1/search?{gq}", timeout=8)
        res = geo.get("results") or []
        if not res:
            return ""
        lat, lon = res[0]["latitude"], res[0]["longitude"]
        aq = urllib.parse.urlencode({
            "latitude": lat,
            "longitude": lon,
            "current": "us_aqi,pm2_5,pm10,carbon_monoxide,ozone",
        })
        data = _get_json(f"https://air-quality-api.open-meteo.com/v1/air-quality?{aq}", timeout=8)
        cur = data.get("current") or {}
        if not cur:
            return ""
        return (
            f"Kualitas Udara Real-Time Open-Meteo ({res[0].get('name', city)}):\n"
            f"- US AQI: {cur.get('us_aqi')} | PM2.5: {cur.get('pm2_5')} µg/m³ | PM10: {cur.get('pm10')} µg/m³\n"
            f"- Ozon (O3): {cur.get('ozone')} µg/m³ | CO: {cur.get('carbon_monoxide')} µg/m³"
        )
    except Exception:
        return ""


def fetch_languagetool_sync(prompt: str) -> str:
    if not _GRAMMAR_RE.search(prompt):
        return ""
    # Extract text inside quotes or after colon
    qm = re.search(r'["“](.+?)["”]', prompt, flags=re.DOTALL)
    target = qm.group(1).strip() if qm else (prompt.split(":", 1)[1].strip() if ":" in prompt else "")
    if len(target) < 5:
        return ""
    try:
        body = urllib.parse.urlencode({"text": target[:1200], "language": "auto"}).encode("utf-8")
        req = urllib.request.Request(
            "https://api.languagetool.org/v2/check",
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": "WannFlowCloud/2.0"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=9) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        matches = data.get("matches") or []
        if not matches:
            return f"Hasil LanguageTool: Tidak ditemukan kesalahan grammar pada teks \"{target[:120]}\"."
        lines = [f"Hasil Koreksi Grammar LanguageTool ({len(matches)} temuan):"]
        for m in matches[:6]:
            sugg = ", ".join(r.get("value", "") for r in (m.get("replacements") or [])[:3])
            lines.append(f"- {m.get('message')} → Saran: {sugg or '-'}")
        return "\n".join(lines)
    except Exception:
        return ""
