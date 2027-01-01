"""Cloud Document Generator (.docx & .pdf) for WannFlow Smart Router.

Generates clean, publication-ready Microsoft Word (.docx) and PDF (.pdf) files
directly in the Cloud Relay Server (pure Python: python-docx + fpdf2) so users
can preview and download generated documents right inside the WannFlow mobile app.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import time
from typing import Any
import uuid

DOCS_DIR = Path(os.getenv("WANN_DOCS_DIR", "/tmp/wann_docs"))
MAX_STORED_DOCS = 60

# In-memory registry mapping doc_id -> metadata for fast download validation
_DOC_REGISTRY: dict[str, dict[str, Any]] = {}


def _ensure_docs_dir() -> Path:
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    # Prune oldest files if exceeding MAX_STORED_DOCS to keep cloud disk light
    try:
        files = sorted(
            (p for p in DOCS_DIR.iterdir() if p.is_file()),
            key=lambda p: p.stat().st_mtime,
        )
        while len(files) > MAX_STORED_DOCS:
            oldest = files.pop(0)
            try:
                oldest.unlink(missing_ok=True)
            except Exception:
                pass
    except Exception:
        pass
    return DOCS_DIR


def _sanitize_filename(title: str, ext: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9_\- ]+", "", title or "").strip()
    clean = re.sub(r"\s+", "_", clean)[:48].strip("_")
    if not clean:
        clean = f"WannFlow_Dokumen_{int(time.time())}"
    return f"{clean}.{ext}"


def _strip_inline_md(text: str) -> str:
    text = re.sub(r"\*\*\*(.+?)\*\*\*", r"\1", text)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"__(.+?)__", r"\1", text)
    text = re.sub(r"`([^`]+)`", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1 (\2)", text)
    return text.replace("***", "").replace("**", "").strip()


def _pdf_safe_text(text: str) -> str:
    """Normalize Unicode punctuation/symbols to clean Latin-1 for built-in PDF Helvetica."""
    replacements = {
        "\u2014": " - ",
        "\u2013": "-",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2022": "-",
        "\u2026": "...",
        "\u00a0": " ",
        "\u2192": "->",
        "\u2190": "<-",
        "\u2713": "[OK]",
        "\u2714": "[OK]",
        "\u26a0": "[!]",
    }
    for k, v in replacements.items():
        text = text.replace(k, v)
    return text.encode("latin-1", errors="ignore").decode("latin-1")


def _extract_title(markdown_text: str, fallback: str = "Dokumen WannFlow") -> str:
    for line in markdown_text.splitlines():
        s = line.strip()
        if s.startswith("#"):
            t = re.sub(r"^#{1,4}\s*", "", s).strip()
            t = _strip_inline_md(t)
            if t:
                return t[:90]
    return fallback


def _build_docx(markdown_text: str, out_path: Path, doc_title: str) -> None:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Inches, Pt, RGBColor

    doc = Document()

    # Clean executive margins (1 inch)
    for sec in doc.sections:
        sec.top_margin = Inches(0.85)
        sec.bottom_margin = Inches(0.85)
        sec.left_margin = Inches(0.95)
        sec.right_margin = Inches(0.95)

    # Default Normal style
    normal_style = doc.styles["Normal"]
    normal_style.font.name = "Calibri"
    normal_style.font.size = Pt(11)
    normal_style.font.color.rgb = RGBColor(0x1E, 0x29, 0x3B)

    # Subtle header banner
    hdr = doc.sections[0].header.paragraphs[0]
    hdr.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    hrun = hdr.add_run(f"WannFlow AI  •  {datetime.now(timezone(timedelta(hours=8))).strftime('%d %b %Y')}")
    hrun.font.size = Pt(8.5)
    hrun.font.color.rgb = RGBColor(0x64, 0x74, 0x8B)

    lines = markdown_text.replace("\r\n", "\n").splitlines()
    in_code = False
    code_buf: list[str] = []

    def _add_formatted_runs(p: Any, raw_text: str) -> None:
        pattern = re.compile(r"(\*\*(.+?)\*\*|`([^`]+)`|\*([^\s*][^*]*?)\*)")
        pos = 0
        for m in pattern.finditer(raw_text):
            if m.start() > pos:
                p.add_run(raw_text[pos : m.start()])
            if m.group(2) is not None:
                r = p.add_run(m.group(2))
                r.bold = True
            elif m.group(3) is not None:
                r = p.add_run(m.group(3))
                r.font.name = "Consolas"
                r.font.size = Pt(10)
                r.font.color.rgb = RGBColor(0x0E, 0x74, 0x90)
            elif m.group(4) is not None:
                r = p.add_run(m.group(4))
                r.italic = True
            pos = m.end()
        if pos < len(raw_text):
            p.add_run(raw_text[pos:])

    has_h1 = False
    for line in lines:
        s = line.strip()
        if s.startswith("```"):
            if in_code:
                cp = doc.add_paragraph()
                cp.paragraph_format.left_indent = Inches(0.25)
                cp.paragraph_format.space_before = Pt(4)
                cp.paragraph_format.space_after = Pt(6)
                crun = cp.add_run("\n".join(code_buf))
                crun.font.name = "Consolas"
                crun.font.size = Pt(9.5)
                crun.font.color.rgb = RGBColor(0x0F, 0x17, 0x2A)
                code_buf = []
                in_code = False
            else:
                in_code = True
            continue
        if in_code:
            code_buf.append(line)
            continue
        if not s or re.match(r"^[-*_]{3,}$", s):
            continue

        hm = re.match(r"^(#{1,4})\s+(.+)$", s)
        if hm:
            lvl = len(hm.group(1))
            txt = _strip_inline_md(hm.group(2))
            if lvl == 1:
                has_h1 = True
                p = doc.add_paragraph()
                p.paragraph_format.space_before = Pt(2)
                p.paragraph_format.space_after = Pt(8)
                r = p.add_run(txt)
                r.bold = True
                r.font.size = Pt(18)
                r.font.color.rgb = RGBColor(0x0F, 0x17, 0x2A)
            elif lvl == 2:
                p = doc.add_paragraph()
                p.paragraph_format.space_before = Pt(12)
                p.paragraph_format.space_after = Pt(4)
                r = p.add_run(txt)
                r.bold = True
                r.font.size = Pt(13.5)
                r.font.color.rgb = RGBColor(0x0E, 0x74, 0x90)
            else:
                p = doc.add_paragraph()
                p.paragraph_format.space_before = Pt(8)
                p.paragraph_format.space_after = Pt(3)
                r = p.add_run(txt)
                r.bold = True
                r.font.size = Pt(11.5)
                r.font.color.rgb = RGBColor(0x33, 0x41, 0x55)
            continue

        bm = re.match(r"^[-*•]\s+(.+)$", s)
        if bm:
            p = doc.add_paragraph(style="List Bullet")
            p.paragraph_format.space_after = Pt(3)
            _add_formatted_runs(p, bm.group(1).strip())
            continue

        nm = re.match(r"^(\d+)[.)]\s+(.+)$", s)
        if nm:
            p = doc.add_paragraph(style="List Number")
            p.paragraph_format.space_after = Pt(3)
            _add_formatted_runs(p, nm.group(2).strip())
            continue

        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(6)
        p.paragraph_format.line_spacing = 1.25
        _add_formatted_runs(p, s)

    if not has_h1 and doc_title:
        # Insert title at top if markdown didn't include one
        first_p = doc.paragraphs[0] if doc.paragraphs else doc.add_paragraph()
        title_p = first_p.insert_paragraph_before()
        tr = title_p.add_run(doc_title)
        tr.bold = True
        tr.font.size = Pt(18)
        tr.font.color.rgb = RGBColor(0x0F, 0x17, 0x2A)

    doc.save(str(out_path))


def _build_pdf(markdown_text: str, out_path: Path, doc_title: str) -> None:
    from fpdf import FPDF

    class _WannPDF(FPDF):
        def header(self) -> None:
            self.set_font("Helvetica", "B", 8)
            self.set_text_color(100, 116, 139)
            stamp = datetime.now(timezone(timedelta(hours=8))).strftime("%d %b %Y")
            self.cell(0, 6, _pdf_safe_text(f"WannFlow AI  |  {stamp}"), align="R")
            self.ln(8)

        def footer(self) -> None:
            self.set_y(-13)
            self.set_font("Helvetica", "", 8)
            self.set_text_color(148, 163, 184)
            self.cell(0, 8, f"Halaman {self.page_no()}", align="C")

    pdf = _WannPDF(orientation="P", unit="mm", format="A4")
    pdf.set_auto_page_break(auto=True, margin=18)
    pdf.set_margins(20, 18, 20)
    pdf.add_page()

    lines = markdown_text.replace("\r\n", "\n").splitlines()
    in_code = False
    code_buf: list[str] = []
    has_h1 = False

    for line in lines:
        s = line.strip()
        if s.startswith("```"):
            if in_code:
                pdf.set_fill_color(241, 245, 249)
                pdf.set_text_color(15, 23, 42)
                pdf.set_font("Courier", "", 9)
                pdf.multi_cell(0, 5, _pdf_safe_text("\n".join(code_buf)), fill=True)
                pdf.ln(3)
                code_buf = []
                in_code = False
            else:
                in_code = True
            continue
        if in_code:
            code_buf.append(line)
            continue
        if not s:
            pdf.ln(2)
            continue
        if re.match(r"^[-*_]{3,}$", s):
            pdf.set_draw_color(203, 213, 225)
            y = pdf.get_y()
            pdf.line(20, y, 190, y)
            pdf.ln(4)
            continue

        hm = re.match(r"^(#{1,4})\s+(.+)$", s)
        if hm:
            lvl = len(hm.group(1))
            txt = _pdf_safe_text(_strip_inline_md(hm.group(2)))
            if lvl == 1:
                has_h1 = True
                pdf.set_font("Helvetica", "B", 17)
                pdf.set_text_color(15, 23, 42)
                pdf.multi_cell(0, 8, txt)
                pdf.set_draw_color(34, 211, 238)
                pdf.set_line_width(0.6)
                pdf.line(20, pdf.get_y() + 1, 75, pdf.get_y() + 1)
                pdf.set_line_width(0.2)
                pdf.ln(5)
            elif lvl == 2:
                pdf.ln(3)
                pdf.set_font("Helvetica", "B", 13)
                pdf.set_text_color(14, 116, 144)
                pdf.multi_cell(0, 7, txt)
                pdf.ln(1.5)
            else:
                pdf.ln(2)
                pdf.set_font("Helvetica", "B", 11)
                pdf.set_text_color(51, 65, 85)
                pdf.multi_cell(0, 6, txt)
                pdf.ln(1)
            continue

        bm = re.match(r"^[-*•]\s+(.+)$", s)
        if bm:
            txt = _pdf_safe_text(_strip_inline_md(bm.group(1)))
            pdf.set_font("Helvetica", "", 10.5)
            pdf.set_text_color(30, 41, 59)
            pdf.set_x(24)
            pdf.multi_cell(0, 5.8, f"-  {txt}")
            pdf.ln(0.8)
            continue

        nm = re.match(r"^(\d+)[.)]\s+(.+)$", s)
        if nm:
            txt = _pdf_safe_text(_strip_inline_md(nm.group(2)))
            pdf.set_font("Helvetica", "", 10.5)
            pdf.set_text_color(30, 41, 59)
            pdf.set_x(24)
            pdf.multi_cell(0, 5.8, f"{nm.group(1)}.  {txt}")
            pdf.ln(0.8)
            continue

        txt = _pdf_safe_text(_strip_inline_md(s))
        pdf.set_font("Helvetica", "", 10.5)
        pdf.set_text_color(30, 41, 59)
        pdf.multi_cell(0, 6, txt)
        pdf.ln(1.8)

    if not has_h1 and doc_title:
        pdf.set_title(_pdf_safe_text(doc_title))

    pdf.output(str(out_path))


def generate_cloud_document(
    *,
    markdown_content: str,
    fmt: str,
    suggested_title: str = "",
) -> dict[str, Any] | None:
    """Create a .docx or .pdf file on disk and register it for download + preview."""
    ext = "docx" if fmt.lower() in ("docx", "word", "doc") else "pdf"
    docs_dir = _ensure_docs_dir()
    doc_id = f"doc_{uuid.uuid4().hex[:12]}"
    title = _extract_title(markdown_content, fallback=suggested_title or "Dokumen WannFlow")
    filename = _sanitize_filename(title, ext)
    out_path = docs_dir / f"{doc_id}.{ext}"

    try:
        if ext == "docx":
            _build_docx(markdown_content, out_path, title)
        else:
            _build_pdf(markdown_content, out_path, title)
    except Exception:
        return None

    if not out_path.exists():
        return None

    size_bytes = out_path.stat().st_size
    meta = {
        "doc_id": doc_id,
        "filename": filename,
        "format": ext,
        "size_bytes": size_bytes,
        "path": str(out_path),
        "download_url": f"/api/v1/cloud/docs/{doc_id}/download",
        "preview_text": markdown_content[:14000],
    }
    _DOC_REGISTRY[doc_id] = meta
    return {
        "doc_id": doc_id,
        "filename": filename,
        "format": ext,
        "size_bytes": size_bytes,
        "download_url": meta["download_url"],
        "preview_text": meta["preview_text"],
    }


def resolve_cloud_document(doc_id: str) -> tuple[Path, str, str] | None:
    """Look up a generated document by doc_id and return (path, filename, media_type)."""
    safe_id = re.sub(r"[^A-Za-z0-9_\-]", "", doc_id or "")
    if not safe_id:
        return None
    meta = _DOC_REGISTRY.get(safe_id)
    if meta:
        p = Path(meta["path"])
        if p.exists():
            ext = meta["format"]
            mime = (
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                if ext == "docx"
                else "application/pdf"
            )
            return p, str(meta["filename"]), mime

    # Fallback scan on disk in case worker reloaded
    for ext, mime in (
        ("pdf", "application/pdf"),
        ("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    ):
        cand = DOCS_DIR / f"{safe_id}.{ext}"
        if cand.exists():
            return cand, f"{safe_id}.{ext}", mime
    return None
