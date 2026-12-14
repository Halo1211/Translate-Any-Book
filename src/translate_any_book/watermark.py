"""Watermark / stamp removal for extracted text (deterministic, no AI).

Many legitimate PDFs (publisher portals, library downloads, licensed copies) stamp every page with a URL,
"Downloaded from ...", "Licensed to ..." or similar. Left in place, those lines get translated as if they were
book content and pollute the result. This module removes such lines from the *extracted text only*:
the original file is never modified, and every removed line is reported (nothing disappears silently).
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import replace

STAMP_PATTERNS = [
    r"^\s*(?:https?://|www\.)\S+\s*$",                                   # bare URL
    r"^\s*[\w.-]+\.(?:com|net|org|ir|ru|info|io|co|edu|xyz|me|in|cn)/?\s*$",  # bare domain
    r"^\s*(?:downloaded|accessed|retrieved|printed)\s+(?:from|by|on)\b.{0,120}$",
    r"^\s*(?:licensed|provided|prepared)\s+(?:to|for|by)\b.{0,120}$",
    r"^\s*(?:for\s+personal\s+use\s+only|not\s+for\s+(?:re)?distribution|do\s+not\s+distribute)\b.{0,80}$",
    r"^\s*(?:this\s+(?:copy|document|pdf)\s+(?:belongs|is\s+licensed|was\s+downloaded))\b.{0,120}$",
    r"^\s*(?:copyright|©)\s.{0,60}(?:all\s+rights\s+reserved)?\s*$",
    r"^\s*(?:diunduh|didownload)\s+(?:dari|oleh)\b.{0,120}$",              # Indonesian portals
]
_STAMP = [re.compile(p, re.I) for p in STAMP_PATTERNS]


def _norm(line: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"\d+", "#", line.strip().casefold()))


def looks_like_stamp(line: str) -> bool:
    return any(p.match(line) for p in _STAMP)


def find_watermarks(blocks, *, min_pages: int = 3, min_fraction: float = 0.3, extra_patterns=()) -> dict[str, int]:
    """Return {normalised line: number of pages} for stamp-like lines repeated on many pages.

    A line counts only if it (a) looks like a stamp and repeats on >= min_pages pages and >= min_fraction of
    pages with text, or (b) matches a user-supplied extra pattern (any number of pages).
    User patterns run against the actual line (they may contain dates or \\d), not against the digit-normalised
    form; the normalised line stays the grouping key so all variants of one stamp are removed together."""
    extra = [re.compile(p, re.I) for p in extra_patterns]
    pages_per_line: dict[str, set] = defaultdict(set)
    user_hits: set[str] = set()
    pages = set()
    for b in blocks:
        page = b.page if b.page is not None else b.chapter
        pages.add(page)
        for line in b.text.splitlines():
            if line.strip():
                key = _norm(line)
                pages_per_line[key].add(page)
                if any(p.search(line.strip()) or p.search(key) for p in extra):
                    user_hits.add(key)
    total = max(1, len(pages))
    found = {}
    for norm, pg in pages_per_line.items():
        if norm in user_hits:
            found[norm] = len(pg)
        elif looks_like_stamp(norm) and len(pg) >= min_pages and len(pg) / total >= min_fraction:
            found[norm] = len(pg)
    return found


def strip_watermarks(doc, *, enabled: bool = True, min_pages: int = 3, min_fraction: float = 0.3,
                     extra_patterns=()):
    """Return (new_doc, report). report = {"removed": {line: pages}, "lines_removed": n, "blocks_dropped": [...]}.
    Blocks that become empty are dropped; every removal is listed in the report and in doc.warnings."""
    report = {"removed": {}, "lines_removed": 0, "blocks_dropped": []}
    if not enabled:
        return doc, report
    marks = find_watermarks(doc.blocks, min_pages=min_pages, min_fraction=min_fraction,
                            extra_patterns=extra_patterns)
    if not marks:
        return doc, report
    new_blocks = []
    removed = Counter()
    for b in doc.blocks:
        kept = []
        for line in b.text.splitlines():
            if line.strip() and _norm(line) in marks:
                removed[line.strip()] += 1
                continue
            kept.append(line)
        text = "\n".join(kept).strip()
        if not text:
            report["blocks_dropped"].append(b.id)
            continue
        new_blocks.append(replace(b, text=text) if text != b.text else b)
    report["removed"] = dict(removed)
    report["lines_removed"] = sum(removed.values())
    warnings = list(doc.warnings) + [f"watermark removed ({n}x): {line[:80]}" for line, n in removed.items()]
    return replace(doc, blocks=new_blocks, warnings=warnings), report
