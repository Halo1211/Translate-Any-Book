"""One preparation path for a book, used by `tab plan`, `tab start` and export.

extract -> watermark/stamp removal -> text repair (lists, boxes, symbol fonts, ...) -> PDF reading-order repair
-> local OCR for pages without a text layer. The prepared document is saved next to the job so export places
figures against exactly the block ids that were translated, without extracting (or OCR-ing) the book again.

OCR is a *deferred* step: reading scanned pages runs a (local) vision model, so it must never happen while
planning ("no AI calls") or before the user confirmed the work. :func:`prepare_document` only extracts; the CLI
calls :func:`read_scanned_pages` for the selected pages after confirmation, and saves that result with the job.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict
from pathlib import Path

from .extraction import Block, Document, extract
from .safeio import atomic_write_text

_NO_TEXT_LAYER = re.compile(r"^\s*page\s+(\d+)\s*:\s*no text layer", re.IGNORECASE)
_OCR_BLOCK_ID = re.compile(r"^c\d+-o\d+-\d+$")


def is_ocr_block_id(block_id: str) -> bool:
    """True for the block ids apply_ocr() creates (``cNNN-oPPPP-NN``): the only blocks a cached OCR result adds."""
    return bool(_OCR_BLOCK_ID.match(str(block_id or "")))


def pending_ocr_pages(doc: Document) -> list[int]:
    """1-based pages the extraction reports without a text layer (the deferred OCR step reads exactly these)."""
    pages = set()
    for warning in doc.warnings:
        m = _NO_TEXT_LAYER.match(warning or "")
        if m:
            pages.add(int(m.group(1)))
    return sorted(pages)


def ocr_ready(ex: dict | None) -> bool:
    """True when OCR is enabled; non-Ollama engines do not need a model name."""
    cfg = (ex or {}).get("ocr") or {}
    return bool(cfg.get("enabled"))


def read_scanned_pages(doc: Document, path: str | Path, ex: dict | None = None,
                       pages: list[int] | None = None) -> Document:
    """The deferred OCR step. ONLY call this after the user confirmed (a vision model reads the pages).

    A bad endpoint or an unreadable page only warns: the text already extracted is never lost."""
    ex = ex or {}
    cfg = dict(ex.get("ocr") or {})
    wanted = sorted({int(p) for p in (pages or [])})
    if not wanted or not cfg.get("enabled"):
        return doc
    from .ocr import apply_ocr
    try:
        from .ocr_engines import quality_check, run_ocr
        cfg["layout_detector"] = ex.get("layout_detector") or {}
        res, report = run_ocr(path, wanted, cfg)
        if report.get("engine") and res:
            if report.get("model") and not cfg.get("model"):
                cfg["model"] = report["model"]
            res = quality_check(path, wanted, res, report["engine"], cfg)
        doc.warnings.append(
            f"OCR engine: {report.get('engine') or 'none'} ({report.get('reason') or 'not available'})"
        )
        doc.warnings.extend(f"OCR: {warning}" for warning in report.get("warnings") or [])
    except Exception as e:
        doc.warnings.append(f"OCR was not run: {e}")
        return doc
    if not res:
        return doc
    return apply_ocr(doc, res)


def prepare_document(path: str | Path, ex: dict | None = None, ocr: bool = True) -> Document:
    """Extract and repair a book. With ``ocr=False`` (planning and pre-confirmation start) scanned pages are
    only reported in ``doc.warnings``; nothing is sent to a vision model."""
    ex = ex or {}
    from .watermark import strip_watermarks
    try:
        doc = extract(path, options=ex)
    except TypeError as exc:
        # A few public callers/tests wrap the old one-argument extractor. Keep
        # that seam usable while production extraction receives its settings.
        if "options" not in str(exc):
            raise
        doc = extract(path)
    doc, _wm = strip_watermarks(doc, enabled=ex.get("strip_watermarks", True),
                                min_pages=int(ex.get("watermark_min_pages", 3)),
                                extra_patterns=ex.get("watermark_patterns") or ())
    if ex.get("repair_text", True) and doc.format in ("pdf", "epub"):
        from .text_repair import repair_text
        doc, rep = repair_text(doc, path)
        doc.warnings.extend(rep.get("warnings", []))
    if doc.format == "pdf" and ex.get("repair_pdf_glyphs", True):
        from .text_repair import repair_pdf_glyphs
        doc, glyph_reports = repair_pdf_glyphs(
            doc, path, approved_words=ex.get("glyph_vocabulary") or ()
        )
        doc.warnings.extend(glyph_reports)
    if doc.format == "pdf":
        if ex.get("repair_pdf_reading_order", True):
            from .pdf_repair import repair
            doc, rep = repair(doc)
            doc.warnings.extend(rep.get("warnings", []))
        need = pending_ocr_pages(doc)
        if need and ocr and ocr_ready(ex):
            doc = read_scanned_pages(doc, path, ex, need)
        elif need and not ocr_ready(ex):
            doc.warnings.append(f"{len(need)} page(s) need local OCR. Install an engine and its models, then "
                                "select it with tab setup --ocr-engine (see docs/INSTALL.md).")
        from .tables import join_page_break_tables
        doc.warnings.extend(join_page_break_tables(doc))
        if ex.get("repair_tables", True) and any(
            getattr(block, "kind", None) == "table" for block in doc.blocks
        ):
            from .tables import repair_tables, _preserves
            repaired = repair_tables(doc, str(path))
            doc.table_repairs = repaired.rows
            doc.table_repair_reports = repaired.reports
            doc.table_repair_suspects = sorted(repaired.suspect)
            for block in doc.blocks:
                bid = str(getattr(block, "id", ""))
                rows = repaired.rows.get(bid)
                if not rows:
                    continue
                candidate = "\n".join(" | ".join(cell for cell in row) for row in rows)
                if candidate != block.text and _preserves(block.text, candidate):
                    block.text = candidate
                elif candidate != block.text:
                    doc.table_repair_reports.append({
                        "rule": "retain_original_word_guard",
                        "block_id": bid,
                        "page": getattr(block, "page", None),
                        "detail": "Kept the original table text because the proposed grid would lose a word.",
                    })
    return doc


def repair_continuations(doc: Document, reviewers, cache_path: str | Path, selected_chapters=None) -> dict:
    """Run the opt-in two-reviewer source continuation repair after user confirmation."""
    from .continuation import review_document
    return review_document(doc, reviewers, cache_path, selected_chapters)


def save_document(doc: Document, path: Path) -> None:
    atomic_write_text(path, json.dumps(asdict(doc), ensure_ascii=False))


def load_document(path: Path) -> Document | None:
    if not path.is_file():
        return None
    d = json.loads(path.read_text(encoding="utf-8"))
    d["blocks"] = [Block(**b) for b in d["blocks"]]
    return Document(**d)
