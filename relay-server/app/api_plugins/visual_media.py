"""Wave 2 Zero-Key Visual & Media Plugins (QuickChart Chart/QR, Jikan, iTunes, AI Image)."""

from __future__ import annotations

import json
import os
import re
from typing import Any
import urllib.parse
import urllib.request

_IMG_GEN_RE = re.compile(
    r"(?i)\b(buat(?:kan)?|bikin(?:kan)?|generate|gambar(?:kan)?|lukis(?:kan)?)\b"
    r".{0,35}\b(gambar|foto|ilustrasi|poster|wallpaper|logo|artwork|image)\b"
)
_QR_RE = re.compile(
    r"(?i)\b(buat(?:kan)?|bikin(?:kan)?|generate)\b.{0,25}\b(qr\s*code|qrcode|kode\s*qr|qr)\b|"
    r"^\s*qr\s+(?:code\s+)?(.+)"
)
_CHART_RE = re.compile(
    r"(?i)\b(buat(?:kan)?|bikin(?:kan)?|generate|tampilkan)\b.{0,30}\b(grafik|chart|diagram\s+batang|bar\s+chart|line\s+chart|pie\s+chart)\b"
)
_ANIME_RE = re.compile(r"(?i)\b(anime|manga|myanimelist|jikan)\b")
_ITUNES_RE = re.compile(r"(?i)\b(cari\s+lagu|info\s+lagu|album\s+lagu|podcast|itunes)\b")
_URL_RE = re.compile(r"https?://[^\s<>()\"']+", re.IGNORECASE)


def _get_json(url: str, timeout: int = 9) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": "WannFlowCloud/2.0"}, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _slugify(text: str, prefix: str, ext: str = "png") -> str:
    clean = re.sub(r"[^A-Za-z0-9]+", "_", text or "").strip("_")[:36]
    return f"{prefix}_{clean or 'wannflow'}.{ext}"


def build_pollinations_image_card(prompt: str) -> dict[str, Any] | None:
    if not _IMG_GEN_RE.search(prompt):
        return None
    base = (os.getenv("WANN_IMAGE_GEN_BASE") or "").strip().rstrip("/")
    if not base:
        return None
    cleaned = re.sub(
        r"(?i)^\s*(tolong\s+)?(buat(?:kan)?|bikin(?:kan)?|generate|gambar(?:kan)?|lukis(?:kan)?)\s*"
        r"(saya\s+|aku\s+)?(sebuah\s+)?(gambar|foto|ilustrasi|poster|wallpaper|logo|artwork|image)\s*"
        r"(tentang|dari|berupa|dengan)?\s*",
        "",
        prompt.strip(),
    ).strip(" .?!")
    img_prompt = cleaned if len(cleaned) >= 4 else prompt.strip()
    encoded = urllib.parse.quote(img_prompt[:320], safe="")
    url = f"{base}/{encoded}?width=768&height=768"
    return {
        "type": "image",
        "title": f"Gambar AI: {img_prompt[:46]}",
        "subtitle": "AI Image • 768×768 PNG",
        "image_url": url,
        "filename": _slugify(img_prompt, "WannFlow_AI", "png"),
    }


def build_quickchart_qr_card(prompt: str) -> dict[str, Any] | None:
    if not _QR_RE.search(prompt):
        return None
    urls = _URL_RE.findall(prompt)
    if urls:
        payload = urls[0].rstrip(".,);]")
    else:
        cleaned = re.sub(
            r"(?i)\b(tolong|buat(?:kan)?|bikin(?:kan)?|generate|qr\s*code|qrcode|kode\s*qr|qr|untuk|dari|link|teks)\b",
            "",
            prompt,
        ).strip(" :\"'.,?!")
        payload = cleaned if cleaned else "WannFlow AI"
    q = urllib.parse.urlencode({
        "text": payload[:400],
        "size": 420,
        "margin": 2,
        "dark": "00e5ff",
        "light": "070d19",
    })
    return {
        "type": "qr",
        "title": f"QR Code: {payload[:42]}",
        "subtitle": "QuickChart QR • 420×420 PNG",
        "image_url": f"https://quickchart.io/qr?{q}",
        "filename": _slugify(payload, "WannFlow_QR", "png"),
    }


def build_quickchart_chart_card(prompt: str) -> dict[str, Any] | None:
    if not _CHART_RE.search(prompt):
        return None
    pairs = re.findall(r"([A-Za-z0-9_\- ]{1,18})\s*[:=]\s*(-?\d+(?:\.\d+)?)", prompt)
    if len(pairs) < 2:
        return None
    labels = [p[0].strip() for p in pairs[:10]]
    values = [float(p[1]) for p in pairs[:10]]
    low = prompt.lower()
    chart_type = "pie" if "pie" in low else ("line" if ("line" in low or "garis" in low) else "bar")
    cfg = {
        "type": chart_type,
        "data": {
            "labels": labels,
            "datasets": [
                {
                    "label": "Data",
                    "data": values,
                    "backgroundColor": [
                        "#22d3ee", "#818cf8", "#34d399", "#fb7185",
                        "#fbbf24", "#38bdf8", "#a78bfa", "#4ade80",
                    ][: len(values)],
                    "borderColor": "#22d3ee",
                    "fill": chart_type != "line",
                }
            ],
        },
        "options": {
            "plugins": {"legend": {"labels": {"color": "#e2e8f0"}}},
            "scales": {}
            if chart_type == "pie"
            else {
                "x": {"ticks": {"color": "#cbd5e1"}},
                "y": {"ticks": {"color": "#cbd5e1"}},
            },
        },
    }
    q = urllib.parse.urlencode({
        "c": json.dumps(cfg, separators=(",", ":")),
        "width": 720,
        "height": 420,
        "backgroundColor": "#0b1220",
    })
    return {
        "type": "chart",
        "title": f"Grafik {chart_type.title()} ({len(labels)} titik data)",
        "subtitle": "QuickChart • 720×420 PNG",
        "image_url": f"https://quickchart.io/chart?{q}",
        "filename": _slugify(chart_type, "WannFlow_Chart", "png"),
    }


def fetch_jikan_anime_sync(prompt: str) -> str:
    if not _ANIME_RE.search(prompt):
        return ""
    q_txt = re.sub(
        r"(?i)\b(cari|carikan|info|sinopsis|rating|skor|jadwal|rekomendasi|anime|manga|myanimelist|jikan|tentang)\b",
        "",
        prompt,
    ).strip(" ?!.,")
    if len(q_txt) < 2:
        return ""
    try:
        q = urllib.parse.urlencode({"q": q_txt[:80], "limit": 4, "sfw": "true"})
        data = _get_json(f"https://api.jikan.moe/v4/anime?{q}", timeout=8)
        items = data.get("data") or []
        if not items:
            return ""
        lines = ["Info Anime (Jikan / MyAnimeList):"]
        for it in items[:4]:
            title = it.get("title") or "-"
            score = it.get("score") or "-"
            eps = it.get("episodes") or "?"
            status = it.get("status") or "-"
            year = it.get("year") or "-"
            syn = str(it.get("synopsis") or "").replace("\n", " ")[:180]
            lines.append(f"- {title} ({year}) | Skor: {score} | Ep: {eps} | {status}\n  {syn}...")
        return "\n".join(lines)
    except Exception:
        return ""


def fetch_itunes_search_sync(prompt: str) -> str:
    if not _ITUNES_RE.search(prompt):
        return ""
    q_txt = re.sub(
        r"(?i)\b(cari|carikan|info|lagu|album|podcast|itunes|tentang|dari)\b",
        "",
        prompt,
    ).strip(" ?!.,")
    if len(q_txt) < 2:
        return ""
    try:
        entity = "podcast" if "podcast" in prompt.lower() else "song"
        q = urllib.parse.urlencode({"term": q_txt[:80], "country": "ID", "entity": entity, "limit": 5})
        data = _get_json(f"https://itunes.apple.com/search?{q}", timeout=8)
        items = data.get("results") or []
        if not items:
            return ""
        lines = ["Hasil Pencarian Musik/Podcast (iTunes Apple):"]
        for it in items[:5]:
            track = it.get("trackName") or it.get("collectionName") or "-"
            artist = it.get("artistName") or "-"
            album = it.get("collectionName") or "-"
            rel = str(it.get("releaseDate") or "")[:10]
            lines.append(f"- {track} — {artist} (Album: {album}, Rilis: {rel})")
        return "\n".join(lines)
    except Exception:
        return ""
