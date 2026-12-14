"""Merge team for Translate Any Book (task T4).

Deterministic port of legacy/merge.py: combine several translated books on one
subject into ONE neutral book (pipeline.build_book shape), chapter by chapter,
with source labels and no duplicate chapters by normalized title.

No AI is used, so the result is fully testable and no text is silently dropped:
every block of every book is carried over, marked with the book it came from.
"""

from __future__ import annotations

import re

from .pipeline import build_book

_TITLE_NOISE = re.compile(r"[^a-z0-9]+")


def _norm_title(title: str) -> str:
    return _TITLE_NOISE.sub(" ", str(title or "").strip().casefold()).strip()


def merge_books(job_ids, ledger, title: str) -> dict:
    """Merge several translated jobs into one neutral book.

    Chapters are grouped by normalized title across all books, so the same
    chapter from two books becomes a single chapter (never duplicated).  Every
    block keeps its source label (the job it came from); no block text is
    dropped, exact duplicate blocks are kept once.
    """
    books = []
    for job_id in job_ids:
        job = ledger.job(job_id)
        if job is None:
            continue
        books.append((job_id, job, build_book(ledger, job_id, drop_title_heading=False)))

    groups: dict[str, list[tuple[str, dict]]] = {}
    order: list[str] = []
    for job_id, job, book in books:
        label = job.get("title") or job_id
        for ch in book.get("chapters") or []:
            key = _norm_title(ch.get("title")) or f"chapter {ch.get('number')}"
            if key not in groups:
                groups[key] = []
                order.append(key)
            groups[key].append((label, ch))

    merged: list[dict] = []
    for index, key in enumerate(order, 1):
        members = groups[key]
        chapter_title = members[0][1].get("title") or f"Section {index}"
        blocks: list[dict] = []
        seen: set[tuple[str, str]] = set()
        for label, ch in members:
            for b in ch.get("blocks") or []:
                text = b.get("text", "")
                dedupe_key = (str(b.get("id")), text)
                if dedupe_key in seen:
                    continue  # exact duplicate block: keep one copy
                seen.add(dedupe_key)
                nb = dict(b)
                nb["text"] = f"{text} [{label}]" if text else text
                nb["book"] = label
                blocks.append(nb)
        merged.append({"number": index, "title": chapter_title, "blocks": blocks})

    src_lang = books[0][2].get("source_language", "auto") if books else "auto"
    tgt_lang = books[0][2].get("language", "id") if books else "id"
    return {
        "title": title,
        "language": tgt_lang,
        "source_language": src_lang,
        "status": "merged_draft",
        "source_sha256": "",
        "generator": "Translate Any Book",
        "chapters": merged,
    }
