"""Modular Wave 2 Zero-Key Plugin Orchestrator for WannFlow Cloud Router."""

from __future__ import annotations

from typing import Any

from app.api_plugins.dev_sec_utils import (
    check_hibp_password_sync,
    fetch_cloudflare_dns_sync,
    fetch_hackernews_top_sync,
    fetch_pkg_registry_sync,
    fetch_stackoverflow_sync,
    fetch_timeapi_zone_sync,
    run_wandbox_code_sync,
    shorten_cleanuri_sync,
)
from app.api_plugins.research_knowledge import (
    fetch_air_quality_sync,
    fetch_arxiv_sync,
    fetch_crossref_sync,
    fetch_holidays_sync,
    fetch_languagetool_sync,
    fetch_pubchem_sync,
    fetch_quran_ayah_sync,
    fetch_worldbank_sync,
)
from app.api_plugins.visual_media import (
    build_pollinations_image_card,
    build_quickchart_chart_card,
    build_quickchart_qr_card,
    fetch_itunes_search_sync,
    fetch_jikan_anime_sync,
)


def gather_wave2_plugins_sync(prompt: str) -> tuple[list[str], list[str], list[dict[str, Any]]]:
    """Run matching Wave 2 Zero-Key plugins.

    Returns `(context_sections, provider_labels, media_cards)`.
    """
    sections: list[str] = []
    providers: list[str] = []
    media_cards: list[dict[str, Any]] = []

    # 1. Visual Media Cards (Pollinations AI Image, QuickChart QR & Chart)
    qr_card = build_quickchart_qr_card(prompt)
    if qr_card:
        media_cards.append(qr_card)
        providers.append("QuickChart QR")
        sections.append(f"QR Code berhasil dibuat ({qr_card['title']}). Kartu gambar QR langsung tampil di chat.")

    chart_card = build_quickchart_chart_card(prompt)
    if chart_card:
        media_cards.append(chart_card)
        providers.append("QuickChart")
        sections.append(f"Grafik berhasil dibuat ({chart_card['title']}). Kartu gambar grafik langsung tampil di chat.")

    if not qr_card and not chart_card:
        img_card = build_pollinations_image_card(prompt)
        if img_card:
            media_cards.append(img_card)
            providers.append("Pollinations AI")
            sections.append(f"Gambar AI berhasil digenerate ({img_card['title']}). Kartu preview gambar langsung tampil di chat.")

    # 2. Text/Data Zero-Key Plugins
    text_plugins: tuple[tuple[str, Any], ...] = (
        ("World Bank", fetch_worldbank_sync),
        ("Crossref DOI", fetch_crossref_sync),
        ("arXiv", fetch_arxiv_sync),
        ("PubChem", fetch_pubchem_sync),
        ("Al-Qur'an Cloud", fetch_quran_ayah_sync),
        ("Hari Libur Nager", fetch_holidays_sync),
        ("Open-Meteo AQI", fetch_air_quality_sync),
        ("LanguageTool", fetch_languagetool_sync),
        ("Wandbox Runner", run_wandbox_code_sync),
        ("StackOverflow", fetch_stackoverflow_sync),
        ("PyPI/NPM Registry", fetch_pkg_registry_sync),
        ("HackerNews", fetch_hackernews_top_sync),
        ("HIBP Password", check_hibp_password_sync),
        ("Cloudflare DoH", fetch_cloudflare_dns_sync),
        ("CleanURI", shorten_cleanuri_sync),
        ("TimeAPI", fetch_timeapi_zone_sync),
        ("Jikan Anime", fetch_jikan_anime_sync),
        ("iTunes Search", fetch_itunes_search_sync),
    )

    for label, fn in text_plugins:
        try:
            res = fn(prompt)
            if res:
                sections.append(res)
                providers.append(label)
        except Exception:
            continue

    # 3. Wave 3 Pro Extensions (GitHub works public; others auto-activate when env vars are set)
    from app.api_plugins.pro_extensions import gather_wave3_pro_plugins_sync

    w3_sec, w3_prov, w3_media = gather_wave3_pro_plugins_sync(prompt)
    sections.extend(w3_sec)
    providers.extend(w3_prov)
    media_cards.extend(w3_media)

    # 4. Wave 4 Productivity & Curated Daily-Life Extras
    from app.api_plugins.productivity_extras import gather_wave4_plugins_sync

    w4_sec, w4_prov = gather_wave4_plugins_sync(prompt)
    sections.extend(w4_sec)
    providers.extend(w4_prov)

    return sections, providers, media_cards
