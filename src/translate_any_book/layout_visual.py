"""Visual layout check: the third layer of the layout team.

The deterministic audit and fixes in :mod:`translate_any_book.layout_team` reason
about markdown, and the AI fixer is guarded by a word multiset.  Both still missed
damage a reader sees immediately: a table rendered with merged/shifted cells, a
list flattened by indentation, a caption detached from its picture, ``==...==``
or ``![[...]]`` syntax leaking into the page.  Those are *visual* problems, not
text problems.

This module ports the idea of the legacy visual reviewer, without a browser:

1. :func:`render_note` converts the markdown subset the exporter writes to simple
   HTML and renders it with ``pymupdf.Story`` (HTML -> PDF -> PNG).  One long note
   becomes one or more PNG pages that look like an Obsidian reading view.
2. :func:`sample_notes` picks note sections deterministically (same seed, same
   sample), so a dry run and a paid run look at the same pages.
3. :func:`visual_review` shows each rendered page to a vision provider with one
   question: *look at this rendered note like a reader; report only visible
   layout damage*.  Answers are cached by the PNG's sha256, so reruns only pay for
   new pages, and a provider without image support is reported, never fatal.
4. :func:`rule_suggestions` turns recurring findings into candidate deterministic
   rules (text) for a human to add to ``layout_team``.  The legacy lesson was that
   a vision finding should become a cheap check, not an endless AI cost.
5. :func:`run_visual_check` ties these together for a vault and writes
   ``00 - Visual check.md``.

Image embeds are resolved under ``assets_dir`` (normally the vault root, exactly
like ``layout_team.LAY005``).  A missing or remote asset is drawn as a visible
dashed placeholder instead of being dropped, so the reader (and the reviewer)
can see that something is wrong.
"""
from __future__ import annotations

import hashlib
import html as _html
import io
import json
import random
import re
import tempfile
from pathlib import Path

import pymupdf

from .providers import ProviderError, parse_json
from .safeio import atomic_write_json, atomic_write_text

REPORT_NOTE = "00 - Visual check.md"
CACHE_NAME = ".layout-visual-cache.json"

#: Every finding is normalized to one of these kinds, whatever language the
#: vision model answered in.
KINDS = ("broken_table", "broken_list", "missing_image", "duplicate_image",
         "raw_markup", "other")

DEFAULT_WIDTH = 700       # points
DEFAULT_HEIGHT = 900      # points per rendered page
DEFAULT_DPI = 110
PAGE_MARGIN = 6           # white space kept below the last line of a page

REVIEW_PROMPT = """You look at one rendered page of an Obsidian note (a note exported from a book).
Look at this rendered note like a reader; report ONLY visible layout damage, not content:
- broken_table: a table is visibly damaged (merged or shifted columns, header glued into a cell,
  rows with the wrong number of cells, a table shown as loose text, an image breaking a cell)
- broken_list: list structure is visibly wrong (items flattened into a paragraph, nesting lost,
  a heading glued into an item, stray bullets/numbers)
- missing_image: an embed is shown as a placeholder or the picture is absent where the text needs it
- duplicate_image: the same picture appears twice on the page in a way that looks like a mistake
- raw_markup: markup characters (==, **, ![[, |220, [[ ]], HTML tags, escaped entities) are visible
- other: any other clearly visible layout damage
Intentional highlights, bold text, callouts, captions and ordinary page breaks are NOT damage.
Do not judge the language, the medical content or the translation quality.
Reply with JSON only (an empty list when the page is clean):
{"findings":[{"kind":"broken_table","problem":"<short, what the reader sees>"}]}"""

# Cache: sha256(png bytes) -> {"findings": [raw finding, ...]}.  Findings are stored
# without note/section so one picture can be attached to different sample metadata.
_CACHE: dict[str, dict] = {}

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
_EMPTY_HEADING_RE = re.compile(r"^#{1,6}\s*$")
_LIST_RE = re.compile(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_HR_RE = re.compile(r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$")
_QUOTE_RE = re.compile(r"^\s*>\s?(.*)$")
_CALLOUT_RE = re.compile(r"^\[!([A-Za-z0-9_-]+)\][+-]?\s*(.*)$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?\s*$")
_CAPTION_RE = re.compile(r"^\*(?!\*)(.+?)\*\s*$")
_EMBED_RE = re.compile(r"!\[\[([^\]\n]+)\]\]")
_EMBED_LINE_RE = re.compile(r"^\s*!\[\[([^\]\n]+)\]\]\s*$")
_WIKILINK_RE = re.compile(r"\[\[([^\]\n]+)\]\]")
_CODE_RE = re.compile(r"`([^`\n]+)`")
_HIGHLIGHT_RE = re.compile(r"==(.+?)==")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_ITALIC_RE = re.compile(r"(?<![*\w])\*(?!\s)([^*\n]+?)\*(?!\w)")
_COMMENT_RE = re.compile(r"%%[\s\S]*?%%")
_SIZE_RE = re.compile(r"^(\d{1,4})(?:x(\d{1,4}))?$")
_BLOCK_START_RE = re.compile(
    r"^\s*(?:#{1,6}\s|>|\||```|~~~|!\[\[|\[!\[|"
    r"(?:[-*+]|\d+[.)])\s|(?:-{3,}|\*{3,}|_{3,})\s*$)")

_CALLOUT_CLASS = {
    "note": "callout-note", "info": "callout-note", "abstract": "callout-note",
    "summary": "callout-note", "todo": "callout-note",
    "tip": "callout-tip", "hint": "callout-tip", "success": "callout-success",
    "check": "callout-success", "done": "callout-success",
    "warning": "callout-warning", "caution": "callout-warning", "attention": "callout-warning",
    "danger": "callout-danger", "error": "callout-danger", "bug": "callout-danger",
    "failure": "callout-danger", "fail": "callout-danger", "missing": "callout-danger",
    "question": "callout-question", "help": "callout-question", "faq": "callout-question",
    "quote": "callout-quote", "cite": "callout-quote", "example": "callout-example",
}

CSS = """
body { font-family: sans-serif; font-size: 10pt; color: #222; }
h1 { font-size: 17pt; margin: 8px 0 4px 0; border-bottom: 1px solid #ccc; }
h2 { font-size: 14pt; margin: 8px 0 4px 0; }
h3 { font-size: 12pt; margin: 6px 0 3px 0; }
h4, h5, h6 { font-size: 10.5pt; margin: 5px 0 2px 0; }
p { margin: 4px 0; }
ul, ol { margin: 2px 0 4px 0; padding-left: 20px; }
li { margin: 1px 0; }
table { border-collapse: collapse; width: 100%; margin: 4px 0; }
th, td { border: 1px solid #888; padding: 2px 4px; vertical-align: top;
         font-size: 9pt; text-align: left; }
th { background: #eee; font-weight: bold; }
blockquote { margin: 4px 0; padding-left: 8px; border-left: 2px solid #bbb; color: #444; }
.callout { border-left: 4px solid #69c; background: #eef4fb; padding: 2px 8px; margin: 5px 0; }
.callout-tip, .callout-success { border-color: #2a8a4a; background: #eef8ee; }
.callout-warning { border-color: #d9822b; background: #fdf3e7; }
.callout-danger { border-color: #cc3333; background: #fdecec; }
.callout-question { border-color: #8a6d3b; background: #faf6ec; }
.callout-quote { border-color: #999; background: #f5f5f5; }
.callout-example { border-color: #7a4fb5; background: #f4eefb; }
.callout-title { margin: 2px 0; }
figure { margin: 6px 0; }
figcaption { font-size: 9pt; color: #555; font-style: italic; margin-top: 2px; }
mark { background: #ffe066; }
code { background: #f2f2f2; }
pre { background: #f5f5f5; padding: 4px; font-size: 8.5pt; }
.missing-image { border: 1px dashed #cc3333; color: #cc3333; padding: 2px 6px;
                 display: inline-block; }
img { max-width: 100%; }
.wikilink { color: #3366cc; text-decoration: underline; }
"""


# --------------------------------------------------------------------------------------------- helpers

class _Context:
    """Where relative image embeds are looked up and how their src is written."""

    def __init__(self, assets_dir: Path | None, note_dir: Path | None):
        self.root = Path(assets_dir).resolve() if assets_dir else Path.cwd().resolve()
        self.note_dir = Path(note_dir).resolve() if note_dir else self.root

    def resolve(self, target: str) -> str | None:
        """Return a posix path relative to the archive root, or None when absent."""
        raw = target.strip().replace("\\", "/")
        if not raw or re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", raw):
            return None
        raw = raw.lstrip("/")
        candidates = [self.root / raw]
        if raw.startswith("assets/"):
            candidates.append(self.root / raw.split("/", 1)[1])
        candidates.append(self.root / Path(raw).name)
        candidates.append(self.note_dir / raw)
        for candidate in candidates:
            try:
                candidate = candidate.resolve()
            except OSError:
                continue
            if not candidate.is_file():
                continue
            try:
                return candidate.relative_to(self.root).as_posix()
            except ValueError:
                return None          # outside the archive root: cannot embed safely
        return None


def _split_embed(spec: str) -> tuple[str, int | None, int | None]:
    """``assets/x.png|220`` -> (target, 220, None); likewise ``|220x140``."""
    parts = [p.strip() for p in spec.split("|")]
    target, width, height = parts[0], None, None
    for part in parts[1:]:
        match = _SIZE_RE.match(part)
        if match:
            width = int(match.group(1))
            if match.group(2):
                height = int(match.group(2))
            break
    return target, width, height


def _size_style(width: int | None, height: int | None) -> str:
    bits = []
    if width:
        bits.append(f"width:{max(24, min(width, 2400))}px")
    if height:
        bits.append(f"height:{max(24, min(height, 2400))}px")
    return f' style="{";".join(bits)}"' if bits else ""


def _embed_tag(spec: str, ctx: _Context) -> str:
    """HTML for one embed: a real <img> or a visible placeholder (never nothing)."""
    target, width, height = _split_embed(spec)
    label = _html.escape(target, quote=True)
    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", target):
        return (f'<span class="missing-image">[remote image not rendered: '
                f'{label}]</span>')
    src = ctx.resolve(target)
    if src is None:
        return f'<span class="missing-image">[missing image: {label}]</span>'
    src = _html.escape(src, quote=True)
    return f'<img src="{src}"{_size_style(width, height)}/>'


def _inline(text: str, ctx: _Context) -> str:
    """Inline markdown subset -> HTML.  Code spans are protected from emphasis."""
    literals: list[str] = []

    def stash(fragment: str) -> str:
        literals.append(fragment)
        return f"\x00{len(literals) - 1}\x00"

    text = _CODE_RE.sub(lambda m: stash("<code>" + _html.escape(m.group(1), quote=False)
                                       + "</code>"), text)
    text = _html.escape(text, quote=False)
    text = _EMBED_RE.sub(lambda m: stash(_embed_tag(m.group(1), ctx)), text)

    def wikilink(match: re.Match) -> str:
        body = match.group(1)
        label = body.split("|", 1)[1] if "|" in body else body
        return f'<span class="wikilink">{label}</span>'

    text = _WIKILINK_RE.sub(wikilink, text)
    text = _HIGHLIGHT_RE.sub(r"<mark>\1</mark>", text)
    text = _BOLD_RE.sub(r"<b>\1</b>", text)
    text = _ITALIC_RE.sub(r"<i>\1</i>", text)
    text = re.sub(r"\x00(\d+)\x00", lambda m: literals[int(m.group(1))], text)
    return text


def _split_row(row: str) -> list[str]:
    """Split a markdown table row on unescaped ``|`` outside ``[[...]]`` (``|220`` stays)."""
    text = row.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|") and not text.endswith("\\|"):
        text = text[:-1]
    cells: list[str] = []
    buf: list[str] = []
    i = 0
    while i < len(text):
        char = text[i]
        if char == "\\" and i + 1 < len(text) and text[i + 1] == "|":
            buf.append("|")
            i += 2
            continue
        if text.startswith("[[", i):
            end = text.find("]]", i + 2)
            if end != -1:
                buf.append(text[i:end + 2])
                i = end + 2
                continue
        if char == "|":
            cells.append("".join(buf).strip())
            buf = []
            i += 1
            continue
        buf.append(char)
        i += 1
    cells.append("".join(buf).strip())
    return cells


def _table_html(block: list[str], ctx: _Context) -> str:
    rows = [_split_row(line) for line in block]
    separator = next((i for i, line in enumerate(block) if _TABLE_SEP_RE.match(line)), None)
    if separator is None:
        header, body = [], rows
    else:
        header, body = rows[:separator], rows[separator + 1:]
    columns = max([len(row) for row in rows] or [1])
    out = ["<table>"]
    if header:
        out.append("<thead>")
        for row in header:
            row = row + [""] * (columns - len(row))
            out.append("<tr>" + "".join(f"<th>{_inline(cell, ctx)}</th>" for cell in row) + "</tr>")
        out.append("</thead>")
    if body:
        out.append("<tbody>")
        for row in body:
            row = row + [""] * (columns - len(row))
            out.append("<tr>" + "".join(f"<td>{_inline(cell, ctx)}</td>" for cell in row) + "</tr>")
        out.append("</tbody>")
    out.append("</table>")
    return "".join(out)


def _callout_class(kind: str) -> str:
    return _CALLOUT_CLASS.get(kind.lower(), "callout-note")


def _quote_html(lines: list[str], ctx: _Context) -> str:
    """A blockquote or an Obsidian ``> [!type]`` callout (body may hold lists/tables)."""
    while lines and not lines[0].strip():
        lines = lines[1:]
    if not lines:
        return ""
    first = lines[0].strip()
    match = _CALLOUT_RE.match(first)
    if match:
        kind = match.group(1).lower()
        title = match.group(2).strip()
        body = lines[1:]
        inner = "".join(_render_blocks(body, ctx))
        label = title or kind.capitalize()
        return (f'<div class="callout {_callout_class(kind)}">'
                f'<p class="callout-title"><b>{_inline(label, ctx)}</b></p>{inner}</div>')
    inner = "".join(_render_blocks(lines, ctx))
    return f"<blockquote>{inner}</blockquote>"


def _list_html(lines: list[str], ctx: _Context, start: int) -> tuple[str, int]:
    """Render a (possibly nested) markdown list starting at ``lines[start]``."""
    out: list[str] = []
    stack: list[dict] = []          # [{"indent", "tag", "open"}], innermost last

    def close_item() -> None:
        if stack and stack[-1]["open"]:
            out.append("</li>")
            stack[-1]["open"] = False

    i = start
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            break
        match = _LIST_RE.match(line)
        if not match:
            # A lazy continuation of the current item (markdown keeps it inside).
            if stack and stack[-1]["open"] and not _BLOCK_START_RE.match(line):
                out.append(" " + _inline(line.strip(), ctx))
                i += 1
                continue
            break
        indent = len(match.group(1).replace("\t", "    "))
        tag = "ol" if match.group(2)[0].isdigit() else "ul"
        while stack and indent < stack[-1]["indent"]:
            close_item()
            out.append(f"</{stack[-1]['tag']}>")
            stack.pop()
        if stack and indent == stack[-1]["indent"]:
            close_item()
            if stack[-1]["tag"] != tag:
                out.append(f"</{stack[-1]['tag']}>")
                stack.pop()
                out.append(f"<{tag}>")
                stack.append({"indent": indent, "tag": tag, "open": False})
        elif not stack or indent > stack[-1]["indent"]:
            out.append(f"<{tag}>")
            stack.append({"indent": indent, "tag": tag, "open": False})
        out.append(f"<li>{_inline(match.group(3), ctx)}")
        stack[-1]["open"] = True
        i += 1
    while stack:
        close_item()
        out.append(f"</{stack[-1]['tag']}>")
        stack.pop()
    return "".join(out), i


def _figure_html(lines: list[str], start: int, ctx: _Context) -> tuple[str, int]:
    """A standalone embed plus an optional italic caption (blank lines are skipped)."""
    match = _EMBED_LINE_RE.match(lines[start])
    spec = match.group(1)
    body = _embed_tag(spec, ctx)
    i = start + 1
    caption = None
    while i < len(lines) and not lines[i].strip():
        i += 1
    if i < len(lines):
        cap = _CAPTION_RE.match(lines[i].strip())
        if cap:
            caption = cap.group(1).strip()
            i += 1
    else:
        i = start + 1
    html = f"<figure>{body}"
    if caption:
        html += f"<figcaption>{_inline(caption, ctx)}</figcaption>"
    return html + "</figure>", i


def _render_blocks(lines: list[str], ctx: _Context) -> list[str]:
    """Convert block-level markdown to HTML fragments (used at top level and in callouts)."""
    out: list[str] = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        fence = _FENCE_RE.match(line)
        if fence:
            marker = fence.group(1)
            i += 1
            code: list[str] = []
            while i < n and not lines[i].strip().startswith(marker):
                code.append(lines[i])
                i += 1
            if i < n:
                i += 1
            out.append('<pre class="code"><code>'
                       + _html.escape("\n".join(code), quote=False) + "</code></pre>")
            continue
        heading = _HEADING_RE.match(line)
        if heading:
            level = len(heading.group(1))
            out.append(f"<h{level}>{_inline(heading.group(2), ctx)}</h{level}>")
            i += 1
            continue
        if _EMPTY_HEADING_RE.match(line):
            level = len(line.split()[0]) if line.split() else 1
            out.append(f"<h{level}></h{level}>")
            i += 1
            continue
        if _HR_RE.match(line) and not _LIST_RE.match(line):
            out.append("<hr/>")
            i += 1
            continue
        if line.lstrip().startswith("|"):
            j = i
            block: list[str] = []
            while j < n and lines[j].lstrip().startswith("|"):
                block.append(lines[j])
                j += 1
            out.append(_table_html(block, ctx))
            i = j
            continue
        if _QUOTE_RE.match(line):
            j = i
            quote: list[str] = []
            while j < n:
                qmatch = _QUOTE_RE.match(lines[j])
                if qmatch:
                    quote.append(qmatch.group(1))
                    j += 1
                    continue
                if not lines[j].strip() and j + 1 < n and _QUOTE_RE.match(lines[j + 1]):
                    quote.append("")
                    j += 1
                    continue
                break
            out.append(_quote_html(quote, ctx))
            i = j
            continue
        if _LIST_RE.match(line):
            html, i = _list_html(lines, ctx, i)
            out.append(html)
            continue
        if _EMBED_LINE_RE.match(line):
            html, i = _figure_html(lines, i, ctx)
            out.append(html)
            continue
        caption = _CAPTION_RE.match(line.strip())
        if caption:
            out.append(f'<p class="caption"><i>{_inline(caption.group(1), ctx)}</i></p>')
            i += 1
            continue
        # Plain paragraph: soft line breaks join with a space, blocks end it.
        paragraph: list[str] = []
        while i < n:
            current = lines[i]
            if not current.strip() or _BLOCK_START_RE.match(current) or _CAPTION_RE.match(current.strip()):
                break
            paragraph.append(current.strip())
            i += 1
        if paragraph:
            out.append("<p>" + _inline(" ".join(paragraph), ctx) + "</p>")
        else:
            i += 1
    return out


def markdown_to_html(md_text: str, assets_dir: str | Path | None = None,
                     note_dir: str | Path | None = None) -> str:
    """Convert the markdown subset the exporter writes into simple Obsidian-like HTML.

    The subset covers headings, nested ordered/unordered lists, tables (including
    ``![[assets/pic.png|220]]`` inside a cell), ``> [!note]`` callouts, image
    embeds with an italic caption, ``==highlight==``, ``**bold**``, ``*italic*``,
    inline code, wiki links, fenced code and horizontal rules.  YAML front matter
    and ``%% comments %%`` are not rendered.
    """
    text = md_text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    text = _COMMENT_RE.sub("", text)
    lines = text.split("\n")
    if lines and lines[0].strip() == "---":
        for index in range(1, len(lines)):
            if lines[index].strip() == "---":
                lines = lines[index + 1:]
                break
    ctx = _Context(assets_dir, note_dir)
    return ('<div class="note">' + "".join(_render_blocks(lines, ctx)) + "</div>")


# ---------------------------------------------------------------------------------------------- render

def _page_paths(out_png: Path, count: int) -> list[Path]:
    if count <= 1:
        return [out_png]
    suffix = out_png.suffix or ".png"
    return [out_png.parent / f"{out_png.stem}-{index:02d}{suffix}"
            for index in range(1, count + 1)]


def render_markdown(md_text: str, out_png: str | Path,
                    assets_dir: str | Path | None = None, *,
                    note_dir: str | Path | None = None,
                    width: int = DEFAULT_WIDTH, height: int = DEFAULT_HEIGHT,
                    dpi: int = DEFAULT_DPI) -> list[Path]:
    """Render one markdown chunk to one or more PNG pages (no browser).

    ``out_png`` is used exactly for a single-page result; longer content writes
    ``<stem>-01.png``, ``<stem>-02.png``, ... and returns all paths.  ``assets_dir``
    is the archive root for relative embeds (normally the vault root).
    """
    out = Path(out_png)
    root = Path(assets_dir) if assets_dir is not None else Path.cwd()
    html_doc = markdown_to_html(md_text, assets_dir=root, note_dir=note_dir)
    archive = pymupdf.Archive(str(Path(root).resolve())) if "<img " in html_doc else None
    story = pymupdf.Story(html_doc, user_css=CSS, archive=archive)
    rect = pymupdf.Rect(0, 0, width, height)
    buffer = io.BytesIO()
    writer = pymupdf.DocumentWriter(buffer)
    fills: list[float] = []
    guard = 0
    while True:
        guard += 1
        device = writer.begin_page(rect)
        more, filled = story.place(rect)
        story.draw(device)
        writer.end_page()
        used = pymupdf.Rect(filled).y1
        fills.append(max(1.0, min(float(used), float(height))))
        if not more or guard >= 200:
            break
    writer.close()
    paths = _page_paths(out, len(fills))
    out.parent.mkdir(parents=True, exist_ok=True)
    document = pymupdf.open("pdf", buffer.getvalue())
    try:
        for page, path, used in zip(document, paths, fills):
            clip = pymupdf.Rect(0, 0, width, max(1.0, used + PAGE_MARGIN))
            pixmap = page.get_pixmap(clip=clip, dpi=dpi, alpha=False)
            pixmap.save(str(path))
    finally:
        document.close()
    return paths


def render_note(md_path: str | Path, out_png: str | Path,
                assets_dir: str | Path | None = None) -> list[Path]:
    """Render an Obsidian-style note file to PNG page(s) without a browser.

    ``assets_dir`` defaults to the note's own directory; pass the vault root when
    embeds use vault-relative paths such as ``![[assets/x.png]]``.  A note that
    does not fit one page returns ``[out-01.png, out-02.png, ...]``.
    """
    note = Path(md_path)
    text = note.read_text(encoding="utf-8", errors="replace")
    root = Path(assets_dir) if assets_dir is not None else note.parent
    return render_markdown(text, out_png, assets_dir=root, note_dir=note.parent)


# ---------------------------------------------------------------------------------------------- sampler

def _strip_front_matter(lines: list[str]) -> list[str]:
    if lines and lines[0].strip() == "---":
        for index in range(1, len(lines)):
            if lines[index].strip() == "---":
                return lines[index + 1:]
    return lines


def _note_sections(md_text: str) -> list[str]:
    """Split a note at headings; each section keeps its heading and its own body."""
    lines = _strip_front_matter(
        md_text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff").split("\n"))
    sections: list[str] = []
    current: list[str] = []
    for line in lines:
        if _HEADING_RE.match(line) and any(item.strip() for item in current):
            sections.append("\n".join(current).strip("\n"))
            current = [line]
        else:
            current.append(line)
    if any(item.strip() for item in current):
        sections.append("\n".join(current).strip("\n"))
    return [section for section in sections if section.strip()]


def section_label(chunk: str) -> str:
    """A short label for a section: its first heading, or ``(intro)``."""
    for line in chunk.splitlines():
        match = _HEADING_RE.match(line)
        if match:
            return match.group(2).strip() or "untitled section"
    return "(intro)"


def sample_notes(vault_dir: str | Path, n: int, seed=0) -> list[tuple[str, str]]:
    """Deterministically sample ``n`` note sections from a vault.

    Returns ``[(note_relative_posix, section_markdown), ...]``.  Report notes
    (``00 - ...``) and hidden directories (backups, trash, caches) are ignored.
    The same seed always returns the same sections in the same order, so a dry
    run, a review and a rerun look at exactly the same pages.
    """
    vault = Path(vault_dir)
    if not vault.is_dir():
        raise NotADirectoryError(str(vault))
    try:
        limit = int(n)
    except (TypeError, ValueError):
        raise ValueError(f"sample count must be an integer, got {n!r}") from None
    if limit <= 0:
        return []
    candidates: list[tuple[str, int, str]] = []
    for path in sorted(vault.rglob("*.md")):
        try:
            relative = path.relative_to(vault)
        except ValueError:
            continue
        if any(part.startswith(".") for part in relative.parts):
            continue
        if path.name.startswith("00 - "):
            continue        # index/report notes are generated, not book content
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for index, chunk in enumerate(_note_sections(text)):
            candidates.append((relative.as_posix(), index, chunk))
    if not candidates:
        return []
    rng = random.Random(seed)
    picked = sorted(rng.sample(range(len(candidates)), min(limit, len(candidates))))
    return [(candidates[index][0], candidates[index][2]) for index in picked]


# ----------------------------------------------------------------------------------------------- review

_KIND_ALIASES = {
    "broken_table": "broken_table", "table": "broken_table", "tabel": "broken_table",
    "table_broken": "broken_table", "broken-table": "broken_table",
    "tabel_rusak": "broken_table", "merged_table": "broken_table",
    "shifted_table": "broken_table", "table_layout": "broken_table",
    "broken_list": "broken_list", "list": "broken_list", "daftar": "broken_list",
    "list_broken": "broken_list", "broken-list": "broken_list",
    "daftar_rusak": "broken_list", "bullet": "broken_list", "bullets": "broken_list",
    "missing_image": "missing_image", "image_missing": "missing_image",
    "gambar_hilang": "missing_image", "missing_picture": "missing_image",
    "missing_asset": "missing_image", "image": "missing_image",
    "duplicate_image": "duplicate_image", "image_duplicate": "duplicate_image",
    "gambar_ganda": "duplicate_image", "dobel": "duplicate_image",
    "duplicate": "duplicate_image", "duplicate_picture": "duplicate_image",
    "raw_markup": "raw_markup", "markup": "raw_markup", "simbol": "raw_markup",
    "syntax": "raw_markup", "leaked_markup": "raw_markup", "raw_html": "raw_markup",
    "other": "other", "lain": "other", "layout": "other", "spacing": "other",
}


def _normalize_kind(value) -> str:
    text = re.sub(r"[\s-]+", "_", str(value or "").strip().lower())
    return _KIND_ALIASES.get(text, "other")


def clear_cache() -> None:
    """Forget in-memory vision results (tests; the on-disk cache is separate)."""
    _CACHE.clear()


def _load_cache(path: Path) -> None:
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError):
        return
    if not isinstance(data, dict):
        return
    for key, entry in data.items():
        if isinstance(entry, dict) and isinstance(entry.get("findings"), list):
            _CACHE[key] = entry
        elif isinstance(entry, list):
            _CACHE[key] = {"findings": entry}


def _save_cache(path: Path) -> None:
    try:
        atomic_write_json(path, _CACHE)
    except OSError:
        pass        # a cache that cannot be written must never break a review


def _png_items(pngs) -> list[dict]:
    if isinstance(pngs, (str, Path, dict)):
        pngs = [pngs]
    items: list[dict] = []
    for entry in pngs or []:
        if isinstance(entry, dict):
            path = entry.get("png") or entry.get("path") or entry.get("file")
            if path is None:
                continue
            items.append({"png": Path(path), "note": str(entry.get("note") or ""),
                          "section": str(entry.get("section") or "")})
        else:
            items.append({"png": Path(entry), "note": "", "section": ""})
    return items


def _answer_findings(answer: dict) -> list[dict]:
    """Normalize a model answer (also the legacy Indonesian shape) to raw findings."""
    if not isinstance(answer, dict):
        return [{"kind": "other", "problem": "review answer is not a JSON object",
                 "section": ""}]
    raw = answer.get("findings")
    if raw is None:
        raw = answer.get("masalah")
    if raw is None:
        raw = answer.get("issues")
    if raw is None:
        return []
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        return [{"kind": "other", "problem": "review answer has an unexpected shape",
                 "section": ""}]
    findings: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            findings.append({"kind": "other", "problem": "non-object finding in answer",
                             "section": ""})
            continue
        kind = _normalize_kind(item.get("kind") or item.get("jenis") or item.get("type")
                               or item.get("k"))
        problem = str(item.get("problem") or item.get("masalah") or item.get("detail")
                      or "").strip()
        quote = str(item.get("kutipan") or item.get("quote") or "").strip()
        fix = str(item.get("saran") or item.get("fix") or "").strip()
        if quote:
            problem = (problem + " " if problem else "") + f'"{quote}"'
        if fix:
            problem = (problem + " " if problem else "") + f"(suggested: {fix})"
        if not problem:
            problem = "unspecified visible layout damage"
        findings.append({"kind": kind, "problem": problem[:600],
                         "section": str(item.get("section") or "")[:200]})
    return findings


def visual_review(pngs, provider, model: str, timeout: int = 120, *,
                  cache_path: str | Path | None = None):
    """Ask a vision provider about rendered note pages.

    ``pngs`` is a list of PNG paths, or of ``{"png", "note", "section"}`` dicts
    (the metadata is copied into the findings).  Answers are cached per PNG
    sha256 in memory and, when ``cache_path`` is given, on disk.

    Returns a list of ``{"note", "section", "problem", "kind"}`` findings, or
    ``{"skipped": reason}`` when the provider cannot take images / reports a
    provider failure.  A malformed answer becomes an ``other`` finding instead
    of disappearing.
    """
    items = _png_items(pngs)
    if cache_path is not None:
        _load_cache(Path(cache_path))
    findings: list[dict] = []
    for item in items:
        path = item["png"]
        try:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError as exc:
            findings.append({"note": item["note"], "section": item["section"],
                             "problem": f"picture missing: {path.name} ({exc})",
                             "kind": "other"})
            continue
        if digest not in _CACHE:
            try:
                result = provider.run(model, REVIEW_PROMPT, timeout, images=[str(path)])
            except ProviderError as exc:
                if cache_path is not None:
                    _save_cache(Path(cache_path))   # keep the pages already paid for
                return {"skipped": str(exc)}
            except Exception as exc:          # noqa: BLE001 - report, never crash a vault run
                _CACHE[digest] = {"findings": [{
                    "kind": "other", "section": "",
                    "problem": f"review provider crashed: {type(exc).__name__}: {exc}"[:600]}]}
            else:
                text = str(getattr(result, "text", result))
                try:
                    answer = parse_json(text)
                except ProviderError as exc:
                    raw = [{"kind": "other", "section": "",
                            "problem": f"unreadable review answer: {exc}"[:600]}]
                else:
                    raw = _answer_findings(answer)
                _CACHE[digest] = {"findings": raw}
        for finding in _CACHE[digest]["findings"]:
            findings.append({"note": item["note"],
                             "section": str(finding.get("section") or item["section"]),
                             "problem": str(finding.get("problem") or ""),
                             "kind": _normalize_kind(finding.get("kind"))})
    if cache_path is not None:
        _save_cache(Path(cache_path))
    return findings


# --------------------------------------------------------------------------------------------- rules

_RULE_HINT = {
    "broken_table": "Require every table block to have a header, one separator row and the "
                    "same cell count per row; every embed inside a cell must resolve.",
    "broken_list": "Require list items to stay at their own indentation level and forbid a "
                   "blank line or a heading from splitting one list in two.",
    "missing_image": "Require every ![[...]] image embed to point at an existing file under "
                     "the assets directory.",
    "duplicate_image": "Require the same image asset to be embedded at most once per note.",
    "raw_markup": "Forbid visible markdown/HTML markup: ==, **, [[ ]], ![[, |NNN and escaped "
                  "entities must be rendered away before the note is shown.",
    "other": "Review the quoted evidence and add a check that reproduces the visible damage.",
}
_RULE_ID = {
    "broken_table": "LAY-VIS-TABLE", "broken_list": "LAY-VIS-LIST",
    "missing_image": "LAY-VIS-IMAGE", "duplicate_image": "LAY-VIS-DUP",
    "raw_markup": "LAY-VIS-MARKUP", "other": "LAY-VIS-OTHER",
}


def rule_suggestions(findings) -> list[str]:
    """Turn vision findings into candidate deterministic rules (plain text, stable order).

    One suggestion per finding kind: counts, affected notes and up to two example
    problems, so a human can copy the idea into ``layout_team`` without another
    vision call.  The legacy reviewer stored findings forever; here every finding
    kind is meant to become a cheap deterministic check once and then stop paying.
    """
    if isinstance(findings, dict):
        findings = findings.get("findings") or []
    if not isinstance(findings, (list, tuple)):
        return []
    grouped: dict[str, list[dict]] = {}
    for finding in findings:
        if not isinstance(finding, dict):
            continue
        kind = _normalize_kind(finding.get("kind"))
        grouped.setdefault(kind, []).append(finding)
    suggestions: list[str] = []
    for kind in sorted(grouped, key=lambda name: (-len(grouped[name]), name)):
        group = grouped[kind]
        notes = sorted({str(item.get("note") or "").strip()
                        for item in group if str(item.get("note") or "").strip()})
        examples: list[str] = []
        for item in group:
            problem = re.sub(r"\s+", " ", str(item.get("problem") or "")).strip()
            if problem and problem not in examples:
                examples.append(problem[:140])
        text = (f"CANDIDATE {_RULE_ID[kind]}: add a deterministic layout_team check for "
                f"{kind} (seen in {len(group)} rendered finding(s)"
                + (f"; notes: {', '.join(notes[:3])}" if notes else "") + "). "
                + _RULE_HINT[kind])
        if examples:
            text += " Evidence: " + " | ".join(examples[:2])
        suggestions.append(text)
    return suggestions


# ----------------------------------------------------------------------------------------------- vault

def _vision_config(ai):
    """Return ``(provider, model, timeout)`` or None from the run's ``ai`` argument."""
    if ai is None:
        return None
    if isinstance(ai, dict):
        provider = ai.get("provider")
        if provider is None:
            raise ValueError("ai dict needs a 'provider'")
        return provider, str(ai.get("model") or ""), int(ai.get("timeout", 120))
    if hasattr(ai, "run"):
        return ai, "", 120
    raise TypeError("ai must be None, a provider, or a dict with provider/model/timeout")


def _render_report(report: dict) -> str:
    lines = ["# Visual layout check", "",
             f"- Vault: `{Path(report['vault']).name}`",
             f"- Sections sampled: {report['sampled']} (requested {report['sample_requested']})",
             f"- Pictures rendered: {report['pictures']}",
             f"- Findings: {len(report['findings'])}",
             "- Vision review: " + (f"skipped - {report['skipped']}"
                                    if report.get("skipped") else "done"),
             f"- Cache: `{CACHE_NAME}` (each picture is reviewed at most once, keyed by sha256)",
             ""]
    if report.get("errors"):
        lines += ["## Render errors", ""]
        for error in report["errors"]:
            lines.append(f"- {error['note']} / {error['section']}: {error['error']}")
        lines.append("")
    lines += ["## Findings", ""]
    if not report["findings"]:
        lines.append("- No visible layout damage reported.")
    else:
        by_note: dict[str, list[dict]] = {}
        for finding in report["findings"]:
            by_note.setdefault(finding.get("note") or "(unspecified note)", []).append(finding)
        for note in sorted(by_note):
            lines += [f"### {note}", ""]
            for finding in by_note[note]:
                section = finding.get("section") or ""
                where = f" (section: {section})" if section else ""
                lines.append(f"- {finding['kind']}{where}: {finding['problem']}")
            lines.append("")
    lines += ["## Rule suggestions", ""]
    if report["suggestions"]:
        lines += [f"- {suggestion}" for suggestion in report["suggestions"]]
    else:
        lines.append("- None (no findings to turn into a rule).")
    lines += ["",
              "Candidate rules are suggestions for a human to add to `layout_team`; "
              "this check changed no note.", ""]
    return "\n".join(lines)


def run_visual_check(vault_dir: str | Path, *, ai=None, sample: int = 8,
                     seed=0) -> dict:
    """Sample note sections, render them, optionally review the pictures, write the report.

    ``ai`` is ``None`` (render/report only, no AI), a provider with
    ``run(model, prompt, timeout, images=[png])``, or
    ``{"provider": provider, "model": str, "timeout": int}``.  Writes
    ``00 - Visual check.md`` in the vault and returns the report dict.  One
    failing section or picture is reported; it never loses the other sections.
    """
    vault = Path(vault_dir)
    if not vault.is_dir():
        raise NotADirectoryError(str(vault))
    vision = _vision_config(ai)
    sampled = sample_notes(vault, sample, seed)
    findings: list[dict] = []
    errors: list[dict] = []
    skipped = None
    pictures = 0
    if vision is None:
        skipped = "no AI provider supplied"
    elif not sampled:
        skipped = "no note sections found to render"
    else:
        provider, model, timeout = vision
        with tempfile.TemporaryDirectory(prefix="tab-visual-") as temp:
            items: list[dict] = []
            for index, (note, chunk) in enumerate(sampled, 1):
                try:
                    pages = render_markdown(chunk, Path(temp) / f"page-{index:03d}.png",
                                            assets_dir=vault,
                                            note_dir=vault / Path(note).parent)
                except Exception as exc:   # noqa: BLE001 - keep the other sections
                    errors.append({"note": note, "section": section_label(chunk),
                                   "error": f"{type(exc).__name__}: {exc}"})
                    continue
                for page in pages:
                    items.append({"png": page, "note": note,
                                  "section": section_label(chunk)})
            pictures = len(items)
            if not items:
                skipped = "no picture could be rendered"
            else:
                review = visual_review(items, provider, model, timeout,
                                       cache_path=vault / CACHE_NAME)
                if isinstance(review, dict):
                    skipped = review.get("skipped") or "vision review skipped"
                else:
                    findings = review
    suggestions = rule_suggestions(findings)
    report = {"vault": str(vault), "sample_requested": int(sample),
              "sampled": len(sampled), "pictures": pictures,
              "findings": findings, "skipped": skipped, "errors": errors,
              "suggestions": suggestions}
    atomic_write_text(vault / REPORT_NOTE, _render_report(report))
    return report
