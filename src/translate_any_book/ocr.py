"""Local OCR for PDF pages without a text layer (Task P-2).

Pages are rendered with PyMuPDF and sent as PNG to a local Ollama-style
``/api/generate`` endpoint.  The result is folded back into a
:class:`~translate_any_book.extraction.Document` with :func:`apply_ocr`.

Security notes (this fixes a bug in the legacy scanner):

* only loopback endpoints (``127.0.0.1``, ``localhost``, ``[::1]``) are accepted;
* the request goes through ``urllib`` with proxies disabled and redirects
  refused, so a book can never make the machine talk to an outside host.
"""

from __future__ import annotations

import base64
import json
import re
import urllib.error
import urllib.parse
import urllib.request

import pymupdf

from .extraction import Block, Document

# DeepSeek-OCR models are trained on their own short task prompts. A long instruction makes them
# loop and invent text (measured: 32,619 characters of repeated lines for one page, against 688
# clean characters with "Free OCR.").
DEEPSEEK_OCR_PROMPT = "Free OCR."


def prompt_for(model: str | None) -> str:
    """The OCR prompt that suits ``model``."""
    name = str(model or "").lower().replace("_", "-")
    return DEEPSEEK_OCR_PROMPT if "deepseek-ocr" in name else PROMPT


PROMPT = (
    "Extract all visible text from this book page. Preserve headings, list hierarchy, "
    "table rows and units. Do not infer missing text. Mark illegible spans as [unclear]. "
    "Return only the extracted text."
)

_ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects instead of following them to another host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(
            req.full_url, code, f"redirect refused: {newurl}", headers, fp
        )


def _validate_endpoint(endpoint: str) -> str:
    parts = urllib.parse.urlsplit(endpoint)
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https"):
        raise ValueError(f"unsupported OCR endpoint scheme: {endpoint!r}")
    if host not in _ALLOWED_HOSTS:
        raise ValueError(
            f"refusing non-local OCR endpoint {endpoint!r} (host {host!r}); "
            "only 127.0.0.1, localhost and [::1] are allowed"
        )
    return endpoint.rstrip("/")


def _opener() -> urllib.request.OpenerDirector:
    # No proxy (ProxyHandler({})) and no redirects (_NoRedirect).
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def _post(endpoint: str, payload: dict, timeout: float) -> dict:
    url = endpoint + "/api/generate"
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}, method="POST"
    )
    with _opener().open(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8", errors="replace")
    return json.loads(body)


_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")


def is_junk(text: str) -> bool:
    """Port of the legacy ``ocr_junk`` check: very long and repetitive output.

    Junk is still kept (the caller flags it); nothing is thrown away here.
    """
    if len(text) < 1500:
        return False
    parts = [p.strip() for p in _SENTENCE_SPLIT.split(text) if p.strip()]
    if len(parts) < 20:
        return False
    unique_ratio = len(set(parts)) / len(parts)
    return unique_ratio < 0.2


def _render_png_b64(doc: pymupdf.Document, page_no: int, dpi: int) -> str:
    page = doc[page_no - 1]
    pix = page.get_pixmap(dpi=dpi, alpha=False)
    return base64.b64encode(pix.tobytes("png")).decode("ascii")


def ocr_pages(
    pdf_path,
    pages: list[int],
    *,
    endpoint: str = "http://127.0.0.1:11434",
    model: str,
    dpi: int = 200,
    timeout: float = 600,
) -> dict[int, dict]:
    """OCR the given 1-based ``pages`` of ``pdf_path``.

    Returns ``{page: {"text", "confidence", "junk", "error"}}``.  One failing
    page never loses the others.
    """
    endpoint = _validate_endpoint(endpoint)
    results: dict[int, dict] = {}
    doc = pymupdf.open(str(pdf_path))
    try:
        for raw_page in pages:
            page_no = int(raw_page)
            entry: dict = {"text": "", "confidence": None, "junk": False, "error": None}
            try:
                if not 1 <= page_no <= doc.page_count:
                    raise ValueError(f"page {page_no} out of range 1..{doc.page_count}")
                image = _render_png_b64(doc, page_no, dpi)
                payload = {
                    "model": model,
                    "prompt": prompt_for(model),
                    "images": [image],
                    "stream": False,
                    "options": {"temperature": 0},
                }
                reply = _post(endpoint, payload, timeout)
                text = (reply.get("response") or "").strip()
                entry["text"] = text
                entry["junk"] = is_junk(text)
            except Exception as exc:  # noqa: BLE001 - report per page, keep going
                entry["error"] = f"{type(exc).__name__}: {exc}"
            results[page_no] = entry
    finally:
        doc.close()
    return results


_NO_TEXT_LAYER = re.compile(r"^\s*page\s+(\d+)\s*:\s*no text layer", re.IGNORECASE)


def _chapter_for_page(doc: Document, page: int) -> int:
    on_page = [b.chapter for b in doc.blocks if b.page == page]
    if on_page:
        return on_page[0]
    earlier = [b for b in doc.blocks if b.page is not None and b.page <= page]
    if earlier:
        return earlier[-1].chapter
    return doc.blocks[0].chapter if doc.blocks else 1


def _ocr_blocks(doc: Document, page: int, text: str) -> list[Block]:
    chapter = _chapter_for_page(doc, page)
    out: list[Block] = []
    n = 0
    paras = re.split(r"\n\s*\n", text)
    for para in paras:
        lines = [line.strip() for line in para.splitlines() if line.strip()]
        if not lines:
            continue
        is_table = len(lines) > 1 and all(
            "|" in line and (line.lstrip().startswith("|") or line.count("|") >= 2) for line in lines
        )
        content = "\n".join(lines) if is_table else re.sub(r"\s+", " ", " ".join(lines)).strip()
        if not content:
            continue
        n += 1
        out.append(
            Block(
                id=f"c{chapter:03d}-o{page:04d}-{n:02d}",
                chapter=chapter,
                kind="table" if is_table else "paragraph",
                text=content,
                page=page,
                level=0,
            )
        )
    return out


def _norm_for_match(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip().casefold()


def apply_ocr(doc: Document, results: dict[int, dict]) -> Document:
    """Insert OCR text into ``doc`` for pages that succeeded and are not junk.

    The matching ``"page N: no text layer"`` warning is replaced by
    ``"page N: OCR text (verify)"``.  Junk or failed pages are left untouched.
    Every line the quality filter removed is listed in the warning so a human
    can check it, and existing blocks whose text the OCR read again are dropped
    instead of being exported twice.
    """
    pending: dict[int, list[Block]] = {}
    inserted: set[int] = set()
    cleanup_notes: list[str] = []
    ocr_text: dict[int, str] = {}
    for raw_page, result in results.items():
        page = int(raw_page)
        if not result:
            continue
        if result.get("error"):
            cleanup_notes.append(f"page {page}: OCR failed and original page was retained for human review: "
                                 f"{result['error']}")
            continue
        if result.get("warning"):
            cleanup_notes.append(f"page {page}: {result['warning']}")
        from .checks import ocr_junk
        raw_text = result.get("text") or ""
        junk = bool(result.get("junk")) or ocr_junk(raw_text)
        if junk:
            # Lesson: a local OCR model can hallucinate one line hundreds of times. That output is not
            # book text: it is not translated, and the page stays reported as unread (never silent).
            cleanup_notes.append(f"page {page}: OCR output was junk (repeated text) and was not used; the page "
                                 f"stays marked as not read - try another OCR engine")
            continue
        else:
            from .ocr_quality import clean_ocr
            cleaned, crep = clean_ocr(raw_text)
        removed = crep.get("removed") or []
        quality = result.get("quality") or {}
        numeric = quality.get("patch_numbers") or {}
        if numeric.get("review"):
            cleanup_notes.append(f"page {page}: OCR engines disagree on numbers; human review required: "
                                 f"{numeric['review']}")
        if numeric.get("applied"):
            cleanup_notes.append(f"page {page}: numeric OCR correction applied only after independent reads agreed")
        if quality.get("warning"):
            cleanup_notes.append(f"page {page}: {quality['warning']}")
        if removed:
            # Lines the filter removed are OCR artefacts (model chatter, loops, symbol runs), not book
            # text: they are not translated, and every one is listed in the report for a human check.
            snippets = "; ".join(f'"{entry["text"][:60]}"' for entry in removed[:3])
            extra = f" (+{len(removed) - 3} more)" if len(removed) > 3 else ""
            cleanup_notes.append(
                f"page {page}: OCR clean-up removed {len(removed)} suspicious line(s) "
                f"for review: {snippets}{extra}"
            )
        new_blocks = _ocr_blocks(doc, page, cleaned)
        if new_blocks:
            pending[page] = new_blocks
            inserted.add(page)
            ocr_text[page] = _norm_for_match(cleaned)

    blocks: list[Block] = []
    replaced = 0
    for block in doc.blocks:
        if block.page is not None:
            for page in sorted(p for p in pending if p < block.page):
                blocks.extend(pending.pop(page))
            seen = ocr_text.get(block.page)
            if seen and _norm_for_match(block.text) and _norm_for_match(block.text) in seen:
                # The OCR read this page's short text layer again: keep the OCR
                # copy only, so a page number is not translated twice.
                replaced += 1
                continue
        blocks.append(block)
    for page in sorted(pending):
        blocks.extend(pending[page])
    if replaced:
        cleanup_notes.append(
            f"OCR replaced {replaced} existing block(s) already present in the OCR text"
        )

    def no_text_layer_page(warning: str) -> int | None:
        m = _NO_TEXT_LAYER.match(warning or "")
        return int(m.group(1)) if m else None

    warnings = [w for w in doc.warnings if no_text_layer_page(w) not in inserted]
    for page in sorted(inserted):
        warnings.append(f"page {page}: OCR text (verify)")
    warnings.extend(cleanup_notes)

    return Document(
        title=doc.title,
        source_path=doc.source_path,
        source_sha256=doc.source_sha256,
        format=doc.format,
        blocks=blocks,
        warnings=warnings,
        chapters=list(doc.chapters),
    )
