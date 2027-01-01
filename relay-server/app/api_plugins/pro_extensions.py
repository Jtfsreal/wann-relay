"""Wave 3 Pro Extensions (Auto-enabled when Railway env vars are configured).

Covers: OCR.space, DeepL Free, YouTube Data v3, TMDB, Unsplash (with live visual card),
GitHub REST (works public or with GITHUB_TOKEN), Remove.bg, 17TRACK, Telegram Bot, and ntfy.sh.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any
import urllib.parse
import urllib.request

_OCR_RE = re.compile(r"(?i)\b(ocr|baca\s+teks\s+gambar|ekstrak\s+teks|scan\s+teks)\b")
_DEEPL_RE = re.compile(r"(?i)\b(deepl|terjemahkan\s+pro|translate\s+pro)\b")
_YT_RE = re.compile(r"(?i)\b(youtube|cari\s+video|tutorial\s+video|video\s+yt)\b")
_TMDB_RE = re.compile(r"(?i)\b(tmdb|info\s+film|sinopsis\s+film|rating\s+film|cari\s+film|rekomendasi\s+film)\b")
_UNSPLASH_RE = re.compile(r"(?i)\b(unsplash|foto\s+hd|cari\s+foto|gambar\s+stok|stock\s+photo)\b")
_GITHUB_RE = re.compile(r"(?i)\b(github|repo\s+github|cari\s+repo|repository)\b")
_REMOVEBG_RE = re.compile(r"(?i)\b(remove\.?bg|hapus\s+background|hapus\s+latar)\b")
_TRACK_RE = re.compile(r"(?i)\b(lacak\s+paket|cek\s+resi|tracking\s+paket|17track)\b")
_NOTIFY_RE = re.compile(r"(?i)\b(kirim\s+notif|kirim\s+notifikasi|kirim\s+ke\s+telegram|ping\s+hp|ntfy)\b")
_URL_RE = re.compile(r"https?://[^\s<>()\"']+", re.IGNORECASE)


def _get_json(url: str, *, headers: dict[str, str] | None = None, timeout: int = 10) -> Any:
    hdrs = {"User-Agent": "WannFlowCloud/2.0"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def fetch_ocr_space_sync(prompt: str) -> str:
    api_key = (os.getenv("OCRSPACE_API_KEY") or "").strip()
    if not api_key or not _OCR_RE.search(prompt):
        return ""
    urls = _URL_RE.findall(prompt)
    if not urls:
        return ""
    img_url = urls[0].rstrip(".,);]")
    try:
        q = urllib.parse.urlencode({"apikey": api_key, "url": img_url, "OCREngine": "2"})
        data = _get_json(f"https://api.ocr.space/parse/imageurl?{q}", timeout=15)
        parsed = data.get("ParsedResults") or []
        text = "\n".join(str(p.get("ParsedText") or "").strip() for p in parsed).strip()
        if text:
            return f"Hasil OCR Gambar (OCR.space):\n{text[:2500]}"
        return ""
    except Exception:
        return ""


def fetch_deepl_translate_sync(prompt: str) -> str:
    api_key = (os.getenv("DEEPL_API_KEY") or "").strip()
    if not api_key or not _DEEPL_RE.search(prompt):
        return ""
    qm = re.search(r'["“](.+?)["”]', prompt, flags=re.DOTALL)
    target_text = qm.group(1).strip() if qm else (prompt.split(":", 1)[1].strip() if ":" in prompt else "")
    if len(target_text) < 2:
        return ""
    low = prompt.lower()
    target_lang = "ID"
    for kw, code in (
        ("inggris", "EN"), ("english", "EN"), ("jepang", "JA"),
        ("jerman", "DE"), ("prancis", "FR"), ("korea", "KO"), ("indonesia", "ID"),
    ):
        if kw in low:
            target_lang = code
            break
    try:
        body = urllib.parse.urlencode({"text": target_text[:2000], "target_lang": target_lang}).encode("utf-8")
        req = urllib.request.Request(
            "https://api-free.deepl.com/v2/translate",
            data=body,
            headers={
                "Authorization": f"DeepL-Auth-Key {api_key}",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        tr = (data.get("translations") or [{}])[0].get("text")
        if tr:
            return f"Terjemahan Pro DeepL (→ {target_lang}):\n{tr}"
        return ""
    except Exception:
        return ""


def fetch_youtube_search_sync(prompt: str) -> str:
    api_key = (os.getenv("YOUTUBE_API_KEY") or "").strip()
    if not api_key or not _YT_RE.search(prompt):
        return ""
    q_txt = re.sub(
        r"(?i)\b(cari|carikan|youtube|video|yt|tutorial|tentang)\b",
        "",
        prompt,
    ).strip(" ?!.,")
    if len(q_txt) < 2:
        return ""
    try:
        q = urllib.parse.urlencode({
            "part": "snippet",
            "type": "video",
            "maxResults": 4,
            "q": q_txt[:100],
            "key": api_key,
        })
        data = _get_json(f"https://www.googleapis.com/youtube/v3/search?{q}", timeout=9)
        items = data.get("items") or []
        if not items:
            return ""
        lines = ["Video YouTube Ditemukan (YouTube Data API v3):"]
        for idx, it in enumerate(items[:4], start=1):
            sn = it.get("snippet") or {}
            vid = (it.get("id") or {}).get("videoId") or ""
            lines.append(
                f"[{idx}] {sn.get('title')} — {sn.get('channelTitle')} (https://youtu.be/{vid})"
            )
        return "\n".join(lines)
    except Exception:
        return ""


def fetch_tmdb_search_sync(prompt: str) -> str:
    api_key = (os.getenv("TMDB_API_KEY") or "").strip()
    if not api_key or not _TMDB_RE.search(prompt):
        return ""
    q_txt = re.sub(
        r"(?i)\b(cari|carikan|info|sinopsis|rating|rekomendasi|film|movie|serial|tmdb|tentang)\b",
        "",
        prompt,
    ).strip(" ?!.,")
    if len(q_txt) < 2:
        return ""
    try:
        q = urllib.parse.urlencode({"api_key": api_key, "query": q_txt[:80], "language": "id-ID"})
        data = _get_json(f"https://api.themoviedb.org/3/search/multi?{q}", timeout=9)
        items = data.get("results") or []
        if not items:
            return ""
        lines = ["Info Film & Serial (TMDB):"]
        for it in items[:4]:
            title = it.get("title") or it.get("name") or "-"
            date = (it.get("release_date") or it.get("first_air_date") or "")[:4]
            vote = it.get("vote_average") or "-"
            ov = str(it.get("overview") or "")[:180]
            lines.append(f"- {title} ({date}) | Rating: {vote}/10\n  {ov}")
        return "\n".join(lines)
    except Exception:
        return ""


def fetch_unsplash_photo_sync(prompt: str) -> tuple[str, dict[str, Any] | None]:
    api_key = (os.getenv("UNSPLASH_ACCESS_KEY") or "").strip()
    if not api_key or not _UNSPLASH_RE.search(prompt):
        return "", None
    cleaned = re.sub(
        r"(?i)\b(cari|carikan|tampilkan|berikan|kasih|tolong|coba|unsplash|foto|gambar|hd|stok|stock|photo|tentang|di|ke|dari|yang|dong|ya|yuk|dong|bagus|keren|indah|pemandangan)\b",
        " ",
        prompt,
    )
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ?!.,")
    if len(cleaned) < 2:
        return "", None
    # Translate common Indonesian landmark nouns to English so Unsplash matches the exact place
    id_to_en = [
        (r"(?i)\bair\s+terjun\b", "Waterfall"),
        (r"(?i)\bgunung\b", "Mount"),
        (r"(?i)\bpantai\b", "Beach"),
        (r"(?i)\bdanau\b", "Lake"),
        (r"(?i)\bpulau\b", "Island"),
        (r"(?i)\bhutan\b", "Forest"),
        (r"(?i)\bsungai\b", "River"),
        (r"(?i)\bkota\b", "City"),
        (r"(?i)\bmasjid\b", "Mosque"),
        (r"(?i)\bcandi\b", "Temple"),
    ]
    q_en = cleaned
    for pat, repl in id_to_en:
        q_en = re.sub(pat, repl, q_en)
    q_en = re.sub(r"\s+", " ", q_en).strip()

    # Extract specific subject tokens (e.g. "bromo") to verify Unsplash returned the right landmark
    generic_words = {
        "mount", "mountain", "beach", "lake", "island", "forest", "river",
        "city", "mosque", "temple", "waterfall", "indonesia", "jawa", "java",
        "timur", "barat", "tengah", "utara", "selatan", "sunset", "sunrise",
    }
    subject_tokens = [
        tok.lower()
        for tok in re.findall(r"[A-Za-z0-9]{3,}", q_en)
        if tok.lower() not in generic_words
    ]
    try:
        q = urllib.parse.urlencode({"query": q_en[:80], "per_page": 8, "order_by": "relevant"})
        data = _get_json(
            f"https://api.unsplash.com/search/photos?{q}",
            headers={"Authorization": f"Client-ID {api_key}"},
            timeout=9,
        )
        results = data.get("results") or []
        if not results:
            return "", None

        photo = results[0]
        if subject_tokens:
            best_score = -1
            for cand in results:
                haystack = " ".join([
                    str(cand.get("slug") or ""),
                    str(cand.get("alt_description") or ""),
                    str(cand.get("description") or ""),
                ]).lower()
                score = sum(3 for tok in subject_tokens if tok in haystack)
                if score > best_score:
                    best_score = score
                    photo = cand
            # If none matched with translated query, retry with pure subject tokens (e.g. "bromo")
            if best_score <= 0 and len(subject_tokens) >= 1:
                q_retry = urllib.parse.urlencode({"query": " ".join(subject_tokens)[:80], "per_page": 5})
                data2 = _get_json(
                    f"https://api.unsplash.com/search/photos?{q_retry}",
                    headers={"Authorization": f"Client-ID {api_key}"},
                    timeout=9,
                )
                res2 = data2.get("results") or []
                for cand in res2:
                    haystack = " ".join([
                        str(cand.get("slug") or ""),
                        str(cand.get("alt_description") or ""),
                        str(cand.get("description") or ""),
                    ]).lower()
                    if any(tok in haystack for tok in subject_tokens):
                        photo = cand
                        break

        img_url = (photo.get("urls") or {}).get("regular") or ""
        author = (photo.get("user") or {}).get("name") or "Unsplash"
        desc = photo.get("alt_description") or q_en
        if not img_url:
            return "", None
        slug = re.sub(r"[^A-Za-z0-9]+", "_", q_en).strip("_")[:32] or "photo"
        card = {
            "type": "image",
            "title": f"Foto HD: {desc[:44]}",
            "subtitle": f"Unsplash • oleh {author}",
            "image_url": img_url,
            "filename": f"WannFlow_Unsplash_{slug}.jpg",
        }
        return f"Foto HD Unsplash ditemukan untuk '{q_en}' oleh {author}: {desc}", card
    except Exception:
        return "", None


def fetch_github_repos_sync(prompt: str) -> str:
    if not _GITHUB_RE.search(prompt):
        return ""
    q_txt = re.sub(
        r"(?i)\b(cari|carikan|github|repo|repository|kode|project|tentang)\b",
        "",
        prompt,
    ).strip(" ?!.,")
    if len(q_txt) < 2:
        return ""
    token = (os.getenv("GITHUB_TOKEN") or "").strip()
    hdrs = {"Accept": "application/vnd.github+json"}
    if token:
        hdrs["Authorization"] = f"Bearer {token}"
    try:
        q = urllib.parse.urlencode({"q": q_txt[:100], "sort": "stars", "order": "desc", "per_page": 4})
        data = _get_json(f"https://api.github.com/search/repositories?{q}", headers=hdrs, timeout=9)
        items = data.get("items") or []
        if not items:
            return ""
        lines = ["Repositori GitHub Terpopuler:"]
        for idx, r in enumerate(items[:4], start=1):
            lines.append(
                f"[{idx}] {r.get('full_name')} (★ {r.get('stargazers_count', 0):,}, {r.get('language') or '-'}) — "
                f"{str(r.get('description') or '')[:110]} | {r.get('html_url')}"
            )
        return "\n".join(lines)
    except Exception:
        return ""


def fetch_removebg_sync(prompt: str) -> str:
    api_key = (os.getenv("REMOVEBG_API_KEY") or "").strip()
    if not api_key or not _REMOVEBG_RE.search(prompt):
        return ""
    urls = _URL_RE.findall(prompt)
    if not urls:
        return ""
    img_url = urls[0].rstrip(".,);]")
    try:
        body = urllib.parse.urlencode({"image_url": img_url, "size": "auto"}).encode("utf-8")
        req = urllib.request.Request(
            "https://api.remove.bg/v1.0/removebg",
            data=body,
            headers={"X-Api-Key": api_key, "Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=18) as resp:
            raw = resp.read()
        if raw:
            return f"Remove.bg berhasil memproses gambar ({len(raw):,} bytes PNG transparan siap disimpan)."
        return ""
    except Exception:
        return ""


def fetch_17track_sync(prompt: str) -> str:
    api_key = (os.getenv("TRACK17_API_KEY") or "").strip()
    if not api_key or not _TRACK_RE.search(prompt):
        return ""
    rm = re.search(r"\b([A-Z0-9]{8,26})\b", prompt.upper())
    if not rm:
        return ""
    tracking_no = rm.group(1)
    try:
        payload = [{"number": tracking_no}]
        req = urllib.request.Request(
            "https://api.17track.net/track/v2.2/gettrackinfo",
            data=json.dumps(payload).encode("utf-8"),
            headers={"17token": api_key, "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        accepted = (data.get("data") or {}).get("accepted") or []
        if not accepted:
            return f"Resi {tracking_no} belum terdaftar atau belum ada update di 17TRACK."
        track = accepted[0].get("track_info") or {}
        latest = (track.get("latest_status") or {}).get("status") or "-"
        event = (track.get("latest_event") or {}).get("description") or "-"
        return f"Status Paket 17TRACK ({tracking_no}): {latest} — {event}"
    except Exception:
        return ""


def send_push_notification_sync(prompt: str) -> str:
    if not _NOTIFY_RE.search(prompt):
        return ""
    msg = re.sub(
        r"(?i)\b(tolong|kirim|notif|notifikasi|ke\s+telegram|telegram|ping\s+hp|ntfy)\b",
        "",
        prompt,
    ).strip(" :\"'.,?!")
    if not msg:
        msg = "Notifikasi tes dari WannFlow AI"

    sent_via: list[str] = []
    tg_token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    tg_chat = (os.getenv("TELEGRAM_CHAT_ID") or "").strip()
    if tg_token and tg_chat:
        try:
            body = urllib.parse.urlencode({"chat_id": tg_chat, "text": f"[WannFlow] {msg}"}).encode("utf-8")
            req = urllib.request.Request(
                f"https://api.telegram.org/bot{tg_token}/sendMessage",
                data=body,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=8):
                sent_via.append("Telegram")
        except Exception:
            pass

    ntfy_topic = (os.getenv("NTFY_TOPIC") or "").strip()
    if ntfy_topic:
        try:
            req = urllib.request.Request(
                f"https://ntfy.sh/{urllib.parse.quote(ntfy_topic)}",
                data=msg.encode("utf-8"),
                headers={"Title": "WannFlow AI", "User-Agent": "WannFlowCloud/2.0"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=8):
                sent_via.append("ntfy.sh")
        except Exception:
            pass

    if sent_via:
        return f"Notifikasi berhasil dikirim ke {' & '.join(sent_via)}: \"{msg}\""
    return ""


def gather_wave3_pro_plugins_sync(prompt: str) -> tuple[list[str], list[str], list[dict[str, Any]]]:
    """Run matching Wave 3 Pro Extension plugins."""
    sections: list[str] = []
    providers: list[str] = []
    media_cards: list[dict[str, Any]] = []

    unsplash_txt, unsplash_card = fetch_unsplash_photo_sync(prompt)
    if unsplash_card:
        media_cards.append(unsplash_card)
        providers.append("Unsplash HD")
        sections.append(unsplash_txt)

    plugins: tuple[tuple[str, Any], ...] = (
        ("OCR.space", fetch_ocr_space_sync),
        ("DeepL Pro", fetch_deepl_translate_sync),
        ("YouTube Data v3", fetch_youtube_search_sync),
        ("TMDB", fetch_tmdb_search_sync),
        ("GitHub", fetch_github_repos_sync),
        ("Remove.bg", fetch_removebg_sync),
        ("17TRACK", fetch_17track_sync),
        ("Push Notif", send_push_notification_sync),
    )
    for label, fn in plugins:
        try:
            res = fn(prompt)
            if res:
                sections.append(res)
                providers.append(label)
        except Exception:
            continue

    return sections, providers, media_cards
