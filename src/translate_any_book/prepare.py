"""One preparation path for a book, used by `tab plan`, `tab start` and export.

extract -> watermark/stamp removal -> text repair (lists, boxes, symbol fonts, ...) -> PDF reading-order repair
-> local OCR for pages without a text layer. The prepared document is saved next to the job so export places
figures against exactly the block ids that were translated, without extracting (or OCR-ing) the book again."""
from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from .extraction import Block, Document, extract
from .safeio import atomic_write_text


def prepare_document(path: str | Path, ex: dict | None = None) -> Document:
    ex = ex or {}
    from .watermark import strip_watermarks
    doc = extract(path)
    doc, _wm = strip_watermarks(doc, enabled=ex.get("strip_watermarks", True),
                                min_pages=int(ex.get("watermark_min_pages", 3)),
                                extra_patterns=ex.get("watermark_patterns") or ())
    if ex.get("repair_text", True) and doc.format in ("pdf", "epub"):
        from .text_repair import repair_text
        doc, rep = repair_text(doc, path)
        doc.warnings.extend(rep.get("warnings", []))
    if doc.format == "pdf":
        if ex.get("repair_pdf_reading_order", True):
            from .pdf_repair import repair
            doc, rep = repair(doc)
            doc.warnings.extend(rep.get("warnings", []))
        ocr_cfg = ex.get("ocr") or {}
        need = [int(w.split()[1].rstrip(":")) for w in doc.warnings if "no text layer" in w]
        if need and ocr_cfg.get("enabled") and ocr_cfg.get("model"):
            from .ocr import apply_ocr, ocr_pages
            res = ocr_pages(path, need, endpoint=ocr_cfg.get("endpoint", "http://127.0.0.1:11434"),
                            model=ocr_cfg["model"], dpi=int(ocr_cfg.get("dpi", 200)))
            doc = apply_ocr(doc, res)
        elif need:
            doc.warnings.append(f"{len(need)} page(s) need OCR: enable extraction.ocr with a local Ollama vision "
                                "model (tab config explain extraction.ocr)")
    return doc


def save_document(doc: Document, path: Path) -> None:
    atomic_write_text(path, json.dumps(asdict(doc), ensure_ascii=False))


def load_document(path: Path) -> Document | None:
    if not path.is_file():
        return None
    d = json.loads(path.read_text(encoding="utf-8"))
    d["blocks"] = [Block(**b) for b in d["blocks"]]
    return Document(**d)
