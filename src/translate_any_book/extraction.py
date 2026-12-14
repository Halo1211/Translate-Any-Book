"""Extraction module for Translate Any Book (TAB).

Task D-1: read a document (PDF, EPUB, TXT, Markdown, HTML, DOCX) and split it
into a flat list of :class:`Block` objects grouped into chapters, without ever
dropping text silently.
"""

from __future__ import annotations

import hashlib
import io
import re
import statistics
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

import pymupdf as fitz  # PyMuPDF (the `fitz` module name is deprecated)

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


@dataclass
class Document:
    title: str
    source_path: str
    source_sha256: str
    format: str            # "pdf" | "epub" | "txt" | "md" | "html" | "docx"
    blocks: list[Block]
    warnings: list[str]    # e.g. pages with no text layer -> "page 7: no text layer (OCR needed)"
    chapters: list[str]    # chapter titles, index = chapter-1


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


def _check_zip_bomb(raw: bytes, max_bytes: int) -> None:
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        total = sum(info.file_size for info in zf.infolist())
    if total > max_bytes * 20:
        raise ValueError(
            f"zip bomb detected: uncompressed size {total} bytes exceeds "
            f"20x max_bytes ({max_bytes * 20})"
        )


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def extract(path: str | Path, *, max_bytes: int = 500_000_000) -> Document:
    p = Path(path).resolve()   # absolute: jobs are exported/checked later, possibly from another folder
    raw = p.read_bytes()
    if len(raw) > max_bytes:
        raise ValueError(f"file too large: {len(raw)} bytes (max {max_bytes})")

    sha = hashlib.sha256(raw).hexdigest()
    ext = p.suffix.lower()
    fmt = _EXT_FORMAT.get(ext)
    if fmt is None:
        raise ValueError(f"unsupported file extension: {ext or '(none)'}")

    if fmt in ("epub", "docx"):
        _check_zip_bomb(raw, max_bytes)

    if fmt == "pdf":
        return _extract_pdf(raw, p, sha)
    if fmt == "epub":
        return _extract_epub(p, sha)
    if fmt in ("txt", "md"):
        return _extract_txt_md(raw.decode("utf-8-sig", errors="replace"), p, fmt, sha)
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


def _extract_txt_md(text: str, path: Path, fmt: str, sha: str) -> Document:
    if fmt == "txt":   # plain text has no heading markup: chapter lines become chapter headings
        text = _TXT_CHAPTER.sub(lambda m: "# " + m.group(1).strip(), text.replace("\r\n", "\n"))
    items = _parse_md_items(text)
    builder, first_heading = _build_blocks_with_chapters(items)
    title = first_heading or path.stem
    return Document(
        title=title,
        source_path=str(path),
        source_sha256=sha,
        format=fmt,
        blocks=builder.blocks,
        warnings=[],
        chapters=builder.chapters,
    )


# --------------------------------------------------------------------------- #
# HTML
# --------------------------------------------------------------------------- #

_HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_IGNORE_TAGS = {"script", "style", "head", "title", "meta", "link", "base", "noscript"}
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
        cells = [_norm_inline(_split_nested_figures(cell)[0])
                 for cell in tr.find_all(["td", "th"])]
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


def _walk_html(builder: _Builder, node) -> None:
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
        if name in _HEADING_TAGS:
            flush()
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
            _walk_html(builder, child)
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


def _extract_epub(path: Path, sha: str) -> Document:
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

    builder = _Builder()
    for idref, _linear in book.spine:
        item = book.get_item_with_id(idref)
        if item is None:
            continue
        if isinstance(item, epub.EpubNav) or idref == "nav":
            continue
        if item.get_type() != ebooklib.ITEM_DOCUMENT:
            continue

        from bs4 import BeautifulSoup

        soup = BeautifulSoup(item.get_content(), "html.parser")
        h = soup.find(["h1", "h2"])
        if h is not None and h.get_text(strip=True):
            chap_title = _norm_inline(h.get_text(" ", strip=True))
        else:
            chap_title = nav_map.get(item.get_name()) or item.get_name()

        builder.new_chapter(chap_title)
        body = soup.find("body") or soup
        _walk_html(builder, body)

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
    )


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


def _extract_pdf(raw: bytes, path: Path, sha: str) -> Document:
    doc = fitz.open(stream=raw, filetype="pdf")
    try:
        warnings: list[str] = []
        total_pages = doc.page_count

        all_sizes: list[float] = []
        page_line_sets: list[set[str]] = []
        page_char_counts: list[int] = []
        # per page: list of (block_bbox, [ (line_bbox, [(text, size), ...]), ... ])
        pages_blocks: list[list[tuple]] = []
        page_widths: list[float] = []

        for pno in range(total_pages):
            page = doc.load_page(pno)
            page_widths.append(page.rect.width)
            d = page.get_text("dict")
            line_set: set[str] = set()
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
                        line_set.add(_norm_inline(line_text))
                    if spans_info:
                        lines_info.append((line.get("bbox"), spans_info))
                if lines_info:
                    blocks_info.append((block.get("bbox"), lines_info))
            page_line_sets.append(line_set)
            page_char_counts.append(char_count)
            pages_blocks.append(blocks_info)

        for pno in range(total_pages):
            if page_char_counts[pno] < 20:
                warnings.append(f"page {pno + 1}: no text layer (OCR needed)")

        median = statistics.median(all_sizes) if all_sizes else 0.0
        threshold = median * 1.25

        # repeated header/footer lines (>50% of pages, exact match)
        line_page_count: dict[str, int] = {}
        for line_set in page_line_sets:
            for lt in line_set:
                line_page_count[lt] = line_page_count.get(lt, 0) + 1
        repeated = {lt for lt, c in line_page_count.items()
                    if c >= 2 and c > total_pages / 2}

        removed_repeated: dict[str, int] = {}
        raw_blocks: list[dict] = []
        for pno in range(total_pages):
            for block_bbox, lines_info in pages_blocks[pno]:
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
                })

        for line, n in removed_repeated.items():
            warnings.append(f"repeated header/footer removed ({n}x): {line[:80]}")
        raw_blocks = _reading_order(raw_blocks)

        toc = doc.get_toc()
        level1_toc = [entry for entry in toc if entry[0] == 1]

        chapter_titles: list[str]
        chapter_of: list[int] = []

        if level1_toc:
            chapter_titles = [entry[1] for entry in level1_toc]
            toc_pages = [entry[2] for entry in level1_toc]
            for b in raw_blocks:
                ch = 1
                for i in range(len(toc_pages)):
                    if b["page"] >= toc_pages[i]:
                        ch = i + 1
                    else:
                        break
                chapter_of.append(ch)
        else:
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
                    ch = 1
                    for bd in boundaries[1:]:
                        if idx >= bd:
                            ch += 1
                        else:
                            break
                    chapter_of.append(ch)
            else:
                chapter_titles = [""]
                chapter_of = [1] * len(raw_blocks)

        if not chapter_titles:
            chapter_titles = [""]

        blocks: list[Block] = []
        counts: dict[int, int] = {}
        for idx, b in enumerate(raw_blocks):
            ch = chapter_of[idx]
            counts[ch] = counts.get(ch, 0) + 1
            blocks.append(
                Block(
                    id=f"c{ch:03d}-b{counts[ch]:04d}",
                    chapter=ch,
                    kind=b["kind"],
                    text=b["text"],
                    page=b["page"],
                    level=1 if b["kind"] == "heading" else 0,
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
        )
    finally:
        doc.close()


# --------------------------------------------------------------------------- #
# DOCX
# --------------------------------------------------------------------------- #

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _docx_para_style(p: ET.Element) -> str | None:
    pPr = p.find(f"{_W}pPr")
    if pPr is not None:
        pStyle = pPr.find(f"{_W}pStyle")
        if pStyle is not None:
            return pStyle.get(f"{_W}val")
    return None


def _docx_para_text(p: ET.Element) -> str:
    return "".join((t.text or "") for t in p.iter(f"{_W}t"))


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


def _docx_table_text(tbl: ET.Element) -> str:
    rows: list[str] = []
    for tr in tbl.findall(f"{_W}tr"):
        cells = [
            _norm_inline("".join((t.text or "") for t in tc.iter(f"{_W}t")))
            for tc in tr.findall(f"{_W}tc")
        ]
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


def _extract_docx(raw: bytes, path: Path, sha: str) -> Document:
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        data = zf.read("word/document.xml")

    root = ET.fromstring(data)
    body = root.find(f"{_W}body")
    items: list[tuple[str, str, int]] = []
    if body is not None:
        for child in body:
            if child.tag == f"{_W}p":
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
            elif child.tag == f"{_W}tbl":
                table_text = _docx_table_text(child)
                if table_text.strip():
                    items.append(("table", table_text, 0))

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
