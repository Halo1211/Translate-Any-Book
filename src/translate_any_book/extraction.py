"""Extraction module for Translate Any Book (TAB).

Task D-1: read a document (PDF, EPUB, TXT, Markdown, HTML, DOCX) and split it
into a flat list of :class:`Block` objects grouped into chapters, without ever
dropping text silently.
"""

from __future__ import annotations

import hashlib
import io
import posixpath
import re
import statistics
import urllib.parse
import zipfile
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path

import pymupdf as fitz  # PyMuPDF (the `fitz` module name is deprecated)

EXTRACTOR_VERSION = "1"

# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #


@dataclass
class Block:
    id: str          # stable: f"c{chapter:03d}-b{n:04d}" (n counts within chapter, from 1)
    chapter: int     # 1-based
    kind: str        # "heading" | "paragraph" | "list_item" | "table" | "caption" | "code"
    text: str        # original text, never altered except whitespace normalisation
    page: int | None  # 1-based PDF page, None for other formats
    level: int = 0   # heading level 1-6, list nesting level, else 0
    bbox: tuple[float, float, float, float] | None = None


@dataclass
class Document:
    title: str
    source_path: str
    source_sha256: str
    format: str            # "pdf" | "epub" | "txt" | "md" | "html" | "docx"
    blocks: list[Block]
    warnings: list[str]    # e.g. pages with no text layer -> "page 7: no text layer (OCR needed)"
    chapters: list[str]    # chapter titles, index = chapter-1
    table_repairs: dict[str, list[list[str]]] | None = None
    table_repair_reports: list[dict] | None = None
    table_repair_suspects: list[str] | None = None
    skipped_content: list[dict] | None = None
    superscript_count: int = 0
    extractor_version: str = EXTRACTOR_VERSION
    explicit_pdf_table_ids: list[str] | None = None


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

_EXT_FORMAT = {
    ".pdf": "pdf",
    ".epub": "epub",
    ".txt": "txt",
    ".md": "md",
    ".markdown": "md",
    ".html": "html",
    ".htm": "html",
    ".docx": "docx",
}

_HEADING_RE = re.compile(r"(#{1,6})\s+(.*)$")
_LIST_RE = re.compile(r"^(\s*)([-*+]|\d+\.)\s+(.*)$")
_SEP_CELL_RE = re.compile(r":?-+:?")


def _norm_inline(text: str) -> str:
    """Collapse all whitespace runs to a single space and strip."""
    return re.sub(r"\s+", " ", text).strip()


def _norm_code_block(text: str) -> str:
    lines = text.split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(line.rstrip() for line in lines)


class _Builder:
    """Accumulates blocks and chapter titles, assigning stable ids."""

    def __init__(self) -> None:
        self.blocks: list[Block] = []
        self.chapters: list[str] = []
        self.chapter = 0
        self.count = 0

    def new_chapter(self, title: str) -> None:
        self.chapter += 1
        self.chapters.append(title)
        self.count = 0

    def emit(self, kind: str, text: str, level: int = 0, page: int | None = None) -> None:
        if kind in ("code", "table"):
            text = text.strip()
        else:
            text = _norm_inline(text)
        if not text:
            return
        if self.chapter == 0:
            self.new_chapter("")
        self.count += 1
        self.blocks.append(
            Block(
                id=f"c{self.chapter:03d}-b{self.count:04d}",
                chapter=self.chapter,
                kind=kind,
                text=text,
                page=page,
                level=level,
            )
        )


def _build_blocks_with_chapters(items: list[tuple[str, str, int]]) -> tuple[_Builder, str | None]:
    """Turn parsed ``(kind, text, level)`` items into blocks, breaking chapters
    on level-1 headings (or level-2 when no level-1 headings exist)."""
    headings = [(text, level) for kind, text, level in items if kind == "heading"]
    if any(level == 1 for _, level in headings):
        chap_level = 1
    elif any(level == 2 for _, level in headings):
        chap_level = 2
    else:
        chap_level = None

    builder = _Builder()
    first_heading: str | None = None
    for kind, text, level in items:
        if kind == "heading":
            if first_heading is None:
                first_heading = _norm_inline(text)
            if chap_level is not None and level == chap_level and text.strip():
                builder.new_chapter(_norm_inline(text))
            builder.emit("heading", text, level=level)
        else:
            builder.emit(kind, text, level=level)
    if not builder.chapters:
        builder.chapters.append("")
    return builder, first_heading


# Archive expansion budgets.  ``max_bytes`` limits the *source* file; the
# declared uncompressed size is allowed to grow at most 20x, and never past
# these absolute ceilings (a default run previously allowed 10 GB).
_UNCOMPRESSED_TOTAL_LIMIT = 1_000_000_000      # 1 GB for the whole archive
_UNCOMPRESSED_ENTRY_LIMIT = 200_000_000        # 200 MB for a single member
_EXPANSION_ALLOWANCE = 20


def _check_zip_bomb(raw: bytes, max_bytes: int) -> None:
    """Reject an archive whose declared uncompressed size is unbounded.

    The declared sizes are read from the central directory, so nothing is
    decompressed here; the limits are checked before any member is handed to
    the EPUB/DOCX reader.
    """
    total_limit = min(max_bytes * _EXPANSION_ALLOWANCE, _UNCOMPRESSED_TOTAL_LIMIT)
    entry_limit = min(max_bytes * _EXPANSION_ALLOWANCE, _UNCOMPRESSED_ENTRY_LIMIT)
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        infos = zf.infolist()
    total = 0
    for info in infos:
        if info.file_size > entry_limit:
            raise ValueError(
                f"zip bomb detected: entry {info.filename!r} declares "
                f"{info.file_size} bytes (max {entry_limit} per entry)"
            )
        total += info.file_size
    if total > total_limit:
        raise ValueError(
            f"zip bomb detected: uncompressed size {total} bytes exceeds "
            f"the limit of {total_limit} bytes"
        )


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def extract(path: str | Path, *, max_bytes: int = 500_000_000,
            options: dict | None = None) -> Document:
    p = Path(path).resolve()   # absolute: jobs are exported/checked later, possibly from another folder
    try:
        size = p.stat().st_size
    except OSError as exc:
        raise ValueError(f"cannot read {p}: {exc}") from exc
    if size > max_bytes:
        raise ValueError(f"file too large: {size} bytes (max {max_bytes})")
    # Bounded read: never allocate more than the limit, even if the file grows.
    with p.open("rb") as handle:
        raw = handle.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError(f"file too large: more than {max_bytes} bytes (max {max_bytes})")

    sha = hashlib.sha256(raw).hexdigest()
    ext = p.suffix.lower()
    fmt = _EXT_FORMAT.get(ext)
    if fmt is None:
        raise ValueError(f"unsupported file extension: {ext or '(none)'}")

    if fmt in ("epub", "docx"):
        _check_zip_bomb(raw, max_bytes)

    if fmt == "pdf":
        return _extract_pdf(raw, p, sha, options or {})
    if fmt == "epub":
        return _extract_epub(p, sha, options or {})
    if fmt in ("txt", "md"):
        text, encoding = _decode_text(raw)
        return _extract_txt_md(text, p, fmt, sha, encoding)
    if fmt == "html":
        return _extract_html(raw, p, sha)
    if fmt == "docx":
        return _extract_docx(raw, p, sha)
    raise ValueError(f"unsupported file extension: {ext or '(none)'}")


# --------------------------------------------------------------------------- #
# TXT / Markdown
# --------------------------------------------------------------------------- #


def _split_pipes(line: str) -> list[str]:
    """Split on unescaped pipes; ``\\|`` is a literal pipe and ``\\\\`` a literal backslash."""
    cells: list[str] = []
    buf: list[str] = []
    escaped = False
    for ch in line:
        if escaped:
            if ch not in "|\\":
                buf.append("\\")
            buf.append(ch)
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch == "|":
            cells.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    if escaped:
        buf.append("\\")
    cells.append("".join(buf))
    return cells


def _escape_cell(cell: str) -> str:
    return cell.replace("\\", "\\\\").replace("|", "\\|")


def _join_cells(cells: list[str]) -> str:
    return " | ".join(_escape_cell(cell) for cell in cells)


def _split_table_row(line: str) -> list[str]:
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|") and not line.endswith("\\|"):
        line = line[:-1]
    return [_norm_inline(cell) for cell in _split_pipes(line)]


def _is_sep_cell(cell: str) -> bool:
    return bool(_SEP_CELL_RE.fullmatch(cell))


def _parse_md_items(text: str) -> list[tuple[str, str, int]]:
    lines = text.splitlines()
    items: list[tuple[str, str, int]] = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]

        m = _HEADING_RE.match(line)
        if m:
            title = m.group(2).strip()
            if title:
                items.append(("heading", title, len(m.group(1))))
            i += 1
            continue

        s = line.strip()
        if s.startswith("```") or s.startswith("~~~"):
            fence = s[:3]
            code_lines: list[str] = []
            i += 1
            while i < n:
                if lines[i].strip().startswith(fence):
                    i += 1
                    break
                code_lines.append(lines[i])
                i += 1
            while code_lines and not code_lines[0].strip():
                code_lines.pop(0)
            while code_lines and not code_lines[-1].strip():
                code_lines.pop()
            code_text = "\n".join(line.rstrip() for line in code_lines)
            if code_text.strip():
                items.append(("code", code_text, 0))
            continue

        if s.startswith("|"):
            table_lines: list[str] = []
            while i < n and lines[i].strip().startswith("|"):
                table_lines.append(lines[i])
                i += 1
            rows: list[str] = []
            for tl in table_lines:
                cells = _split_table_row(tl)
                if cells and not all(_is_sep_cell(cell) for cell in cells):
                    rows.append(_join_cells(cells))
            if rows:
                items.append(("table", "\n".join(rows), 0))
            continue

        m = _LIST_RE.match(line)
        if m:
            indent = len(m.group(1).expandtabs(4))
            content = m.group(3).strip()
            if content:
                items.append(("list_item", content, indent // 2 + 1))
            i += 1
            continue

        if s == "":
            i += 1
            continue

        # paragraph: accumulate until a blank line or the next special line
        para = [s]
        i += 1
        while i < n:
            nx = lines[i]
            ns = nx.strip()
            if ns == "" or _HEADING_RE.match(nx) or _LIST_RE.match(nx):
                break
            if ns.startswith("```") or ns.startswith("~~~") or ns.startswith("|"):
                break
            para.append(ns)
            i += 1
        items.append(("paragraph", " ".join(para), 0))

    return items


# a plain-text line on its own that starts a chapter ("Chapter 3", "BAB II", "Part One", "第三章", ...)
_TXT_CHAPTER = re.compile(
    r"(?im)(?:\A|(?<=\n\n))[ \t]*((?:chapter|bab|part|bagian|kapitel|cap[ií]tulo|chapitre|capitolo|hoofdstuk|"
    r"rozdzia[lł]|глава|chương)\b[^\n]{0,70}|第[^\n]{1,6}[章回][^\n]{0,40})[ \t]*(?=\n\s*\n|\Z)")


def _decode_text(raw: bytes) -> tuple[str, str | None]:
    """Decode a plain-text book without ever inserting replacement characters.

    A BOM wins.  Otherwise UTF-8 is tried strictly and, for the many older
    books in Western single-byte encodings, CP1252 (then Latin-1, which cannot
    fail) is used instead of ``errors="replace"``.  The fallback name is
    returned so the caller can warn the user.
    """
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig"), None
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16"), None
    try:
        return raw.decode("utf-8"), None
    except UnicodeDecodeError:
        pass
    for encoding in ("cp1252", "latin-1"):
        try:
            return raw.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    raise ValueError("text file could not be decoded as UTF-8, UTF-16, CP1252 or Latin-1")


def _extract_txt_md(text: str, path: Path, fmt: str, sha: str,
                    encoding: str | None = None) -> Document:
    if fmt == "txt":   # plain text has no heading markup: chapter lines become chapter headings
        text = _TXT_CHAPTER.sub(lambda m: "# " + m.group(1).strip(), text.replace("\r\n", "\n"))
    items = _parse_md_items(text)
    builder, first_heading = _build_blocks_with_chapters(items)
    title = first_heading or path.stem
    warnings = (
        [f"text file is not valid UTF-8; decoded as {encoding} - check special characters"]
        if encoding else []
    )
    return Document(
        title=title,
        source_path=str(path),
        source_sha256=sha,
        format=fmt,
        blocks=builder.blocks,
        warnings=warnings,
        chapters=builder.chapters,
    )


# --------------------------------------------------------------------------- #
# HTML
# --------------------------------------------------------------------------- #

_HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_IGNORE_TAGS = {"script", "style", "head", "title", "meta", "link", "base", "noscript"}
_BOX_CLASS = re.compile(r"^box(?:$|[-_a-z0-9])", re.I)
_CONTAINER_TAGS = {
    "html", "body", "div", "section", "article", "main", "header", "footer",
    "nav", "aside", "ul", "ol", "figure", "blockquote", "dl", "dt", "dd",
    "form", "fieldset",
}


def _list_depth(tag) -> int:
    depth = 0
    for parent in tag.parents:
        if getattr(parent, "name", None) in ("ul", "ol"):
            depth += 1
    return max(depth, 1)


def _emit_table(builder: _Builder, table) -> None:
    caption = table.find("caption")
    if caption is not None:
        builder.emit("caption", caption.get_text(" ", strip=True))
    rows: list[str] = []
    for tr in table.find_all("tr"):
        # a figure inside a cell is placed in that cell by the exporter; its caption is not cell text
        cells = []
        for cell in tr.find_all(["td", "th"]):
            import copy
            clone = copy.copy(cell)
            for figure in clone.find_all("figure"):
                figure.decompose()
            marker = "\u0000TAB_CELL_BREAK\u0000"
            for br in clone.find_all("br"):
                br.replace_with(marker)
            text = clone.get_text(" ", strip=True)
            text = re.sub(r"\s*" + re.escape(marker) + r"\s*", "<br>", text)
            cells.append(_norm_inline(text).replace(" <br> ", "<br>"))
        if cells:
            rows.append(_join_cells(cells))
    if rows:
        builder.emit("table", "\n".join(rows))


def _split_nested_figures(el) -> tuple[str, list[str]]:
    """Text of a <p>/<li> without the <figure>s nested inside it, plus those figures' captions in order.
    Publishers often put the figure INSIDE the list item (regression 2026-12-14, predecessor book: the caption
    'Fig. 3.4 ...' was glued onto the end of the bullet text)."""
    figs = el.find_all("figure")
    if not figs:
        return el.get_text(" ", strip=True), []
    import copy
    clone = copy.copy(el)
    captions = []
    for f in figs:
        cap = f.find("figcaption")
        t = (cap or f).get_text(" ", strip=True)
        if t:
            captions.append(t)
    for f in clone.find_all("figure"):
        f.decompose()
    return clone.get_text(" ", strip=True), captions


def _walk_html(builder: _Builder, node, *, in_box: bool = False) -> None:
    from bs4 import NavigableString

    buf: list[str] = []

    def flush() -> None:
        text = _norm_inline(" ".join(buf))
        buf.clear()
        if text:
            builder.emit("paragraph", text)

    for child in node.children:
        if isinstance(child, NavigableString):
            if str(child).strip():
                buf.append(str(child))
            continue
        if not hasattr(child, "name"):
            continue
        name = child.name
        if name in _IGNORE_TAGS:
            continue
        if name == "br":
            buf.append(" ")
            continue
        classes = child.get("class") or []
        if isinstance(classes, str):
            classes = classes.split()
        is_box = name == "aside" or (
            name in ("div", "section") and any(_BOX_CLASS.match(str(c)) for c in classes)
        )
        if is_box:
            flush()
            first = len(builder.blocks)
            _walk_html(builder, child, in_box=True)
            # Keep the source order/content, but preserve the marked container as
            # the same title/member structure used by the PDF box repair.
            box_blocks = builder.blocks[first:]
            title_index = next(
                (i for i, block in enumerate(box_blocks) if block.kind != "image"),
                None,
            )
            for i, block in enumerate(box_blocks):
                if block.kind == "image":
                    continue
                builder.blocks[first + i] = replace(
                    block,
                    kind="box",
                    level=0 if i == title_index else 1,
                )
            continue
        if name in _HEADING_TAGS:
            flush()
            if in_box:
                builder.emit("paragraph", child.get_text(" ", strip=True))
            else:
                builder.emit("heading", child.get_text(" ", strip=True), level=int(name[1]))
            continue
        if name in ("p", "li"):
            flush()
            text, captions = _split_nested_figures(child)
            if text:
                if name == "li":
                    builder.emit("list_item", text, level=_list_depth(child))
                else:
                    builder.emit("paragraph", text)
            for cap in captions:
                builder.emit("caption", cap)
            continue
        if name == "table":
            flush()
            _emit_table(builder, child)
            continue
        if name == "pre":
            flush()
            code = _norm_code_block(child.get_text())
            if code.strip():
                builder.emit("code", code)
            continue
        if name in ("figcaption", "caption"):
            flush()
            builder.emit("caption", child.get_text(" ", strip=True))
            continue
        if name in _CONTAINER_TAGS:
            flush()
            _walk_html(builder, child, in_box=in_box)
            continue
        # inline / unknown element: flatten its text into the current paragraph
        text = child.get_text(" ", strip=True)
        if text:
            buf.append(text)

    flush()


def _extract_html(raw: bytes, path: Path, sha: str) -> Document:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(raw, "html.parser")
    doc_title: str | None = None
    t = soup.find("title")
    if t is not None and t.get_text(strip=True):
        doc_title = _norm_inline(t.get_text(" ", strip=True))

    h = soup.find(["h1", "h2"])
    if h is not None and h.get_text(strip=True):
        chap_title = _norm_inline(h.get_text(" ", strip=True))
    else:
        chap_title = doc_title or path.stem

    builder = _Builder()
    builder.new_chapter(chap_title)
    body = soup.find("body") or soup
    _walk_html(builder, body)
    if not builder.chapters:
        builder.chapters.append("")

    return Document(
        title=doc_title or path.stem,
        source_path=str(path),
        source_sha256=sha,
        format="html",
        blocks=builder.blocks,
        warnings=[],
        chapters=builder.chapters,
    )


# --------------------------------------------------------------------------- #
# EPUB
# --------------------------------------------------------------------------- #


def _extract_epub(path: Path, sha: str, options: dict | None = None) -> Document:
    import ebooklib
    from ebooklib import epub

    book = epub.read_epub(str(path))

    nav_map: dict[str, str] = {}

    def collect_toc(toc) -> None:
        for link in toc:
            if link is None:
                continue
            if isinstance(link, (list, tuple)):
                collect_toc(link)
                continue
            if hasattr(link, "href"):
                href = link.href.split("#")[0]
                title = getattr(link, "title", None)
                if title:
                    nav_map[href] = title
                children = getattr(link, "children", None)
                if children:
                    collect_toc(children)

    collect_toc(getattr(book, "toc", []) or [])

    options = options or {}
    builder = _Builder()
    spine_paths = {
        posixpath.normpath(book.get_item_with_id(ref).get_name())
        for ref, _linear in book.spine
        if book.get_item_with_id(ref) is not None
        and book.get_item_with_id(ref).get_type() == ebooklib.ITEM_DOCUMENT
    }
    item_by_path: dict[str, object] = {}
    for candidate in book.get_items():
        name = posixpath.normpath(candidate.get_name())
        item_by_path[name] = candidate
    visited: set[str] = set()
    superscript_count = 0
    for idref, _linear in book.spine:
        item = book.get_item_with_id(idref)
        if item is None:
            continue
        if isinstance(item, epub.EpubNav) or idref == "nav":
            continue
        if item.get_type() != ebooklib.ITEM_DOCUMENT:
            continue

        from bs4 import BeautifulSoup

        source_name = posixpath.normpath(item.get_name())
        visited.add(source_name)
        soup = BeautifulSoup(item.get_content(), "html.parser")
        if options.get("preserve_superscripts", True):
            superscript_count += _mark_superscripts(soup)
        h = soup.find(["h1", "h2"])
        if h is not None and h.get_text(strip=True):
            chap_title = _norm_inline(h.get_text(" ", strip=True))
        else:
            chap_title = nav_map.get(item.get_name()) or item.get_name()

        builder.new_chapter(chap_title)
        body = soup.find("body") or soup
        _walk_html(builder, body)

        # Follow local linked descriptions that are deliberately outside the
        # reading spine (common for algorithm/figure long descriptions). All
        # attributes are inspected because some publishers put the link in a
        # data/class attribute rather than href. URLs outside this archive are
        # never fetched.
        if options.get("follow_epub_links", True):
            queue = [(source_name, soup)]
            while queue:
                owner_name, owner_soup = queue.pop(0)
                targets = _epub_linked_documents(owner_name, owner_soup, item_by_path)
                for target_name in targets:
                    if target_name in visited or target_name in spine_paths:
                        continue
                    visited.add(target_name)
                    target = item_by_path[target_name]
                    if target.get_type() != ebooklib.ITEM_DOCUMENT:
                        continue
                    child_soup = BeautifulSoup(target.get_content(), "html.parser")
                    if options.get("preserve_superscripts", True):
                        superscript_count += _mark_superscripts(child_soup)
                    child_body = child_soup.find("body") or child_soup
                    _walk_html(builder, child_body)
                    queue.append((target_name, child_soup))

    if not builder.chapters:
        builder.chapters.append("")

    titles = book.get_metadata("DC", "title")
    doc_title: str | None = None
    if titles:
        first = titles[0]
        doc_title = (first[0] if isinstance(first, tuple) else first) or None

    return Document(
        title=doc_title or path.stem,
        source_path=str(path),
        source_sha256=sha,
        format="epub",
        blocks=builder.blocks,
        warnings=[],
        chapters=builder.chapters,
        superscript_count=superscript_count,
    )


_SUPERSCRIPT = str.maketrans({
    "0": "⁰", "1": "¹", "2": "²", "3": "³", "4": "⁴",
    "5": "⁵", "6": "⁶", "7": "⁷", "8": "⁸", "9": "⁹",
    "+": "⁺", "-": "⁻", "−": "⁻", "=": "⁼", "(": "⁽", ")": "⁾",
    "a": "ᵃ", "b": "ᵇ", "c": "ᶜ", "d": "ᵈ", "e": "ᵉ", "f": "ᶠ",
    "g": "ᵍ", "h": "ʰ", "i": "ⁱ", "j": "ʲ", "k": "ᵏ", "l": "ˡ",
    "m": "ᵐ", "n": "ⁿ", "o": "ᵒ", "p": "ᵖ", "r": "ʳ", "s": "ˢ",
    "t": "ᵗ", "u": "ᵘ", "v": "ᵛ", "w": "ʷ", "x": "ˣ", "y": "ʸ",
    "z": "ᶻ", "A": "ᴬ", "B": "ᴮ", "D": "ᴰ", "E": "ᴱ", "G": "ᴳ",
    "H": "ᴴ", "I": "ᴵ", "J": "ᴶ", "K": "ᴷ", "L": "ᴸ", "M": "ᴹ",
    "N": "ᴺ", "O": "ᴼ", "P": "ᴾ", "R": "ᴿ", "T": "ᵀ", "U": "ᵁ",
    "V": "ⱽ", "W": "ᵂ",
})


def _mark_superscripts(soup) -> int:
    """Encode EPUB <sup> content with Unicode superscript glyphs.

    Unlike a positional side table, the marks then travel with the source
    block through chunking, translation, caching and all exporters.
    """
    count = 0
    for tag in soup.find_all("sup"):
        text = tag.get_text("", strip=False)
        if not text:
            continue
        count += sum(char != char.translate(_SUPERSCRIPT) for char in text) or 1
        tag.replace_with(text.translate(_SUPERSCRIPT))
    return count


def _epub_linked_documents(source_name: str, soup, item_by_path: dict[str, object]) -> list[str]:
    known = set(item_by_path)
    found: list[str] = []
    for tag in soup.find_all(True):
        for value in tag.attrs.values():
            values = value if isinstance(value, list) else [value]
            for raw in values:
                if not isinstance(raw, str):
                    continue
                for match in re.findall(r"""(?i)([^"'<> ]+\.x?html?(?:#[^"'<> ]*)?)""", raw):
                    parsed = urllib.parse.urlsplit(match)
                    if parsed.scheme or parsed.netloc:
                        continue
                    relative = urllib.parse.unquote(parsed.path)
                    if not relative:
                        continue
                    target = posixpath.normpath(posixpath.join(posixpath.dirname(source_name), relative))
                    if target not in known:
                        package_target = posixpath.normpath(relative).lstrip("/")
                        if package_target in known:
                            target = package_target
                        else:
                            suffix_matches = [
                                name for name in known
                                if name.endswith("/" + package_target)
                            ]
                            if len(suffix_matches) == 1:
                                target = suffix_matches[0]
                    if target not in known:
                        continue
                    if target not in found:
                        found.append(target)
    return found


# --------------------------------------------------------------------------- #
# PDF
# --------------------------------------------------------------------------- #


def _join_lines_dehyphen(lines: list[str]) -> str:
    if not lines:
        return ""
    result = lines[0].rstrip()
    for i in range(1, len(lines)):
        prev = lines[i - 1].rstrip()
        curr = lines[i].rstrip()
        if re.search(r"[a-z]-$", prev) and re.match(r"^[a-z]", curr):
            result = result[:-1] + curr
        else:
            result = result + " " + curr
    return result


_CAPTION_RE = re.compile(r"^(?:figure|fig\.|table|tab\.|gambar|tabel|chart|diagram)\s*[A-Z]?\d+(?:[.\-]\d+)*[.:)]?\s", re.I)

# A line repeated on most pages is only page furniture when it sits in the top
# or bottom margin band, at the same place on every page.  Repeated body text
# (a chorus, a refrain, a repeated table row) must survive.
HEADER_BAND = 0.15          # top share of the page height
FOOTER_BAND = 0.18          # bottom share of the page height
REPEAT_POSITION_TOLERANCE = 12.0   # pt of drift allowed between pages


def _is_margin_repeat(hits, page_heights, total_pages: int) -> bool:
    """True when *hits* (page, line bbox) are all in a page margin, at one place.

    ``hits`` are ``(page_no, (x0, y0, x1, y1))`` in page coordinates.
    """
    if total_pages < 2 or not hits:
        return False
    pages = {page for page, _bbox in hits}
    if len(pages) < 2 or len(pages) <= total_pages / 2:
        return False
    tops: list[float] = []
    lefts: list[float] = []
    for page, bbox in hits:
        height = page_heights.get(page) or 0.0
        if not height:
            return False
        x0, y0, _x1, y1 = (float(v) for v in bbox)
        in_header = y0 <= height * HEADER_BAND
        in_footer = y1 >= height * (1.0 - FOOTER_BAND)
        if not (in_header or in_footer):
            return False
        tops.append(y0)
        lefts.append(x0)
    return (max(tops) - min(tops) <= REPEAT_POSITION_TOLERANCE
            and max(lefts) - min(lefts) <= REPEAT_POSITION_TOLERANCE)


def _reading_order(blocks: list[dict]) -> list[dict]:
    """Column-aware reading order per page.

    Blocks spanning most of the page width are section separators; between separators, blocks in the
    left column (ending before the page middle) are read top-to-bottom first, then the right column.
    Single-column pages degrade to plain top-to-bottom order."""
    out: list[dict] = []
    pages: dict[int, list[dict]] = {}
    for b in blocks:
        pages.setdefault(b["page"], []).append(b)
    for pno in sorted(pages):
        pb = sorted(pages[pno], key=lambda b: (b["y"], b["x"]))
        width = pb[0].get("w") or 0
        mid = width / 2 if width else None

        def column(b):
            if not mid:
                return 0
            if b["x1"] <= mid + width * 0.05:
                return 0
            if b["x"] >= mid - width * 0.05:
                return 1
            return -1   # spans both columns

        band: list[dict] = []

        def flush():
            band.sort(key=lambda b: (column(b), b["y"], b["x"]))
            out.extend(band)
            band.clear()

        for b in pb:
            if column(b) == -1:
                flush()
                out.append(b)
            else:
                band.append(b)
        flush()
    return out


def _inside(box, area) -> bool:
    """True when the centre of *box* lies inside *area* (both x0, y0, x1, y1)."""
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    return area[0] <= cx <= area[2] and area[1] <= cy <= area[3]


def _pdf_table_cell_text(page, cell) -> tuple[str, bool, list[str]]:
    """Re-read one cell from its positioned spans, applying only known symbol fonts."""
    if not cell:
        return "", False, []
    try:
        import pymupdf
        from .text_repair import map_symbol_text

        data = page.get_text("dict", clip=pymupdf.Rect(cell))
    except Exception:  # noqa: BLE001 - text extraction remains available as a fallback
        return "", False, []
    lines: list[str] = []
    changed = False
    regular_numbers: list[str] = []
    for block in data.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            parts = []
            for span in line.get("spans", []):
                raw = str(span.get("text") or "")
                font = str(span.get("font") or "")
                mapped, _unknown = map_symbol_text(font, raw)
                if mapped != raw:
                    changed = True
                else:
                    regular_numbers.extend(re.findall(r"\d+(?:[.,]\d+)*", raw))
                parts.append(mapped)
            text = _norm_inline("".join(parts))
            if text:
                lines.append(text)
    return "\n".join(lines), changed, regular_numbers


def _pdf_tables(page, repair_symbols: bool = True) -> tuple[list[tuple], list[str]]:
    """Ruled tables on a PDF page as (bbox, rows text). A table is used only when every word inside its area is
    in its cells; otherwise its text stays ordinary paragraphs (nothing may be lost)."""
    out = []
    reports: list[str] = []
    try:
        found = page.find_tables().tables
    except Exception:  # noqa: BLE001 - table detection is a bonus, never a reason to fail extraction
        return out, reports
    for t in found:
        try:
            extracted = t.extract()
            rows = [[re.sub(r"\s*\n\s*", "<br>", str(c or "").strip()).replace("|", "\\|") for c in r]
                     for r in extracted]
            original_rows = [list(row) for row in rows]
            remapped_symbol = False
            if repair_symbols:
                for ri, row in enumerate(getattr(t, "rows", []) or []):
                    for ci, cell in enumerate(getattr(row, "cells", []) or []):
                        if ri >= len(rows) or ci >= len(rows[ri]) or not cell:
                            continue
                        candidate, changed, regular_numbers = _pdf_table_cell_text(page, cell)
                        if not changed or not candidate.strip():
                            continue
                        regular_digits = Counter("".join(regular_numbers))
                        candidate_digits = Counter(re.findall(r"\d", candidate))
                        if regular_digits - candidate_digits:
                            reports.append(f"table cell {ri + 1},{ci + 1}: retained extractor text; numeric evidence differed")
                            continue
                        rows[ri][ci] = re.sub(r"\s*\n\s*", "<br>", candidate.strip()).replace("|", "\\|")
                        remapped_symbol = True
                        reports.append(f"table cell {ri + 1},{ci + 1}: reapplied known symbol-font glyph mapping")
        except Exception as exc:  # noqa: BLE001
            reports.append(f"table text retained after cell re-read error: {type(exc).__name__}: {str(exc)[:120]}")
            continue
        rows = [r for r in rows if any(c.strip() for c in r)]
        width = max((len(r) for r in rows), default=0)
        rows = [r + [""] * (width - len(r)) for r in rows]
        keep = [c for c in range(width) if any(r[c].strip() for r in rows)]   # drop phantom empty columns
        rows = [[r[c] for c in keep] for r in rows]
        if not rows or max(len(r) for r in rows) < 1:
            continue
        text = "\n".join(" | ".join(r) for r in rows)
        bbox = tuple(t.bbox)
        inside = [w[4] for w in page.get_text("words") if _inside(w[:4], bbox)]
        evidence_text = (
            "\n".join(" | ".join(r) for r in original_rows) if remapped_symbol else text
        )
        cell_words = re.findall(r"[^\W_]+", evidence_text.lower())
        need = re.findall(r"[^\W_]+", " ".join(inside).lower())
        if Counter(need) - Counter(cell_words):
            continue
        out.append((bbox, text))
    return out, reports


def _spaced_pdf_tables(page, blocks_info, ruled_tables):
    """Recognize consecutive, uniformly spaced rows with explicit multi-space column separators."""
    rows = []
    for _block_bbox, lines in blocks_info:
        for bbox, spans in lines:
            text = "".join(part for part, _size in spans).strip()
            cells = re.split(r" {4,}", text)
            rows.append((bbox, cells))
    rows.sort(key=lambda row: (row[0][1], row[0][0]))

    tables = []
    group = []
    page_words = None
    for bbox, cells in [*rows, (None, [])]:
        if group and (len(cells) != len(group[-1][1]) or
                      abs(bbox[0] - group[-1][0][0]) > 2 or
                      not 8 <= bbox[1] - group[-1][0][1] <= 32 or
                      (len(group) > 1 and abs(
                          (bbox[1] - group[-1][0][1]) - (group[-1][0][1] - group[-2][0][1])
                      ) > 2)):
            if len(group) >= 3:
                bounds = fitz.Rect(group[0][0])
                for row_bbox, _ in group[1:]:
                    bounds |= fitz.Rect(row_bbox)
                overlaps_table = any(bounds.intersects(fitz.Rect(other)) for other, _ in ruled_tables)
                cuts_block = any(bounds.intersects(fitz.Rect(other)) and not _inside(other, tuple(bounds))
                                 for other, _ in blocks_info)
                if not overlaps_table and not cuts_block:
                    if page_words is None:
                        page_words = page.get_text("words")
                    tokens = r"[^\W_]+"
                    source = [word[4] for word in page_words if _inside(word[:4], tuple(bounds))]
                    represented = " ".join(cell for _, row in group for cell in row)
                    if Counter(re.findall(tokens, " ".join(source))) == Counter(re.findall(tokens, represented)):
                        text = "\n".join(" | ".join(cell.replace("|", "\\|") for cell in row) for _, row in group)
                        tables.append((tuple(bounds), text))
            group = []
        if len(cells) >= 3 and all(cells):
            group.append((bbox, cells))
    return tables


def _extract_pdf(raw: bytes, path: Path, sha: str, options: dict | None = None) -> Document:
    options = options or {}
    doc = fitz.open(stream=raw, filetype="pdf")
    try:
        warnings: list[str] = []
        total_pages = doc.page_count

        all_sizes: list[float] = []
        # per page: list of (block_bbox, [ (line_bbox, [(text, size), ...]), ... ])
        pages_blocks: list[list[tuple]] = []
        page_widths: list[float] = []
        page_heights: dict[int, float] = {}
        # repeated-line candidates: normalised text -> [(page_no, line bbox), ...]
        line_hits: dict[str, list[tuple[int, tuple]]] = {}
        page_tables: list[list[tuple]] = []      # per page: [(bbox, "a | b\nc | d"), ...]
        explicit_table_regions: set[tuple[int, tuple]] = set()
        table_reports: list[str] = []

        for pno in range(total_pages):
            page = doc.load_page(pno)
            page_widths.append(page.rect.width)
            page_heights[pno + 1] = page.rect.height
            d = page.get_text("dict")
            char_count = 0
            blocks_info: list[tuple] = []
            for block in d.get("blocks", []):
                if block.get("type") != 0:
                    continue
                lines_info: list[tuple] = []
                for line in block.get("lines", []):
                    spans_info: list[tuple[str, float]] = []
                    line_text = ""
                    for span in line.get("spans", []):
                        t = span.get("text", "")
                        if t.strip():
                            line_text += t
                            char_count += sum(1 for ch in t if not ch.isspace())
                            all_sizes.append(span.get("size", 0.0))
                            spans_info.append((t, span.get("size", 0.0)))
                    if line_text.strip():
                        key = _norm_inline(line_text)
                        line_hits.setdefault(key, []).append(
                            (pno + 1, tuple(line.get("bbox") or (0, 0, 0, 0)))
                        )
                    if spans_info:
                        lines_info.append((line.get("bbox"), spans_info))
                if lines_info:
                    blocks_info.append((block.get("bbox"), lines_info))
            # A short title or an intentionally blank page is valid. A large raster
            # with little searchable text is likely a scan, even with a page number.
            if char_count < 20 and any(
                fitz.Rect(image["bbox"]).get_area() >= page.rect.get_area() * 0.25
                for image in page.get_image_info()
            ):
                warnings.append(f"page {pno + 1}: no text layer (OCR needed)")
            pages_blocks.append(blocks_info)
            tables, table_report = _pdf_tables(
                page, repair_symbols=options.get("repair_pdf_table_symbols", True)
            )
            spaced_tables = _spaced_pdf_tables(page, blocks_info, tables)
            explicit_table_regions.update((pno, bbox) for bbox, _ in spaced_tables)
            tables.extend(spaced_tables)
            page_tables.append(tables)
            table_reports.extend(f"page {pno + 1}: {item}" for item in table_report)

        median = statistics.median(all_sizes) if all_sizes else 0.0
        threshold = median * 1.25

        # repeated header/footer lines: >50% of pages, in a margin band, in the
        # same place on every page (repeated body text stays).
        repeated = {
            text for text, hits in line_hits.items()
            if _is_margin_repeat(hits, page_heights, total_pages)
        }

        removed_repeated: dict[str, int] = {}
        raw_blocks: list[dict] = []
        for pno in range(total_pages):
            for t_bbox, t_text in page_tables[pno]:
                raw_blocks.append({"page": pno + 1, "y": t_bbox[1], "x": t_bbox[0], "x1": t_bbox[2],
                                   "w": page_widths[pno], "text": t_text, "kind": "table",
                                   "is_heading": False, "size": 0.0, "bbox": tuple(t_bbox),
                                   "explicit_table": (pno, tuple(t_bbox)) in explicit_table_regions})
            for block_bbox, lines_info in pages_blocks[pno]:
                if any(_inside(block_bbox, t_bbox) for t_bbox, _t in page_tables[pno]):
                    continue                     # this text is a table cell: it is in the table block
                is_heading = True
                max_size = 0.0
                for _line_bbox, spans_info in lines_info:
                    for _t, sz in spans_info:
                        if sz > max_size:
                            max_size = sz
                        if median and sz < threshold:
                            is_heading = False
                line_texts: list[str] = []
                for _line_bbox, spans_info in lines_info:
                    joined = "".join(t for t, _sz in spans_info)
                    if _norm_inline(joined) in repeated:
                        key = _norm_inline(joined)
                        removed_repeated[key] = removed_repeated.get(key, 0) + 1
                        continue
                    line_texts.append(joined)
                if not line_texts:
                    continue
                if is_heading:
                    text = _norm_inline(" ".join(line_texts))
                    kind = "heading"
                else:
                    text = _norm_inline(_join_lines_dehyphen(line_texts))
                    kind = "caption" if _CAPTION_RE.match(text) else "paragraph"
                raw_blocks.append({
                    "page": pno + 1,
                    "y": block_bbox[1],
                    "x": block_bbox[0],
                    "x1": block_bbox[2],
                    "w": page_widths[pno],
                    "text": text,
                    "kind": kind,
                    "is_heading": is_heading,
                    "size": max_size,
                    "bbox": tuple(block_bbox),
                })

        for line, n in removed_repeated.items():
            warnings.append(f"repeated header/footer removed ({n}x): {line[:80]}")
        raw_blocks = _reading_order(raw_blocks)

        toc = doc.get_toc()
        effective_level = 1
        level1_toc = [entry for entry in toc if entry[0] == 1]
        level2_toc = [entry for entry in toc if entry[0] == 2]
        if options.get("repair_pdf_chapters", True) and level1_toc and level2_toc:
            l1_pages = sorted(entry[2] for entry in level1_toc) + [total_pages + 1]
            if max((b - a for a, b in zip(l1_pages, l1_pages[1:])), default=0) > 0.4 * total_pages:
                effective_level = 2
        active_toc = [entry for entry in toc if entry[0] == effective_level]
        openers: list[tuple[int, int, str]] = []
        if options.get("repair_pdf_chapters", True) and total_pages >= 200 and len(level1_toc) <= 2:
            for pno in range(total_pages):
                spans = [sp for block in doc.load_page(pno).get_text("dict").get("blocks", [])
                         if block.get("type") == 0
                         for line in block.get("lines", []) for sp in line.get("spans", [])]
                number = None
                title_parts = []
                for span in spans:
                    text = str(span.get("text") or "").strip()
                    size = float(span.get("size") or 0)
                    if size >= 30 and re.fullmatch(r"\d{1,3}", text):
                        number = int(text)
                    elif 17 <= size < 40 and len(text) > 1 and not re.match(
                            r"^(?:PART\b|SECTION\b|\d+$)", text, re.I):
                        title_parts.append(text)
                title = _norm_inline(" ".join(title_parts))
                if number and title and (
                        not openers or number == openers[-1][1] + 1):
                    openers.append((pno + 1, number, title))
            if len(openers) >= 5:
                # One stray top-level bookmark is not a chapter map for a giant
                # book; the printed numbered openers are stronger evidence.
                active_toc = []

        chapter_titles: list[str]
        chapter_of: list[int] = []

        if active_toc:
            chapter_titles = [entry[1] for entry in active_toc]
            toc_pages = [entry[2] for entry in active_toc]
            for b in raw_blocks:
                ch = 1
                for i in range(len(toc_pages)):
                    if b["page"] >= toc_pages[i]:
                        ch = i + 1
                    else:
                        break
                chapter_of.append(ch)
        else:
            chapter_titles = []
            chapter_of = []
            if len(openers) >= 5:
                opener_titles = []
                for _page, num, title in openers:
                    clean_title = re.sub(r"^PART\s+[IVXL]+\s+", "", title, flags=re.I)
                    opener_titles.append(f"Chapter {num} {clean_title}")
                chapter_titles = ["Prelims"] + opener_titles
                boundaries = [0] + [item[0] for item in openers]
                for b in raw_blocks:
                    chapter_of.append(max(
                        1, sum(1 for boundary in boundaries[1:] if b["page"] >= boundary) + 1
                    ))
            if not chapter_titles:
                heading_blocks = [(idx, b) for idx, b in enumerate(raw_blocks) if b["is_heading"]]
                if heading_blocks:
                    max_size = max(b["size"] for _idx, b in heading_blocks)
                    start_indices = [idx for idx, b in heading_blocks if b["size"] == max_size]
                    if start_indices[0] == 0:
                        chapter_titles = [raw_blocks[i]["text"] for i in start_indices]
                        boundaries = start_indices
                    else:
                        chapter_titles = [""] + [raw_blocks[i]["text"] for i in start_indices]
                        boundaries = [0] + start_indices
                    for idx, _b in enumerate(raw_blocks):
                        chapter_of.append(1 + sum(1 for bd in boundaries[1:] if idx >= bd))
                else:
                    chapter_titles = [""]
                    chapter_of = [1] * len(raw_blocks)

        if not chapter_titles:
            chapter_titles = [""]

        skipped_content: list[dict] = []
        if options.get("repair_pdf_chapters", True):
            refs_heading = re.compile(
                r"^\s*(?:references|suggested readings?|further readings?|bibliography)\s*"
                r"(?:$|1\.\s)",
                re.I,
            )
            cite_like = re.compile(
                r"(?:\bet al\.?\b|\bdoi\b|\b(?:19|20)\d{2}\b|"
                r"^\s*(?:\[\d+\]|\d+[.)]\s)|\b\d{1,4}\s*[-–:]\s*\d{1,4}\b)",
                re.I,
            )
            active_chapter = None
            ref_page = None
            ref_bbox = None
            retained = []
            retained_chapters = []
            for b, chapter_no in zip(raw_blocks, chapter_of):
                if chapter_no != active_chapter:
                    active_chapter = chapter_no
                    ref_page = ref_bbox = None
                is_heading = bool(b.get("is_heading"))
                if is_heading and not refs_heading.match(b["text"]):
                    ref_page = ref_bbox = None
                is_refs = is_heading and bool(refs_heading.match(b["text"]))
                if is_refs:
                    ref_page = b["page"]
                    ref_bbox = b.get("bbox")
                in_refs = ref_page is not None
                text = b["text"]
                same_column = True
                if in_refs and b["page"] == ref_page and ref_bbox and b.get("bbox"):
                    heading_x = (ref_bbox[0] + ref_bbox[2]) / 2
                    block_x = (b["bbox"][0] + b["bbox"][2]) / 2
                    same_column = abs(heading_x - block_x) < b.get("w", 612) * 0.35
                citation_item = bool(cite_like.search(text))
                long_prose = len(re.findall(r"\b\w+\b", text)) >= 18 and re.search(r"[.!?]\s", text)
                should_skip = is_refs or (in_refs and same_column and citation_item and not long_prose)
                if should_skip:
                    skipped_content.append({
                        "text": text,
                        "page": b.get("page"),
                        "chapter": chapter_no,
                        "kind": b.get("kind"),
                        "reason": "bibliography/reference section",
                    })
                    continue
                retained.append(b)
                retained_chapters.append(chapter_no)
            if skipped_content:
                raw_blocks, chapter_of = retained, retained_chapters
                warnings.append(
                    f"intentionally skipped {len(skipped_content)} PDF bibliography/reference block(s); "
                    "full source text is retained in skipped_content"
                )
        warnings.extend(table_reports)

        blocks: list[Block] = []
        explicit_pdf_table_ids = []
        counts: dict[int, int] = {}
        for idx, b in enumerate(raw_blocks):
            ch = chapter_of[idx]
            counts[ch] = counts.get(ch, 0) + 1
            block_id = f"c{ch:03d}-b{counts[ch]:04d}"
            if b.get("explicit_table"):
                explicit_pdf_table_ids.append(block_id)
            blocks.append(
                Block(
                    id=block_id,
                    chapter=ch,
                    kind=b["kind"],
                    text=b["text"],
                    page=b["page"],
                    level=1 if b["kind"] == "heading" else 0,
                    bbox=b.get("bbox"),
                )
            )

        meta_title = doc.metadata.get("title") if doc.metadata else None
        return Document(
            title=meta_title or path.stem,
            source_path=str(path),
            source_sha256=sha,
            format="pdf",
            blocks=blocks,
            warnings=warnings,
            chapters=chapter_titles,
            skipped_content=skipped_content,
            explicit_pdf_table_ids=explicit_pdf_table_ids or None,
        )
    finally:
        doc.close()


# --------------------------------------------------------------------------- #
# DOCX
# --------------------------------------------------------------------------- #

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_M = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"

# Block-level containers whose children are read in document order.  Content
# controls (``w:sdt``) are extremely common in structured/generated files and
# used to be skipped silently.
_DOCX_CONTAINERS = ("sdt", "sdtContent", "customXml")
_DOCX_CONTAINER_TAGS = frozenset(f"{_W}{name}" for name in _DOCX_CONTAINERS)


def _docx_para_style(p: ET.Element) -> str | None:
    pPr = p.find(f"{_W}pPr")
    if pPr is not None:
        pStyle = pPr.find(f"{_W}pStyle")
        if pStyle is not None:
            return pStyle.get(f"{_W}val")
    return None


def _docx_run_text(element: ET.Element) -> str:
    """Text of a paragraph (or table cell) in document order.

    ``w:tab`` and ``w:br``/``w:cr`` become whitespace so ``foo<tab/>bar<br/>baz``
    does not turn into ``foobarbaz``, and OMML equation text (``m:t``) is kept.
    """
    parts: list[str] = []
    for node in element.iter():
        tag = node.tag
        if tag == f"{_W}t" or tag == f"{_M}t":
            parts.append(node.text or "")
        elif tag == f"{_W}tab":
            parts.append("\t")
        elif tag == f"{_W}br" or tag == f"{_W}cr":
            parts.append(" ")
    return "".join(parts)


def _docx_para_text(p: ET.Element) -> str:
    return _docx_run_text(p)


def _docx_is_list(p: ET.Element) -> bool:
    pPr = p.find(f"{_W}pPr")
    if pPr is not None:
        return pPr.find(f"{_W}numPr") is not None
    return False


def _docx_ilvl(p: ET.Element) -> int:
    pPr = p.find(f"{_W}pPr")
    if pPr is not None:
        numPr = pPr.find(f"{_W}numPr")
        if numPr is not None:
            ilvl = numPr.find(f"{_W}ilvl")
            if ilvl is not None:
                val = ilvl.get(f"{_W}val")
                if val is not None:
                    return int(val)
    return 0


def _docx_cell_text(tc: ET.Element) -> str:
    """Cell text: its paragraphs joined with a space, so they never glue together."""
    parts = [_docx_para_text(p) for p in tc.iter(f"{_W}p")]
    text = _norm_inline(" ".join(part for part in parts if part.strip()))
    if text:
        return text
    return _norm_inline(_docx_run_text(tc))


def _docx_table_text(tbl: ET.Element) -> str:
    rows: list[str] = []
    for tr in tbl.findall(f"{_W}tr"):
        cells = [_docx_cell_text(tc) for tc in tr.findall(f"{_W}tc")]
        if cells:
            rows.append(_join_cells(cells))
    return "\n".join(rows)


def _docx_core_title(raw: bytes) -> str | None:
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            if "docProps/core.xml" not in zf.namelist():
                return None
            data = zf.read("docProps/core.xml")
        root = ET.fromstring(data)
        for el in root.iter():
            if el.tag.endswith("}title") and el.text and el.text.strip():
                return _norm_inline(el.text)
    except Exception:
        return None
    return None


def _docx_body_items(container: ET.Element, items: list[tuple[str, str, int]]) -> None:
    """Collect body items in document order, descending into content controls."""
    for child in container:
        tag = child.tag
        if tag == f"{_W}p":
            text = _docx_para_text(child)
            if not text.strip():
                continue
            style = _docx_para_style(child)
            m = re.match(r"heading([1-6])", style or "", re.IGNORECASE)
            if m:
                items.append(("heading", text, int(m.group(1))))
            elif _docx_is_list(child):
                items.append(("list_item", text, _docx_ilvl(child) + 1))
            else:
                items.append(("paragraph", text, 0))
        elif tag == f"{_W}tbl":
            table_text = _docx_table_text(child)
            if table_text.strip():
                items.append(("table", table_text, 0))
        elif tag in _DOCX_CONTAINER_TAGS:
            _docx_body_items(child, items)


def _extract_docx(raw: bytes, path: Path, sha: str) -> Document:
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        data = zf.read("word/document.xml")

    root = ET.fromstring(data)
    body = root.find(f"{_W}body")
    items: list[tuple[str, str, int]] = []
    if body is not None:
        _docx_body_items(body, items)

    builder, first_heading = _build_blocks_with_chapters(items)
    title = _docx_core_title(raw) or first_heading or path.stem
    return Document(
        title=title,
        source_path=str(path),
        source_sha256=sha,
        format="docx",
        blocks=builder.blocks,
        warnings=[],
        chapters=builder.chapters,
    )
