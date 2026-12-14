"""Reading-order repair for PDF extractions (Task P-2).

Pure, deterministic, no AI.  A PDF's reading order often cuts one paragraph into
several blocks (across blocks, pages or columns).  :func:`repair` joins those
pieces again and :func:`split_ratio` reports how much is still cut.

Watermark/URL stripping is deliberately *not* done here (legal reasons): URLs
are left exactly as they are.
"""

from __future__ import annotations

import re
from dataclasses import replace

from .extraction import Block, Document

# Sentence punctuation that means a paragraph is finished.
END = re.compile(r'[.!?:;)\]"”]\s*$')
_LOWERCASE_START = re.compile(r"\s*[a-z]")
_NO_TEXT_LAYER = re.compile(r"^\s*page\s+(\d+)\s*:\s*no text layer", re.IGNORECASE)

# Legacy threshold (rejoin.py): above this share of split paragraphs, review.
SPLIT_RATIO_THRESHOLD = 0.08


def _ends_sentence(text: str) -> bool:
    return bool(END.search(text or ""))


def _starts_lowercase(text: str) -> bool:
    return bool(_LOWERCASE_START.match(text or ""))


def _unresolved_pages(doc: Document) -> set[int]:
    """Pages that still need OCR: their text is missing, so they cannot be crossed."""
    pages: set[int] = set()
    for warning in doc.warnings:
        match = _NO_TEXT_LAYER.match(warning or "")
        if match:
            pages.add(int(match.group(1)))
    return pages


def _adjacent(a: Block, b: Block, unresolved: set[int]) -> bool:
    """True when *b* may continue *a*: same chapter, no missing page in between.

    Merging across a chapter boundary or over a page that still needs OCR
    re-attaches text to the wrong place and exports it out of reading order.
    """
    if a.chapter != b.chapter:
        return False
    if a.page is None or b.page is None:
        return True
    low, high = sorted((a.page, b.page))
    return not any(page in unresolved for page in range(low, high + 1))


def split_ratio(doc: Document) -> float:
    """Share of paragraph blocks that end mid-sentence while the next block
    continues in lowercase (port of the legacy ``rejoin.split_ratio``).

    Only adjacent blocks inside one chapter are counted, so text that is merely
    cut by a chapter break or an unresolved page is not reported as split and
    is never joined by :func:`repair`.
    """
    n = tot = 0
    blocks = doc.blocks
    unresolved = _unresolved_pages(doc)
    for a, b in zip(blocks, blocks[1:]):
        if a.kind != "paragraph" or not _adjacent(a, b, unresolved):
            continue
        tot += 1
        if not _ends_sentence(a.text) and _starts_lowercase(b.text):
            n += 1
    return n / max(tot, 1)


def split_candidates(doc: Document) -> list[dict]:
    """Return the adjacent PDF paragraph pairs that contribute to ``split_ratio``."""
    unresolved = _unresolved_pages(doc)
    findings = []
    for left, right in zip(doc.blocks, doc.blocks[1:]):
        if (left.kind == right.kind == "paragraph" and _adjacent(left, right, unresolved)
                and not _ends_sentence(left.text) and _starts_lowercase(right.text)):
            findings.append({"left": left.id, "right": right.id, "page": left.page or right.page})
    return findings


def _content_chars(blocks: list[Block]) -> int:
    """Number of characters that are not whitespace."""
    return sum(len(re.sub(r"\s", "", b.text)) for b in blocks)


def repair(doc: Document) -> tuple[Document, dict]:
    """Join paragraphs split mid-sentence and report what changed.

    A paragraph block ``A`` that does not end in sentence punctuation followed
    by a paragraph block ``B`` starting lowercase is merged into ``A`` (``A``
    keeps its id).  ``"swal-"`` + ``"lowed"`` becomes ``"swallowed"`` only when
    the characters on both sides of the hyphen are letters.
    """
    before = split_ratio(doc)
    unresolved = _unresolved_pages(doc)

    out: list[Block] = []
    merged: list[str] = []
    dehyphenated = 0

    for block in doc.blocks:
        prev = out[-1] if out else None
        if (
            prev is not None
            and prev.kind == "paragraph"
            and block.kind == "paragraph"
            and _adjacent(prev, block, unresolved)
            and not _ends_sentence(prev.text)
            and _starts_lowercase(block.text)
        ):
            left = prev.text.rstrip()
            right = block.text.lstrip()
            if (
                left.endswith("-")
                and len(left) >= 2
                and left[-2].isalpha()
                and right[:1].isalpha()
            ):
                text = left[:-1] + right  # "swal-" + "lowed" -> "swallowed"
                dehyphenated += 1
            else:
                text = (left + " " + right).strip()
            out[-1] = replace(prev, text=text)
            merged.append(block.id)
            continue
        out.append(block)

    result = Document(
        title=doc.title,
        source_path=doc.source_path,
        source_sha256=doc.source_sha256,
        format=doc.format,
        blocks=out,
        warnings=list(doc.warnings),
        chapters=list(doc.chapters),
    )

    # Never drop text: every non-whitespace character must survive.  A
    # line-break hyphen is typography, not content, so each dehyphenated join
    # removes exactly one hyphen and nothing else.
    before_chars = _content_chars(doc.blocks)
    after_chars = _content_chars(result.blocks)
    assert after_chars == before_chars - dehyphenated, (
        f"text lost during repair: {before_chars} -> {after_chars} "
        f"({dehyphenated} dehyphenated joins)"
    )

    after = split_ratio(result)
    needs_review = after > SPLIT_RATIO_THRESHOLD
    warnings: list[str] = []
    if needs_review:
        warnings.append(
            f"split_ratio {after:.3f} > {SPLIT_RATIO_THRESHOLD}: paragraphs still "
            "cut mid-sentence - check reading order or run OCR"
        )

    report = {
        "merged": merged,
        "merged_count": len(merged),
        "dehyphenated": dehyphenated,
        "split_ratio_before": before,
        "split_ratio_after": after,
        "needs_review": needs_review,
        "warnings": warnings,
    }
    return result, report
