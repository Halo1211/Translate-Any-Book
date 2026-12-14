"""Output-format exporters for Translate Any Book's neutral book dictionary.

The public entry point is :func:`export`.  A *book* is the neutral dictionary
described in ``TASK.md``::

    {
      "title": str, "language": "id", "source_language": "en",
      "status": "reviewed" | "draft_unverified",
      "source_sha256": str, "generator": "Translate Any Book 0.1.0a1",
      "chapters": [{"number": 1, "title": str,
                    "blocks": [{"id": ..., "kind": ..., "text": ...,
                                "source": ..., "level": ..., "page": ...,
                                "verified": bool, "image_path": ...}]}],
    }

Only the standard library, PyYAML, PyMuPDF and ebooklib are used.  DOCX files
are written by hand with :mod:`zipfile` and WordprocessingML XML.
"""

from __future__ import annotations

import base64
import html as _html
import io
import os
import re
import tempfile
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Iterable

import pymupdf
import yaml
from ebooklib import epub as _epub

FORMATS = ["obsidian", "markdown", "docx", "pdf", "epub", "html", "txt"]

DRAFT_NOTICE = "DRAFT - not fully verified. Compare with the source."
UNVERIFIED_MARKER = "[unverified]"

#: Characters that had to be replaced/removed while producing PDF output.
#: Populated by :func:`_pdf_safe_text` / :func:`_pdf_ascii_fallback`; documented
#: in ``X1_NOTES.md``.
PDF_REPLACEMENTS: list[tuple[str, str]] = []

_EXTENSIONS = {
    "obsidian": "",
    "markdown": ".md",
    "docx": ".docx",
    "pdf": ".pdf",
    "epub": ".epub",
    "html": ".html",
    "txt": ".txt",
}

_INVALID_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_WINDOWS = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

_IMAGE_CONTENT_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
    ".webp": "image/webp",
}


# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------


def _truncate_bytes(text: str, max_bytes: int) -> str:
    """Cut *text* so its UTF-8 encoding fits *max_bytes* (never split a character)."""
    if max_bytes <= 0:
        return ""
    data = text.encode("utf-8")
    if len(data) <= max_bytes:
        return text
    return data[:max_bytes].decode("utf-8", "ignore")


def _safe_name(name: object, max_len: int = 80, max_bytes: int = 200) -> str:
    """Return a filename-safe component (no separators, bounded in characters AND UTF-8 bytes)."""
    text = str(name or "").strip()
    text = _INVALID_FILENAME.sub("_", text)
    text = re.sub(r"\s+", " ", text)
    text = text.strip(" .")
    if not text:
        text = "untitled"
    if text.split(".")[0].upper() in _RESERVED_WINDOWS:
        text = "_" + text
    if len(text) > max_len:
        text = text[:max_len].rstrip(" .")
    text = _truncate_bytes(text, max_bytes).rstrip(" .")
    return text or "untitled"


def _compose_filename(prefix: str, name: object, ext: str, max_total: int = 80) -> str:
    prefix, ext = str(prefix), str(ext)
    room = max(1, max_total - len(prefix) - len(ext))
    # ext4/NTFS limit a path component to 255 bytes; emoji and other 4-byte characters overflow quickly
    # even when the character count looks short (finding 47).
    room_bytes = max(1, 240 - len(prefix.encode("utf-8")) - len(ext.encode("utf-8")))
    return f"{prefix}{_safe_name(name, room, room_bytes)}{ext}"


def _ensure_within(out_dir: Path, path: Path) -> Path:
    base = out_dir.resolve()
    resolved = path.resolve()
    if resolved != base and base not in resolved.parents:
        raise ValueError(f"refusing to write outside output directory: {path}")
    return resolved


def _atomic_write(out_dir: Path, path: Path, data: bytes | str) -> Path:
    """Write *data* to *path* atomically (temp file in the same directory)."""
    target = _ensure_within(out_dir, path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        data = data.encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=".tmp-", suffix=target.suffix)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return target


def _chapters(book: dict) -> list[dict]:
    chapters = book.get("chapters") or []
    return [chapter for chapter in chapters if isinstance(chapter, dict)]


def _blocks(chapter: dict) -> list[dict]:
    blocks = chapter.get("blocks") or []
    return [block for block in blocks if isinstance(block, dict)]


def _chapter_number(chapter: dict, index: int) -> int:
    try:
        return int(chapter.get("number", index + 1))
    except (TypeError, ValueError):
        return index + 1


def _chapter_title(chapter: dict, index: int) -> str:
    title = str(chapter.get("title") or "").strip()
    return title or f"Chapter {_chapter_number(chapter, index)}"


def _book_title(book: dict) -> str:
    return str(book.get("title") or "Untitled Book").strip() or "Untitled Book"


def _is_draft(book: dict) -> bool:
    return book.get("status") != "reviewed"


def _is_unverified(block: dict) -> bool:
    return block.get("verified") is False


def _kind(block: dict) -> str:
    return str(block.get("kind") or "paragraph")


def _text(block: dict) -> str:
    return str(block.get("text") or "")


def _source(block: dict) -> str:
    return str(block.get("source") or "")


def _level(block: dict) -> int:
    try:
        return max(1, min(6, int(block.get("level") or 2)))
    except (TypeError, ValueError):
        return 2


def _table_rows(text: str) -> list[str]:
    return [row for row in text.split("\n") if row.strip()]


def _split_escaped_row(row: str) -> list[str]:
    """Split on unescaped pipes; ``\\|`` is a literal pipe inside a cell (finding 46)."""
    cells: list[str] = []
    buf: list[str] = []
    escaped = False
    for ch in row:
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
    return [cell.strip() for cell in cells]


def _table_cells(row: str) -> list[str]:
    return _split_escaped_row(row)


def _list_level(block: dict) -> int:
    try:
        return max(1, min(9, int(block.get("level") or 1)))
    except (TypeError, ValueError):
        return 1


def _sniff_image_ext(data: bytes, fallback: str) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if data.startswith(b"BM"):
        return ".bmp"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return fallback if fallback in _IMAGE_CONTENT_TYPES else ".png"


def _image_info(block: dict, index: int) -> tuple[str, bytes, str] | None:
    """Return ``(filename, data, extension)`` for an image block, if usable."""
    raw_path = block.get("image_path")
    if not raw_path:
        return None
    path = Path(str(raw_path))
    try:
        if not path.is_file():
            return None
        data = path.read_bytes()
    except OSError:
        return None
    ext = _sniff_image_ext(data, path.suffix.lower())
    stem = _safe_name(block.get("id") or f"image{index + 1:04d}", 60)
    return f"{stem}{ext}", data, ext


def _image_meta(block: dict, index: int) -> tuple[str, Path, str] | None:
    """Like :func:`_image_info`, but without loading the image bytes into memory (DOCX streams them)."""
    raw_path = block.get("image_path")
    if not raw_path:
        return None
    path = Path(str(raw_path))
    try:
        if not path.is_file():
            return None
        with path.open("rb") as handle:
            head = handle.read(16)
    except OSError:
        return None
    ext = _sniff_image_ext(head, path.suffix.lower())
    stem = _safe_name(block.get("id") or f"image{index + 1:04d}", 60)
    return f"{stem}{ext}", path, ext


def _copy_asset(out_dir: Path, assets_dir: Path, block: dict, index: int) -> str | None:
    info = _image_info(block, index)
    if info is None:
        return None
    name, data, _ext = info
    _atomic_write(out_dir, assets_dir / name, data)
    return name


def _data_uri(block: dict, index: int) -> str | None:
    info = _image_info(block, index)
    if info is None:
        return None
    _name, data, ext = info
    mime = _IMAGE_CONTENT_TYPES.get(ext, "application/octet-stream")
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def _image_size(path: str) -> tuple[int, int]:
    try:
        pix = pymupdf.Pixmap(str(path))
        if pix.width and pix.height:
            return pix.width, pix.height
    except Exception:  # pragma: no cover - defensive, unusual image formats
        pass
    return 600, 400


# ---------------------------------------------------------------------------
# Markdown / Obsidian
# ---------------------------------------------------------------------------


def _md_pipe(text: str) -> str:
    return text.replace("|", "\\|")


def _render_table_rows(rows: list[list[str]], render_spans: bool) -> list[list[str]]:
    if render_spans:
        from .tables import render_colspan
        return render_colspan(rows)
    return rows


def _md_table(text: str, render_spans: bool = True) -> str:
    rows = [_table_cells(row) for row in _table_rows(text)]
    if not rows:
        return ""
    rows = _render_table_rows(rows, render_spans)
    width = max(1, max(len(row) for row in rows))
    header = rows[0] + [""] * (width - len(rows[0]))
    lines = ["| " + " | ".join(_md_pipe(cell) for cell in header) + " |"]
    lines.append("| " + " | ".join("---" for _ in range(width)) + " |")
    for row in rows[1:]:
        cells = row + [""] * (width - len(row))
        lines.append("| " + " | ".join(_md_pipe(cell) for cell in cells) + " |")
    return "\n".join(lines)


def _fence(code: str) -> str:
    """A fence strictly longer than any backtick run in *code* (finding 45)."""
    longest = max((len(m.group(0)) for m in re.finditer(r"`+", code or "")), default=0)
    return "`" * max(3, longest + 1)


def _md_block(
    block: dict, index: int, asset_prefix: str, bilingual: bool, wikilinks: bool = False,
    render_spans: bool = True,
) -> str:
    kind = _kind(block)
    text = _text(block)
    marker = f" {UNVERIFIED_MARKER}" if _is_unverified(block) else ""
    source = _source(block)

    if kind == "heading":
        main = f"{'#' * _level(block)} {text}{marker}"
    elif kind == "summary":
        points = text.splitlines()
        title = points[0] if points else "Summary"
        body = "\n".join(f"> {line}" for line in points[1:])
        main = f"> [!summary] {title}\n{body}".rstrip()
    elif kind == "list_item":
        main = f"{'  ' * (_list_level(block) - 1)}- {text}{marker}"
    elif kind == "table":
        main = _md_table(text, render_spans) or text
        if marker:
            main += f"\n\n{marker.strip()}"
    elif kind == "caption":
        main = f"*{text}*{marker}"
    elif kind == "code":
        fence = _fence(text)
        main = f"{fence}\n{text}\n{fence}"
        if marker:
            # A separate paragraph: appending to the closing fence would break it.
            main += f"\n\n{marker.strip()}"
    elif kind == "image":
        info = _image_info(block, index)
        if info and wikilinks:
            main = f"![[{asset_prefix}{info[0]}]]{marker}"
        elif info:
            main = f"![]({asset_prefix}{info[0]}){marker}"
        else:
            main = f"*[image: {text or 'missing'}]*{marker}"
        if block.get("figure_text"):
            from .ocr_quality import render_figure_text
            picture_text = render_figure_text(block["figure_text"])
            if picture_text:
                main += "\n\n" + picture_text
    elif kind == "box":
        if int(block.get("level") or 0) == 0:
            main = f"> [!note] {text}{marker}"
        else:
            main = "\n".join(f"> {line}" for line in (text + marker).split("\n"))
    else:
        main = f"{text}{marker}"

    if bilingual and kind != "heading" and source:
        quoted = "\n".join(f"> *{line}*" for line in source.split("\n"))
        main = f"{main}\n\n{quoted}"
    return main


def _md_chapter(chapter: dict, index: int, asset_prefix: str, bilingual: bool,
                render_spans: bool = True) -> str:
    parts = [f"## {_chapter_title(chapter, index)}", ""]
    blocks = _blocks(chapter)
    block_index = 0
    while block_index < len(blocks):
        block = blocks[block_index]
        if _kind(block) == "box":
            level = int(block.get("level") or 0)
            if level == 0:
                end = block_index + 1
                while (end < len(blocks) and _kind(blocks[end]) == "box"
                       and int(blocks[end].get("level") or 0) > 0):
                    end += 1
                parts.append(_md_box_group(blocks[block_index:end], bilingual))
                block_index = end
                parts.append("")
                continue
        parts.append(_md_block(block, block_index, asset_prefix, bilingual, render_spans=render_spans))
        parts.append("")
        block_index += 1
    return "\n".join(parts)


def _md_box_group(blocks: list[dict], bilingual: bool) -> str:
    """Keep box title, members and bilingual source inside one Markdown callout."""
    if not blocks:
        return ""
    def quote(text: str) -> list[str]:
        return ["> " + line for line in (text or "").split("\n")]

    title = blocks[0]
    marker = f" {UNVERIFIED_MARKER}" if _is_unverified(title) else ""
    title_lines = _text(title).split("\n")
    lines = [f"> [!note] {title_lines[0]}{marker}"]
    lines.extend("> " + line for line in title_lines[1:])
    if bilingual and _source(title):
        lines.extend("> *" + line + "*" for line in _source(title).split("\n"))
    for member in blocks[1:]:
        member_marker = f" {UNVERIFIED_MARKER}" if _is_unverified(member) else ""
        lines.extend(quote(_text(member) + member_marker))
        if bilingual and _source(member):
            lines.extend("> *" + line + "*" for line in _source(member).split("\n"))
    return "\n".join(lines)


def _markdown_document(book: dict, chapters: list[dict], asset_prefix: str, bilingual: bool,
                       render_spans: bool = True) -> str:
    parts: list[str] = []
    if _is_draft(book):
        parts += [f"> **{DRAFT_NOTICE}**", ""]
    for index, chapter in enumerate(chapters):
        parts.append(_md_chapter(chapter, index, asset_prefix, bilingual, render_spans))
    return "\n".join(parts).rstrip() + "\n"


def _yaml_front_matter(meta: dict) -> str:
    body = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True).strip()
    return f"---\n{body}\n---\n"


def _note_name(chapter: dict, index: int) -> str:
    number = _chapter_number(chapter, index)
    # Characters that would break an Obsidian [[wikilink]].
    title = re.sub(r"[\[\]|#^]", "-", _chapter_title(chapter, index))
    return _compose_filename("", f"{number:02d} - {title}", "", 80)


def _obsidian_note(book: dict, chapter: dict, index: int, asset_prefix: str, bilingual: bool,
                   render_spans: bool = True) -> str:
    meta = {
        "title": _book_title(book),
        "language": book.get("language") or "id",
        "status": book.get("status") or "reviewed",
        "source_sha256": book.get("source_sha256") or "",
        "chapter": _chapter_number(chapter, index),
    }
    parts = [_yaml_front_matter(meta), f"# {_chapter_title(chapter, index)}", ""]
    if _is_draft(book):
        parts += [f"> **{DRAFT_NOTICE}**", ""]
    blocks = _blocks(chapter)
    block_index = 0
    while block_index < len(blocks):
        block = blocks[block_index]
        if _kind(block) == "box" and int(block.get("level") or 0) == 0:
            end = block_index + 1
            while (end < len(blocks) and _kind(blocks[end]) == "box"
                   and int(blocks[end].get("level") or 0) > 0):
                end += 1
            parts.append(_md_box_group(blocks[block_index:end], bilingual))
            block_index = end
        else:
            parts.append(_md_block(block, block_index, asset_prefix, bilingual, wikilinks=True,
                                   render_spans=render_spans))
            block_index += 1
        parts.append("")
    return "\n".join(parts).rstrip() + "\n"


def _export_obsidian(
    book: dict, out_dir: Path, chapters: list[dict], split: str, bilingual: bool,
    render_spans: bool = True,
) -> list[Path]:
    written: list[Path] = []
    # Obsidian output is always a single vault folder, whatever the split mode:
    # one index, one note per chapter, and a shared assets folder.
    grouped = list(enumerate(chapters))
    groups: list[tuple[dict | None, list[tuple[int, dict]]]] = [(None, grouped)]

    for chapter, grouped in groups:
        if chapter is None:
            folder_name = _safe_name(_book_title(book), 80)
            heading = _book_title(book)
            chapter_meta = None
        else:  # pragma: no cover - kept for symmetry with future grouping modes
            index = grouped[0][0]
            folder_name = _compose_filename(
                "", f"{_chapter_number(chapter, index):03d} - {_chapter_title(chapter, index)}", "", 80
            )
            heading = _chapter_title(chapter, index)
            chapter_meta = _chapter_number(chapter, index)
        folder = out_dir / folder_name
        assets = folder / "assets"

        note_names: list[tuple[dict, int, str]] = [
            (item, item_index, _note_name(item, item_index)) for item_index, item in grouped
        ]

        meta = {
            "title": _book_title(book),
            "language": book.get("language") or "id",
            "status": book.get("status") or "reviewed",
            "source_sha256": book.get("source_sha256") or "",
            "chapter": chapter_meta,
        }
        index_lines = [_yaml_front_matter(meta), f"# {heading}", ""]
        if _is_draft(book):
            index_lines += [f"> **{DRAFT_NOTICE}**", ""]
        for _item, _idx, note_name in note_names:
            index_lines.append(f"- [[{note_name}]]")
        index_path = folder / "00 - Index.md"
        written.append(_atomic_write(out_dir, index_path, "\n".join(index_lines).rstrip() + "\n"))

        for item, item_index, note_name in note_names:
            note_path = folder / f"{note_name}.md"
            written.append(
                _atomic_write(
                    out_dir,
                    note_path,
                    _obsidian_note(book, item, item_index, "assets/", bilingual, render_spans),
                )
            )
            for block_index, block in enumerate(_blocks(item)):
                if _kind(block) == "image":
                    # Images are supporting files (like Markdown's assets/):
                    # they are written, but only the notes are returned.
                    _copy_asset(out_dir, assets, block, block_index)
    return written


# ---------------------------------------------------------------------------
# HTML (shared by the HTML and PDF exporters)
# ---------------------------------------------------------------------------


CSS = """
body { font-family: "Segoe UI", Arial, sans-serif; color: #222; line-height: 1.55; margin: 0; }
h1, h2, h3, h4, h5, h6 { color: #111; line-height: 1.2; margin: 1.2em 0 .5em; }
h1 { font-size: 1.8em; } h2 { font-size: 1.5em; } h3 { font-size: 1.25em; }
p { margin: .5em 0; }
.draft-notice { background: #fff4ce; border: 1px solid #d39e00; padding: .6em 1em;
                margin: 0 0 1em; font-weight: 600; font-family: Courier, monospace; }
.unverified { color: #b00020; font-size: .8em; font-style: italic; white-space: nowrap;
              font-family: Courier, monospace; }
.source { color: #666; font-style: italic; border-left: 3px solid #ccc;
          margin: .25em 0 .8em; padding-left: .7em; }
table { border-collapse: collapse; width: 100%; margin: .6em 0; }
th, td { border: 1px solid #999; padding: .3em .5em; text-align: left; vertical-align: top; }
th { background: #eee; }
.caption { color: #555; font-style: italic; }
img { max-width: 100%; height: auto; }
pre { background: #f5f5f5; border: 1px solid #ddd; padding: .6em; white-space: pre-wrap; }
code { font-family: Consolas, monospace; }
blockquote { margin: .5em 0; padding-left: .8em; border-left: 3px solid #ccc; color: #555; }
aside.box { border: 1px solid #7890a8; background: #f1f5f9; padding: .65em .9em;
            margin: .8em 0; break-inside: avoid; }
.box-title { font-weight: 700; margin-top: 0; }
.box-member:last-child { margin-bottom: 0; }
""".strip()


_XML_ILLEGAL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def _esc(value: object) -> str:
    return _html.escape(_XML_ILLEGAL.sub(" ", str(value)))


def _html_table(text: str, render_spans: bool = True) -> str:
    rows = [_table_cells(row) for row in _table_rows(text)]
    if not rows:
        return ""
    rows = _render_table_rows(rows, render_spans)
    width = max(1, max(len(row) for row in rows))
    header = rows[0] + [""] * (width - len(rows[0]))
    parts = ["<table>", "<thead><tr>"]
    parts += [f"<th>{_html_cell(cell)}</th>" for cell in header]
    parts.append("</tr></thead><tbody>")
    for row in rows[1:]:
        cells = row + [""] * (width - len(row))
        parts.append("<tr>" + "".join(f"<td>{_html_cell(cell)}</td>" for cell in cells) + "</tr>")
    parts.append("</tbody></table>")
    return "".join(parts)


def _html_cell(value: object) -> str:
    """Render the portable intra-cell <br> marker as an HTML break, not literal escaped text."""
    return "<br>".join(_esc(part) for part in str(value).split("<br>"))


def _html_list_inner(block: dict, index: int, image_src, bilingual: bool) -> str:
    marker = (
        f' <small class="unverified">{_esc(UNVERIFIED_MARKER)}</small>'
        if _is_unverified(block)
        else ""
    )
    inner = f"{_esc(_text(block))}{marker}"
    source = _source(block)
    if bilingual and source:
        inner += f'<blockquote class="source"><em>{_esc(source)}</em></blockquote>'
    return inner


def _html_block(block: dict, index: int, image_src, bilingual: bool, render_spans: bool = True) -> str:
    kind = _kind(block)
    text = _text(block)
    marker = (
        f' <small class="unverified">{_esc(UNVERIFIED_MARKER)}</small>'
        if _is_unverified(block)
        else ""
    )
    source = _source(block)

    if kind == "heading":
        level = _level(block)
        main = f"<h{level}>{_esc(text)}{marker}</h{level}>"
    elif kind == "list_item":
        return f"<li>{_html_list_inner(block, index, image_src, bilingual)}</li>"
    elif kind == "table":
        main = _html_table(text, render_spans) + marker
    elif kind == "caption":
        main = f'<p class="caption">{_esc(text)}{marker}</p>'
    elif kind == "code":
        main = f"<pre><code>{_esc(text)}</code></pre>{marker}"
    elif kind == "image":
        src = image_src(block, index)
        if src:
            main = f'<figure><img src="{src}" alt="{_esc(text or "image")}"/>{marker}</figure>'
        else:
            main = f'<p class="caption">[image: {_esc(text or "missing")}]{marker}</p>'
    elif kind == "box":
        main = f"<p>{_esc(text)}{marker}</p>"
    else:
        main = f"<p>{_esc(text)}{marker}</p>"

    if bilingual and kind != "heading" and source:
        main += f'<blockquote class="source"><em>{_esc(source)}</em></blockquote>'
    return main


def _render_list_tree(items: list[tuple[int, str]]) -> str:
    """Render (level, inner HTML) list items with real nested <ul> containers (finding 44)."""
    roots: list[dict] = []
    stack: list[tuple[int, dict]] = []
    for level, inner in items:
        node = {"inner": inner, "children": []}
        while stack and stack[-1][0] >= level:
            stack.pop()
        if stack:
            stack[-1][1]["children"].append(node)
        else:
            roots.append(node)
        stack.append((level, node))

    def render(nodes: list[dict]) -> str:
        parts = ["<ul>"]
        for node in nodes:
            children = render(node["children"]) if node["children"] else ""
            parts.append(f"<li>{node['inner']}{children}</li>")
        parts.append("</ul>")
        return "".join(parts)

    return render(roots)


def _html_blocks(blocks: Iterable[dict], image_src, bilingual: bool, render_spans: bool = True) -> str:
    parts: list[str] = []
    pending: list[tuple[int, str]] = []

    def flush() -> None:
        if pending:
            parts.append(_render_list_tree(pending))
            pending.clear()

    all_blocks = list(blocks)
    index = 0
    while index < len(all_blocks):
        block = all_blocks[index]
        if _kind(block) == "box":
            flush()
            level = int(block.get("level") or 0)
            if level == 0:
                members = []
                end = index + 1
                while (end < len(all_blocks) and _kind(all_blocks[end]) == "box"
                       and int(all_blocks[end].get("level") or 0) > 0):
                    members.append((end, all_blocks[end]))
                    end += 1
                parts.append(_html_box(block, members, image_src, bilingual, render_spans))
                index = end
                continue
            parts.append(_html_box(None, [(index, block)], image_src, bilingual, render_spans))
            index += 1
            continue
        if _kind(block) == "list_item":
            pending.append((_list_level(block), _html_list_inner(block, index, image_src, bilingual)))
        else:
            flush()
            parts.append(_html_block(block, index, image_src, bilingual, render_spans))
        index += 1
    flush()
    return "\n".join(parts)


def _html_box(title: dict | None, members: list[tuple[int, dict]], image_src, bilingual: bool,
              render_spans: bool = True) -> str:
    """Render a title and its level-1 members as one visible HTML/EPUB/PDF box."""
    parts = ['<aside class="box">']
    if title is not None:
        title_text = _esc(_text(title))
        marker = (
            f' <small class="unverified">{_esc(UNVERIFIED_MARKER)}</small>'
            if _is_unverified(title) else ""
        )
        parts.append(f'<p class="box-title"><strong>{title_text}{marker}</strong></p>')
        source = _source(title)
        if bilingual and source:
            parts.append(f'<blockquote class="source"><em>{_esc(source)}</em></blockquote>')
    for index, member in members:
        parts.append(
            f'<div class="box-member">{_html_block(member, index, image_src, bilingual, render_spans)}</div>'
        )
    parts.append("</aside>")
    return "".join(parts)


def _html_document(book: dict, chapters: list[dict], image_src, bilingual: bool,
                   render_spans: bool = True) -> str:
    body: list[str] = []
    if _is_draft(book):
        body.append(f'<div class="draft-notice">{_esc(DRAFT_NOTICE)}</div>')
    for index, chapter in enumerate(chapters):
        body.append(f"<h1>{_esc(_chapter_title(chapter, index))}</h1>")
        body.append(_html_blocks(_blocks(chapter), image_src, bilingual, render_spans))
    return (
        "<!DOCTYPE html>\n"
        f'<html lang="{_esc(book.get("language") or "id")}">\n'
        "<head>\n<meta charset=\"utf-8\"/>\n"
        f"<title>{_esc(_book_title(book))}</title>\n"
        f"<style>{CSS}</style>\n</head>\n<body>\n" + "\n".join(body) + "\n</body>\n</html>\n"
    )


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------


_PDF_ASCII_FALLBACK = {
    "\u2264": "<=",
    "\u2265": ">=",
    "\u00b5": "u",
    "\u2013": "-",
    "\u2014": "-",
    "\u2018": "'",
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u2026": "...",
    "\u00a0": " ",
    "\u2022": "-",
    "\u2192": "->",
    "\u2190": "<-",
}


_NON_BMP = re.compile("[\U00010000-\U0010FFFF]")
_NUMERIC_ENTITY = re.compile(r"&#(?:x([0-9a-fA-F]{1,6})|(\d{1,7}));", re.I)


def _pdf_unsupported_char(text: str) -> str | None:
    """First character the PyMuPDF PDF text layer would truncate to 16 bits, if any (finding 40)."""
    match = _NON_BMP.search(text)
    if match:
        return match.group(0)
    for match in _NUMERIC_ENTITY.finditer(text):
        code = int(match.group(1), 16) if match.group(1) else int(match.group(2))
        if code > 0xFFFF:
            return chr(code)
    return None


def _pdf_safe_text(text: str) -> str:
    """Drop characters that cannot be represented in the PDF HTML at all.

    Characters above U+FFFF cannot be written by the Story text layer: PyMuPDF silently truncates them to
    16 bits (😀 -> U+1F60).  Fail clearly instead of writing a corrupt text layer.
    """
    unsupported = _pdf_unsupported_char(text)
    if unsupported is not None:
        raise ValueError(
            "PDF export cannot represent characters above U+FFFF "
            f"(found U+{ord(unsupported):04X}); remove the emoji/rare character or export another format."
        )
    out: list[str] = []
    for char in text:
        code = ord(char)
        if 0xD800 <= code <= 0xDFFF:
            PDF_REPLACEMENTS.append((char, ""))
            continue
        if char in "\t\n\r" or code >= 0x20:
            out.append(char)
        else:
            PDF_REPLACEMENTS.append((char, ""))
    return "".join(out)


def _pdf_ascii_fallback(text: str) -> str:
    out: list[str] = []
    for char in text:
        try:
            char.encode("ascii")
        except UnicodeEncodeError:
            replacement = _PDF_ASCII_FALLBACK.get(char, "?")
            PDF_REPLACEMENTS.append((char, replacement))
            out.append(replacement)
        else:
            out.append(char)
    return "".join(out)


def _render_pdf(html_text: str, path: Path) -> None:
    story = pymupdf.Story(html=html_text)
    writer = pymupdf.DocumentWriter(str(path))
    mediabox = pymupdf.paper_rect("a4")
    where = mediabox + (50, 60, -50, -60)  # A4 with 50/60 pt margins
    more = True
    try:
        while more:
            device = writer.begin_page(mediabox)
            more, _filled = story.place(where)
            story.draw(device)
            writer.end_page()
    finally:
        writer.close()


def _export_pdf(
    book: dict, out_dir: Path, path: Path, chapters: list[dict], bilingual: bool,
    render_spans: bool = True,
) -> Path:
    path = _ensure_within(out_dir, path)
    html_text = _pdf_safe_text(_html_document(book, chapters, _data_uri, bilingual, render_spans))
    fd, tmp1 = tempfile.mkstemp(dir=str(out_dir), prefix=".tmp-", suffix=".pdf")
    os.close(fd)
    fd, tmp2 = tempfile.mkstemp(dir=str(out_dir), prefix=".tmp-", suffix=".pdf")
    os.close(fd)
    try:
        _render_pdf(html_text, Path(tmp1))
        doc = pymupdf.open(tmp1)
        try:
            for number, page in enumerate(doc, start=1):
                rect = page.rect
                footer = pymupdf.Rect(50, rect.height - 45, rect.width - 50, rect.height - 20)
                page.insert_textbox(footer, str(number), fontsize=9, align=1)
            doc.save(tmp2)
        finally:
            doc.close()
        os.replace(tmp2, path)
    finally:
        for leftover in (tmp1, tmp2):
            try:
                if os.path.exists(leftover):
                    os.unlink(leftover)
            except OSError:
                pass
    return path


# ---------------------------------------------------------------------------
# Plain text
# ---------------------------------------------------------------------------


def _txt_block(block: dict, index: int, bilingual: bool, render_spans: bool = True) -> list[str]:
    kind = _kind(block)
    text = _text(block)
    marker = f" {UNVERIFIED_MARKER}" if _is_unverified(block) else ""
    source = _source(block)
    lines: list[str] = []

    if kind == "heading":
        lines += [text + marker, ""]
    elif kind == "list_item":
        lines += [f"{'  ' * (_list_level(block) - 1)}- {text}{marker}"]
    elif kind == "table":
        rows = [_table_cells(row) for row in _table_rows(text)]
        rows = _render_table_rows(rows, render_spans)
        # Parse escaped cells so TXT shows one column per cell without a stray escape backslash.
        lines += [" | ".join(cell.replace("<br>", "\n") for cell in row) for row in rows]
        if marker:
            lines.append(marker.strip())
        if rows:
            lines.append("")
    elif kind == "caption":
        lines += [text + marker, ""]
    elif kind == "code":
        lines += ["    " + line for line in text.split("\n")]
        if marker:
            lines.append(marker.strip())   # TXT must show the draft marker too (finding 45)
        lines.append("")
    elif kind == "image":
        info = _image_info(block, index)
        lines += [f"[image: {info[0] if info else (text or 'missing')}]{marker}", ""]
    elif kind == "box":
        if int(block.get("level") or 0) == 0:
            lines += [f"+--- BOX: {text}{marker} ---+"]
        else:
            lines += ["| " + line for line in (text + marker).split("\n")]
    else:
        lines += [text + marker, ""]

    if bilingual and kind != "heading" and source:
        source_lines = source.split("\n")
        lines += ["    (source) " + source_lines[0]]
        lines += ["             " + line for line in source_lines[1:]]
        lines.append("")
    return lines


def _txt_document(book: dict, chapters: list[dict], bilingual: bool, render_spans: bool = True) -> str:
    lines: list[str] = [_book_title(book), "=" * len(_book_title(book)), ""]
    if _is_draft(book):
        lines += [DRAFT_NOTICE, ""]
    for index, chapter in enumerate(chapters):
        title = _chapter_title(chapter, index)
        lines += [title, "-" * len(title), ""]
        blocks = _blocks(chapter)
        block_index = 0
        while block_index < len(blocks):
            block = blocks[block_index]
            if _kind(block) == "box":
                level = int(block.get("level") or 0)
                if level == 0:
                    members = []
                    end = block_index + 1
                    while (end < len(blocks) and _kind(blocks[end]) == "box"
                           and int(blocks[end].get("level") or 0) > 0):
                        members.append(blocks[end])
                        end += 1
                    lines += _txt_box_group(block, members, bilingual)
                    block_index = end
                    continue
                lines += _txt_box_group(None, [block], bilingual)
            else:
                lines += _txt_block(block, block_index, bilingual, render_spans)
            block_index += 1
    return "\n".join(lines).rstrip() + "\n"


def _txt_box_group(title: dict | None, members: list[dict], bilingual: bool) -> list[str]:
    """A plain-text box with an explicit border and preserved bilingual source lines."""
    title_text = _text(title) if title is not None else "Box"
    marker = f" {UNVERIFIED_MARKER}" if title is not None and _is_unverified(title) else ""
    inner_lines = [title_text + marker]
    if title is not None and bilingual and _source(title):
        inner_lines.extend("(source) " + line for line in _source(title).splitlines())
    for member in members:
        inner_lines.extend((_text(member) + (f" {UNVERIFIED_MARKER}" if _is_unverified(member) else "")).splitlines())
        if bilingual and _source(member):
            inner_lines.extend("(source) " + line for line in _source(member).splitlines())
    width = max(24, max((len(line) for line in inner_lines), default=0) + 4)
    border = "+" + "-" * (width - 2) + "+"
    output = [border, "| " + (title_text + marker).ljust(width - 4) + " |", border]
    if title is not None and bilingual and _source(title):
        output.extend("| " + line.ljust(width - 4) + " |"
                      for line in ("(source) " + _source(title)).splitlines())
    for member in members:
        text = _text(member)
        if _is_unverified(member):
            text += f" {UNVERIFIED_MARKER}"
        for line in text.splitlines() or [""]:
            output.append("| " + line)
        if bilingual and _source(member):
            output.extend("| (source) " + line for line in _source(member).splitlines())
    output.append(border)
    output.append("")
    return output


# ---------------------------------------------------------------------------
# DOCX (hand-written OOXML)
# ---------------------------------------------------------------------------

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
_A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
_PIC_NS = "http://schemas.openxmlformats.org/drawingml/2006/picture"

_DOCX_CONTENT_TYPES_HEAD = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
)
_DOCX_CONTENT_TYPES_TAIL = (
    '<Override PartName="/word/document.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
    '<Override PartName="/word/styles.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
    '<Override PartName="/word/numbering.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/>'
    '<Override PartName="/docProps/core.xml" '
    'ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
    '<Override PartName="/docProps/app.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>'
    "</Types>"
)

_DOCX_ROOT_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" '
    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
    'Target="word/document.xml"/>'
    '<Relationship Id="rId2" '
    'Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" '
    'Target="docProps/core.xml"/>'
    '<Relationship Id="rId3" '
    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" '
    'Target="docProps/app.xml"/>'
    "</Relationships>"
)

_DOCX_STYLES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    f'<w:styles xmlns:w="{_W_NS}">'
    '<w:docDefaults><w:rPrDefault><w:rPr>'
    '<w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="Calibri" w:cs="Calibri"/>'
    '<w:sz w:val="22"/><w:szCs w:val="22"/>'
    "</w:rPr></w:rPrDefault></w:docDefaults>"
    '<w:style w:type="paragraph" w:default="1" w:styleId="Normal">'
    '<w:name w:val="Normal"/></w:style>'
    '<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/>'
    '<w:basedOn w:val="Normal"/><w:pPr><w:spacing w:after="160"/></w:pPr>'
    '<w:rPr><w:b/><w:sz w:val="48"/><w:szCs w:val="48"/></w:rPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/>'
    '<w:basedOn w:val="Normal"/><w:pPr><w:keepNext/><w:spacing w:before="240" w:after="120"/>'
    '<w:outlineLvl w:val="0"/></w:pPr>'
    '<w:rPr><w:b/><w:sz w:val="32"/><w:szCs w:val="32"/></w:rPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/>'
    '<w:basedOn w:val="Normal"/><w:pPr><w:keepNext/><w:spacing w:before="200" w:after="100"/>'
    '<w:outlineLvl w:val="1"/></w:pPr>'
    '<w:rPr><w:b/><w:sz w:val="28"/><w:szCs w:val="28"/></w:rPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="Heading3"><w:name w:val="heading 3"/>'
    '<w:basedOn w:val="Normal"/><w:pPr><w:keepNext/><w:spacing w:before="160" w:after="80"/>'
    '<w:outlineLvl w:val="2"/></w:pPr>'
    '<w:rPr><w:b/><w:sz w:val="26"/><w:szCs w:val="26"/></w:rPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="Heading4"><w:name w:val="heading 4"/>'
    '<w:basedOn w:val="Normal"/><w:pPr><w:outlineLvl w:val="3"/></w:pPr>'
    '<w:rPr><w:b/><w:i/><w:sz w:val="24"/></w:rPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="Heading5"><w:name w:val="heading 5"/>'
    '<w:basedOn w:val="Normal"/><w:pPr><w:outlineLvl w:val="4"/></w:pPr>'
    '<w:rPr><w:b/><w:i/><w:sz w:val="22"/></w:rPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="Heading6"><w:name w:val="heading 6"/>'
    '<w:basedOn w:val="Normal"/><w:pPr><w:outlineLvl w:val="5"/></w:pPr>'
    '<w:rPr><w:b/><w:i/><w:sz w:val="20"/></w:rPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="ListBullet"><w:name w:val="List Bullet"/>'
    '<w:basedOn w:val="Normal"/><w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr>'
    '<w:ind w:left="720" w:hanging="360"/></w:pPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="Caption"><w:name w:val="Caption"/>'
    '<w:basedOn w:val="Normal"/><w:rPr><w:i/><w:color w:val="555555"/></w:rPr></w:style>'
    '<w:style w:type="table" w:styleId="TableGrid"><w:name w:val="Table Grid"/>'
    "<w:tblPr><w:tblBorders>"
    '<w:top w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
    '<w:left w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
    '<w:bottom w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
    '<w:right w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
    '<w:insideH w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
    '<w:insideV w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
    "</w:tblBorders></w:tblPr></w:style>"
    "</w:styles>"
)

def _docx_numbering() -> str:
    """Bullet definition with one level per nesting depth (finding 44)."""
    levels = []
    for ilvl in range(9):
        levels.append(
            f'<w:lvl w:ilvl="{ilvl}"><w:start w:val="1"/><w:numFmt w:val="bullet"/>'
            '<w:lvlText w:val="\u2022"/><w:lvlJc w:val="left"/>'
            f'<w:pPr><w:ind w:left="{720 * (ilvl + 1)}" w:hanging="360"/></w:pPr>'
            '<w:rPr><w:rFonts w:ascii="Symbol" w:hAnsi="Symbol" w:hint="default"/></w:rPr></w:lvl>'
        )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        f'<w:numbering xmlns:w="{_W_NS}">'
        '<w:abstractNum w:abstractNumId="0"><w:multiLevelType w:val="hybridMultilevel"/>'
        + "".join(levels)
        + "</w:abstractNum>"
        '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>'
        "</w:numbering>"
    )


def _xml_escape(value: object) -> str:
    """Escape for XML, dropping control characters XML 1.0 forbids (a form feed would break the whole DOCX)."""
    return _html.escape(_XML_ILLEGAL.sub(" ", str(value)), quote=True)


def _w_run(
    text: str,
    *,
    bold: bool = False,
    italic: bool = False,
    color: str | None = None,
    size: int | None = None,
    mono: bool = False,
) -> str:
    rpr = ""
    if bold or italic or color or size or mono:
        rpr = "<w:rPr>"
        if mono:
            rpr += '<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas"/>'
        if bold:
            rpr += "<w:b/>"
        if italic:
            rpr += "<w:i/>"
        if color:
            rpr += f'<w:color w:val="{color}"/>'
        if size:
            rpr += f'<w:sz w:val="{size}"/><w:szCs w:val="{size}"/>'
        rpr += "</w:rPr>"
    return f'<w:r>{rpr}<w:t xml:space="preserve">{_xml_escape(text)}</w:t></w:r>'


def _w_run_multiline(text: str, **kwargs) -> str:
    lines = str(text).split("\n")
    parts: list[str] = []
    for index, line in enumerate(lines):
        parts.append(_w_run(line, **kwargs))
        if index < len(lines) - 1:
            parts.append("<w:r><w:br/></w:r>")
    return "".join(parts)


def _w_paragraph(runs: str = "", style: str | None = None) -> str:
    ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    return f"<w:p>{ppr}{runs}</w:p>"


def _w_box_paragraph(runs: str) -> str:
    """A shaded paragraph with a complete border so boxes remain visible in Word."""
    borders = (
        '<w:pBdr><w:top w:val="single" w:sz="6" w:space="2" w:color="7890A8"/>'
        '<w:left w:val="single" w:sz="6" w:space="8" w:color="7890A8"/>'
        '<w:bottom w:val="single" w:sz="6" w:space="2" w:color="7890A8"/>'
        '<w:right w:val="single" w:sz="6" w:space="8" w:color="7890A8"/></w:pBdr>'
    )
    shading = '<w:shd w:val="clear" w:color="auto" w:fill="EAF1F8"/>'
    spacing = '<w:spacing w:before="80" w:after="80"/>'
    ppr = f"<w:pPr>{spacing}{shading}{borders}</w:pPr>"
    return f"<w:p>{ppr}{runs}</w:p>"


def _w_list_paragraph(runs: str, level: int) -> str:
    ilvl = max(0, min(8, level - 1))
    ppr = (
        '<w:pPr><w:pStyle w:val="ListBullet"/>'
        f'<w:numPr><w:ilvl w:val="{ilvl}"/><w:numId w:val="1"/></w:numPr>'
        f'<w:ind w:left="{720 * (ilvl + 1)}" w:hanging="360"/></w:pPr>'
    )
    return f"<w:p>{ppr}{runs}</w:p>"


def _w_table(text: str, render_spans: bool = True) -> str:
    rows = _table_rows(text)
    if not rows:
        return ""
    matrix = [_table_cells(row) for row in rows]
    matrix = _render_table_rows(matrix, render_spans)
    columns = max(len(row) for row in matrix)
    grid = "".join('<w:gridCol w:w="2400"/>' for _ in range(columns))
    trs: list[str] = []
    for row_index, row in enumerate(matrix):
        cells = row + [""] * (columns - len(row))
        tcs = []
        for cell in cells:
            run = _w_run_multiline(cell.replace("<br>", "\n"), bold=row_index == 0)
            tcs.append(
                '<w:tc><w:tcPr><w:tcW w:w="2400" w:type="dxa"/></w:tcPr>'
                f"<w:p>{run}</w:p></w:tc>"
            )
        trs.append("<w:tr>" + "".join(tcs) + "</w:tr>")
    return (
        "<w:tbl><w:tblPr>"
        '<w:tblStyle w:val="TableGrid"/><w:tblW w:w="0" w:type="auto"/>'
        '<w:tblLook w:val="04A0" w:firstRow="1" w:lastRow="0" w:firstColumn="1" '
        'w:lastColumn="0" w:noHBand="0" w:noVBand="1"/>'
        f"</w:tblPr><w:tblGrid>{grid}</w:tblGrid>{''.join(trs)}</w:tbl>"
    )


def _w_image(rel_id: str, image_name: str, cx: int, cy: int, doc_id: int) -> str:
    return (
        "<w:p><w:pPr><w:jc w:val=\"center\"/></w:pPr><w:r><w:drawing>"
        '<wp:inline distT="0" distB="0" distL="0" distR="0">'
        f'<wp:extent cx="{cx}" cy="{cy}"/>'
        f'<wp:docPr id="{doc_id}" name="Picture {doc_id}"/>'
        '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        "<pic:pic>"
        f'<pic:nvPicPr><pic:cNvPr id="{doc_id}" name="{_xml_escape(image_name)}"/>'
        "<pic:cNvPicPr/></pic:nvPicPr>"
        f'<pic:blipFill><a:blip r:embed="{rel_id}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
        f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
        "</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>"
    )


def _docx_block(block: dict, index: int, media: list[tuple[str, str]], rels: list[tuple[str, str]],
                bilingual: bool, render_spans: bool = True) -> str:
    kind = _kind(block)
    text = _text(block)
    marker = (
        _w_run(" " + UNVERIFIED_MARKER, italic=True, color="B00020", size=16)
        if _is_unverified(block)
        else ""
    )
    source = _source(block)
    source_xml = ""
    if bilingual and kind != "heading" and source:
        source_xml = _w_paragraph(_w_run_multiline(source, italic=True, color="777777"))

    if kind == "box":
        title = int(block.get("level") or 0) == 0
        main = _w_box_paragraph(_w_run_multiline(text, bold=title) + marker)
        if bilingual and source:
            main += _w_box_paragraph(_w_run_multiline(source, italic=True, color="777777"))
        return main
    if kind == "heading":
        level = _level(block)
        return _w_paragraph(_w_run(text) + marker, style=f"Heading{level}")
    if kind == "list_item":
        return _w_list_paragraph(_w_run(text) + marker, _list_level(block)) + source_xml
    if kind == "caption":
        return _w_paragraph(_w_run(text) + marker, style="Caption") + source_xml
    if kind == "code":
        return _w_paragraph(_w_run_multiline(text, mono=True) + marker) + source_xml
    if kind == "table":
        return _w_table(text, render_spans) + _w_paragraph(marker) + source_xml
    if kind == "image":
        info = _image_meta(block, index)
        if info is None:
            return _w_paragraph(_w_run(f"[image: {text or 'missing'}]") + marker, style="Caption")
        image_name, source_path, ext = info
        media_name = f"image{len(media) + 1}{ext}"
        rel_id = f"rIdImg{len(media) + 1}"
        media.append((media_name, str(source_path)))
        rels.append((rel_id, f"media/{media_name}"))
        width, height = _image_size(str(source_path))
        max_width = 5_700_000  # EMU, roughly A4 width minus 1 inch margins
        max_height = 7_000_000
        scale = min(max_width / (width * 9525), max_height / (height * 9525), 1.0)
        cx = max(1, int(width * 9525 * scale))
        cy = max(1, int(height * 9525 * scale))
        return _w_image(rel_id, media_name, cx, cy, len(media)) + source_xml
    return _w_paragraph(_w_run(text) + marker) + source_xml


def _build_docx(book: dict, chapters: list[dict], bilingual: bool, path: Path,
                render_spans: bool = True) -> Path:
    """Write the DOCX straight to *path*; media files are streamed with ZipFile.write (finding 48)."""
    media: list[tuple[str, str]] = []
    image_rels: list[tuple[str, str]] = []
    body: list[str] = [_w_paragraph(_w_run(_book_title(book)), style="Title")]
    if _is_draft(book):
        body.append(_w_paragraph(_w_run(DRAFT_NOTICE, bold=True, color="B00020")))

    for chapter_index, chapter in enumerate(chapters):
        if chapter_index:
            body.append('<w:p><w:r><w:br w:type="page"/></w:r></w:p>')
        body.append(_w_paragraph(_w_run(_chapter_title(chapter, chapter_index)), style="Heading1"))
        for block_index, block in enumerate(_blocks(chapter)):
            body.append(_docx_block(block, block_index, media, image_rels, bilingual, render_spans))

    sect_pr = (
        "<w:sectPr>"
        '<w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" '
        'w:header="708" w:footer="708" w:gutter="0"/>'
        "</w:sectPr>"
    )
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        f'<w:document xmlns:w="{_W_NS}" xmlns:r="{_R_NS}" xmlns:wp="{_WP_NS}" '
        f'xmlns:a="{_A_NS}" xmlns:pic="{_PIC_NS}">'
        f"<w:body>{''.join(body)}{sect_pr}</w:body></w:document>"
    )

    document_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rIdStyles" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
        'Target="styles.xml"/>'
        '<Relationship Id="rIdNumbering" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering" '
        'Target="numbering.xml"/>'
        + "".join(
            f'<Relationship Id="{rel_id}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
            f'Target="{target}"/>'
            for rel_id, target in image_rels
        )
        + "</Relationships>"
    )

    core = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
        'xmlns:dcmitype="http://purl.org/dc/dcmitype/" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        f"<dc:title>{_xml_escape(_book_title(book))}</dc:title>"
        "<dc:creator>Translate Any Book</dc:creator>"
        "<cp:lastModifiedBy>Translate Any Book</cp:lastModifiedBy>"
        "</cp:coreProperties>"
    )
    app = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties" '
        'xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
        "<Application>Translate Any Book</Application>"
        "</Properties>"
    )

    extensions = sorted({Path(name).suffix.lower() for name, _source in media})
    defaults = "".join(
        f'<Default Extension="{ext.lstrip(".")}" ContentType="{_IMAGE_CONTENT_TYPES.get(ext, "application/octet-stream")}"/>'
        for ext in extensions
    )
    content_types = _DOCX_CONTENT_TYPES_HEAD + defaults + _DOCX_CONTENT_TYPES_TAIL

    parts: dict[str, bytes | str] = {
        "[Content_Types].xml": content_types,
        "_rels/.rels": _DOCX_ROOT_RELS,
        "word/document.xml": document,
        "word/_rels/document.xml.rels": document_rels,
        "word/styles.xml": _DOCX_STYLES,
        "word/numbering.xml": _docx_numbering(),
        "docProps/core.xml": core,
        "docProps/app.xml": app,
    }

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
        for name, source in media:
            archive.write(source, f"word/media/{name}")
    _validate_ooxml(
        path,
        required=[
            "[Content_Types].xml",
            "_rels/.rels",
            "word/document.xml",
            "word/_rels/document.xml.rels",
            "word/styles.xml",
        ],
    )
    return path


# ---------------------------------------------------------------------------
# EPUB
# ---------------------------------------------------------------------------


def _build_epub(
    book: dict, chapters: list[dict], path: Path, bilingual: bool, render_spans: bool = True
) -> None:
    eb = _epub.EpubBook()
    identifier = str(book.get("source_sha256") or "translate-any-book")
    eb.set_identifier(f"urn:sha256:{identifier}" if book.get("source_sha256") else identifier)
    eb.set_title(_book_title(book))
    eb.set_language(str(book.get("language") or "id"))
    eb.add_author("Translate Any Book")

    images_added: dict[str, str] = {}
    stylesheet = _epub.EpubItem(
        uid="tab-box-style",
        file_name="style/tab.css",
        media_type="text/css",
        content=CSS.encode("utf-8"),
    )
    eb.add_item(stylesheet)

    def add_image(block: dict, index: int) -> str | None:
        info = _image_info(block, index)
        if info is None:
            return None
        name, data, ext = info
        if name not in images_added:
            item = _epub.EpubImage()
            item.file_name = f"images/{name}"
            item.media_type = _IMAGE_CONTENT_TYPES.get(ext, "application/octet-stream")
            item.content = data
            eb.add_item(item)
            images_added[name] = f"images/{name}"
        return f"images/{name}"

    items: list[_epub.EpubHtml] = []
    for index, chapter in enumerate(chapters):
        content = f"<h1>{_esc(_chapter_title(chapter, index))}</h1>" + _html_blocks(
            _blocks(chapter), add_image, bilingual, render_spans
        )
        item = _epub.EpubHtml(
            title=_chapter_title(chapter, index),
            file_name=f"chap_{index + 1:03d}.xhtml",
            lang=str(book.get("language") or "id"),
        )
        item.content = content
        item.add_item(stylesheet)
        eb.add_item(item)
        items.append(item)

    spine: list[object] = []
    if _is_draft(book):
        notice = _epub.EpubHtml(
            title="Notice", file_name="notice.xhtml", lang=str(book.get("language") or "id")
        )
        notice.content = (
            f'<div class="draft-notice"><strong>{_esc(DRAFT_NOTICE)}</strong></div>'
        )
        eb.add_item(notice)
        spine.append(notice)
    spine.append("nav")
    spine.extend(items)
    eb.toc = tuple(items)
    eb.add_item(_epub.EpubNcx())
    eb.add_item(_epub.EpubNav())
    eb.spine = spine
    _epub.write_epub(str(path), eb)


def _validate_ooxml(payload: bytes | Path, required: Iterable[str]) -> None:
    source = io.BytesIO(payload) if isinstance(payload, (bytes, bytearray)) else payload
    with zipfile.ZipFile(source) as archive:
        names = set(archive.namelist())
        missing = [name for name in required if name not in names]
        if missing:
            raise ValueError(f"missing OOXML parts: {missing}")
        for name in names:
            if name.endswith((".xml", ".rels")):
                try:
                    # Incremental parse: never builds a whole XML tree for a large document (finding 48).
                    with archive.open(name) as handle:
                        for _event, element in ET.iterparse(handle, events=("end",)):
                            element.clear()
                except ET.ParseError as exc:  # pragma: no cover - defensive
                    raise ValueError(f"malformed XML in {name}: {exc}") from exc


def _validate_epub(path: Path) -> None:
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        if "mimetype" not in names:
            raise ValueError("EPUB is missing the mimetype entry")
        for name in names:
            if name.endswith((".xml", ".xhtml", ".opf", ".ncx")):
                try:
                    ET.fromstring(archive.read(name))
                except ET.ParseError as exc:  # pragma: no cover - defensive
                    raise ValueError(f"malformed XML in {name}: {exc}") from exc


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def export(
    book: dict,
    out_dir: Path,
    formats: list[str],
    *,
    split: str = "book",
    bilingual: bool = False,
    render_colspan: bool = True,
) -> list[Path]:
    """Export *book* to *out_dir* in each requested format.

    ``split="book"`` writes one output per format; ``split="chapter"`` writes
    one output per chapter per format.  Obsidian output is always a folder.
    Returns the paths that were written.
    """
    if split not in ("book", "chapter"):
        raise ValueError(f"unsupported split mode: {split!r}")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    requested: list[str] = []
    for fmt in formats:
        if fmt not in FORMATS:
            raise ValueError(f"unsupported format: {fmt!r}")
        if fmt not in requested:
            requested.append(fmt)

    chapters = _chapters(book)
    written: list[Path] = []

    if "obsidian" in requested:
        written.extend(_export_obsidian(book, out_dir, chapters, split, bilingual, render_colspan))

    if split == "book":
        groups: list[tuple[dict | None, int, list[dict]]] = [(None, -1, chapters)]
    else:
        groups = [(chapter, index, [chapter]) for index, chapter in enumerate(chapters)]

    for chapter, group_index, group in groups:
        if chapter is None:
            prefix = ""
            stem = _book_title(book)
        else:
            prefix = f"{_chapter_number(chapter, group_index):03d} - "
            stem = _chapter_title(chapter, group_index)

        for fmt in requested:
            if fmt == "obsidian":
                continue

            ext = _EXTENSIONS[fmt]
            filename = _compose_filename(prefix, stem, ext)
            path = out_dir / filename

            if fmt == "markdown":
                for item in group:
                    for block_index, block in enumerate(_blocks(item)):
                        if _kind(block) == "image":
                            _copy_asset(out_dir, out_dir / "assets", block, block_index)
                written.append(
                    _atomic_write(
                        out_dir, path, _markdown_document(book, group, "assets/", bilingual, render_colspan)
                    )
                )
            elif fmt == "html":
                written.append(
                    _atomic_write(
                        out_dir,
                        path,
                        _html_document(book, group, _data_uri, bilingual, render_colspan),
                    )
                )
            elif fmt == "txt":
                written.append(
                    _atomic_write(out_dir, path, _txt_document(book, group, bilingual, render_colspan))
                )
            elif fmt == "pdf":
                written.append(_export_pdf(book, out_dir, path, group, bilingual, render_colspan))
            elif fmt == "docx":
                fd, tmp_name = tempfile.mkstemp(dir=str(out_dir), prefix=".tmp-", suffix=".docx")
                os.close(fd)
                try:
                    _build_docx(book, group, bilingual, Path(tmp_name), render_colspan)
                    os.replace(tmp_name, _ensure_within(out_dir, path))
                finally:
                    try:
                        if os.path.exists(tmp_name):
                            os.unlink(tmp_name)
                    except OSError:
                        pass
                written.append(_ensure_within(out_dir, path))
            elif fmt == "epub":
                fd, tmp_name = tempfile.mkstemp(dir=str(out_dir), prefix=".tmp-", suffix=".epub")
                os.close(fd)
                try:
                    _build_epub(book, group, Path(tmp_name), bilingual, render_colspan)
                    _validate_epub(Path(tmp_name))
                    os.replace(tmp_name, _ensure_within(out_dir, path))
                finally:
                    try:
                        if os.path.exists(tmp_name):
                            os.unlink(tmp_name)
                    except OSError:
                        pass
                written.append(_ensure_within(out_dir, path))

    # De-duplicate while preserving order.
    unique: list[Path] = []
    seen: set[str] = set()
    for path in written:
        key = str(path)
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique
