"""Deterministic text/structure repair for Translate Any Book (task T2).

The extraction step is honest about what it saw, but a PDF text layer or an
EPUB markup stream is rarely a clean book: paragraphs are cut mid-sentence,
real content is thrown away together with running headers, bullets are drawn
as pictures, boxes swallow the paragraph after them, symbol fonts come out as
plain letters.  This module repairs those failure *classes* on an already
extracted :class:`~translate_any_book.extraction.Document`.

Every repair is recorded in the returned report as
``{"rule", "block_id", "page", "detail"}`` and the whole pass is guarded: the
amount of non-whitespace text may only change by the amount the repairs
declare (bullet glyphs turned into list structure, caption separators, text
that was recovered from the source).  A repair can therefore never silently
drop text.

Public API
----------
repair_text(doc, source_path) -> (Document, report)

``source_path`` is the original book (PDF or EPUB).  Geometry-dependent rules
(PDF columns, boxes, drawn bullets, missing sentences, ...) need it; without a
readable source only the text-only rules run.  The function never mutates
``doc`` and never prints or stores book text.
"""

from __future__ import annotations

import re
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from html.parser import HTMLParser
from pathlib import Path

import pymupdf
import yaml

from . import checks
from .extraction import Block, Document

# --------------------------------------------------------------------------- #
# Report
# --------------------------------------------------------------------------- #


class _Report:
    """Collects repair records and the declared content delta."""

    def __init__(self) -> None:
        self.repairs: list[dict] = []
        self.warnings: list[str] = []
        self.expected_delta = 0

    def add(self, rule: str, block_id: str | None, page: int | None, detail: str) -> None:
        self.repairs.append(
            {"rule": rule, "block_id": block_id, "page": page, "detail": detail}
        )

    def warn(self, message: str) -> None:
        if message not in self.warnings:
            self.warnings.append(message)

    def result(self) -> dict:
        counts = Counter(r["rule"] for r in self.repairs)
        return {
            "repairs": list(self.repairs),
            "counts": dict(counts),
            "warnings": list(self.warnings),
            "unchanged": not self.repairs,
            "content_delta": self.expected_delta,
        }


def _content(text: str) -> str:
    """Text without whitespace - the unit the preservation guard counts."""
    return re.sub(r"\s+", "", text or "")


def _content_len(blocks: list[Block]) -> int:
    return sum(len(_content(b.text)) for b in blocks)


def _with_blocks(doc: Document, blocks: list[Block]) -> Document:
    return replace(doc, blocks=list(blocks))


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _key(text: str) -> str:
    """Language-independent comparison key: lowercase letters and digits."""
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


# --------------------------------------------------------------------------- #
# Symbol fonts (glyph code points that stand for other characters)
# --------------------------------------------------------------------------- #

_SYMBOL_FONT = re.compile(
    r"(?:symbol|wingdings|webdings|zapf|dingbat|math(?:ematical)?pi)", re.I
)

# Adobe Symbol encoding: the code point is a Latin letter but the glyph is a
# Greek letter / math operator.  Only 1:1 mappings belong here.
_ADOBE_SYMBOL = {
    " ": " ",
    "!": "!", "#": "#", "%": "%", "&": "&", "(": "(", ")": ")",
    "+": "+", ",": ",", "-": "\u2212", ".": ".", "/": "/",
    "0": "0", "1": "1", "2": "2", "3": "3", "4": "4",
    "5": "5", "6": "6", "7": "7", "8": "8", "9": "9",
    ":": ":", ";": ";", "<": "<", "=": "=", ">": ">", "?": "?",
    "[": "[", "]": "]", "_": "_", "{": "{", "|": "|", "}": "}",
    '"': "\u2200", "$": "\u2203", "'": "\u220b", "*": "\u2217",
    "@": "\u2245", "\\": "\u2234", "^": "\u22a5", "~": "\u223c",
    "A": "\u0391", "B": "\u0392", "C": "\u03a7", "D": "\u0394",
    "E": "\u0395", "F": "\u03a6", "G": "\u0393", "H": "\u0397",
    "I": "\u0399", "J": "\u03d1", "K": "\u039a", "L": "\u039b",
    "M": "\u039c", "N": "\u039d", "O": "\u039f", "P": "\u03a0",
    "Q": "\u0398", "R": "\u03a1", "S": "\u03a3", "T": "\u03a4",
    "U": "\u03a5", "V": "\u03c2", "W": "\u03a9", "X": "\u039e",
    "Y": "\u03a8", "Z": "\u0396",
    "a": "\u03b1", "b": "\u03b2", "c": "\u03c7", "d": "\u03b4",
    "e": "\u03b5", "f": "\u03c6", "g": "\u03b3", "h": "\u03b7",
    "i": "\u03b9", "j": "\u03d5", "k": "\u03ba", "l": "\u03bb",
    "m": "\u03bc", "n": "\u03bd", "o": "\u03bf", "p": "\u03c0",
    "q": "\u03b8", "r": "\u03c1", "s": "\u03c3", "t": "\u03c4",
    "u": "\u03c5", "v": "\u03d6", "w": "\u03c9", "x": "\u03be",
    "y": "\u03c8", "z": "\u03b6",
}

# MathematicalPi fonts used by science publishers.  Legacy mapping, ASCII part
# only (private-use code points cannot be reproduced portably).
_MATH_PI = {
    "1": "+", "2": "\u2212", "3": "\u00d7", "5": "=", "6": "\u00b1",
    "8": "\u00b0", "9": "\u2032", ".": ">", ",": "<", "#": "\u2264",
    "$": "\u2265", "a": "\u03b1", "b": "\u03b2", "g": "\u03b3",
    "d": "\u03b4", "e": "\u03b5", "k": "\u03ba", "m": "\u03bc",
}

# Wingdings/Webdings: a known subset.  Anything not listed is flagged.
_WINGDINGS = {
    "l": "\u25cf", "n": "\u25a0", "q": "\u2751", "\u00a7": "\u25aa",
    "v": "\u2756", "\u00fc": "\u2713", "\u00fd": "\u2717",
    "J": "\u263a", "K": "\U0001f610", "L": "\u2639", "P": "\u2702",
    "!": "\u2709",
}

_ZAPF = {
    "l": "\u25cf", "n": "\u25a0", "u": "\u25c6", "v": "\u2756",
    "H": "\u2605", "4": "\u2714", "8": "\u2718", "a": "\u2764",
}


def _symbol_table(font: str) -> dict[str, str] | None:
    name = font or ""
    if not _SYMBOL_FONT.search(name):
        return None
    if re.search(r"math(?:ematical)?pi", name, re.I):
        return _MATH_PI
    if re.search(r"wingdings|webdings", name, re.I):
        return _WINGDINGS
    if re.search(r"zapf|dingbat", name, re.I):
        return _ZAPF
    if re.search(r"symbol", name, re.I):
        return _ADOBE_SYMBOL
    return None


def map_symbol_text(font: str, text: str) -> tuple[str, list[str]]:
    """Map a symbol-font string to real characters.

    Returns ``(mapped, unknown)`` where ``unknown`` lists the characters the
    table does not know (they are left unchanged and must be flagged).
    """
    table = _symbol_table(font)
    if table is None:
        return text, []
    out: list[str] = []
    unknown: list[str] = []
    for ch in text:
        if ch in table:
            out.append(table[ch])
        elif ch.isspace():
            out.append(ch)
        else:
            out.append(ch)
            unknown.append(ch)
    return "".join(out), unknown


_PRIVATE_GLYPH = re.compile(r"[\ue000-\uf8ff]")
_GLYPH_OPTIONS = ("fi", "fl", "ff", "ffi", "ffl", "Th", "l")


def repair_pdf_glyphs(doc: Document, source_path, approved_words=()) -> tuple[Document, list[str]]:
    """Conservatively recover private-use and dropped ligature glyphs.

    A private-use character is changed only when the source page contains that
    glyph and exactly one candidate word is attested elsewhere in this book or
    explicitly approved by the user. Missing-character reconstruction requires
    an exact match to the explicit vocabulary. Every edit is returned as a
    report line; unresolved text is untouched.
    """
    source = Path(source_path) if source_path else None
    page_glyphs: dict[int, set[str]] = defaultdict(set)
    if source and source.suffix.lower() == ".pdf" and source.exists():
        try:
            with pymupdf.open(str(source)) as pdf:
                for page_no, page in enumerate(pdf, 1):
                    for block in page.get_text("dict").get("blocks", []):
                        if block.get("type") != 0:
                            continue
                        for line in block.get("lines", []):
                            for span in line.get("spans", []):
                                page_glyphs[page_no].update(
                                    ch for ch in str(span.get("text") or "")
                                    if _PRIVATE_GLYPH.fullmatch(ch) or ch == "\ufeff"
                                )
        except Exception as exc:  # noqa: BLE001 - text is retained if font evidence is unavailable
            return doc, [f"PDF glyph repair not applied: source font evidence unavailable ({type(exc).__name__})"]

    approved = {str(word).strip().lower() for word in approved_words if str(word).strip()}
    vocabulary: Counter = Counter(
        word.lower()
        for block in doc.blocks
        for word in re.findall(r"[A-Za-z]{3,}", block.text)
        if not _PRIVATE_GLYPH.search(word) and "\ufeff" not in word
    )
    trusted = approved | {word for word, count in vocabulary.items() if count >= 2}
    out: list[Block] = []
    reports: list[str] = []

    for block in doc.blocks:
        text = block.text
        original = text

        def repair_private(match):
            char = match.group(0)
            if block.page is None or char not in page_glyphs.get(int(block.page), set()):
                return char
            word_match = next(
                (word for word in re.finditer(r"[A-Za-z\ue000-\uf8ff\ufeff]+", text)
                 if word.start() <= match.start() < word.end()),
                None,
            )
            if not word_match:
                return char
            damaged = word_match.group(0)
            choices = set()
            options = ("s",) if char == "\ufeff" else _GLYPH_OPTIONS
            for replacement in options:
                candidate = damaged.replace(char, replacement).lower()
                if candidate in trusted:
                    choices.add(replacement)
            if len(choices) == 1:
                return next(iter(choices))
            return char

        text = re.sub(r"[\ue000-\uf8ff]|\ufeff", repair_private, text)

        # A dropped fi/fl/ff glyph often leaves two adjacent fragments. Only a
        # word the user explicitly approved can authorize this inference.
        if approved:
            def rejoin(match):
                left, right = match.group(1), match.group(2)
                if len(left) + len(right) < 7:
                    return match.group(0)
                candidates = [
                    word for word in approved
                    if word.startswith(left.lower()) and word.endswith(right.lower())
                    and len(word) - len(left) - len(right) in (1, 2, 3)
                ]
                if len(candidates) != 1:
                    return match.group(0)
                word = candidates[0]
                reports.append(
                    f"glyph repair: {block.id} page {block.page}: joined fragments using approved word {word!r}"
                )
                return word
            text = re.sub(r"\b([A-Za-z]{2,})\s+([A-Za-z]{3,})\b", rejoin, text)

        if text != original:
            reports.append(
                f"glyph repair: {block.id} page {block.page}: substituted damaged glyph(s)"
            )
            out.append(replace(block, text=text))
        else:
            out.append(block)
    return _with_blocks(doc, out), reports


# --------------------------------------------------------------------------- #
# PDF geometry
# --------------------------------------------------------------------------- #


@dataclass
class _Line:
    page: int
    index: int
    bbox: tuple[float, float, float, float]
    text: str
    font: str
    size: float
    spans: list[tuple[str, str]]  # (text, font) in reading order
    mapped: str = ""


def _font_family(font: str) -> str:
    name = (font or "").split("+")[-1]
    return re.split(r"[-,_]", name)[0]


class _Context:
    """Source access, cached geometry and the per-run report."""

    def __init__(self, source: Path | None, report: _Report) -> None:
        self.source = source
        self.report = report
        self.pdf = None
        self.lines: dict[int, list[_Line]] = {}
        self.page_size: dict[int, tuple[float, float]] = {}
        self.geom: dict[str, tuple[int, tuple, list[int]]] = {}
        self.block_spans: dict[str, list[tuple[str, str]]] = {}
        self._drawings: dict[int, list] = {}
        self._pictures: dict[int, list] = {}
        self._frames: dict[int, list] = {}
        self._body: tuple[str, float] | None = None

    # -- source ---------------------------------------------------------
    def load_pdf(self) -> None:
        self.pdf = pymupdf.open(str(self.source))
        for pno in range(self.pdf.page_count):
            page = self.pdf.load_page(pno)
            self.page_size[pno + 1] = (float(page.rect.width), float(page.rect.height))
            lines: list[_Line] = []
            for block in page.get_text("dict").get("blocks", []):
                if block.get("type") != 0:
                    continue
                for line in block.get("lines", []):
                    spans = [sp for sp in line.get("spans", []) if sp.get("text")]
                    text = "".join(sp["text"] for sp in spans)
                    if not text.strip():
                        continue
                    big = max(spans, key=lambda sp: len(sp["text"]))
                    lines.append(
                        _Line(
                            page=pno + 1,
                            index=len(lines),
                            bbox=tuple(float(v) for v in line["bbox"]),
                            text=text,
                            font=big.get("font") or "",
                            size=float(big.get("size") or 0.0),
                            spans=[(sp["text"], sp.get("font") or "") for sp in spans],
                        )
                    )
            self.lines[pno + 1] = lines

    def close(self) -> None:
        if self.pdf is not None:
            self.pdf.close()
            self.pdf = None

    def page(self, pno: int):
        return self.pdf.load_page(pno - 1)

    def drawings(self, pno: int) -> list:
        if pno not in self._drawings:
            self._drawings[pno] = list(self.page(pno).get_drawings())
        return self._drawings[pno]

    def pictures(self, pno: int) -> list:
        if pno not in self._pictures:
            page = self.page(pno)
            rects = [pymupdf.Rect(info["bbox"]) for info in page.get_image_info()]
            rects += [
                pymupdf.Rect(d["rect"])
                for d in self.drawings(pno)
                if pymupdf.Rect(d["rect"]).width > 3 and pymupdf.Rect(d["rect"]).height > 3
            ]
            self._pictures[pno] = rects
        return self._pictures[pno]

    def frames(self, pno: int) -> list:
        if pno not in self._frames:
            width, height = self.page_size.get(pno, (612.0, 792.0))
            found = []
            for d in self.drawings(pno):
                rect = pymupdf.Rect(d["rect"])
                if rect.width < 80 or rect.height < 20:
                    continue
                if rect.width > 0.98 * width and rect.height > 0.98 * height:
                    continue
                if not (d.get("color") or d.get("fill")):
                    continue
                found.append(rect)
            self._frames[pno] = found
        return self._frames[pno]

    # -- fonts ----------------------------------------------------------
    def body_font(self) -> tuple[str, float]:
        if self._body is None:
            counts: Counter = Counter()
            for lines in self.lines.values():
                for ln in lines:
                    for raw, font in ln.spans:
                        counts[(_font_family(font), round(ln.size))] += len(raw.strip())
            self._body = counts.most_common(1)[0][0] if counts else ("", 0.0)
        return self._body

    # -- pairing extracted blocks with PDF lines -------------------------
    def pair(self, blocks: list[Block]) -> None:
        by_page: dict[int, list[Block]] = defaultdict(list)
        for b in blocks:
            if b.page is not None:
                by_page[int(b.page)].append(b)
        for pno, page_blocks in by_page.items():
            lines = self.lines.get(pno) or []
            if not lines:
                continue
            order = sorted(
                range(len(lines)), key=lambda i: (lines[i].bbox[1], lines[i].bbox[0])
            )
            used: set[int] = set()
            for block in page_blocks:
                want = _key(block.text)
                if not want:
                    continue
                chosen: list[int] | None = None
                for oi in order:
                    if oi in used:
                        continue
                    have = _key(lines[oi].text)
                    if have and have == want:
                        chosen = [oi]
                        break
                if chosen is None:
                    for pos, oi in enumerate(order):
                        if oi in used:
                            continue
                        have = _key(lines[oi].text)
                        if not have or not (have in want or want in have):
                            continue
                        idx = [oi]
                        got = have
                        box = pymupdf.Rect(lines[oi].bbox)
                        j = pos
                        while len(got) < len(want) and j + 1 < len(order):
                            j += 1
                            jj = order[j]
                            if jj in used:
                                continue
                            nxt = _key(lines[jj].text)
                            if nxt and nxt in want and lines[jj].bbox[1] >= box.y1 - 3:
                                idx.append(jj)
                                box |= pymupdf.Rect(lines[jj].bbox)
                                got += nxt
                            else:
                                break
                        if got in want or want in got or len(got) >= 0.6 * len(want):
                            chosen = idx
                            break
                if not chosen:
                    continue
                for oi in chosen:
                    used.add(oi)
                box = pymupdf.Rect()
                for oi in chosen:
                    box |= pymupdf.Rect(lines[oi].bbox)
                self.geom[block.id] = (pno, tuple(box), sorted(chosen))
                spans: list[tuple[str, str]] = []
                for oi in sorted(chosen):
                    spans.extend(lines[oi].spans)
                self.block_spans[block.id] = spans


def _is_body_line(line: _Line, body: tuple[str, float]) -> bool:
    family, size = body
    return bool(family) and _font_family(line.font) == family and abs(line.size - size) <= 0.6


def _line_role(line: _Line, body: tuple[str, float]) -> str | None:
    """'text' for body font, 'heading' for a large bold face, else None."""
    family, size = body
    if family and _font_family(line.font).startswith(family) and line.size >= size - 1.5:
        return "text"
    if "bold" in (line.font or "").lower() and line.size >= max(11.0, size + 1.0):
        return "heading"
    return None


def _in_picture(ctx: _Context, pno: int, bbox) -> bool:
    width, height = ctx.page_size.get(pno, (612.0, 792.0))
    probe = pymupdf.Rect(bbox) + (-3, -3, 3, 3)
    for rect in ctx.pictures(pno):
        if not rect.intersects(probe):
            continue
        if rect.width > 0.8 * width and rect.height > 0.8 * height:
            continue
        return True
    return False


# --------------------------------------------------------------------------- #
# Symbol-font repair
# --------------------------------------------------------------------------- #


def _repair_symbols(doc: Document, ctx: _Context) -> Document:
    changes: dict[str, str] = {}
    for block in doc.blocks:
        spans = ctx.block_spans.get(block.id)
        if not spans:
            continue
        text = block.text
        cursor = 0
        parts: list[str] = []
        touched = False
        for raw, font in spans:
            mapped, unknown = map_symbol_text(font, raw)
            if unknown:
                ctx.report.warn(
                    f"unknown symbol code point(s) {''.join(sorted(set(unknown)))} in font {font!r}"
                )
            if mapped == raw:
                continue
            at = text.find(raw, cursor)
            if at < 0:
                ctx.report.warn(f"symbol-font span could not be located in block {block.id}")
                continue
            parts.append(text[cursor:at])
            parts.append(mapped)
            cursor = at + len(raw)
            touched = True
            ctx.report.expected_delta += len(_content(mapped)) - len(_content(raw))
        if not touched:
            continue
        parts.append(text[cursor:])
        new_text = "".join(parts)
        if new_text == text:
            continue
        changes[block.id] = new_text
        ctx.report.add("symbol_font", block.id, block.page, "remapped glyph code points of a symbol font")

    for lines in ctx.lines.values():
        for line in lines:
            line.mapped = "".join(map_symbol_text(font, raw)[0] for raw, font in line.spans)

    if not changes:
        return doc
    blocks = [replace(b, text=changes[b.id]) if b.id in changes else b for b in doc.blocks]
    return _with_blocks(doc, blocks)


# --------------------------------------------------------------------------- #
# Reading order (columns)
# --------------------------------------------------------------------------- #


def _repair_reading_order(doc: Document, ctx: _Context) -> Document:
    blocks = list(doc.blocks)
    by_page: dict[int, list[int]] = defaultdict(list)
    for i, b in enumerate(blocks):
        if b.page is not None:
            by_page[int(b.page)].append(i)

    for pno, positions in by_page.items():
        width = ctx.page_size.get(pno, (612.0, 792.0))[0]
        mid = width / 2
        items = []
        for slot, index in enumerate(positions):
            geom = ctx.geom.get(blocks[index].id)
            if not geom:
                continue
            x0, y0, x1, _y1 = geom[1]
            side = 0 if x1 <= mid + 20 else 1 if x0 >= mid - 20 else 2
            items.append((slot, index, side, y0))
        if len(items) < 2:
            continue

        bands = []
        current = []
        for item in sorted(items, key=lambda t: t[3]):
            if item[2] == 2:  # full-width separator
                bands.extend(sorted(current, key=lambda t: (t[2], t[3])))
                bands.append(item)
                current = []
            else:
                current.append(item)
        bands.extend(sorted(current, key=lambda t: (t[2], t[3])))

        slots = [t[0] for t in sorted(items, key=lambda t: t[0])]
        for slot, item in zip(slots, bands):
            blocks[positions[slot]] = doc.blocks[item[1]]

    moved = [b for b, old in zip(blocks, doc.blocks) if b.id != old.id]
    if not moved:
        return doc
    assert sorted(b.id for b in blocks) == sorted(b.id for b in doc.blocks)
    for b in moved:
        ctx.report.add("reading_order", b.id, b.page, "moved into column reading order")
    return _with_blocks(doc, blocks)


# --------------------------------------------------------------------------- #
# Restore blocks wrongly dropped as running header/footer
# --------------------------------------------------------------------------- #


def _looks_running_header(text: str, patterns: Counter) -> bool:
    value = (text or "").strip()
    if not value:
        return True
    if re.fullmatch(r"[\divxlcdmIVXLCDM]{1,6}", value):
        return True  # page number / roman numeral
    if re.search(r"\bcontents?\b", value, re.I):
        return True
    key = re.sub(r"\d+", "#", re.sub(r"\s+", " ", value.lower()))
    if patterns.get(key, 0) >= 3:
        return True
    if (
        len(value) <= 90
        and re.search(r"(?:^\d{1,4}\s|\s\d{1,4}$)", value)
        and not re.match(r"(?i)(?:fig(?:ure)?|table|box|plate|chart)\b", value)
    ):
        return True
    return False


def _header_band_noise(ctx: _Context, line: _Line) -> bool:
    height = ctx.page_size.get(line.page, (612.0, 792.0))[1]
    if not (line.bbox[3] < 0.12 * height or line.bbox[1] > 0.88 * height):
        return False
    return _looks_running_header(line.mapped or line.text, Counter())


def _insert_position(blocks: list[Block], page: int, y: float, ctx: _Context) -> int:
    last_on_page = None
    for i, b in enumerate(blocks):
        if b.page != page:
            if b.page is not None and b.page < page:
                last_on_page = i
            continue
        last_on_page = i
        geom = ctx.geom.get(b.id)
        if geom and geom[1][1] > y:
            return i
    return len(blocks) if last_on_page is None else last_on_page + 1


def _unique_id(base: str, used: set[str]) -> str:
    candidate = base
    n = 1
    while candidate in used:
        n += 1
        candidate = f"{base}-{n}"
    used.add(candidate)
    return candidate


def _repair_dropped(doc: Document, ctx: _Context) -> Document:
    if not ctx.lines:
        return doc
    page_flat: dict[int, str] = defaultdict(str)
    for b in doc.blocks:
        if b.page is not None:
            page_flat[int(b.page)] += _key(b.text)
    flat = "".join(_key(b.text) for b in doc.blocks)

    patterns: Counter = Counter()
    for lines in ctx.lines.values():
        seen = set()
        for line in lines:
            key = re.sub(r"\d+", "#", re.sub(r"\s+", " ", (line.mapped or line.text).lower()))
            if key not in seen:
                patterns[key] += 1
                seen.add(key)

    additions: dict[int, list[_Line]] = defaultdict(list)
    for pno, lines in ctx.lines.items():
        height = ctx.page_size.get(pno, (612.0, 792.0))[1]
        for line in lines:
            text = (line.mapped or line.text).strip()
            if not text:
                continue
            if not (line.bbox[3] < 0.12 * height or line.bbox[1] > 0.88 * height):
                continue
            key = _key(text)
            if len(key) < 6:
                continue
            if key in page_flat[pno] or key[:30] in flat:
                continue
            if _looks_running_header(text, patterns):
                continue
            if _in_picture(ctx, pno, line.bbox):
                continue
            additions[pno].append(line)

    if not additions:
        return doc

    out = list(doc.blocks)
    used = {b.id for b in out}
    for pno in sorted(additions):
        for line in sorted(additions[pno], key=lambda ln: ln.bbox[1]):
            text = _norm_ws(line.mapped or line.text)
            pos = _insert_position(out, pno, line.bbox[3], ctx)
            chapter = 1
            for neighbour in (out[pos - 1] if pos > 0 else None, out[pos] if pos < len(out) else None):
                if neighbour is not None:
                    chapter = neighbour.chapter
                    break
            new_id = _unique_id(f"c{chapter:03d}-r{pno:04d}", used)
            block = Block(
                id=new_id,
                chapter=chapter,
                kind=_guess_kind(text),
                text=text,
                page=pno,
                level=0,
            )
            out.insert(pos, block)
            ctx.geom[new_id] = (pno, line.bbox, [line.index])
            ctx.report.expected_delta += len(_content(text))
            ctx.report.add(
                "restore_dropped", new_id, pno,
                f"restored {len(_content(text))} chars wrongly dropped as header/footer",
            )
            page_flat[pno] += _key(text)
            flat += _key(text)
    return _with_blocks(doc, out)


_CAPTION_SHAPE = re.compile(r"^\W*(?:[A-Za-z]{2,12}\.?\s+)?\d+(?:[.\-]\d+)+\s*[:.)]?")


def _guess_kind(text: str) -> str:
    return "caption" if _CAPTION_SHAPE.match(text or "") else "paragraph"


# --------------------------------------------------------------------------- #
# Recover source sentences missing from the extraction
# --------------------------------------------------------------------------- #

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9(\"“])|(?<=[。！？])")
_REFS_HEADING = re.compile(
    r"^\s*(?:references|bibliography|suggested readings?|further readings?|literature cited)\b",
    re.I,
)
_CITATION = re.compile(r"\b(?:19|20)\d\d[;:,]\s?\d|\bet al\b|\bdoi\b|\bpp?\.\s?\d+")


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_SPLIT.split(text or "") if s.strip()]


def _locate_sentence(lines: list[_Line], sentence: str):
    words = sentence.split()
    want = _key(sentence)
    for n in (8, 6, 4):
        if len(words) < n:
            continue
        needle = _key(" ".join(words[:n]))
        if len(needle) < 6:
            continue
        for i, line in enumerate(lines):
            have = _key(line.mapped or line.text)
            if needle not in have:
                continue
            rect = pymupdf.Rect(line.bbox)
            got = have
            j = i
            while len(got) < len(want) and j + 1 < len(lines):
                j += 1
                rect |= pymupdf.Rect(lines[j].bbox)
                got += _key(lines[j].mapped or lines[j].text)
            return rect
    return None


def _in_references(ctx: _Context, pno: int, rect) -> bool:
    for line in ctx.lines.get(pno, []):
        if not _REFS_HEADING.match(line.mapped or line.text):
            continue
        if line.bbox[1] < rect.y0 and (
            abs(line.bbox[0] - rect.x0) < 200 or line.bbox[2] <= rect.x0
        ):
            return True
    return False


def _host_block(blocks: list[Block], pno: int, rect, ctx: _Context) -> Block | None:
    candidates = []
    for b in blocks:
        if b.page != pno:
            continue
        geom = ctx.geom.get(b.id)
        if not geom:
            continue
        x0, _y0, x1, y1 = geom[1]
        if y1 <= rect.y0 + 3 and min(x1, rect.x1) - max(x0, rect.x0) > 10:
            candidates.append((y1, b))
    if candidates:
        return max(candidates, key=lambda item: item[0])[1]
    page_blocks = [b for b in blocks if b.page == pno]
    if page_blocks:
        return page_blocks[-1]
    prior = [b for b in blocks if (b.page or 0) < pno]
    if prior:
        return prior[-1]
    return blocks[0] if blocks else None


def _repair_missing_sentences(doc: Document, ctx: _Context) -> Document:
    if not ctx.lines:
        return doc
    body = ctx.body_font()
    hay = "".join(_key(b.text) for b in doc.blocks)
    out = list(doc.blocks)
    used = {b.id for b in out}
    added = False

    for pno in sorted(ctx.lines):
        lines = [
            ln for ln in ctx.lines[pno]
            if _is_body_line(ln, body) and not _header_band_noise(ctx, ln)
        ]
        if not lines:
            continue
        text = " ".join((ln.mapped or ln.text).strip() for ln in lines)
        for sentence in _sentences(text):
            key = _key(sentence)
            if len(key) < 30:
                continue
            if key[:40] in hay or key[-40:] in hay or key in hay:
                continue
            rect = _locate_sentence(lines, sentence)
            if rect is None:
                continue
            if _in_picture(ctx, pno, rect):
                continue
            if _in_references(ctx, pno, rect) or _CITATION.search(sentence):
                continue
            host = _host_block(out, pno, rect, ctx)
            if host is None:
                continue
            new_id = _unique_id(f"{host.id}-S", used)
            block = Block(
                id=new_id,
                chapter=host.chapter,
                kind="paragraph",
                text=_norm_ws(sentence),
                page=pno,
                level=0,
            )
            host_pos = next(i for i, b in enumerate(out) if b is host)
            out.insert(host_pos + 1, block)
            ctx.geom[new_id] = (pno, tuple(rect), [])
            hay += key
            added = True
            ctx.report.expected_delta += len(_content(sentence))
            ctx.report.add(
                "recover_sentence", new_id, pno,
                f"recovered source sentence missing from the extraction ({len(_content(sentence))} chars)",
            )
    return _with_blocks(doc, out) if added else doc


# --------------------------------------------------------------------------- #
# Body text misclassified as figure labels
# --------------------------------------------------------------------------- #

_CAPTION_LIKE = re.compile(
    r"^\W*(?:(?:fig(?:ure)?s?|table|box|chart|plate|map|diagram|flow\s*chart|exhibit|graph)\b"
    r"|\S{2,12}\s+\d+(?:[.\-]\d+)+)",
    re.I,
)
_SEP = " \u00b7 "


def _words(text: str) -> list[str]:
    return re.findall(r"[0-9a-z]+", (text or "").lower())


def _locate_part(lines: list[_Line], part: str) -> int | None:
    words = _words(part)
    if len(words) < 2:
        return None
    for i, line in enumerate(lines):
        have = _words(line.mapped or line.text)
        if not have:
            continue
        k = min(len(have), len(words))
        if k < 2 or words[:k] != have[:k]:
            continue
        got = len(have)
        j = i
        while got < len(words) and j + 1 < len(lines):
            nxt = _words(lines[j + 1].mapped or lines[j + 1].text)
            if nxt and words[got:got + len(nxt)] == nxt:
                j += 1
                got += len(nxt)
            else:
                break
        if got >= 0.8 * len(words):
            return i
    return None


def _repair_labels(doc: Document, ctx: _Context) -> Document:
    body = ctx.body_font()
    out: list[Block] = []
    for block in doc.blocks:
        if block.kind != "caption":
            out.append(block)
            continue
        geom = ctx.geom.get(block.id)
        if not geom:
            out.append(block)
            continue
        pno = geom[0]
        lines = ctx.lines.get(pno) or []
        parts = [p.strip() for p in block.text.split(_SEP)] if _SEP in block.text else [block.text]

        if len(parts) == 1:
            at = _locate_part(lines, block.text)
            role = _line_role(lines[at], body) if at is not None else None
            if role and not _CAPTION_LIKE.match(block.text):
                out.append(replace(block, kind="paragraph" if role == "text" else "heading", level=0))
                ctx.report.add("label_body", block.id, pno, f"restored {role} text misclassified as a figure label")
            else:
                out.append(block)
            continue

        rebuilt: list[Block] = []
        restored = 0
        for i, part in enumerate(parts):
            if not part:
                continue
            at = _locate_part(lines, part)
            role = _line_role(lines[at], body) if at is not None else None
            part_id = block.id if i == 0 else f"{block.id}-C{i}"
            if at is not None:
                ctx.geom[part_id] = (pno, tuple(lines[at].bbox), [at])
            if role and not _CAPTION_LIKE.match(part):
                rebuilt.append(
                    replace(block, id=part_id, text=part, kind="paragraph" if role == "text" else "heading", level=0)
                )
                restored += 1
            else:
                rebuilt.append(replace(block, id=part_id, text=part, kind="caption"))
        if restored == 0:
            out.append(block)
            continue
        out.extend(rebuilt)
        ctx.report.expected_delta -= len(parts) - 1  # the ' · ' separators become structure
        ctx.report.add(
            "label_body", block.id, pno,
            f"{restored} of {len(parts)} joined label parts are really body text",
        )
    return _with_blocks(doc, out)


# --------------------------------------------------------------------------- #
# Boxes and lists
# --------------------------------------------------------------------------- #

# U+00B7 is included on purpose: OCR text layers commonly render a drawn
# bullet as a middle dot.
_BULLETS = "•●▪■◦‣∙⦾⦿❑❖◆◇○➢✓✔➤·"
_BULLET_RE = re.compile(f"[{re.escape(_BULLETS)}]")


def _share_inside(ctx: _Context, geom, frame) -> float:
    pno, _bbox, idxs = geom
    lines = [ctx.lines[pno][i] for i in idxs] if idxs else []
    total = inside = 0
    for line in lines:
        n = len(_content(line.mapped or line.text))
        total += n
        if pymupdf.Rect(line.bbox) in frame + (-1, -1, 1, 1):
            inside += n
    if total == 0:
        return 1.0 if frame.contains(pymupdf.Rect(_bbox)) else 0.0
    return inside / total


def _cut_text(text: str, share: float) -> tuple[str, str]:
    k = int(round(len(text) * share))
    k = max(0, min(len(text), k))
    if 0 < k < len(text) and not text[k].isspace() and not text[k - 1].isspace():
        left = text.rfind(" ", 0, k)
        right = text.find(" ", k)
        options = [p for p in (left, right) if 0 < p < len(text)]
        if options:
            k = min(options, key=lambda p: abs(p - k))
    return text[:k].strip(), text[k:].strip()


def _levels_from_x(xs: list[float]) -> list[int]:
    if not xs:
        return []
    base = min(xs)
    return [1 + (0 if x - base < 4 else 1 if x - base < 18 else 2) for x in xs]


def _items_from_markers(block: Block, markers, ctx: _Context,
                        geom) -> tuple[str, list[tuple[str, int]]] | None:
    lead = block.text[: markers[0].start()].strip()
    items: list[str] = []
    for i, marker in enumerate(markers):
        end = markers[i + 1].start() if i + 1 < len(markers) else len(block.text)
        item = block.text[marker.end():end].strip()
        if item:
            items.append(item)
    if len(items) < 2:
        return None
    levels = [1] * len(items)
    if geom:
        pno, _bbox, idxs = geom
        lines = sorted((ctx.lines[pno][i] for i in idxs), key=lambda ln: ln.bbox[1])
        xs = [ln.bbox[0] for ln in lines if (ln.mapped or ln.text).lstrip()[:1] in _BULLETS]
        if len(xs) == len(items):
            levels = _levels_from_x(xs)
    rebuilt = " ".join(([lead] if lead else []) + items)
    assert _key(rebuilt) == _key(_BULLET_RE.sub("", block.text)), "list split lost text"
    return lead, list(zip(items, levels))


def _small_marks(ctx: _Context, geom) -> list[tuple[float, float]]:
    pno, bbox, _idxs = geom
    # Bullet marks are drawn just left of the text, so widen the horizontal reach.
    area = pymupdf.Rect(bbox) + (-30, -2, 4, 2)
    marks = set()
    for drawing in ctx.drawings(pno):
        rect = pymupdf.Rect(drawing["rect"])
        if not (1.5 < rect.width < 7 and 1.5 < rect.height < 7):
            continue
        if area.intersects(rect):
            marks.add((round(rect.x0, 1), round(rect.y0, 1)))
    return sorted(marks, key=lambda t: t[1])


def _items_from_marks(ctx: _Context, block: Block, geom,
                      marks: list[tuple[float, float]]) -> tuple[str, list[tuple[str, int]]] | None:
    pno, _bbox, idxs = geom
    lines = sorted(
        (ctx.lines[pno][i] for i in idxs), key=lambda ln: (ln.bbox[1], ln.bbox[0])
    ) if idxs else []
    ys = [y for _x, y in marks]
    items: list[str] = []
    xs: list[float] = []
    for k, y in enumerate(ys):
        end = ys[k + 1] if k + 1 < len(ys) else 1e9
        text = " ".join(
            (ln.mapped or ln.text).strip()
            for ln in lines
            if y - 3 <= ln.bbox[1] < end - 3
        ).strip()
        if text:
            items.append(text)
            xs.append(marks[k][0])
    if len(items) < 2:
        return None
    if _key(" ".join(items)) != _key(_BULLET_RE.sub("", block.text)):
        return None  # would lose text: leave the paragraph alone
    return "", list(zip(items, _levels_from_x(xs)))


def _repair_lists(doc: Document, ctx: _Context) -> Document:
    out: list[Block] = []
    for block in doc.blocks:
        if block.kind in ("code", "table", "heading", "caption"):
            out.append(block)
            continue
        geom = ctx.geom.get(block.id)
        markers = list(_BULLET_RE.finditer(block.text))
        parsed = None
        how = ""
        if len(markers) >= 2:
            parsed = _items_from_markers(block, markers, ctx, geom)
            how = "bullet glyphs"
        elif geom:
            marks = _small_marks(ctx, geom)
            if len(marks) >= 2:
                parsed = _items_from_marks(ctx, block, geom, marks)
                how = "drawn bullet marks"
        if not parsed:
            out.append(block)
            continue
        lead, items = parsed
        if lead:
            out.append(replace(block, text=lead))
        for i, (text, level) in enumerate(items):
            new_id = block.id if (not lead and i == 0) else f"{block.id}-L{i + 1}"
            out.append(replace(block, id=new_id, kind="list_item", text=text, level=level))
        removed = sum(len(_content(m.group())) for m in markers)
        ctx.report.expected_delta -= removed
        ctx.report.add(
            "list_split", block.id, block.page,
            f"split into {len(items)} list items ({how}), levels {[lv for _t, lv in items]}",
        )
    return _with_blocks(doc, out)


def _repair_pdf_boxes(doc: Document, ctx: _Context) -> Document:
    out = list(doc.blocks)
    handled: set[str] = set()
    for pno in sorted(ctx.page_size):
        frames = ctx.frames(pno)
        if not frames:
            continue
        page_blocks = [
            b for b in out
            if b.page == pno and b.id not in handled and b.id in ctx.geom
        ]
        for frame in frames:
            members = []
            for block in page_blocks:
                geom = ctx.geom[block.id]
                share = _share_inside(ctx, geom, frame)
                if share <= 0.0:
                    continue
                members.append((geom[1][1], block, share))
            if len(members) < 2:
                continue
            members.sort(key=lambda item: item[0])
            for rank, (_y, block, share) in enumerate(members):
                if block.id in handled:
                    continue
                pos = next(i for i, b in enumerate(out) if b.id == block.id)
                if share < 0.9:
                    inside, outside = _cut_text(block.text, share)
                    if not inside or not outside:
                        continue
                    geom = ctx.geom[block.id]
                    out[pos] = replace(
                        block, kind="box", level=0 if rank == 0 else 1, text=inside
                    )
                    outside_id = _unique_id(f"{block.id}-O", {b.id for b in out})
                    outside_block = replace(
                        block, id=outside_id, kind="paragraph", level=0, text=outside
                    )
                    out.insert(pos + 1, outside_block)
                    ctx.geom[outside_id] = (geom[0], geom[1], [])
                    handled.add(block.id)
                    assert _key(inside + outside) == _key(block.text), "box split lost text"
                    ctx.report.add(
                        "box_split", block.id, pno,
                        f"{share:.0%} of the block is inside the box frame; the rest kept as a paragraph",
                    )
                else:
                    level = 0 if rank == 0 else 1
                    out[pos] = replace(block, kind="box", level=level)
                    handled.add(block.id)
                    ctx.report.add(
                        "box", block.id, pno,
                        f"box {'title' if level == 0 else f'member of {len(members)}'}",
                    )
    return _with_blocks(doc, out)


# --------------------------------------------------------------------------- #
# EPUB boxes
# --------------------------------------------------------------------------- #

_BOX_CLASS = re.compile(
    r"(?:^|\s)(?:[a-z]?box\d*|box\w*|sidebar|aside|feature|callout|note|warning|tip|keypoint\w*)(?:\s|$)",
    re.I,
)


class _BoxParser(HTMLParser):
    """Collects the paragraph texts of every top-level box in one XHTML file."""

    _BLOCKS = {"p", "li", "h1", "h2", "h3", "h4", "h5", "h6", "figcaption", "div", "td", "dt", "dd"}

    def __init__(self) -> None:
        super().__init__()
        self.boxes: list[list[str]] = []
        self.stack: list[bool] = []
        self.current: list[str] | None = None
        self.paragraph: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = a.get("class") or ""
        is_box = (
            tag in ("div", "aside", "section")
            and bool(_BOX_CLASS.search(cls))
            and "image" not in cls.lower()
        ) or tag == "aside"
        self.stack.append(is_box and self.current is None)
        if is_box and self.current is None:
            self.current = []
        if self.current is not None and tag in self._BLOCKS:
            if self.paragraph is not None:
                self._close()
            self.paragraph = []

    def _close(self) -> None:
        text = re.sub(r"\s+", " ", "".join(self.paragraph or [])).strip()
        if text and self.current is not None:
            self.current.append(text)
        self.paragraph = None

    def handle_endtag(self, tag):
        if self.paragraph is not None and tag in self._BLOCKS:
            self._close()
        if self.stack and self.stack.pop():
            if self.paragraph is not None:
                self._close()
            if self.current:
                self.boxes.append(self.current)
            self.current = None

    def handle_data(self, data):
        if self.paragraph is not None:
            self.paragraph.append(data)


def _epub_box_groups(path: Path) -> list[list[str]]:
    groups: list[list[str]] = []
    with zipfile.ZipFile(path) as archive:
        for name in sorted(archive.namelist()):
            if not name.lower().endswith((".xhtml", ".html", ".htm")):
                continue
            parser = _BoxParser()
            parser.feed(archive.read(name).decode("utf-8", "replace"))
            groups.extend(parser.boxes)
    return groups


def _walk_box(blocks: list[Block], norms: list[str], body: str, k0: int):
    pos = len(norms[k0])
    members: list[str] = []
    i = k0 + 1
    while i < len(blocks) and pos < len(body) - 3:
        nb = norms[i]
        if not nb or blocks[i].kind == "caption":
            i += 1
            continue
        at = body.find(nb, pos)
        if at < 0 or at > pos + 60:
            break
        members.append(blocks[i].id)
        pos = at + len(nb)
        i += 1
    return members, i, pos >= len(body) - 3


def _repair_epub_boxes(doc: Document, ctx: _Context) -> Document:
    if ctx.source is None or not ctx.source.exists():
        return doc
    try:
        groups = _epub_box_groups(ctx.source)
    except (zipfile.BadZipFile, OSError):
        return doc
    if not groups:
        return doc
    blocks = list(doc.blocks)
    norms = [_key(b.text) for b in blocks]
    start = 0
    levels: dict[str, int] = {}
    titles: dict[str, int] = {}
    for paras in groups:
        body = "".join(_key(p) for p in paras)
        if len(body) < 20:
            continue
        best = None
        for k in list(range(start, len(blocks))) + list(range(0, start)):
            if len(norms[k]) < 4 or not body.startswith(norms[k]):
                continue
            if blocks[k].kind in ("caption", "table", "code"):
                continue
            members, nxt, full = _walk_box(blocks, norms, body, k)
            if full:
                best = (k, members, nxt)
                break
        if not best:
            continue
        k, members, nxt = best
        levels[blocks[k].id] = 0
        titles[blocks[k].id] = len(members)
        for member in members:
            levels[member] = 1
        start = nxt
    if not levels:
        return doc
    out = [
        replace(b, kind="box", level=levels[b.id]) if b.id in levels else b
        for b in blocks
    ]
    for title_id, count in titles.items():
        block = next(b for b in out if b.id == title_id)
        ctx.report.add("box", title_id, block.page, f"box title with {count} members")
    return _with_blocks(doc, out)


# --------------------------------------------------------------------------- #
# Text-only fixes: glued words, stray single-char lines, letter-spaced runs
# --------------------------------------------------------------------------- #

_PACK_DIR = Path(__file__).parent / "langpacks"
_FUNCTION_WORDS: dict[str, set[str]] = {}


def _function_words(lang: str) -> set[str]:
    code = checks.pack_code(lang)
    if code in _FUNCTION_WORDS:
        return _FUNCTION_WORDS[code]
    path = _PACK_DIR / f"{code}.yaml"
    if not path.exists():
        path = _PACK_DIR / "generic.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    words = {str(w).lower() for w in (data.get("function_words") or [])}
    _FUNCTION_WORDS[code] = words
    return words


# A run of function words longer than this is not a word that lost its spaces
# (the longest English ones are ~20 characters); capping also bounds the work.
MAX_SPLIT_TOKEN = 60


def _split_function_words(token: str, words: set[str]) -> list[str] | None:
    """Split *token* into function words, or ``None`` when that is not plausible.

    Iterative dynamic programming (no recursion, so a pathological token cannot
    exhaust the stack) with the fewest parts winning over longer splits.  Tokens
    longer than :data:`MAX_SPLIT_TOKEN` are never segmented: they are junk from
    a broken PDF/EPUB, not a glued phrase.
    """
    lowered = token.lower()
    if lowered in words or len(lowered) > MAX_SPLIT_TOKEN:
        return None
    ordered = sorted((word for word in words if word), key=len, reverse=True)
    if not ordered:
        return None
    # best[i] = shortest split of lowered[:i], or None when unreachable
    best: list[list[str] | None] = [None] * (len(lowered) + 1)
    best[0] = []
    for i in range(len(lowered)):
        parts = best[i]
        if parts is None:
            continue
        for word in ordered:
            if not lowered.startswith(word, i):
                continue
            end = i + len(word)
            candidate = parts + [word]
            if best[end] is None or len(candidate) < len(best[end]):
                best[end] = candidate
    result = best[len(lowered)]
    return result if result and len(result) >= 2 else None


def _doc_word_stats(blocks) -> tuple[Counter, Counter]:
    uni: Counter = Counter()
    bi: Counter = Counter()
    for b in blocks:
        ws = re.findall(r"[a-z]+", b.text.lower())
        uni.update(ws)
        bi.update(zip(ws, ws[1:]))
    return uni, bi


def _unglue(text: str, words: set[str], stats: tuple[Counter, Counter] | None = None) -> tuple[str, int]:
    """Split "andthe" -> "and the" ONLY with evidence from the same book: every adjacent pair of the split must
    occur as separate words at least twice elsewhere, and the joined form must be rarer than the split form.
    Real words made of function words ("within", "into", "cannot", "upon") are never split on shape alone
    (regression 2026-12-14: "within" became "with in" in the source text)."""
    changed = 0
    uni, bi = stats or (Counter(), Counter())

    def repl(match):
        nonlocal changed
        parts = _split_function_words(match.group(0), words)
        if not parts:
            return match.group(0)
        pairs = list(zip(parts, parts[1:]))
        support = min(bi.get(p, 0) for p in pairs)
        if support < 2 or uni.get(match.group(0).lower(), 0) >= support:
            return match.group(0)
        changed += 1
        out, pos = [], 0
        for part in parts:
            out.append(match.group(0)[pos:pos + len(part)])
            pos += len(part)
        return " ".join(out)

    return re.sub(r"[A-Za-z]{4,}", repl, text), changed


def _repair_text_fixes(doc: Document, lang: str, report: _Report) -> Document:
    words = _function_words(lang)
    if not words:  # unknown/mixed language: any pack's function words may be glued
        words = set()
        for pack in _PACK_DIR.glob("*.yaml"):
            words |= _function_words(pack.stem)
    blocks = list(doc.blocks)

    # 1. letter-spaced runs ("J A W A N" -> "JAWAN").  Only an all-capitals
    # heading can be display type with added letter spacing; in a paragraph the
    # same shape is a list of options or an abbreviation ("Choose A B C D.") and
    # must not be rewritten (finding 59).
    for i, block in enumerate(blocks):
        if block.kind != "heading":
            continue
        text = block.text
        if any(char.islower() for char in text):
            continue
        new, n = re.subn(
            r"\b(?:[A-Z] ){3,}[A-Z]\b", lambda m: m.group(0).replace(" ", ""), text
        )
        if n:
            blocks[i] = replace(block, text=new)
            report.add("unspace_heading", block.id, block.page, f"closed {n} letter-spaced run(s)")

    # 2. glued function words ("andthe" -> "and the"), only with evidence from this book
    stats = _doc_word_stats(blocks)
    for i, block in enumerate(blocks):
        new, n = _unglue(block.text, words, stats)
        if n:
            blocks[i] = replace(block, text=new)
            report.add("glued_words", block.id, block.page, f"separated {n} glued word(s)")

    # 3. stray single-character lines (drop caps / line numbers)
    i = 0
    while i < len(blocks):
        block = blocks[i]
        stripped = block.text.strip()
        if len(stripped) == 1 and stripped.isalnum():
            nxt = blocks[i + 1] if i + 1 < len(blocks) else None
            prev = blocks[i - 1] if i > 0 else None
            if nxt is not None and re.match(r"[a-z]", nxt.text) and nxt.chapter == block.chapter:
                blocks[i + 1] = replace(nxt, text=stripped + nxt.text)
                report.add("stray_char", nxt.id, nxt.page, f"joined stray character {stripped!r} to the next block")
                del blocks[i]
                continue
            if prev is not None and prev.text and not re.search(r"[.!?:;]\s*$", prev.text):
                blocks[i - 1] = replace(prev, text=prev.text.rstrip() + stripped)
                report.add(
                    "stray_char", prev.id, prev.page,
                    f"joined stray character {stripped!r} to the previous block",
                )
                del blocks[i]
                continue
        i += 1

    return _with_blocks(doc, blocks)


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def repair_text(doc: Document, source_path) -> tuple[Document, dict]:
    """Repair an extracted document and report every change.

    ``doc`` is a :class:`~translate_any_book.extraction.Document`;
    ``source_path`` is the original PDF/EPUB used for geometry (optional for
    text-only formats).  Returns ``(repaired_document, report)`` where report
    holds ``repairs`` (``{rule, block_id, page, detail}``), ``counts``,
    ``warnings`` and the declared ``content_delta``.

    The input document is not mutated.  Raises ``AssertionError`` if a repair
    would lose text without declaring it.
    """
    before = list(doc.blocks)
    report = _Report()
    source = Path(source_path) if source_path else None
    ctx = _Context(source, report)
    fmt = (doc.format or "").lower()
    suffix = source.suffix.lower() if source else ""

    kind = suffix.lstrip(".") if suffix in (".pdf", ".epub") else fmt
    try:
        if kind == "pdf" and source is not None and source.exists():
            ctx.load_pdf()
            ctx.pair(doc.blocks)
            doc = _repair_symbols(doc, ctx)
            doc = _repair_reading_order(doc, ctx)
            doc = _repair_dropped(doc, ctx)
            doc = _repair_missing_sentences(doc, ctx)
            doc = _repair_labels(doc, ctx)
            doc = _repair_pdf_boxes(doc, ctx)
            doc = _repair_lists(doc, ctx)
        elif kind == "epub" and source is not None and source.exists():
            doc = _repair_epub_boxes(doc, ctx)
            doc = _repair_lists(doc, ctx)
        else:
            doc = _repair_lists(doc, ctx)

        lang = checks.detect_language([b.text for b in doc.blocks])
        doc = _repair_text_fixes(doc, lang, report)
    finally:
        ctx.close()

    delta = _content_len(doc.blocks) - _content_len(before)
    if delta != report.expected_delta:
        raise AssertionError(
            f"text repair changed the content by {delta} characters but declared "
            f"{report.expected_delta}: a repair would silently drop or invent text"
        )
    return doc, report.result()
