"""Figure and picture repair for PDFs whose pages are one raster image.

Many scanned books store a whole page as a single raster with an OCR text
layer on top.  The normal asset extractor then either skips the page (it looks
like a background) or keeps it as one oversized "figure", so captions and
pictures drift apart, several pictures share one crop, and page furniture
(running headers, thumb tabs, page numbers) ends up inside a picture.

``repair_assets`` takes the extracted :class:`~translate_any_book.extraction.Document`,
the asset manifest produced by :mod:`translate_any_book.assets` and the asset
directory, and repairs the picture entries in place:

* a caption-anchored crop is cut from the rendered page, excluding the text
  words that the text layer reports (so the crop contains the figure, not the
  paragraph beside it);
* pictures that no manifest entry covers are added;
* one wide crop holding two side-by-side figures is split at a vertical
  whitespace gutter;
* a whole-page grab holding several pictures is split into one crop each;
* coloured thumb-tab strips at a page edge are trimmed;
* running headers and page-number strips are excluded;
* a header-only table crop is extended down over the table body;
* a crop that is only body text, or only decoration, is excluded.

Originals are never overwritten: every changed crop is written to a new
``-fix*.png`` file and the entry keeps the old name in ``fixed_from``.  Text
blocks are never modified or removed; the module only touches picture entries.

The optional :func:`detect_layout` hook asks an installed DocLayout-YOLO
plugin for page boxes.  The import is guarded: when the plugin is absent the
function returns an empty list and repair continues normally.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import subprocess
import tempfile
import warnings
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import pymupdf

from .safeio import contained

# --------------------------------------------------------------------------- #
# Tunables
# --------------------------------------------------------------------------- #

RASTER_PAGE_FRACTION = 0.85   # page covered by one raster: a full-page scan
FULL_PAGE_FRACTION = 0.85     # entry covering this much of the page
HEADER_LINE_FRACTION = 0.18   # page-number lines live above this
TOP_LINE_FRACTION = 0.10      # candidate running-header lines
HEADER_IMAGE_FRACTION = 0.22
MIN_FIGURE_SIDE = 30.0        # pt
MIN_FIGURE_AREA = 0.012       # of the page
INK_LEVEL = 222               # gray below this is ink
WHITE_LEVEL = 248             # gray above this is blank paper
DARK_LEVEL = 180              # dark ink inside a connected component
HEADER_MARGIN = 6.0
CROP_MARGIN = 4.0
MIN_CAPTION_GAP = 80.0        # pt between a picture and its caption
TABLE_ROW_GAP = 25.0          # pt without table rows ends the table
TEXT_COVERAGE = 0.45          # share of a crop covered by body lines

R_FIGURE_RASTER = "figure-from-raster"
R_FIGURE_ADDED = "figure-added"
R_ORPHAN = "orphan-picture"
R_SIDE_SPLIT = "side-by-side-split"
R_PAGE_SPLIT = "page-split"
R_HEADER_TRIM = "header-trim"
R_PAGE_NUMBER = "page-number-strip"
R_EDGE_STRIP = "edge-strip-trim"
R_TABLE_EXTEND = "table-crop-extended"
R_TEXT_CROP = "body-text-crop"
R_DECORATION = "decoration"
R_DUPLICATE = "duplicate-page-image"

# --------------------------------------------------------------------------- #
# Caption vocabulary
# --------------------------------------------------------------------------- #

# These are generic label words found in many languages.  A language pack may
# add its own lists under ``figure_caption_labels`` / ``table_caption_labels``;
# they are merged, never required.
_DEFAULT_FIGURE_LABELS = (
    "figure", "figures", "fig", "figs", "fig.", "gbr", "gambar", "abb",
    "abbildung", "bild", "figura", "figuras", "rysunek", "obr", "obrázek",
    "slika", "εικόνα", "рис", "рисунок", "图", "図", "挿図", "그림",
    "hình", "hình vẽ", "şekil", "sekil", "شكل", "صورة", "afbeelding",
    "figuur", "kuva", "figur", "figura",
)
_DEFAULT_TABLE_LABELS = (
    "table", "tables", "tab", "tab.", "tabel", "tbl", "tabla",
    "tableau", "tabelle", "таблица", "表", "표", "bảng", "جدول",
    "tabela", "tabelka", "taulukko", "tafel",
)

_PACK_DIR = Path(__file__).parent / "langpacks"


def _pack_labels(key: str) -> tuple[str, ...]:
    labels: list[str] = []
    try:
        import yaml  # available in the project; optional for this helper
        for path in sorted(_PACK_DIR.glob("*.yaml")):
            try:
                data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            except Exception:
                continue
            raw = data.get(key) if isinstance(data, dict) else None
            if isinstance(raw, str):
                labels.extend(part.strip() for part in raw.split(",") if part.strip())
            elif isinstance(raw, (list, tuple)):
                labels.extend(str(part).strip() for part in raw if str(part).strip())
    except Exception:
        pass
    return tuple(labels)


@lru_cache(maxsize=1)
def _label_sets() -> tuple[tuple[str, ...], tuple[str, ...]]:
    fig_labels = tuple(dict.fromkeys(_DEFAULT_FIGURE_LABELS + _pack_labels("figure_caption_labels")))
    tab_labels = tuple(dict.fromkeys(_DEFAULT_TABLE_LABELS + _pack_labels("table_caption_labels")))
    return fig_labels, tab_labels


@lru_cache(maxsize=1)
def _caption_patterns() -> tuple[re.Pattern, re.Pattern]:
    fig_labels, tab_labels = _label_sets()
    # A caption number: "1.2", "3-4", "A1", "12.".  The word after the number is
    # checked separately (see _caption_tail) so "Figure 3 shows ..." stays body
    # text while captions in uncased scripts (CJK, Arabic, ...) still match.
    number = r"(?:[A-Z]?\d+[a-z]?(?:\s*[.\-–—:]\s*[A-Z]?\d+[a-z]?)*)"
    fig = re.compile(
        r"^\s*(?:" + "|".join(re.escape(x) for x in sorted(fig_labels, key=len, reverse=True)) + r")"
        r"\.?\s*" + number,
        re.IGNORECASE,
    )
    tab = re.compile(
        r"^\s*(?:" + "|".join(re.escape(x) for x in sorted(tab_labels, key=len, reverse=True)) + r")"
        r"\.?\s*" + number,
        re.IGNORECASE,
    )
    return fig, tab


def _caption_tail(text: str, match: re.Match) -> bool:
    """True when the text after a caption number reads like a caption title.

    A title starts with punctuation, an upper-case word in a cased script, or a
    word in a script without case (CJK, Arabic, Hebrew, ...).  A lower-case word
    in a cased script means the sentence continues as body text.
    """
    rest = (text or "")[match.end():].strip()
    if not rest:
        return True
    if rest[0] in ".:;)-–—":
        return True
    if re.match(r"[(\[][A-Za-z0-9][)\]]", rest):
        return True  # a sub-figure marker such as "(a)" or "[b]"
    word = rest.split(maxsplit=1)[0]
    letters = [char for char in word if char.isalpha()]
    if any(char.isupper() for char in letters):
        return True
    return bool(letters) and not any(char.islower() for char in letters)


def _is_caption(text: str, pattern: re.Pattern) -> bool:
    match = pattern.match(text or "")
    return bool(match) and _caption_tail(text or "", match)


def is_figure_caption(text: str) -> bool:
    """True when *text* starts like a figure caption in any supported language."""
    return _is_caption(text, _caption_patterns()[0])


def is_table_caption(text: str) -> bool:
    """True when *text* starts like a table caption in any supported language."""
    return _is_caption(text, _caption_patterns()[1])


# --------------------------------------------------------------------------- #
# Small dict/object helpers (Document, Block or plain mappings)
# --------------------------------------------------------------------------- #


def _field(obj, name, default=None):
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _norm(text) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _blocks_of(doc) -> list:
    if isinstance(doc, dict):
        return list(doc.get("blocks") or [])
    return list(getattr(doc, "blocks", []) or [])


def _chapters_of(doc) -> list[str]:
    if isinstance(doc, dict):
        return list(doc.get("chapters") or [])
    return list(getattr(doc, "chapters", []) or [])


def _manifest_entries(manifest):
    if isinstance(manifest, dict):
        key = "assets" if "assets" in manifest else "manifest" if "manifest" in manifest else "assets"
        manifest.setdefault(key, [])
        return list(manifest[key])
    return list(manifest or [])


def _store_entries(manifest, entries) -> None:
    if isinstance(manifest, dict):
        key = "assets" if "assets" in manifest else "manifest" if "manifest" in manifest else "assets"
        manifest[key] = entries
    elif isinstance(manifest, list):
        manifest[:] = entries


def _entry_page(entry):
    try:
        value = int(_field(entry, "page"))
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _entry_chapter(entry) -> int:
    try:
        return int(_field(entry, "chapter", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _entry_id(entry):
    return _field(entry, "id")


def _entry_file(entry) -> str:
    return str(_field(entry, "file") or "")


def _entry_caption_id(entry):
    return _field(entry, "caption_block_id")


def _entry_rect(entry):
    raw = _field(entry, "bbox") or _field(entry, "rect")
    if not raw:
        return None
    try:
        rect = pymupdf.Rect(raw)
    except Exception:
        return None
    return rect if not rect.is_empty else None


def _set_rect(entry, rect) -> None:
    values = [round(float(v), 3) for v in (rect.x0, rect.y0, rect.x1, rect.y1)]
    if "bbox" in entry or "rect" not in entry:
        entry["bbox"] = values
    if "rect" in entry:
        entry["rect"] = values


def _is_dropped(entry) -> bool:
    return bool(_field(entry, "drop") or _field(entry, "excluded"))


def _report(report, rule, entry=None, page=None, block_id=None, detail="") -> None:
    report.append({
        "rule": rule,
        "block_id": block_id if block_id is not None else _entry_id(entry),
        "page": page if page is not None else _entry_page(entry),
        "detail": detail,
    })


# --------------------------------------------------------------------------- #
# Geometry / PDF text model
# --------------------------------------------------------------------------- #


@dataclass
class _Line:
    rect: pymupdf.Rect
    text: str
    size: float
    horizontal: bool


@dataclass
class _Layout:
    page: pymupdf.Rect
    lines: list[_Line]
    words: list[pymupdf.Rect]
    body_size: float
    header_bottom: float
    header_found: bool


def _page_lines(page) -> tuple[list[_Line], float]:
    lines: list[_Line] = []
    sizes = Counter()
    data = page.get_text("dict")
    for block in data.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            spans = [span for span in line.get("spans", []) if str(span.get("text", "")).strip()]
            text = _norm("".join(str(span.get("text", "")) for span in spans))
            if not text:
                continue
            line_sizes = [float(span.get("size", 0.0)) for span in spans]
            size = max(line_sizes) if line_sizes else 0.0
            direction = line.get("dir") or (1, 0)
            horizontal = abs(float(direction[0])) > 0.5
            lines.append(_Line(pymupdf.Rect(line.get("bbox")), text, size, horizontal))
            sizes[round(size)] += len(text)
    body = sizes.most_common(1)[0][0] if sizes else 10.0
    return lines, float(body)


def _header_bottom(page, lines: list[_Line], repeated: set[str]) -> tuple[float, bool]:
    """Bottom of the running-header band on *page* (0 when there is none)."""
    height = page.rect.height
    width = page.rect.width
    parts: list[float] = []
    found = False
    for line in lines:
        if not line.horizontal:
            continue
        if line.rect.y1 < height * HEADER_LINE_FRACTION and re.fullmatch(r"\d{1,4}", line.text):
            parts.append(line.rect.y1)
            found = True
        elif line.rect.y1 < height * TOP_LINE_FRACTION and _norm(line.text) in repeated:
            parts.append(line.rect.y1)
            found = True
    for info in page.get_image_info():
        rect = pymupdf.Rect(info["bbox"])
        if (rect.y0 < 5 and rect.y1 < height * HEADER_IMAGE_FRACTION
                and rect.width > 0.6 * width):
            parts.append(rect.y1)
            found = True
    return (max(parts) + HEADER_MARGIN if parts else 0.0), found


def _build_layouts(pdf) -> dict[int, _Layout]:
    raw: dict[int, tuple[list[_Line], float]] = {}
    top_counts: Counter = Counter()
    for index in range(pdf.page_count):
        page = pdf.load_page(index)
        lines, body = _page_lines(page)
        raw[index + 1] = (lines, body)
        for line in lines:
            if line.horizontal and line.rect.y1 < page.rect.height * TOP_LINE_FRACTION:
                top_counts[_norm(line.text)] += 1

    repeated = {text for text, count in top_counts.items() if text and count >= 2}
    layouts: dict[int, _Layout] = {}
    for index in range(pdf.page_count):
        page = pdf.load_page(index)
        lines, body = raw[index + 1]
        header, found = _header_bottom(page, lines, repeated)
        words = [pymupdf.Rect(word[:4]) for word in page.get_text("words")]
        layouts[index + 1] = _Layout(page.rect, lines, words, body, header, found)
    return layouts


def _page_text_rows(page) -> list[dict]:
    rows = []
    for raw in page.get_text("blocks"):
        if len(raw) >= 7 and raw[6] != 0:
            continue
        text = _norm(raw[4]) if len(raw) > 4 else ""
        if not text:
            continue
        rows.append({"bbox": pymupdf.Rect(raw[:4]), "text": text})
    rows.sort(key=lambda row: (row["bbox"].y0, row["bbox"].x0))
    return rows


def _block_geometry(blocks: list, page, page_no: int) -> dict:
    """id(block) -> PDF bbox, by exact text, containment, then order."""
    page_blocks = [b for b in blocks if _field(b, "page") == page_no]
    rows = _page_text_rows(page)
    geometry: dict[int, pymupdf.Rect] = {}
    used = [False] * len(rows)

    for block in page_blocks:
        text = _norm(_field(block, "text", ""))
        if not text:
            continue
        for i, row in enumerate(rows):
            if not used[i] and row["text"] == text:
                geometry[id(block)] = row["bbox"]
                used[i] = True
                break

    for block in page_blocks:
        if id(block) in geometry:
            continue
        text = _norm(_field(block, "text", ""))
        if not text:
            continue
        for i, row in enumerate(rows):
            if used[i]:
                continue
            other = row["text"]
            if other and (text in other or other in text):
                geometry[id(block)] = row["bbox"]
                used[i] = True
                break

    leftover = [b for b in page_blocks if id(b) not in geometry]
    for block, row in zip(leftover, [r for i, r in enumerate(rows) if not used[i]]):
        geometry[id(block)] = row["bbox"]
    return geometry


# --------------------------------------------------------------------------- #
# Pixel analysis
# --------------------------------------------------------------------------- #


def _gray_pixmap(page, rect=None, scale: float = 1.0):
    return page.get_pixmap(
        clip=pymupdf.Rect(rect) if rect is not None else None,
        matrix=pymupdf.Matrix(scale, scale),
        colorspace=pymupdf.csGRAY,
        alpha=False,
    )


def _ink_bbox(page, rect, words: list[pymupdf.Rect], scale: float = 1.0):
    """Bounding box of ink inside *rect*, ignoring text-layer word boxes."""
    rect = pymupdf.Rect(rect) & page.rect
    if rect.is_empty or rect.width < 3 or rect.height < 3:
        return None
    pix = _gray_pixmap(page, rect, scale)
    width, height, stride, samples = pix.width, pix.height, pix.stride, pix.samples
    if width <= 0 or height <= 0:
        return None
    mask = bytearray(width * height)
    for word in words:
        overlap = word & rect
        if overlap.is_empty:
            continue
        x0 = max(0, int((overlap.x0 - rect.x0) * scale) - 2)
        x1 = min(width, int((overlap.x1 - rect.x0) * scale) + 3)
        y0 = max(0, int((overlap.y0 - rect.y0) * scale) - 2)
        y1 = min(height, int((overlap.y1 - rect.y0) * scale) + 3)
        if x1 <= x0 or y1 <= y0:
            continue
        for y in range(y0, y1):
            start = y * width
            mask[start + x0:start + x1] = b"\x01" * (x1 - x0)
    xs: list[int] = []
    ys: list[int] = []
    for y in range(height):
        row = samples[y * stride:y * stride + width]
        base = y * width
        hit = [x for x, value in enumerate(row) if value < INK_LEVEL and not mask[base + x]]
        if len(hit) > 1:
            ys.append(y)
            xs.extend((hit[0], hit[-1]))
    if not ys:
        return None
    result = pymupdf.Rect(
        rect.x0 + min(xs) / scale,
        rect.y0 + min(ys) / scale,
        rect.x0 + (max(xs) + 1) / scale,
        rect.y0 + (max(ys) + 1) / scale,
    )
    return result if result.width > 3 and result.height > 3 else None


def _ink_components(page, words: list[pymupdf.Rect], scale: float = 0.25,
                    dilation: int = 2) -> list[pymupdf.Rect]:
    """Connected ink areas on the page, ignoring text words and page furniture."""
    pix = _gray_pixmap(page, None, scale)
    width, height, stride, samples = pix.width, pix.height, pix.stride, pix.samples
    if width <= 0 or height <= 0:
        return []
    ink = bytearray(width * height)
    for y in range(height):
        row = samples[y * stride:y * stride + width]
        base = y * width
        for x, value in enumerate(row):
            if value < INK_LEVEL:
                ink[base + x] = 1
    for word in words:
        x0 = max(0, int(word.x0 * scale) - 1)
        x1 = min(width, int(word.x1 * scale) + 2)
        y0 = max(0, int(word.y0 * scale) - 1)
        y1 = min(height, int(word.y1 * scale) + 2)
        for y in range(y0, y1):
            start = y * width
            ink[start + x0:start + x1] = b"\x00" * (x1 - x0)
    top = int(page.rect.height * 0.06 * scale)
    for y in range(min(top, height)):
        ink[y * width:(y + 1) * width] = b"\x00" * width

    seen = bytearray(width * height)
    boxes: list[pymupdf.Rect] = []
    for sy in range(height):
        for sx in range(width):
            index = sy * width + sx
            if not ink[index] or seen[index]:
                continue
            stack = [(sx, sy)]
            seen[index] = 1
            bx0 = bx1 = sx
            by0 = by1 = sy
            count = dark = 0
            while stack:
                x, y = stack.pop()
                count += 1
                if samples[y * stride + x] < DARK_LEVEL:
                    dark += 1
                bx0, bx1 = min(bx0, x), max(bx1, x)
                by0, by1 = min(by0, y), max(by1, y)
                for ny in range(max(0, y - dilation), min(height, y + dilation + 1)):
                    for nx in range(max(0, x - dilation), min(width, x + dilation + 1)):
                        ni = ny * width + nx
                        if ink[ni] and not seen[ni]:
                            seen[ni] = 1
                            stack.append((nx, ny))
            rect = pymupdf.Rect(bx0 / scale, by0 / scale, (bx1 + 1) / scale, (by1 + 1) / scale)
            fill = count / max((bx1 - bx0 + 1) * (by1 - by0 + 1), 1)
            page_area = page.rect.width * page.rect.height
            if (rect.width * rect.height < MIN_FIGURE_AREA * page_area
                    or min(rect.width, rect.height) < MIN_FIGURE_SIDE):
                continue
            if fill < 0.2 or dark < 0.2 * count:
                continue
            if rect.width > 0.9 * page.rect.width and rect.height < 3:
                continue
            if rect.width * rect.height > 0.9 * page_area:
                continue
            boxes.append(rect)

    merged = True
    while merged:
        merged = False
        for i in range(len(boxes)):
            for j in range(i + 1, len(boxes)):
                a, b = boxes[i], boxes[j]
                if (a + (-8, -8, 8, 8)).intersects(b):
                    boxes[i] = a | b
                    del boxes[j]
                    merged = True
                    break
            if merged:
                break
    return sorted(((b + (-3, -3, 3, 3)) & page.rect for b in boxes),
                  key=lambda r: (round(r.y0 / 10), r.x0))


def _column_for(rect, page_rect, layout: _Layout) -> tuple[float, float]:
    width = page_rect.width
    if rect.width > 0.55 * width or abs((rect.x0 + rect.x1) / 2 - width / 2) < 40:
        return 20.0, width - 20.0
    if (rect.x0 + rect.x1) / 2 < width / 2:
        return 20.0, width / 2 - 6.0
    return width / 2 + 6.0, width - 20.0


def _qualifies_as_boundary(line: _Line, col: tuple[float, float], body: float) -> bool:
    if not line.horizontal:
        return False
    overlap = min(line.rect.x1, col[1]) - max(line.rect.x0, col[0])
    if overlap <= 0.5 * max(line.rect.width, 1.0):
        return False
    if len(line.text) >= 30 and line.size >= body - 0.5:
        return True
    if line.rect.width > 0.55 * (col[1] - col[0]):
        return True
    if is_figure_caption(line.text) or is_table_caption(line.text):
        return True
    return line.size >= body + 1.0


def _band_above(page, caption, layout: _Layout):
    col = _column_for(caption, page.rect, layout)
    top = max(layout.header_bottom, page.rect.height * 0.065)
    for line in layout.lines:
        if line.rect.y1 > caption.y0 - 2:
            continue
        if _qualifies_as_boundary(line, col, layout.body_size):
            top = max(top, line.rect.y1 + 2)
    band = pymupdf.Rect(col[0], top, col[1], caption.y0 - 2)
    if band.height < 20:
        return None
    return _ink_bbox(page, band, layout.words)


def _band_below(page, caption, layout: _Layout):
    col = _column_for(caption, page.rect, layout)
    bottom = page.rect.height * 0.94
    for line in layout.lines:
        if line.rect.y0 < caption.y1 + 2:
            continue
        if _qualifies_as_boundary(line, col, layout.body_size):
            bottom = min(bottom, line.rect.y0 - 2)
            break
    band = pymupdf.Rect(col[0], caption.y1 + 2, col[1], bottom)
    if band.height < 20:
        return None
    return _ink_bbox(page, band, layout.words)


def _caption_figure(page, caption, layout: _Layout):
    above = _band_above(page, caption, layout)
    below = _band_below(page, caption, layout)
    if above and above.height >= 25 and above.width >= 40 and caption.y0 - above.y1 <= MIN_CAPTION_GAP:
        return (above + (-CROP_MARGIN, -CROP_MARGIN, CROP_MARGIN, CROP_MARGIN)) & page.rect
    if below and below.height >= 25 and below.width >= 40 and below.y0 - caption.y1 <= MIN_CAPTION_GAP:
        return (below + (-CROP_MARGIN, -CROP_MARGIN, CROP_MARGIN, CROP_MARGIN)) & page.rect
    return None


def _vertical_gutter(page, rect, words, left_caption=None, right_caption=None):
    rect = pymupdf.Rect(rect) & page.rect
    if rect.width < 60:
        return None
    pix = _gray_pixmap(page, rect, 1.0)
    width, height, stride, samples = pix.width, pix.height, pix.stride, pix.samples
    if width <= 0:
        return None
    masked = bytearray(width * height)
    for word in words:
        overlap = word & rect
        if overlap.is_empty:
            continue
        x0 = max(0, int(overlap.x0 - rect.x0) - 2)
        x1 = min(width, int(overlap.x1 - rect.x0) + 3)
        y0 = max(0, int(overlap.y0 - rect.y0) - 2)
        y1 = min(height, int(overlap.y1 - rect.y0) + 3)
        for y in range(y0, y1):
            start = y * width
            masked[start + x0:start + x1] = b"\x01" * (x1 - x0)

    empty = [True] * width
    for y in range(height):
        row = samples[y * stride:y * stride + width]
        base = y * width
        for x, value in enumerate(row):
            if value < INK_LEVEL and not masked[base + x]:
                empty[x] = False
    lo = int(width * 0.22)
    hi = int(width * 0.78)
    runs: list[tuple[int, int]] = []
    start = None
    for x in range(lo, hi):
        if empty[x]:
            if start is None:
                start = x
        elif start is not None:
            runs.append((start, x - 1))
            start = None
    if start is not None:
        runs.append((start, hi - 1))
    runs = [run for run in runs if run[1] - run[0] + 1 >= 8]
    if runs:
        a, b = max(runs, key=lambda run: run[1] - run[0])
        return rect.x0 + (a + b + 1) / 2
    if left_caption is not None and right_caption is not None:
        if right_caption.x0 > left_caption.x1 + 10:
            return (left_caption.x1 + right_caption.x0) / 2
    return None


def _strip_side(pix, side: str) -> tuple[int, bool]:
    """Width of a uniform colour strip + following white gap, and strip-only flag."""
    width, height, stride, samples = pix.width, pix.height, pix.stride, pix.samples
    if width <= 0 or height <= 0:
        return 0, False
    step = max(1, height // 120)
    rows = list(range(0, height, step))
    columns = [[samples[y * stride + x] for y in rows] for x in range(width)]

    def mean(values):
        return sum(values) / max(len(values), 1)

    order = list(range(width)) if side == "l" else list(range(width - 1, -1, -1))
    lead = 0
    while lead < min(60, len(order)) and mean(columns[order[lead]]) > WHITE_LEVEL:
        lead += 1
    if lead >= 60 or lead >= len(order):
        return 0, False
    order = order[lead:]
    ref = columns[order[0]]
    run = lead
    for x in order:
        col = columns[x]
        changed = sum(abs(a - b) > 25 for a, b in zip(col, ref))
        if changed > 0.2 * len(col) or mean(col) > WHITE_LEVEL:
            break
        run += 1
    if run < 6:
        return 0, False
    if run > width * 0.25:
        return (width, True) if run >= width * 0.9 else (0, False)
    gap = 0
    start = run
    for x in order[start - lead:start - lead + 40]:
        if mean(columns[x]) > WHITE_LEVEL - 8:
            gap += 1
        else:
            break
    return (run + gap, False) if gap >= 3 else (0, False)


def _uniform_columns(pix) -> bool:
    width, height, stride, samples = pix.width, pix.height, pix.stride, pix.samples
    if width <= 0 or height <= 0:
        return False
    rows = range(0, height, max(1, height // 80))

    def col(x):
        return [samples[y * stride + x] for y in rows]

    mid = col(width // 2)
    samples_x = range(0, width, max(1, width // 20))
    alike = sum(1 for x in samples_x
                if sum(abs(a - b) > 30 for a, b in zip(col(x), mid)) < 0.15 * len(mid))
    return alike >= 0.75 * len(list(samples_x))


# --------------------------------------------------------------------------- #
# Optional DocLayout-YOLO hook
# --------------------------------------------------------------------------- #

_PLUGIN_MODULES = ("doclayout_yolo",)


def detect_layout(page_png, model=None):
    """Return layout boxes from an installed DocLayout-YOLO style plugin.

    ``page_png`` may be a path, bytes or a Pixmap.  The plugin module is looked
    up as ``doclayout_yolo`` (or the module named by ``TAB_LAYOUT_MODULE``) and
    must expose ``detect``/``detect_layout`` returning boxes.  Every import and
    call failure is swallowed: an absent plugin simply means "no boxes".
    """
    module_name = os.environ.get("TAB_LAYOUT_MODULE") or _PLUGIN_MODULES[0]
    try:
        module = importlib.import_module(module_name)
    except Exception:
        return []
    function = None
    for attribute in ("detect", "detect_layout"):
        candidate = getattr(module, attribute, None)
        if callable(candidate):
            function = candidate
            break
    if function is None:
        return []
    try:
        result = function(page_png, model=model) if model is not None else function(page_png)
    except TypeError:
        try:
            result = function(page_png)
        except Exception:
            return []
    except Exception:
        return []
    if isinstance(result, dict):
        result = result.get("boxes") or result.get("detections") or []
    boxes = []
    for item in result or []:
        if isinstance(item, dict):
            raw = item.get("bbox") or item.get("box") or item.get("rect")
        else:
            raw = getattr(item, "bbox", item)
        if hasattr(raw, "tolist"):
            raw = raw.tolist()
        try:
            values = [float(v) for v in raw[:4]]
        except (TypeError, ValueError, IndexError):
            continue
        if values[2] > values[0] and values[3] > values[1]:
            boxes.append(values)
    return boxes


def _layout_detections(page, config: dict | None = None) -> list[tuple[pymupdf.Rect, str, float]]:
    """Run the OCR-environment helper and translate pixel detections to PDF points."""
    config = config or {}
    if not config.get("enabled"):
        return []
    try:
        pix = page.get_pixmap(matrix=pymupdf.Matrix(1, 1), alpha=False)
        with tempfile.TemporaryDirectory(prefix="tab-layout-") as work:
            image = Path(work) / "page.png"
            pix.save(str(image))
            root = Path(__file__).resolve().parents[2]
            default_python = root / ".venv-ocr" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            python = str(config.get("python") or (default_python if default_python.is_file() else os.sys.executable))
            helper = Path(__file__).with_name("helpers") / "doclayout_runner.py"
            device = str(config.get("device") or "auto")
            if device == "auto":
                from .hardware import scan
                gpu_gb = max((float(g.get("vram_gb") or 0) for g in scan().get("gpus", [])), default=0)
                device = "cuda" if gpu_gb >= 8 else "cpu"
            run = subprocess.run(
                [python, str(helper), "--image", str(image), "--device", device,
                 "--conf", str(float(config.get("conf", 0.25)))],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
                env=dict(os.environ, HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1"),
                creationflags=0x08000000 if os.name == "nt" else 0,
            )
            if run.returncode:
                detail = (run.stderr or run.stdout or "").strip()[-300:]
                warnings.warn(
                    "DocLayout-YOLO helper is unavailable; continuing with the legacy plugin and local heuristics"
                    + (f": {detail}" if detail else ""),
                    RuntimeWarning,
                )
                return []
            raw = json.loads(run.stdout)
        if isinstance(raw, dict):
            raw = raw.get("boxes") or raw.get("detections") or []
        result = []
        sx, sy = page.rect.width / max(pix.width, 1), page.rect.height / max(pix.height, 1)
        for item in raw or []:
            if not isinstance(item, dict):
                continue
            coords = item.get("bbox") or item.get("box") or item.get("rect")
            try:
                x0, y0, x1, y1 = [float(v) for v in coords[:4]]
                rect = pymupdf.Rect(x0 * sx, y0 * sy, x1 * sx, y1 * sy) & page.rect
                label = str(item.get("label") or item.get("class") or item.get("name") or "").casefold()
                conf = float(item.get("conf", item.get("confidence", 1.0)))
            except (TypeError, ValueError, IndexError):
                continue
            if (rect.is_empty or rect.width * rect.height < MIN_FIGURE_AREA * page.rect.get_area()
                    or min(rect.width, rect.height) < MIN_FIGURE_SIDE or conf < float(config.get("conf", 0.25))):
                continue
            if label and not any(word in label for word in ("figure", "table", "image", "picture", "chart", "diagram")):
                continue
            result.append((rect, label or "figure", conf))
        return result
    except Exception as exc:
        warnings.warn(
            f"DocLayout-YOLO helper could not run ({type(exc).__name__}: {exc}); "
            "continuing with the legacy plugin and local heuristics",
            RuntimeWarning,
        )
        return []


def _plugin_boxes(page) -> list[pymupdf.Rect]:
    try:
        png = page.get_pixmap(matrix=pymupdf.Matrix(1, 1), alpha=False).tobytes("png")
        boxes = detect_layout(png)
    except Exception:
        return []
    out = []
    for raw in boxes:
        try:
            rect = pymupdf.Rect(raw) & page.rect
        except Exception:
            continue
        if (rect.width * rect.height >= MIN_FIGURE_AREA * page.rect.width * page.rect.height
                and min(rect.width, rect.height) >= MIN_FIGURE_SIDE):
            out.append(rect)
    return out


# --------------------------------------------------------------------------- #
# Manifest writing
# --------------------------------------------------------------------------- #


def _png_size(data: bytes) -> tuple[int, int]:
    if len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    try:
        pix = pymupdf.Pixmap(data)
        return pix.width, pix.height
    except Exception:
        return 0, 0


def _fix_name(original: str, suffix: str = "") -> str:
    stem = Path(original or "figure").stem or "figure"
    return f"{stem}-fix{suffix}.png"


def _atomic_write_bytes(path: Path, data: bytes) -> None:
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


def _write_crop(page, rect, asset_dir: Path, original: str, suffix: str = "") -> tuple[str, str, int, int]:
    """Render *rect* to a new PNG; never reuse the original file name."""
    data = page.get_pixmap(
        clip=pymupdf.Rect(rect) & page.rect,
        matrix=pymupdf.Matrix(2.0, 2.0),
        alpha=False,
    ).tobytes("png")
    name = _fix_name(original, suffix)
    target = contained(asset_dir, name)
    _atomic_write_bytes(target, data)
    width, height = _png_size(data)
    return name, hashlib.sha256(data).hexdigest(), width, height


def _set_file(entry, name: str, digest: str, width: int, height: int, original: str | None) -> None:
    if original and not entry.get("fixed_from"):
        entry["fixed_from"] = original
    entry["file"] = name
    entry["sha256"] = digest
    entry["width"] = int(width)
    entry["height"] = int(height)


def _new_id(entries, chapter: int, page: int) -> str:
    """First free ``<chapter>-p<page>-NN`` id; *entries* must be every entry in use."""
    used = {str(_entry_id(entry)) for entry in entries}
    number = 1
    while True:
        candidate = f"{max(chapter, 1):03d}-p{page:04d}-{number:02d}"
        if candidate not in used:
            return candidate
        number += 1


def _clone_entry(entry, entries, chapter: int, page: int) -> dict:
    """Copy of *entry* under a new id that no entry in *entries* already uses."""
    clone = dict(entry)
    clone["id"] = _new_id(entries, chapter, page)
    clone["chapter"] = chapter
    clone["page"] = page
    clone["duplicates"] = 0
    return clone


def _chapter_for_page(blocks: list, page_no: int) -> int:
    current = None
    for block in blocks:
        block_page = _field(block, "page")
        if block_page is None:
            continue
        if int(block_page) == page_no:
            return max(int(_field(block, "chapter", 1) or 1), 1)
        if int(block_page) < page_no:
            current = max(int(_field(block, "chapter", 1) or 1), 1)
    return current or 1


def _block_text(block) -> str:
    return _norm(_field(block, "text", ""))


def _caption_blocks(blocks, page_no: int, geometry, layout: _Layout | None = None,
                    want_table: bool = False):
    out = []
    for block in blocks:
        if _field(block, "page") != page_no:
            continue
        text = _block_text(block)
        if want_table:
            if not is_table_caption(text):
                continue
        elif not is_figure_caption(text):
            continue
        rect = geometry.get(id(block))
        if rect is not None and not rect.is_empty:
            out.append((block, rect))
    if layout is None or not out:
        return out
    # A PDF may put two side-by-side captions in one text block.  Use the
    # text-layer lines to recover the individual caption boxes, still keeping
    # the block id for anchoring.
    line_out = []
    for line in layout.lines:
        if not line.horizontal:
            continue
        match = is_table_caption(line.text) if want_table else is_figure_caption(line.text)
        if not match:
            continue
        owner = None
        for block, rect in out:
            block_text = _block_text(block)
            if (rect.intersects(line.rect)
                    and (_norm(line.text) in block_text or block_text in _norm(line.text))):
                owner = block
                break
        if owner is not None:
            line_out.append((owner, line.rect))
    return line_out or out


def _overlap_ratio(a, b) -> float:
    inter = pymupdf.Rect(a) & pymupdf.Rect(b)
    if inter.is_empty:
        return 0.0
    return inter.get_area() / max(min(pymupdf.Rect(a).get_area(), pymupdf.Rect(b).get_area()), 1.0)


def _anchor_before(blocks: list, block) -> str | None:
    try:
        index = blocks.index(block)
    except ValueError:
        return None
    for candidate in reversed(blocks[:index]):
        if _field(candidate, "page") == _field(block, "page"):
            return _field(candidate, "id")
    return _field(block, "id")


def _anchor_above(blocks: list, page_no: int, rect, geometry) -> str | None:
    """Id of the last block above *rect* on the page, else the page's first block."""
    above: list[tuple[float, object]] = []
    first: tuple[float, object] | None = None
    for block in blocks:
        if _field(block, "page") != page_no:
            continue
        block_rect = geometry.get(id(block))
        if block_rect is None:
            continue
        if first is None or block_rect.y0 < first[0]:
            first = (block_rect.y0, block)
        if block_rect.y1 <= pymupdf.Rect(rect).y0 + 1e-6:
            above.append((block_rect.y1, block))
    if above:
        return _field(max(above, key=lambda item: item[0])[1], "id")
    return _field(first[1], "id") if first is not None else None


def _uncovered_pictures(page, layout: _Layout, entries, page_no: int,
                        detected: list[tuple[pymupdf.Rect, str, float]] | None = None) -> list[pymupdf.Rect]:
    """Ink components / plugin boxes on a raster page that no entry covers yet."""
    components = _ink_components(page, layout.words)
    if len(components) < 2:
        components = [rect for rect, _label, _conf in (detected or [])]
    if len(components) < 2:
        plugin = _plugin_boxes(page)
        if len(plugin) >= 2:
            components = plugin
    covered: list[pymupdf.Rect] = []
    for entry in entries:
        if _entry_page(entry) != page_no or _is_dropped(entry):
            continue
        rect = _entry_rect(entry)
        if rect is not None:
            covered.append(rect)
    out: list[pymupdf.Rect] = []
    for component in components:
        if _is_full_page(component, page.rect):
            continue
        if any(_overlap_ratio(component, other) > 0.4 for other in covered):
            continue
        if any(_overlap_ratio(component, other) > 0.4 for other in out):
            continue
        out.append(component)
    return out


def _caption_below(page_no, rect, blocks, geometry):
    candidates = []
    for block in blocks:
        if _field(block, "page") != page_no:
            continue
        if _block_text(block) == "":
            continue
        block_rect = geometry.get(id(block))
        if block_rect is None:
            continue
        gap = block_rect.y0 - rect.y1
        if -5 <= gap <= 60 and min(block_rect.x1, rect.x1) - max(block_rect.x0, rect.x0) > 20:
            candidates.append((gap, block, block_rect))
    if not candidates:
        return None, None
    gap, block, block_rect = min(candidates, key=lambda item: item[0])
    return block, block_rect


# --------------------------------------------------------------------------- #
# Entry repair
# --------------------------------------------------------------------------- #


def _is_full_page(rect, page_rect) -> bool:
    return (pymupdf.Rect(rect).get_area()
            >= FULL_PAGE_FRACTION * page_rect.width * page_rect.height)


def _is_raster_page(page) -> bool:
    page_area = page.rect.width * page.rect.height
    for info in page.get_image_info():
        rect = pymupdf.Rect(info["bbox"])
        if rect.width * rect.height >= RASTER_PAGE_FRACTION * page_area:
            return True
    return False


def _has_visible_picture(page, rect) -> bool:
    page_area = page.rect.width * page.rect.height
    for info in page.get_image_info():
        image = pymupdf.Rect(info["bbox"])
        if image.width * image.height >= 0.8 * page_area:
            continue  # page background
        if _overlap_ratio(image, rect) > 0.15:
            return True
    for drawing in page.get_drawings():
        dr = pymupdf.Rect(drawing["rect"])
        if dr.width > 2 and dr.height > 2 and _overlap_ratio(dr, rect) > 0.1:
            return True
    return False


def _body_coverage(rect, lines: list[_Line], body_size: float) -> tuple[float, int, float]:
    rect = pymupdf.Rect(rect)
    covered = 0.0
    count = 0
    rows: list[tuple[float, float]] = []
    for line in lines:
        if not line.horizontal or len(line.text) < 30 or line.size < body_size - 0.5:
            continue
        inter = line.rect & rect
        if inter.is_empty:
            continue
        covered += inter.get_area()
        count += 1
        rows.append((line.rect.y0 - 3, line.rect.y1 + 3))
    coverage = min(1.0, covered / max(rect.get_area(), 1.0))
    rows.sort()
    free = 0.0
    y = rect.y0
    for a, b in rows:
        if a > y:
            free = max(free, a - y)
        y = max(y, b)
    free = max(free, rect.y1 - y)
    return coverage, count, free


def _grow_table(page, rect, layout: _Layout) -> pymupdf.Rect | None:
    rect = pymupdf.Rect(rect) & page.rect
    bottom = min(page.rect.height * 0.94, rect.y1 + 400)
    col = _column_for(rect, page.rect, layout)
    x0, x1 = min(rect.x0, col[0]), max(rect.x1, col[1])
    words = sorted(
        (word for word in layout.words
         if word.y0 >= rect.y1 - 1 and word.y1 <= bottom + 1
         and word.x0 >= x0 - 8 and word.x1 <= x1 + 8),
        key=lambda word: (word.y0, word.x0),
    )
    last = rect.y1
    rows = []
    for word in words:
        if word.y0 - last > TABLE_ROW_GAP:
            break
        rows.append(word)
        last = max(last, word.y1)
    if not rows:
        return None
    grown = pymupdf.Rect(rect)
    for word in rows:
        grown |= word
    fills = [pymupdf.Rect(d["rect"]) for d in page.get_drawings()
             if d.get("fill") is not None and pymupdf.Rect(d["rect"]).width > 20]
    changed = True
    while changed:
        changed = False
        for fill in fills:
            if (grown + (-3, -3, 3, 3)).intersects(fill) and not grown.contains(fill):
                if fill.width > 0.3 * grown.width and fill.y1 < grown.y1 + 120:
                    grown |= fill
                    changed = True
    grown = (grown + (-4, -4, 4, 4)) & page.rect
    return grown if grown.height > rect.height + 20 else None


def _table_entry(entry, blocks, geometry) -> bool:
    if str(_field(entry, "kind") or "") == "table_image":
        return True
    caption_id = _entry_caption_id(entry)
    for block in blocks:
        if _field(block, "id") == caption_id:
            return is_table_caption(_block_text(block))
    return is_table_caption(str(_field(entry, "caption") or ""))


def _decoration(page, entry, rect, blocks, chapters, layout: _Layout) -> bool:
    rect = pymupdf.Rect(rect) & page.rect
    page_no = _entry_page(entry) or page.number + 1
    chapter = _entry_chapter(entry)
    title = _norm(chapters[chapter - 1]) if 0 < chapter <= len(chapters) else ""
    inside = [line for line in layout.lines
              if line.horizontal and (line.rect & rect).get_area() > 0.6 * line.rect.get_area()]
    if (rect.y0 < 15 and rect.height < 0.45 * page.rect.height and len(title) > 6):
        text = _norm(page.get_textbox(rect))
        lines = [line for line in text.split("\n") if line.strip()]
        if len(lines) <= 8 and (title[-12:] in text or text.endswith(title[-12:])):
            return True
    # Chapter-opener artwork: a page-top band with few, title-sized lines on a
    # uniform colour background (the chapter title may not be in chapters[]).
    if rect.y0 < 15 and rect.height < 0.45 * page.rect.height and inside:
        pix = _gray_pixmap(page, rect, 1.0)
        big_lines = [line for line in inside if line.size >= 14]
        if (len(inside) <= 6 and big_lines
                and all(len(line.text) <= 80 for line in inside)
                and _uniform_columns(pix)):
            return True
    # A tall, narrow and uniform crop is a colour tab/strip, not a picture.
    if rect.height > 2.8 * rect.width and rect.width < 260:
        pix = _gray_pixmap(page, rect, 1.0)
        if _uniform_columns(pix):
            return True
    # A page grab that only repeats body lines already present as text.
    body_lines = [line for line in layout.lines
                  if line.horizontal and len(line.text) >= 30
                  and (line.rect & rect).get_area() > 0.6 * line.rect.get_area()]
    if len(body_lines) >= 4:
        known = {_norm(_block_text(block)) for block in blocks if _field(block, "page") == page_no}
        hits = sum(1 for line in body_lines if _norm(line.text) in known)
        if hits >= 0.6 * len(body_lines):
            return True
    return False


def _cleanup_basic(entry, page, layout: _Layout, blocks, geometry, chapters,
                   asset_dir: Path, report: list) -> list[dict]:
    rect = _entry_rect(entry)
    if rect is None or page is None:
        return [entry]
    rect = rect & page.rect
    if rect.is_empty:
        return [entry]
    page_no = _entry_page(entry) or page.number + 1
    original = _entry_file(entry)
    is_table = _table_entry(entry, blocks, geometry)

    # Running header band / page-number strip.
    inside_lines = [line for line in layout.lines
                    if (line.rect & rect).get_area() > 0.6 * line.rect.get_area()]
    if (rect.width < 0.2 * page.rect.width and rect.height > 1.8 * rect.width
            and inside_lines
            and all(re.fullmatch(r"\d{1,4}", line.text) or line.rect.y1 < rect.y0 + 25
                    for line in inside_lines)):
        entry["drop"] = "page_number_strip"
        entry["excluded"] = True
        _report(report, R_PAGE_NUMBER, entry, page_no,
                detail="narrow page-edge crop contained only page numbers")
        return [entry]

    if (layout.header_found and rect.y0 < layout.header_bottom - 2
            and rect.y1 > layout.header_bottom + 20):
        trimmed = pymupdf.Rect(rect.x0, layout.header_bottom, rect.x1, rect.y1)
        if trimmed.height >= 20 and trimmed.width >= 20:
            name, digest, width, height = _write_crop(page, trimmed, asset_dir, original)
            _set_file(entry, name, digest, width, height, original)
            _set_rect(entry, trimmed)
            _report(report, R_HEADER_TRIM, entry, page_no,
                    detail=f"top trimmed to running-header bottom {layout.header_bottom:.0f}pt")
            rect = trimmed

    if not is_table:
        coverage, body_lines, free = _body_coverage(rect, layout.lines, layout.body_size)
        if not _has_visible_picture(page, rect) and (
                coverage >= TEXT_COVERAGE or (body_lines >= 6 and free < 60)):
            entry["drop"] = "body_text"
            entry["excluded"] = True
            _report(report, R_TEXT_CROP, entry, page_no,
                    detail=f"crop was body text (coverage {coverage:.2f})")
            return [entry]

    if _decoration(page, entry, rect, blocks, chapters, layout):
        entry["drop"] = "decoration"
        entry["excluded"] = True
        _report(report, R_DECORATION, entry, page_no,
                detail="crop was chapter artwork, a colour strip or duplicated body text")
        return [entry]

    if is_table:
        grown = _grow_table(page, rect, layout)
        if grown is not None:
            name, digest, width, height = _write_crop(page, grown, asset_dir, original)
            _set_file(entry, name, digest, width, height, original)
            _set_rect(entry, grown)
            _report(report, R_TABLE_EXTEND, entry, page_no,
                    detail=f"header-only table crop extended by {grown.height - rect.height:.0f}pt")
            rect = grown

    # Coloured thumb-tab strip at a page edge.
    pix = _gray_pixmap(page, rect, 1.0)
    left, left_only = _strip_side(pix, "l")
    right, right_only = _strip_side(pix, "r")
    width = pix.width
    tall_strip = rect.height > 2.5 * rect.width
    if tall_strip and (left_only or right_only or left + right >= width * 0.9):
        entry["drop"] = "edge_strip"
        entry["excluded"] = True
        _report(report, R_EDGE_STRIP, entry, page_no,
                detail="crop consisted only of a page-edge colour strip")
        return [entry]
    if left or right:
        if rect.width - left - right >= 20:
            trimmed = pymupdf.Rect(rect.x0 + left, rect.y0, rect.x1 - right, rect.y1)
            name, digest, w, h = _write_crop(page, trimmed, asset_dir, original)
            _set_file(entry, name, digest, w, h, original)
            _set_rect(entry, trimmed)
            _report(report, R_EDGE_STRIP, entry, page_no,
                    detail=f"trimmed {left}pt left and {right}pt right page-edge strip")
            rect = trimmed
    return [entry]


def _split_side_by_side(entry, page, layout: _Layout, captions, asset_dir: Path,
                        entries: list, blocks: list, report: list):
    rect = _entry_rect(entry)
    if rect is None or page is None:
        return None
    rect = rect & page.rect
    if rect.width < 0.75 * page.rect.width or rect.width < 120:
        return None
    mid = page.rect.width / 2
    left = []
    right = []
    for block, cap_rect in captions:
        if not (rect.y0 + 0.35 * rect.height - 10 <= cap_rect.y0 <= rect.y1 + 45):
            continue
        center = (cap_rect.x0 + cap_rect.x1) / 2
        if center < mid and cap_rect.x1 < mid + 10:
            left.append((block, cap_rect))
        elif center > mid and cap_rect.x0 > mid - 10:
            right.append((block, cap_rect))
    if len(left) != 1 or len(right) != 1:
        return None
    (left_block, left_cap), (right_block, right_cap) = left[0], right[0]
    cut = _vertical_gutter(page, rect, layout.words, left_cap, right_cap)
    if cut is None or cut <= rect.x0 + 20 or cut >= rect.x1 - 20:
        return None
    left_rect = pymupdf.Rect(rect.x0, rect.y0, cut, min(rect.y1, left_cap.y0 - 1))
    right_rect = pymupdf.Rect(cut, rect.y0, rect.x1, min(rect.y1, right_cap.y0 - 1))
    if left_rect.height < 40 or right_rect.height < 40:
        return None
    original = _entry_file(entry)
    page_no = _entry_page(entry) or page.number + 1
    chapter = _entry_chapter(entry) or _chapter_for_page(blocks, page_no)
    lname, ldigest, lw, lh = _write_crop(page, left_rect, asset_dir, original, "-left")
    rname, rdigest, rw, rh = _write_crop(page, right_rect, asset_dir, original, "-right")
    left_entry = dict(entry)
    _set_file(left_entry, lname, ldigest, lw, lh, original)
    _set_rect(left_entry, left_rect)
    left_entry["caption_block_id"] = _field(left_block, "id")
    left_entry["caption"] = _block_text(left_block) or None
    left_entry["anchor_block_id"] = _field(left_block, "id")
    right_entry = _clone_entry(entry, entries, chapter, page_no)
    _set_file(right_entry, rname, rdigest, rw, rh, original)
    _set_rect(right_entry, right_rect)
    right_entry["caption_block_id"] = _field(right_block, "id")
    right_entry["caption"] = _block_text(right_block) or None
    right_entry["anchor_block_id"] = _field(right_block, "id")
    _report(report, R_SIDE_SPLIT, entry, page_no,
            detail=f"wide crop split at vertical gutter x={cut:.0f}pt into two figures")
    return [left_entry, right_entry]


def _expand_raster_page(entry, page, layout: _Layout, blocks, geometry, captions,
                        asset_dir: Path, report: list, entries: list = (),
                        detected: list[tuple[pymupdf.Rect, str, float]] | None = None) -> list[dict]:
    """Turn a full-page raster entry into caption-anchored / component crops.

    ``entries`` is the complete manifest (plus anything already created here):
    every generated id is allocated against it, so splitting a page can never
    produce a duplicate id that would later target the wrong crop.
    """
    used = list(entries)
    rect = _entry_rect(entry)
    if rect is None:
        return [entry]
    page_no = _entry_page(entry) or page.number + 1
    chapter = _entry_chapter(entry) or _chapter_for_page(blocks, page_no)
    original = _entry_file(entry)

    caption_figures = []
    for block, cap_rect in captions:
        figure = _caption_figure(page, cap_rect, layout)
        if figure is not None and _overlap_ratio(figure, rect) > 0.5:
            caption_figures.append((block, cap_rect, figure))

    distinct: list[tuple] = []
    for item in caption_figures:
        if not any(_overlap_ratio(item[2], other[2]) > 0.7 for other in distinct):
            distinct.append(item)

    if len(distinct) >= 2:
        made = []
        for index, (block, _cap, figure) in enumerate(distinct, 1):
            if index == 1:
                target = dict(entry)
            else:
                target = _clone_entry(entry, used + made, chapter, page_no)
            name, digest, width, height = _write_crop(
                page, figure, asset_dir, original, f"-part{index}")
            _set_file(target, name, digest, width, height, original)
            _set_rect(target, figure)
            target["caption_block_id"] = _field(block, "id")
            target["caption"] = _block_text(block) or None
            target["anchor_block_id"] = _field(block, "id")
            target["kind"] = target.get("kind") or "image"
            made.append(target)
        _report(report, R_PAGE_SPLIT, entry, page_no,
                detail=f"whole-page raster split into {len(made)} caption-anchored figures")
        return made

    if len(distinct) == 1:
        block, _cap, figure = distinct[0]
        name, digest, width, height = _write_crop(page, figure, asset_dir, original)
        _set_file(entry, name, digest, width, height, original)
        _set_rect(entry, figure)
        entry["caption_block_id"] = _field(block, "id")
        entry["caption"] = _block_text(block) or None
        entry["anchor_block_id"] = _field(block, "id")
        _report(report, R_FIGURE_RASTER, entry, page_no,
                detail="full-page raster replaced by the caption-anchored figure")
        return [entry]

    components = _ink_components(page, layout.words)
    if len(components) < 2:
        components = [rect for rect, _label, _conf in (detected or [])]
    if len(components) < 2:
        plugin = _plugin_boxes(page)
        if len(plugin) >= 2:
            components = plugin
    components = [c for c in components if _overlap_ratio(c, rect) > 0.5]
    if len(components) >= 2:
        made = []
        for index, component in enumerate(components, 1):
            if index == 1:
                target = dict(entry)
            else:
                target = _clone_entry(entry, used + made, chapter, page_no)
            name, digest, width, height = _write_crop(
                page, component, asset_dir, original, f"-part{index}")
            _set_file(target, name, digest, width, height, original)
            _set_rect(target, component)
            target["caption_block_id"] = None
            target["kind"] = target.get("kind") or "image"
            made.append(target)
        _report(report, R_PAGE_SPLIT, entry, page_no,
                detail=f"whole-page raster split into {len(made)} picture panels")
        return made

    if len(components) == 1:
        component = components[0]
        name, digest, width, height = _write_crop(page, component, asset_dir, original)
        _set_file(entry, name, digest, width, height, original)
        _set_rect(entry, component)
        _report(report, R_FIGURE_RASTER, entry, page_no,
                detail="full-page raster tightened to its single picture area")
    return [entry]


# --------------------------------------------------------------------------- #
# Public entry point
# --------------------------------------------------------------------------- #


def repair_assets(source_pdf, doc, manifest, asset_dir, *, layout_detector: dict | None = None):
    """Repair picture entries of *manifest* using the PDF as the only source.

    Parameters
    ----------
    source_pdf:
        Path to the source PDF.
    doc:
        ``extraction.Document`` (or equivalent mapping) with ``blocks`` and
        ``chapters``.  Text blocks are read, never changed.
    manifest:
        Asset manifest list, or a dict containing an ``assets``/``manifest``
        list (as produced by :func:`translate_any_book.assets.extract_assets`).
    asset_dir:
        Directory holding the existing crops and receiving ``-fix*.png`` files.

    Returns
    -------
    (manifest, report)
        The same manifest object with repaired entries, and a list of
        ``{"rule", "block_id", "page", "detail"}`` records, one per repair.
    """
    source_pdf = Path(source_pdf)
    asset_dir = Path(asset_dir)
    asset_dir.mkdir(parents=True, exist_ok=True)
    entries = _manifest_entries(manifest)
    blocks = _blocks_of(doc)
    chapters = _chapters_of(doc)
    report: list[dict] = []

    with pymupdf.open(str(source_pdf)) as pdf:
        layouts = _build_layouts(pdf)
        detected_by_page = {
            page_no: _layout_detections(pdf.load_page(page_no - 1), layout_detector)
            for page_no in range(1, pdf.page_count + 1)
        } if (layout_detector or {}).get("enabled") else {}
        geometry_by_page: dict[int, dict] = {}
        for page_no in range(1, pdf.page_count + 1):
            geometry_by_page[page_no] = _block_geometry(blocks, pdf.load_page(page_no - 1), page_no)
        geometry_all = {}
        for mapping in geometry_by_page.values():
            geometry_all.update(mapping)

        # 1. Full-page raster grabs: one crop per caption or picture panel.
        expanded: list[dict] = []
        full_page_seen: set[int] = set()
        for entry in entries:
            page_no = _entry_page(entry)
            rect = _entry_rect(entry)
            if page_no is None or rect is None or page_no > pdf.page_count or _is_dropped(entry):
                expanded.append(entry)
                continue
            page = pdf.load_page(page_no - 1)
            if not _is_full_page(rect, page.rect):
                expanded.append(entry)
                continue
            if page_no in full_page_seen:
                entry["drop"] = "duplicate_page_image"
                entry["excluded"] = True
                _report(report, R_DUPLICATE, entry, page_no,
                        detail="another entry already covered this full-page raster")
                expanded.append(entry)
                continue
            full_page_seen.add(page_no)
            if not _is_raster_page(page):
                expanded.append(entry)
                continue
            captions = _caption_blocks(blocks, page_no, geometry_by_page[page_no], layouts[page_no])
            expanded.extend(_expand_raster_page(
                entry, page, layouts[page_no], blocks, geometry_by_page[page_no],
                captions, asset_dir, report, entries + expanded, detected_by_page.get(page_no),
            ))
        entries = expanded

        # 2. Raster pages with figure captions but no picture entry at all.
        for page_no in range(1, pdf.page_count + 1):
            page = pdf.load_page(page_no - 1)
            if not _is_raster_page(page):
                continue
            layout = layouts[page_no]
            captions = _caption_blocks(blocks, page_no, geometry_by_page[page_no], layout)
            for block, cap_rect in captions:
                figure = _caption_figure(page, cap_rect, layout)
                if figure is None or _is_full_page(figure, page.rect):
                    continue
                covered = False
                for entry in entries:
                    if _entry_page(entry) != page_no or _is_dropped(entry):
                        continue
                    if _entry_caption_id(entry) == _field(block, "id"):
                        covered = True
                        break
                    other = _entry_rect(entry)
                    if other is not None and _overlap_ratio(other, figure) > 0.4:
                        covered = True
                        break
                if covered:
                    continue
                chapter = int(_field(block, "chapter", 0) or 0) or _chapter_for_page(blocks, page_no)
                name, digest, width, height = _write_crop(
                    page, figure, asset_dir, f"{_field(block, 'id')}.png")
                new_entry = {
                    "id": _new_id(entries, chapter, page_no),
                    "kind": "image",
                    "chapter": chapter,
                    "page": page_no,
                    "bbox": [round(float(v), 3) for v in figure],
                    "file": name,
                    "sha256": digest,
                    "width": int(width),
                    "height": int(height),
                    "caption_block_id": _field(block, "id"),
                    "anchor_block_id": _field(block, "id"),
                    "caption": _block_text(block) or None,
                    "duplicates": 0,
                }
                entries.append(new_entry)
                _report(report, R_FIGURE_ADDED, new_entry, page_no,
                        detail="caption had no picture entry; figure cut from the raster page")

            # Pictures on the scan that no entry covers and no caption points at.
            # Initial extraction skips the whole raster when the page has an OCR
            # text layer, so without this pass an uncaptioned diagram is lost
            # (finding 53).
            index = 0
            for component in _uncovered_pictures(
                    page, layout, entries, page_no, detected_by_page.get(page_no)):
                index += 1
                chapter = _chapter_for_page(blocks, page_no)
                name, digest, width, height = _write_crop(
                    page, component, asset_dir, f"p{page_no:04d}-picture-{index}.png")
                caption, _cap_rect = _caption_below(
                    page_no, component, blocks, geometry_by_page[page_no])
                caption_id = None
                if caption is not None and is_figure_caption(_block_text(caption)):
                    used_captions = {_entry_caption_id(item) for item in entries}
                    if _field(caption, "id") not in used_captions:
                        caption_id = _field(caption, "id")
                new_entry = {
                    "id": _new_id(entries, chapter, page_no),
                    "kind": "image",
                    "chapter": chapter,
                    "page": page_no,
                    "bbox": [round(float(v), 3) for v in component],
                    "file": name,
                    "sha256": digest,
                    "width": int(width),
                    "height": int(height),
                    "caption_block_id": caption_id,
                    "anchor_block_id": caption_id or _anchor_above(
                        blocks, page_no, component, geometry_by_page[page_no]),
                    "caption": _block_text(caption) if caption_id and caption else None,
                    "duplicates": 0,
                }
                entries.append(new_entry)
                _report(report, R_ORPHAN, new_entry, page_no,
                        detail="picture on a raster page had no entry; crop added")

        # 2b. DocLayout detections can find vector-only figures/tables and
        # cropped pictures on ordinary pages.  Existing assets still win on
        # overlap; the original page/text is never altered.
        for page_no, detections in detected_by_page.items():
            page = pdf.load_page(page_no - 1)
            for index, (rect, label, _confidence) in enumerate(detections, 1):
                if any(_entry_page(entry) == page_no and not _is_dropped(entry)
                       and _entry_rect(entry) is not None
                       and _overlap_ratio(_entry_rect(entry), rect) > 0.4 for entry in entries):
                    continue
                chapter = _chapter_for_page(blocks, page_no)
                name, digest, width, height = _write_crop(
                    page, rect, asset_dir, f"p{page_no:04d}-layout-{index}.png")
                caption, _cap_rect = _caption_below(page_no, rect, blocks, geometry_by_page[page_no])
                caption_id = _field(caption, "id") if caption is not None else None
                if caption_id and not (is_figure_caption(_block_text(caption)) or
                                       is_table_caption(_block_text(caption))):
                    caption_id = None
                kind = "table_image" if "table" in label else "image"
                new_entry = {
                    "id": _new_id(entries, chapter, page_no),
                    "kind": kind,
                    "chapter": chapter,
                    "page": page_no,
                    "bbox": [round(float(v), 3) for v in rect],
                    "file": name,
                    "sha256": digest,
                    "width": int(width),
                    "height": int(height),
                    "caption_block_id": caption_id,
                    "anchor_block_id": caption_id or _anchor_above(
                        blocks, page_no, rect, geometry_by_page[page_no]),
                    "caption": _block_text(caption) if caption_id and caption else None,
                    "duplicates": 0,
                    "layout_detector": {"label": label, "confidence": _confidence},
                }
                entries.append(new_entry)
                _report(report, R_ORPHAN, new_entry, page_no,
                        detail=f"uncovered {label} detected by local DocLayout-YOLO")

        # 3. Raster pictures that no entry covers: add them before their caption.
        for page_no in range(1, pdf.page_count + 1):
            page = pdf.load_page(page_no - 1)
            page_area = page.rect.width * page.rect.height
            for info in page.get_image_info():
                image = pymupdf.Rect(info["bbox"])
                if image.width < 60 or image.height < 60:
                    continue
                if image.width > 0.95 * page.rect.width and image.height > 0.9 * page.rect.height:
                    continue
                if image.width * image.height >= 0.8 * page_area:
                    continue
                covered = any(
                    _entry_rect(entry) is not None
                    and _entry_page(entry) == page_no
                    and not _is_dropped(entry)
                    and _overlap_ratio(_entry_rect(entry), image) > 0.3
                    for entry in entries
                )
                if covered:
                    continue
                caption, cap_rect = _caption_below(page_no, image, blocks, geometry_by_page[page_no])
                if caption is None:
                    continue
                chapter = int(_field(caption, "chapter", 0) or 0) or _chapter_for_page(blocks, page_no)
                name, digest, width, height = _write_crop(
                    page, image, asset_dir, f"{_field(caption, 'id')}.png")
                new_entry = {
                    "id": _new_id(entries, chapter, page_no),
                    "kind": "image",
                    "chapter": chapter,
                    "page": page_no,
                    "bbox": [round(float(v), 3) for v in image],
                    "file": name,
                    "sha256": digest,
                    "width": int(width),
                    "height": int(height),
                    "caption_block_id": _field(caption, "id") if is_figure_caption(_block_text(caption)) else None,
                    "anchor_block_id": _anchor_before(blocks, caption) or _field(caption, "id"),
                    "caption": _block_text(caption) or None,
                    "duplicates": 0,
                }
                entries.append(new_entry)
                _report(report, R_ORPHAN, new_entry, page_no,
                        detail="picture had no covering entry; crop added before its text")

        # 4. Split wide side-by-side crops, then clean up every remaining entry.
        final: list[dict] = []
        for entry in entries:
            page_no = _entry_page(entry)
            if page_no is None or page_no > pdf.page_count or _is_dropped(entry):
                final.append(entry)
                continue
            page = pdf.load_page(page_no - 1)
            layout = layouts[page_no]
            captions = _caption_blocks(blocks, page_no, geometry_by_page[page_no], layout)
            split = None
            if not _table_entry(entry, blocks, geometry_all):
                split = _split_side_by_side(
                    entry, page, layout, captions, asset_dir, entries, blocks, report)
            if split is not None:
                for part in split:
                    final.extend(_cleanup_basic(
                        part, page, layout, blocks, geometry_all, chapters, asset_dir, report))
            else:
                final.extend(_cleanup_basic(
                    entry, page, layout, blocks, geometry_all, chapters, asset_dir, report))

    _store_entries(manifest, final)
    return manifest, report


_FIGURE_NUMBER = re.compile(
    r"^\s*(?:figures?|figs?\.?|gambar|gbr\.?)\s*"
    r"([A-Z]?\d+(?:\s*[.\-–]\s*[A-Z]?\d+)*(?:[a-z])?)",
    re.I,
)
_FIGURE_REFERENCE = re.compile(
    r"\b(?:figures?|figs?\.?|gambar|gbr\.?)\s*"
    r"([A-Z]?\d+(?:\s*[.\-–]\s*[A-Z]?\d+)*(?:[a-z])?)",
    re.I,
)


def audit_figure_inventory(doc, assets, notes_dir, *, with_figures=True) -> dict:
    """Compare source figure captions/references with picture entries and final note embeds.

    The audit reports gaps; it never removes or rewrites source text. In
    particular, figure labels remain ordinary translated document blocks even
    when they also appear in a rendered figure crop.
    """
    blocks = _blocks_of(doc) if doc is not None else []
    captions = []
    references = []
    for block in blocks:
        text = _block_text(block)
        if not text:
            continue
        if is_figure_caption(text):
            match = _FIGURE_NUMBER.match(text)
            captions.append({
                "block_id": _field(block, "id"),
                "page": _field(block, "page"),
                "number": re.sub(r"\s+", "", match.group(1)).casefold() if match else None,
                "text": text,
            })
        for match in _FIGURE_REFERENCE.finditer(text):
            references.append({
                "block_id": _field(block, "id"),
                "page": _field(block, "page"),
                "number": re.sub(r"\s+", "", match.group(1)).casefold(),
            })

    entries = [entry for entry in (assets or []) if not _is_dropped(entry)]
    caption_ids = {str(_entry_caption_id(entry)) for entry in entries if _entry_caption_id(entry)}
    missing_caption_assets = [item for item in captions
                              if item["block_id"] and str(item["block_id"]) not in caption_ids]
    caption_numbers = {item["number"] for item in captions if item["number"]}
    missing_references = [item for item in references
                          if item["number"] not in caption_numbers]

    embedded = set()
    absent_files = []
    for entry in entries:
        name = _entry_file(entry)
        path = Path(notes_dir) / "assets" / name
        if not name or not path.is_file():
            absent_files.append(name or str(_entry_id(entry)))
        else:
            embedded.add(name)
    actual_embeds = set()
    for note in Path(notes_dir).glob("[0-9][0-9][0-9]*.md"):
        text = note.read_text(encoding="utf-8", errors="replace")
        actual_embeds.update(re.findall(r"!\[\[assets/([^\]]+)\]\]", text))
    not_placed = sorted(embedded - actual_embeds)
    return {
        "enabled": True,
        "figures_requested": bool(with_figures),
        "source_captions": len(captions),
        "source_figure_references": len(references),
        "placed_figure_entries": len(entries),
        "vector_figure_entries": [str(_entry_id(entry)) for entry in entries
                                  if _field(entry, "figure_source") == "vector-drawings"],
        "vector_figure_labels": {
            str(_entry_id(entry)): list(_field(entry, "figure_label_block_ids", []) or [])
            for entry in entries if _field(entry, "figure_source") == "vector-drawings"
        },
        "missing_caption_assets": missing_caption_assets,
        "references_without_source_caption": missing_references,
        "missing_asset_files": absent_files,
        "assets_not_embedded_in_notes": not_placed,
        "source_label_blocks_retained": [
            str(_field(block, "id")) for block in blocks
            if _field(block, "id") is not None and _block_text(block)
        ],
    }
