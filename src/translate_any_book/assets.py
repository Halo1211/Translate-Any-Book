"""Deterministic figure/table asset extraction for Translate Any Book (task P-3).

The legacy pipeline cropped only the embedded raster (labels/arrows drawn as
vectors were lost), never linked a crop back to its caption/anchor block, and
kept one file per placement instead of per unique picture.  This module:

* renders PDF image areas from the page (2x) so overlaid vector labels stay;
* links every asset to a caption block and the block it belongs after;
* keeps PDF tables as text blocks *and* stores a visual reference crop;
* extracts EPUB <img> items in spine order with figure captions/alt text;
 * tracks repeated crop bytes without collapsing placements, writes atomically, and only touches
  ``source_path`` and ``out_dir``.

No AI / network calls: the same input always produces the same manifest.
"""

from __future__ import annotations

import base64
import hashlib
import os
import posixpath
import re
import tempfile
from collections import defaultdict
from pathlib import Path
from urllib.parse import unquote

import pymupdf

from .safeio import contained

# --------------------------------------------------------------------------- #
# Tunables from the task
# --------------------------------------------------------------------------- #

MARGIN = 4.0                 # pt added around every crop
SCALE = 2.0                  # render scale for crops (keeps vector labels)
MIN_IMAGE_SIDE = 40.0        # pt; smaller images are decorations
FULL_PAGE_FRACTION = 0.90    # of page area; background images
CAPTION_GAP = 80.0           # pt vertical distance to a caption block
MIN_TABLE_SIDE = 10.0        # pt; ignore find_tables noise smaller than this

CAPTION_RE = re.compile(
    r"^\s*(?:figure|fig\.?|gambar|table|tabel)(?=\s|$|[.:;,!?0-9])",
    re.IGNORECASE,
)

_EPUB_IGNORE = {"script", "style", "head", "title", "meta", "link", "base", "noscript"}
_EPUB_BLOCK = {"h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "table", "pre", "figcaption"}
_EPUB_CONTAINER = {
    "html", "body", "div", "section", "article", "main", "header", "footer",
    "nav", "aside", "ul", "ol", "figure", "blockquote", "dl", "dt", "dd",
    "form", "fieldset",
}


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #


def _norm(text) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _field(obj, name, default=None):
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _block_id(block):
    return _field(block, "id")


def _block_kind(block) -> str:
    return str(_field(block, "kind", "") or "")


def _block_text(block) -> str:
    return _norm(_field(block, "text", ""))


def _block_chapter(block) -> int:
    try:
        return int(_field(block, "chapter", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _block_page(block):
    page = _field(block, "page")
    if page is None:
        return None
    try:
        return int(page)
    except (TypeError, ValueError):
        return None


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _clamp_expand(rect, page) -> pymupdf.Rect:
    expanded = pymupdf.Rect(
        rect.x0 - MARGIN,
        rect.y0 - MARGIN,
        rect.x1 + MARGIN,
        rect.y1 + MARGIN,
    )
    return expanded & page.rect


def _crop_png(page, rect):
    """Render ``rect`` at 2x and return (png bytes, pixel width, pixel height)."""
    pix = page.get_pixmap(
        clip=rect,
        matrix=pymupdf.Matrix(SCALE, SCALE),
        alpha=False,
    )
    return pix.tobytes("png"), pix.width, pix.height


def _vertical_gap(bbox, rect) -> float:
    """Vertical distance between two boxes; 0 when they overlap vertically."""
    x0, y0, x1, y1 = (float(v) for v in bbox)
    if y1 <= rect.y0:
        return max(0.0, rect.y0 - y1)
    if y0 >= rect.y1:
        return max(0.0, y0 - rect.y1)
    return 0.0


def _intersects(a, b) -> bool:
    return pymupdf.Rect(a).intersects(pymupdf.Rect(b))


def _png_ihdr_size(data: bytes):
    """Width/height from a PNG IHDR without decoding pixels."""
    if len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    return None


def _epub_png(data: bytes):
    """Return (png bytes, width, height), converting non-PNG images when possible."""
    size = _png_ihdr_size(data)
    if size is not None:
        return data, size[0], size[1]
    try:
        pix = pymupdf.Pixmap(data)
        return pix.tobytes("png"), pix.width, pix.height
    except Exception:
        pass
    try:  # SVG (and other vector images) can be rendered by pymupdf
        with pymupdf.open(stream=data, filetype="svg") as svg:
            pix = svg[0].get_pixmap(matrix=pymupdf.Matrix(SCALE, SCALE), alpha=False)
            return pix.tobytes("png"), pix.width, pix.height
    except Exception:
        return None


# --------------------------------------------------------------------------- #
# Document indexing / PDF block geometry
# --------------------------------------------------------------------------- #


def _document_blocks(doc):
    if isinstance(doc, dict):
        return list(doc.get("blocks") or [])
    return list(getattr(doc, "blocks", []) or [])


def _document_chapters(doc):
    if isinstance(doc, dict):
        return list(doc.get("chapters") or [])
    return list(getattr(doc, "chapters", []) or [])


def _index_blocks(blocks):
    by_page = defaultdict(list)
    by_chapter = defaultdict(list)
    first_by_chapter = {}
    for block in blocks:
        chapter = _block_chapter(block)
        by_chapter[chapter].append(block)
        first_by_chapter.setdefault(chapter, block)
        page = _block_page(block)
        if page is not None:
            by_page[page].append(block)
    return by_page, by_chapter, first_by_chapter


def _pdf_text_rows(page):
    rows = []
    for raw in page.get_text("blocks"):
        if len(raw) >= 7 and raw[6] != 0:  # 0 == text block
            continue
        text = raw[4] if len(raw) > 4 else ""
        if not isinstance(text, str):
            continue
        bbox = [float(v) for v in raw[:4]]
        rows.append({"bbox": bbox, "text": text})
    rows.sort(key=lambda row: (row["bbox"][1], row["bbox"][0]))
    return rows


def _pair_geometry(page_blocks, rows):
    """Map id(doc block) -> PDF text bbox (exact text, containment, then order)."""
    geometry = {}
    used = [False] * len(rows)

    for block in page_blocks:
        text = _block_text(block)
        if not text:
            continue
        for i, row in enumerate(rows):
            if not used[i] and _norm(row["text"]) == text:
                geometry[id(block)] = row["bbox"]
                used[i] = True
                break

    for block in page_blocks:
        if id(block) in geometry:
            continue
        text = _block_text(block)
        if not text:
            continue
        for i, row in enumerate(rows):
            if used[i]:
                continue
            row_text = _norm(row["text"])
            if row_text and (text in row_text or row_text in text):
                geometry[id(block)] = row["bbox"]
                used[i] = True
                break

    leftover_blocks = [b for b in page_blocks if id(b) not in geometry]
    leftover_rows = [row for i, row in enumerate(rows) if not used[i]]
    for block, row in zip(leftover_blocks, leftover_rows):
        geometry[id(block)] = row["bbox"]

    return geometry


def _bbox_of(block, geometry):
    bbox = geometry.get(id(block))
    if bbox is None:
        bbox = _field(block, "bbox") or _field(block, "rect")
    if not bbox:
        return None
    try:
        x0, y0, x1, y1 = (float(v) for v in bbox)
    except (TypeError, ValueError):
        return None
    if x1 <= x0 or y1 <= y0:
        return None
    return [x0, y0, x1, y1]


def _caption_for(page_blocks, rect, chapter, geometry):
    def same_chapter(block):
        block_chapter = _block_chapter(block)
        return not block_chapter or not chapter or block_chapter == chapter

    def match(block):
        return (
            same_chapter(block)
            and CAPTION_RE.match(_block_text(block)) is not None
            and _bbox_of(block, geometry) is not None
        )

    # Prefer blocks the extractor classified as captions.  PDF extraction
    # currently emits every text block as paragraph/heading, so fall back to
    # any block whose text is clearly a caption ("Figure 1.", "Table 2.", ...).
    candidates = [b for b in page_blocks if _block_kind(b) == "caption" and match(b)]
    if not candidates:
        candidates = [b for b in page_blocks if match(b)]
    candidate_ids = {id(b) for b in candidates}

    best = None
    best_key = None
    for order, block in enumerate(page_blocks):
        if id(block) not in candidate_ids:
            continue
        bbox = _bbox_of(block, geometry)
        gap = _vertical_gap(bbox, rect)
        if gap > CAPTION_GAP:
            continue
        below = 0 if bbox[1] >= rect.y1 else 1
        key = (gap, below, order)
        if best_key is None or key < best_key:
            best_key, best = key, block
    return best


def _anchor_for(page_blocks, rect, chapter, geometry, first_by_chapter):
    above = []
    for block in page_blocks:
        block_chapter = _block_chapter(block)
        if block_chapter and chapter and block_chapter != chapter:
            continue
        bbox = _bbox_of(block, geometry)
        if bbox is not None and bbox[3] <= rect.y0 + 1e-6:
            above.append(block)
    if above:
        return _block_id(above[-1])
    first = first_by_chapter.get(chapter)
    return _block_id(first) if first is not None else None


def _table_anchor_for(page_blocks, rect, chapter, geometry, first_by_chapter):
    for block in page_blocks:
        block_chapter = _block_chapter(block)
        if block_chapter and chapter and block_chapter != chapter:
            continue
        if _block_kind(block) != "table":
            continue
        bbox = _bbox_of(block, geometry)
        if bbox is not None and _intersects(bbox, rect):
            return _block_id(block)
    return _anchor_for(page_blocks, rect, chapter, geometry, first_by_chapter)


# --------------------------------------------------------------------------- #
# Manifest entries
# --------------------------------------------------------------------------- #


def _base_entry(kind, chapter, page, number, bbox, filename, data, width, height):
    return {
        "id": f"{chapter:03d}-p{page:04d}-{number:02d}",
        "kind": kind,
        "chapter": int(chapter),
        "page": int(page),
        "bbox": [round(float(v), 3) for v in bbox] if bbox is not None else None,
        "file": filename,
        "sha256": _sha256(data),
        "width": int(width),
        "height": int(height),
        "caption_block_id": None,
        "anchor_block_id": None,
        "caption": None,
        "duplicates": 0,
    }


def _attach_caption(entry, caption):
    if caption is not None:
        entry["caption_block_id"] = _block_id(caption)
        entry["caption"] = _block_text(caption) or None


# --------------------------------------------------------------------------- #
# PDF
# --------------------------------------------------------------------------- #


def _extract_pdf(source_path: Path, blocks, chapters, out_dir: Path):
    entries = []
    seen = {}
    counters = defaultdict(int)
    by_page, _by_chapter, first_by_chapter = _index_blocks(blocks)

    with pymupdf.open(str(source_path)) as pdf:
        # Page -> chapter; pages without text inherit the preceding chapter.
        page_chapter = {}
        for page_no, page_blocks in by_page.items():
            page_chapter[page_no] = _block_chapter(page_blocks[0])
        last_chapter = min(page_chapter.values()) if page_chapter else 1
        for page_no in range(1, pdf.page_count + 1):
            if page_no in page_chapter:
                last_chapter = page_chapter[page_no]
            else:
                page_chapter[page_no] = last_chapter

        for page_index in range(pdf.page_count):
            page = pdf.load_page(page_index)
            page_no = page_index + 1
            chapter = page_chapter.get(page_no, 1)
            page_blocks = by_page.get(page_no, [])
            geometry = _pair_geometry(page_blocks, _pdf_text_rows(page))
            page_area = max(page.rect.width * page.rect.height, 1.0)
            has_text = bool(page.get_text("text").strip())
            covered_rects = []

            # --- raster images -------------------------------------------------
            infos = page.get_image_info(xrefs=True)
            infos = sorted(infos, key=lambda info: (info["bbox"][1], info["bbox"][0]))
            for info in infos:
                raw_rect = pymupdf.Rect(info["bbox"])
                if raw_rect.width < MIN_IMAGE_SIDE or raw_rect.height < MIN_IMAGE_SIDE:
                    continue  # decoration / bullet / rule
                if (raw_rect.width * raw_rect.height > FULL_PAGE_FRACTION * page_area
                        and has_text):
                    continue  # page background behind a text layer
                crop_rect = _clamp_expand(raw_rect, page)
                if crop_rect.is_empty or crop_rect.width <= 0 or crop_rect.height <= 0:
                    continue
                data, width, height = _crop_png(page, crop_rect)
                digest = _sha256(data)
                if digest in seen:
                    seen[digest]["duplicates"] += 1
                counters[(chapter, page_no)] += 1
                number = counters[(chapter, page_no)]
                filename = f"{chapter:03d}-p{page_no:04d}-{number:02d}.png"
                _atomic_write_bytes(contained(out_dir, filename), data)
                entry = _base_entry(
                    "image", chapter, page_no, number, crop_rect,
                    filename, data, width, height,
                )
                _attach_caption(entry, _caption_for(page_blocks, raw_rect, chapter, geometry))
                entry["anchor_block_id"] = _anchor_for(
                    page_blocks, raw_rect, chapter, geometry, first_by_chapter,
                )
                entries.append(entry)
                seen.setdefault(digest, entry)
                covered_rects.append(raw_rect)

            # Ordinary-page vector figures have no image xref and are not found
            # by find_tables(). Group nearby drawing paths, then render the page
            # region so arrows and vector labels appear in the crop. Text blocks
            # are deliberately left in the document for translation/search.
            drawing_rects = []
            for drawing in page.get_drawings():
                try:
                    rect = pymupdf.Rect(drawing["rect"]) & page.rect
                except (KeyError, TypeError, ValueError):
                    continue
                if (rect.is_empty or rect.width < 5 or rect.height < 5
                        or rect.width * rect.height > 0.80 * page_area
                        or (max(rect.width, rect.height) > 15 * min(rect.width, rect.height))):
                    continue
                drawing_rects.append(rect)
            clusters = []
            for rect in drawing_rects:
                joined = rect
                keep = []
                for cluster in clusters:
                    if (joined + (-12, -12, 12, 12)).intersects(cluster):
                        joined |= cluster
                    else:
                        keep.append(cluster)
                clusters = keep + [joined]
            # A broad cluster can bridge paths in one diagram; consolidate again.
            changed = True
            while changed:
                changed = False
                merged = []
                while clusters:
                    current = clusters.pop(0)
                    for i, other in enumerate(clusters):
                        if (current + (-12, -12, 12, 12)).intersects(other):
                            clusters[i] = current | other
                            changed = True
                            break
                    else:
                        merged.append(current)
                clusters = merged
            for rect in sorted(clusters, key=lambda r: (r.y0, r.x0)):
                label_ids = []
                padded = rect + (-14, -14, 14, 14)
                for block in page_blocks:
                    if _block_kind(block) == "caption":
                        continue
                    text = _block_text(block)
                    if not text or len(text) > 80 or len(text.split()) > 10:
                        continue
                    block_rect = _bbox_of(block, geometry)
                    if block_rect is not None and padded.intersects(block_rect):
                        rect |= block_rect
                        label_ids.append(str(_block_id(block)))
                rect = _clamp_expand(rect, page)
                if (rect.width < 40 or rect.height < 35 or rect.get_area() < 0.006 * page_area
                        or rect.get_area() > 0.80 * page_area):
                    continue
                if any((rect & used).get_area() > 0.45 * min(rect.get_area(), used.get_area())
                       for used in covered_rects):
                    continue
                words = page.get_text("words", clip=rect)
                word_area = sum(pymupdf.Rect(word[:4]).get_area() for word in words)
                if word_area / max(rect.get_area(), 1.0) > 0.42:
                    continue  # likely prose, not a diagram
                data, width, height = _crop_png(page, rect)
                digest = _sha256(data)
                if digest in seen:
                    seen[digest]["duplicates"] += 1
                    continue
                counters[(chapter, page_no)] += 1
                number = counters[(chapter, page_no)]
                filename = f"{chapter:03d}-p{page_no:04d}-{number:02d}.png"
                _atomic_write_bytes(contained(out_dir, filename), data)
                entry = _base_entry("image", chapter, page_no, number, rect,
                                    filename, data, width, height)
                entry["figure_source"] = "vector-drawings"
                entry["figure_label_block_ids"] = label_ids
                _attach_caption(entry, _caption_for(page_blocks, rect, chapter, geometry))
                entry["anchor_block_id"] = _anchor_for(
                    page_blocks, rect, chapter, geometry, first_by_chapter,
                )
                entries.append(entry)
                seen[digest] = entry
                covered_rects.append(rect)

            # --- tables: keep text blocks, add a visual reference crop --------
            try:
                found_tables = list(page.find_tables().tables)
            except Exception:
                found_tables = []
            for table in found_tables:
                table_rect = pymupdf.Rect(table.bbox)
                if (table_rect.width < MIN_TABLE_SIDE
                        or table_rect.height < MIN_TABLE_SIDE):
                    continue
                crop_rect = _clamp_expand(table_rect, page)
                if crop_rect.is_empty or crop_rect.width <= 0 or crop_rect.height <= 0:
                    continue
                data, width, height = _crop_png(page, crop_rect)
                digest = _sha256(data)
                if digest in seen:
                    seen[digest]["duplicates"] += 1
                counters[(chapter, page_no)] += 1
                number = counters[(chapter, page_no)]
                filename = f"{chapter:03d}-p{page_no:04d}-{number:02d}.png"
                _atomic_write_bytes(contained(out_dir, filename), data)
                entry = _base_entry(
                    "table_image", chapter, page_no, number, crop_rect,
                    filename, data, width, height,
                )
                _attach_caption(entry, _caption_for(page_blocks, table_rect, chapter, geometry))
                entry["anchor_block_id"] = _table_anchor_for(
                    page_blocks, table_rect, chapter, geometry, first_by_chapter,
                )
                entries.append(entry)
                seen.setdefault(digest, entry)
                covered_rects.append(table_rect)

    return entries


# --------------------------------------------------------------------------- #
# EPUB
# --------------------------------------------------------------------------- #


def _own_text(el) -> str:
    """Text of an element without the <figure>s nested in it (what extraction emits for it)."""
    import copy
    if not el.find("figure"):
        return _norm(el.get_text(" ", strip=True))
    clone = copy.copy(el)
    for f in clone.find_all("figure"):
        f.decompose()
    return _norm(clone.get_text(" ", strip=True))


def _cell_of(img):
    """(table ordinal in the document, row, col) when the image sits inside a table cell, else None. Rows are
    counted like extraction does (every <tr> with cells)."""
    cell = img.find_parent(["td", "th"])
    if cell is None:
        return None
    table = cell.find_parent("table")
    tr = cell.find_parent("tr")
    if table is None or tr is None:
        return None
    soup_root = table
    while soup_root.parent is not None:
        soup_root = soup_root.parent
    ordinal = next(i for i, t in enumerate(soup_root.find_all("table")) if t is table)
    rows = [r for r in table.find_all("tr") if r.find_all(["td", "th"])]
    row = next(i for i, r in enumerate(rows) if r is tr)
    col = next(i for i, c in enumerate(tr.find_all(["td", "th"])) if c is cell)
    return ordinal, row, col


def _epub_image_records(item):
    """Images in document order: (img, number of preceding text blocks, text of the preceding text element,
    table cell or None). The preceding text lets the caller anchor by content, which survives block merges and
    splits made by later repairs (the count alone drifts)."""
    from bs4 import BeautifulSoup, NavigableString

    soup = BeautifulSoup(item.get_content(), "html.parser")
    body = soup.body or soup
    records = []
    state = {"blocks": 0, "last": ""}

    def walk(node):
        for child in node.children:
            if isinstance(child, NavigableString):
                continue
            name = getattr(child, "name", None)
            if not name:
                continue
            name = name.lower()
            if name in _EPUB_IGNORE:
                continue
            if name == "img":
                records.append((child, state["blocks"], state["last"], _cell_of(child)))
                continue
            if name == "table":
                text = _norm(child.get_text(" ", strip=True))
                if text:
                    state["blocks"] += 1
                    state["last"] = text
                for image in child.find_all("img"):
                    records.append((image, state["blocks"], state["last"], _cell_of(image)))
                continue
            if name in _EPUB_BLOCK:
                # Extraction emits no block for e.g. <p><img/></p>; only count
                # block elements that actually contribute text.
                own = _own_text(child)
                if own:
                    state["blocks"] += 1
                    state["last"] = own
                for image in child.find_all("img"):
                    records.append((image, state["blocks"], state["last"], _cell_of(image)))
                continue
            walk(child)

    walk(body)
    return records


def _anchor_by_text(chapter_blocks, text: str):
    """The block whose text starts like ``text`` (first 60 normalised chars), searching in document order."""
    key = _norm(text)[:60].lower()
    if len(key) < 8:
        return None
    for blk in chapter_blocks:
        bt = _norm(_block_text(blk)).lower()
        if bt.startswith(key) or key.startswith(bt[:60]) and len(bt) >= 8:
            return blk
    return None


def _epub_find_item(book, chapter_item, src):
    src = (src or "").strip()
    if not src:
        return None
    src = unquote(src.split("#", 1)[0].split("?", 1)[0])
    base = posixpath.dirname(chapter_item.get_name())
    href = posixpath.normpath(posixpath.join(base, src))
    candidates = [href, src.lstrip("/")]

    for candidate in candidates:
        item = book.get_item_with_href(candidate)
        if item is not None:
            return item

    wanted = posixpath.basename(href)
    matches = []
    for item in book.get_items():
        name = item.get_name()
        if name in candidates or posixpath.basename(name) == wanted:
            matches.append(item)
    return matches[0] if len(matches) == 1 else None


def _epub_caption(img):
    figure = img.find_parent("figure")
    if figure is not None:
        figcaption = figure.find("figcaption")
        if figcaption is not None:
            text = _norm(figcaption.get_text(" ", strip=True))
            if text:
                return text
    alt = _norm(img.get("alt") or "")
    if alt:
        return alt
    return None


def _match_caption_block(chapter_blocks, text):
    if not text:
        return None
    wanted = _norm(text)
    for block in chapter_blocks:
        if _block_kind(block) == "caption" and _block_text(block) == wanted:
            return block
    for block in chapter_blocks:
        if _block_kind(block) != "caption":
            continue
        block_text = _block_text(block)
        if block_text and (block_text in wanted or wanted in block_text):
            return block
    return None


def _epub_payload(source, src):
    if src.startswith("data:"):
        try:
            header, payload = src.split(",", 1)
            if ";base64" in header:
                return base64.b64decode(payload)
        except Exception:
            return None
    return None


def _extract_epub(source_path: Path, blocks, chapters, out_dir: Path):
    import ebooklib
    from ebooklib import epub

    entries = []
    seen = {}
    counters = defaultdict(int)
    _by_page, by_chapter, first_by_chapter = _index_blocks(blocks)

    book = epub.read_epub(str(source_path))
    chapter = 0
    for idref, _linear in book.spine:
        item = book.get_item_with_id(idref)
        if item is None:
            continue
        if isinstance(item, epub.EpubNav) or idref == "nav":
            continue
        if item.get_type() != ebooklib.ITEM_DOCUMENT:
            continue
        chapter += 1
        chapter_blocks = by_chapter.get(chapter, [])
        tables = [blk for blk in chapter_blocks if _block_kind(blk) == "table"]
        positions = {_block_id(block): index for index, block in enumerate(chapter_blocks)}
        previous_position = 0
        for img, preceding, last_text, cell in _epub_image_records(item):
            src = img.get("src") or ""
            data = _epub_payload(source_path, src)
            if data is None:
                img_item = _epub_find_item(book, item, src)
                if img_item is None:
                    continue
                data = img_item.get_content()
            payload = _epub_png(data)
            if payload is None:
                continue
            png, width, height = payload
            digest = _sha256(png)
            if digest in seen:
                seen[digest]["duplicates"] += 1

            counters[(chapter, 0)] += 1
            number = counters[(chapter, 0)]
            filename = f"{chapter:03d}-p0000-{number:02d}.png"
            _atomic_write_bytes(contained(out_dir, filename), png)
            entry = _base_entry(
                "image", chapter, 0, number, None, filename, png, width, height,
            )

            caption_text = _epub_caption(img)
            caption_block = _match_caption_block(chapter_blocks, caption_text)
            if caption_block is not None:
                _attach_caption(entry, caption_block)
            elif caption_text:
                entry["caption"] = caption_text

            # Inside a table cell: anchor to that table and remember the cell (rendered in place).
            if cell is not None and cell[0] < len(tables):
                entry["anchor_block_id"] = _block_id(tables[cell[0]])
                previous_position = max(previous_position, positions[entry["anchor_block_id"]])
                entry["cell"] = [cell[1], cell[2]]
                entries.append(entry)
                seen.setdefault(digest, entry)
                continue
            # Otherwise: the block whose text matches the element just before the image; the block count is only
            # the fallback.
            by_text = _anchor_by_text(chapter_blocks[previous_position:], last_text) if last_text else None
            index = max(previous_position, preceding - 1)
            if by_text is not None:
                entry["anchor_block_id"] = _block_id(by_text)
            elif 0 <= index < len(chapter_blocks):
                entry["anchor_block_id"] = _block_id(chapter_blocks[index])
            elif chapter_blocks:
                entry["anchor_block_id"] = _block_id(chapter_blocks[previous_position])
            else:
                fallback = first_by_chapter.get(chapter)
                entry["anchor_block_id"] = _block_id(fallback) if fallback else None
            previous_position = positions.get(entry["anchor_block_id"], previous_position)

            entries.append(entry)
            seen.setdefault(digest, entry)

    return entries


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #


def extract_assets(source_path, doc, out_dir: Path) -> list[dict]:
    """Extract figures/table images and return a deterministic manifest list.

    ``doc`` is the object from :func:`translate_any_book.extraction.extract`
    (a ``Document``) or an equivalent mapping with ``blocks``/``chapters``.
    Every path written is contained in ``out_dir``; nothing outside
    ``source_path`` and ``out_dir`` is read.
    """
    source_path = Path(source_path)
    out_dir = Path(out_dir)
    blocks = _document_blocks(doc)
    chapters = _document_chapters(doc)

    suffix = source_path.suffix.lower()
    if suffix == ".pdf":
        out_dir.mkdir(parents=True, exist_ok=True)
        return _extract_pdf(source_path, blocks, chapters, out_dir)
    if suffix == ".epub":
        out_dir.mkdir(parents=True, exist_ok=True)
        return _extract_epub(source_path, blocks, chapters, out_dir)
    raise ValueError(f"unsupported asset source: {suffix or '(none)'}")


def _manifest_entries(manifest):
    if isinstance(manifest, dict):
        return list(manifest.get("assets") or manifest.get("manifest") or [])
    return list(manifest or [])


def _embed_lines(entry):
    file_name = str(entry.get("file") or "").strip()
    if not file_name:
        return []
    lines = [f"![[assets/{file_name}]]"]
    caption = _norm(entry.get("caption") or "")
    if caption:
        lines.append(f"*{caption}*")
    return lines


def _anchor_line_index(lines, anchor):
    if not anchor:
        return None
    anchor = str(anchor)
    for index, line in enumerate(lines):
        if anchor in line:
            return index
    match = re.search(r"b(\d+)$", anchor)
    if match:
        index = int(match.group(1)) - 1
        if 0 <= index < len(lines):
            return index
    return None


def place_assets(chapter_lines: list[str], manifest, chapter) -> list[str]:
    """Return ``chapter_lines`` with image embeds inserted after their anchors.

    ``chapter_lines`` is block-aligned (one line per block, as used by the
    export step) or contains the block id in each line.  Entries for other
    chapters are ignored.  Unanchored assets are appended at the end so no
    picture is ever dropped.
    """
    try:
        wanted_chapter = int(chapter)
    except (TypeError, ValueError):
        wanted_chapter = chapter

    entries = [
        entry for entry in _manifest_entries(manifest)
        if int(entry.get("chapter", 0) or 0) == wanted_chapter
    ]
    if not entries:
        return list(chapter_lines)

    entries.sort(key=lambda entry: (
        int(entry.get("page", 0) or 0),
        str(entry.get("file") or ""),
    ))

    inserts = defaultdict(list)
    trailing = []
    for entry in entries:
        index = _anchor_line_index(chapter_lines, entry.get("anchor_block_id"))
        if index is None:
            trailing.append(entry)
        else:
            inserts[index].append(entry)

    result = []
    for index, line in enumerate(chapter_lines):
        result.append(line)
        for entry in inserts.get(index, []):
            result.extend(_embed_lines(entry))
    for entry in trailing:
        result.extend(_embed_lines(entry))
    return result
