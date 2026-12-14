"""Conservative, auditable table repair helpers for extracted TAB documents.

Rows are returned in a sidecar result keyed by block id; ``Block`` remains unchanged.
Every edit has a report entry and is accepted only when the original text remains
recoverable from the repaired rows/paragraphs.
"""
from __future__ import annotations

import re
import hashlib
import json
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import pymupdf as fitz


@dataclass
class TableRepairResult:
    """Rows and paragraphs keyed by block id, with an audit trail."""

    rows: dict[str, list[list[str]]] = field(default_factory=dict)
    paragraphs: dict[str, str] = field(default_factory=dict)
    cell_images: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    reports: list[dict[str, Any]] = field(default_factory=list)
    suspect: set[str] = field(default_factory=set)


def _text(block: Any) -> str:
    return str(getattr(block, "text", "") or "")


def _id(block: Any, index: int) -> str:
    return str(getattr(block, "id", f"block-{index}"))


def _page(block: Any) -> int | None:
    return getattr(block, "page", None)


def _kind(block: Any) -> str:
    return str(getattr(block, "kind", ""))


def _bbox(block: Any) -> fitz.Rect | None:
    value = getattr(block, "bbox", None)
    if value is None:
        value = getattr(block, "meta", {}).get("bbox") if isinstance(getattr(block, "meta", None), dict) else None
    try:
        if value is None:
            return None
        rect = fitz.Rect(value)
        return rect if rect.is_valid and not rect.is_empty else None
    except (TypeError, ValueError):
        return None


def _words(page: fitz.Page, clip: fitz.Rect | None = None) -> list[tuple]:
    return sorted(page.get_text("words", clip=clip), key=lambda w: (round(w[1], 1), w[0]))


def _cluster_columns(words: list[tuple], tolerance: float = 14.0) -> list[float]:
    """Infer stable text-column starts from repeated x positions."""
    # Word starts within a cell vary, while column centers are separated. Use
    # robust large gaps to identify boundaries, with two columns as a minimum.
    xs = sorted(float(w[0]) for w in words)
    if len(xs) < 2:
        return []
    gaps = [(xs[i + 1] - xs[i], i) for i in range(len(xs) - 1)]
    split_threshold = max(tolerance * 2, 60.0)
    splits = {i for gap, i in gaps if gap >= split_threshold}
    if splits:
        groups = []
        current = [xs[0]]
        for i, x in enumerate(xs[1:]):
            if i in splits:
                groups.append(current)
                current = [x]
            else:
                current.append(x)
        groups.append(current)
        # Word starts may differ in wrapped lines; median start per cluster is
        # suitable as a left boundary, retaining only well separated groups.
        centers = [sorted(group)[0] for group in groups if len(group) >= 1]
        if len(centers) >= 2:
            return centers
    groups: list[list[float]] = []
    sums: list[float] = []
    counts: list[int] = []
    for x in xs:
        # Keep each cluster's running sum/count: re-summing the whole cluster for every word was O(n^2)
        # (finding 39).
        if not groups or x - sums[-1] / counts[-1] > tolerance:
            groups.append([x])
            sums.append(x)
            counts.append(1)
        else:
            groups[-1].append(x)
            sums[-1] += x
            counts[-1] += 1
    # Small indentation variations should not turn into extra table columns.
    return [sums[i] / counts[i] for i in range(len(groups)) if counts[i] >= 2]


def _rows_from_words(words: list[tuple], columns: list[float], row_tolerance: float = 3.5) -> list[list[str]]:
    if not words or not columns:
        return []
    rows: list[list[tuple[float, str]]] = []
    for word in words:
        y, x, value = float(word[1]), float(word[0]), str(word[4])
        line_y = (sum(item[0] for item in rows[-1]) / len(rows[-1])) if rows else None
        if not rows or abs(y - line_y) > row_tolerance:
            rows.append([])
        rows[-1].append((y, x, value))
    output: list[list[str]] = []
    for line in rows:
        cells = [[] for _ in columns]
        for _y, x, value in sorted(line, key=lambda item: item[1]):
            col = max((i for i, start in enumerate(columns) if start <= x + 3), default=0)
            cells[col].append(value)
        output.append([" ".join(cell) for cell in cells])
    return [row for row in output if any(row)]


def render_colspan(rows: list[list[str]], marker: str = "← same") -> list[list[str]]:
    """Make plain exporter rows for a spanning cell marker (empty cells are safe in Markdown)."""
    width = _row_width(rows)
    return [["" if value.strip() == marker and col else value
             for col, value in enumerate(row + [""] * (width - len(row)))] for row in rows]


def _flatten(rows: list[list[str]]) -> str:
    return " ".join(cell for row in rows for cell in row)


def _tokens(text: str) -> Counter[str]:
    return Counter(re.findall(r"\w+", text.casefold(), flags=re.UNICODE))


def _preserves(before: str, after: str) -> bool:
    """Require every source word token, with multiplicity, to remain present."""
    return not (_tokens(before) - _tokens(after))


def _report(result: TableRepairResult, rule: str, block: Any, index: int, detail: str) -> None:
    result.reports.append({"rule": rule, "block_id": _id(block, index), "page": _page(block), "detail": detail})


def _split_row(line: str) -> list[str]:
    """Split a neutral-model table row on unescaped pipes; ``\\|`` is a literal pipe in a cell."""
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
    return [cell.strip() for cell in cells]


def _table_rows(block: Any) -> list[list[str]]:
    meta = getattr(block, "meta", None)
    rows = meta.get("rows") if isinstance(meta, dict) else None
    if rows is not None:
        return [["" if c is None else str(c) for c in row] for row in rows]
    lines = _text(block).splitlines()
    return [_split_row(line) for line in lines if line.strip()]


def _row_width(rows: list[list[str]]) -> int:
    return max((len(row) for row in rows), default=0)


def _number_guard(original: str, proposed: str) -> bool:
    number = re.compile(r"\d+(?:[.,]\d+)*%?")
    return Counter(number.findall(proposed)) == Counter(number.findall(original))


def review_table_with_ai(image_png: bytes, rows: list[list[str]], provider: Callable[..., Any] | Any) -> list[list[str]] | None:
    """Optionally ask a vision provider to repair layout; reject invented numbers.

    The provider can be a callable ``(image_png, rows)`` or expose the same
    method. Its response may be a rows list or a mapping containing ``rows``.
    """
    try:
        method = provider if callable(provider) else provider.review_table_with_ai
        answer = method(image_png, rows)
        proposed = answer.get("rows") if isinstance(answer, dict) else answer
        if not isinstance(proposed, list) or not all(isinstance(row, list) for row in proposed):
            return None
        candidate = [["" if cell is None else str(cell) for cell in row] for row in proposed]
        if any(len(row) != _row_width(rows) for row in candidate):
            return None
        if not _number_guard(_flatten(rows), _flatten(candidate)):
            return None
        # A layout repair may not silently delete cell text (finding 37).
        if not _preserves(_flatten(rows), _flatten(candidate)):
            return None
        return candidate
    except Exception:  # provider failures leave deterministic extraction intact
        return None


def repair_tables(document: Any, pdf: str | None = None, *, image_provider: Any = None) -> TableRepairResult:
    """Repair obvious PDF table fragments; call after ``extraction.extract``.

    Results are sidecar rows/paragraphs. No source blocks are mutated or removed.
    """
    result = TableRepairResult()
    blocks = list(getattr(document, "blocks", []))
    explicit_tables = set(getattr(document, "explicit_pdf_table_ids", None) or ())
    opened = fitz.open(pdf) if pdf else None
    try:
        # Existing tables: normalize rows, recognize colspan markers, and retain image metadata.
        for i, block in enumerate(blocks):
            if _kind(block) != "table":
                continue
            rows = _table_rows(block)
            if not rows:
                continue
            if len(rows) < 2 or len({_row_width([row]) for row in rows}) > 1 or _row_width(rows) < 2:
                result.suspect.add(_id(block, i))
            width = _row_width(rows)
            rows = [row + [""] * (width - len(row)) for row in rows]
            for row in rows:
                for col, value in enumerate(row):
                    if value.strip() in {"← same", "←", "↔ same"} and col:
                        row[col] = ""
            result.rows[_id(block, i)] = rows

        if opened is None:
            return result

        # Rebuild loose lines only when a caption or existing table defines a nearby region.
        for i, block in enumerate(blocks):
            page_no, rect = _page(block), _bbox(block)
            if page_no is None or rect is None or not 1 <= page_no <= opened.page_count:
                continue
            page = opened[page_no - 1]
            if _kind(block) != "table" and _kind(block) not in {"caption", "paragraph"}:
                continue
            if _kind(block) == "table" and _id(block, i) in result.rows:
                if _id(block, i) in explicit_tables:
                    continue
                # Recover an empty/broken row grid from words occupying the table bbox.
                words = _words(page, rect)
                current = result.rows[_id(block, i)]
                plain = _text(block).replace("\\|", "|").replace("|", " ")
                if words:
                    cols = _cluster_columns(words)
                    rebuilt = _rows_from_words(words, cols)
                    heading_matches = rebuilt and current and _tokens(_flatten([rebuilt[0]])) == _tokens(_flatten([current[0]]))
                    combined = [current[0]] + rebuilt[1:] if heading_matches else rebuilt
                    if combined and _preserves(_text(block), _flatten(combined)) and combined != current:
                        result.rows[_id(block, i)] = combined
                        _report(result, "rebuild_from_word_positions", block, i, "Reconstructed rows using x-position column clusters.")
                    elif combined and not _preserves(_text(block), _flatten(combined)):
                        result.suspect.add(_id(block, i))
                        _report(result, "retain_original_word_guard", block, i,
                                "Kept the original table grid because rebuilding would lose a word.")
                    if len(cols) != width:
                        result.suspect.add(_id(block, i))
                continue
            if _kind(block) != "paragraph" or len(_text(block)) > 180:
                continue
            # Loose line should be visually adjacent to a table on same/next page.
            related = next(((j, t) for j, t in enumerate(blocks) if _kind(t) == "table" and
                            _id(t, j) not in explicit_tables and
                            _page(t) in (page_no, page_no - 1) and _bbox(t) is not None and
                            (_bbox(t).y1 >= rect.y0 - 55 or _page(t) == page_no - 1)), None)
            if not related:
                continue
            t_idx, table = related
            _bbox(table)
            words = _words(page, rect)
            base_rows = result.rows.get(_id(table, t_idx), [])
            width = _row_width(base_rows)
            cols = _cluster_columns(words)
            if width > 1 and len(cols) >= width:
                loose_rows = _rows_from_words(words, cols[:width])
                if loose_rows and _preserves(_text(block), _flatten(loose_rows)):
                    result.rows[_id(table, t_idx)].extend(loose_rows)
                    _report(result, "recover_loose_page_break_row", table, t_idx, f"Joined loose words from page {page_no} into the table using x positions.")

        # Page-break continuation: a same-width table on the following page, only with real continuation
        # evidence: the header repeats, or the first table sits low and the second high on its page.  A
        # different same-width table is NOT a continuation (finding 38).
        table_indices = [(i, b) for i, b in enumerate(blocks)
                         if _kind(b) == "table" and _id(b, i) in result.rows]
        consumed: set[str] = set()
        for (i, first), (j, second) in zip(table_indices, table_indices[1:]):
            if _id(second, j) in consumed:
                continue
            if _page(second) != (_page(first) or 0) + 1:
                continue
            a, b = result.rows[_id(first, i)], result.rows[_id(second, j)]
            if len(a) < 1 or len(b) < 1 or _row_width(a) != _row_width(b):
                continue
            if not _text(second).strip() or not _text(first).strip():
                continue
            repeats_header = _tokens(_flatten([b[0]])) == _tokens(_flatten([a[0]]))
            first_box, second_box = _bbox(first), _bbox(second)
            page_break_position = bool(
                first_box and second_box and first_box.y0 > second_box.y0 + 50
            )
            if not (repeats_header or page_break_position):
                continue
            result.rows[_id(first, i)].extend(b[1:] if repeats_header else b)
            # The continuation must be emitted exactly once: drop its own sidecar entry.
            result.rows.pop(_id(second, j), None)
            consumed.add(_id(second, j))
            _report(result, "join_continued_table", first, i,
                    f"Joined page {_page(second)} continuation into one table; source rows retained.")

        # Pictures are associated with the cell whose PDF rectangle contains their center.
        # A cell metadata record may be a Rect or a mapping with ``bbox`` and ``image``.
        for i, block in enumerate(blocks):
            if _kind(block) != "table" or not _page(block) or not 1 <= _page(block) <= opened.page_count:
                continue
            meta = getattr(block, "meta", {})
            cell_boxes = meta.get("cell_boxes", []) if isinstance(meta, dict) else []
            if not cell_boxes:
                continue
            page = opened[_page(block) - 1]
            rows = result.rows.get(_id(block, i), [])
            for row_no, row in enumerate(rows):
                for col_no, _cell in enumerate(row):
                    box_record = next((x for x in cell_boxes if int(x.get("row", -1)) == row_no
                                       and int(x.get("col", -1)) == col_no), None)
                    if not box_record:
                        continue
                    cell_rect = fitz.Rect(box_record["bbox"])
                    images = []
                    for image_no, info in enumerate(page.get_image_info(xrefs=True)):
                        image_rect = fitz.Rect(info["bbox"])
                        center = fitz.Point((image_rect.x0 + image_rect.x1) / 2,
                                            (image_rect.y0 + image_rect.y1) / 2)
                        if not cell_rect.contains(center):
                            continue
                        crop = image_rect & cell_rect & page.rect
                        if crop.is_empty:
                            continue
                        payload = page.get_pixmap(clip=crop, dpi=150, alpha=False).tobytes("png")
                        target_dir = getattr(document, "asset_dir", None)
                        if target_dir is None:
                            target_dir = meta.get("asset_dir")
                        if target_dir is None:
                            continue
                        from pathlib import Path
                        target_dir = Path(target_dir)
                        target_dir.mkdir(parents=True, exist_ok=True)
                        name = f"{_id(block, i)}-r{row_no + 1}-c{col_no + 1}-{image_no + 1}.png"
                        (target_dir / name).write_bytes(payload)
                        images.append({"path": str(target_dir / name), "row": row_no, "col": col_no})
                    if images:
                        result.cell_images.setdefault(_id(block, i), []).extend(images)
                        _report(result, "crop_cell_images", block, i,
                                f"Cropped {len(images)} image(s) into row {row_no + 1}, column {col_no + 1}.")

        # Cells that span columns use an empty trailing cell; never duplicate the original phrase.
        for i, block in enumerate(blocks):
            bid = _id(block, i)
            if bid in result.rows and any("← same" in c for row in result.rows[bid] for c in row):
                _report(result, "normalize_colspan_marker", block, i, "Converted continuation marker to an empty spanning cell.")

        # Keep an obvious prose column alongside the table, as a paragraph sidecar.
        for i, block in enumerate(blocks):
            bid = _id(block, i)
            rows = result.rows.get(bid)
            if bid in explicit_tables or not rows or len(rows) < 3 or _page(block) is None:
                continue
            width = _row_width(rows)
            if width < 2:
                continue
            for col in range(width):
                values = [row[col] for row in rows if col < len(row) and row[col].strip()]
                if len(values) < 2 or sum(len(x) > 35 for x in values) < 2:
                    continue
                body = "\n".join(values)
                if opened and _bbox(block):
                    page = opened[_page(block) - 1]
                    hits = page.search_for(values[0][:24])
                    box = _bbox(block)
                    if not hits:
                        hits = next((page.search_for(v[:24]) for v in values[1:] if page.search_for(v[:24])), [])
                    if hits and ((hits[0].x0 < page.rect.width / 2) != (box.x0 < page.rect.width / 2)):
                        result.paragraphs[bid] = body
                        kept = [[cell for k, cell in enumerate(row) if k != col] for row in rows]
                        result.rows[bid] = kept
                        _report(result, "move_neighbor_column_prose", block, i, f"Moved column {col + 1} to paragraph sidecar; all cell text retained.")
                        break

        if image_provider is not None:
            # Vision is intentionally opt-in and requires caller-supplied image bytes.
            for i, block in enumerate(blocks):
                bid = _id(block, i)
                image = getattr(block, "table_image_png", None)
                if bid not in result.rows or not image:
                    continue
                candidate = review_table_with_ai(image, result.rows[bid], image_provider)
                if candidate is not None:
                    result.rows[bid] = candidate
                    _report(result, "vision_table_review", block, i, "Accepted vision row repair after text and number guards.")
        return result
    finally:
        if opened is not None:
            opened.close()


def review_suspect_tables(document: Any, pdf: str, provider: Any, *, cache_path: str | None = None,
                          model: str = "default", timeout: int = 600,
                          provider_id: str = "", cloud_document_transfer: bool = False) -> list[dict[str, Any]]:
    """Review only structurally suspect PDF tables, with a cached local/approved vision provider."""
    if provider is None or not pdf:
        return []
    import pymupdf as fitz
    from .providers import parse_json
    provider_cfg = getattr(provider, "cfg", None)
    if provider_cfg and not cloud_document_transfer:
        from .providers import is_local_kind
        if not is_local_kind(provider_cfg):
            return [{"rule": "vision_table_review_skipped_privacy", "detail":
                     "Vision review skipped because the configured route is not local and "
                     "privacy.cloud_document_transfer is false."}]

    cache: dict[str, Any] = {}
    if cache_path:
        try:
            from pathlib import Path
            cache = json.loads(Path(cache_path).read_text(encoding="utf-8"))
            if not isinstance(cache, dict):
                cache = {}
        except (OSError, ValueError):
            cache = {}
    reports = []
    blocks = list(getattr(document, "blocks", []))
    rows_by_id = getattr(document, "table_repairs", {}) or {}
    suspect_ids = set(getattr(document, "table_repair_suspects", []) or [])
    for index, block in enumerate(blocks):
        bid = _id(block, index)
        if _kind(block) != "table" or bid not in suspect_ids:
            continue
        rect = _bbox(block)
        page_no = _page(block)
        if rect is None or page_no is None:
            reports.append({"rule": "vision_table_review_skipped", "block_id": bid, "page": page_no,
                            "detail": "No stored table bounds are available for an image review."})
            continue
        rows = rows_by_id.get(bid) or _table_rows(block)
        try:
            with fitz.open(pdf) as source:
                if not 1 <= page_no <= source.page_count:
                    continue
                page = source[page_no - 1]
                clip = rect & page.rect
                if clip.is_empty:
                    continue
                image = page.get_pixmap(clip=clip, dpi=150, alpha=False).tobytes("png")
        except (OSError, ValueError):
            continue
        key = hashlib.sha256(
            image + json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            + f"{provider_id}:{model}".encode("utf-8")
        ).hexdigest()
        cache_hit = key in cache
        provider_failed = False
        if cache_hit:
            candidate = cache[key]
        else:
            provider_error = []

            def ask(image_png, current_rows):
                prompt = (
                    "Read this table image and return only JSON: {\"rows\":[[\"...\"]]}. "
                    "Repair column/row placement only. Preserve every word. Every number and numeric value "
                    "must match the image and input exactly; do not infer missing values."
                )
                try:
                    with tempfile.TemporaryDirectory(prefix="tab-table-review-") as temp_dir:
                        image_path = Path(temp_dir) / "table.png"
                        image_path.write_bytes(image_png)
                        result = provider.run(model, prompt, timeout, images=[str(image_path)])
                        return parse_json(result.text)
                except Exception as exc:
                    provider_error.append(exc)
                    raise
            candidate = review_table_with_ai(image, rows, ask)
            provider_failed = bool(provider_error)
            if not provider_error:
                cache[key] = candidate
            if cache_path and not provider_error:
                from .safeio import atomic_write_json
                atomic_write_json(cache_path, cache)
        if candidate is not None:
            detail = "Accepted cached vision table review; word and number guards passed." if cache_hit else \
                     "Accepted vision table review; word and number guards passed."
            rule = "vision_table_review"
        else:
            if provider_failed:
                detail = "Vision route failed; deterministic table text was retained and the failure was not cached."
                rule = "vision_table_review_failed"
            else:
                detail = "Vision review was rejected; deterministic table text was retained."
                rule = "vision_table_review_rejected"
        reports.append({"rule": rule, "block_id": bid, "page": page_no, "detail": detail,
                        "cache_hit": cache_hit})
    return reports



def join_page_break_tables(document: Any) -> list[str]:
    """Join a table that continues on the next page into one table block (PDF, after extraction).

    Joined only with clear evidence: the continuation is the very next block, on the next page of the same
    chapter, with the same number of columns. A repeated header row on the new page is dropped once. Every
    cell word must survive, or nothing is changed. Returns one note per join for the plan's warnings.
    """
    blocks = getattr(document, "blocks", None)
    if not blocks:
        return []
    notes: list[str] = []
    last_page: dict[int, int] = {}      # a joined table ends on the page of its last part
    i = 0
    while i < len(blocks) - 1:
        first, second = blocks[i], blocks[i + 1]
        end = last_page.get(id(first), _page(first))
        if (_kind(first) == "table" and _kind(second) == "table"
                and getattr(first, "chapter", None) == getattr(second, "chapter", None)
                and end and _page(second) == end + 1):
            a, b = _table_rows(first), _table_rows(second)
            if a and b and _row_width(a) == _row_width(b) >= 2:
                first_lines = [ln for ln in _text(first).split("\n") if ln.strip()]
                lines = [ln for ln in _text(second).split("\n") if ln.strip()]
                # Only discard a header when its original text is identical. Token/bag
                # equality can mistake a reordered (and meaningful) header for a repeat.
                repeated = bool(first_lines and lines and lines[0] == first_lines[0] and len(lines) > 1)
                merged = _text(first).rstrip("\n") + "\n" + "\n".join(lines[1:] if repeated else lines)
                expected = _tokens(_text(first)) + _tokens(_text(second))
                if repeated:
                    expected -= _tokens(lines[0])
                if not expected - _tokens(merged):
                    first.text = merged
                    last_page[id(first)] = _page(second)
                    del blocks[i + 1]
                    notes.append(f"table continued on page {_page(second)} joined with page {end}"
                                 + (" (repeated header removed)" if repeated else ""))
                    continue          # the joined table may continue on yet another page
        i += 1
    return notes
