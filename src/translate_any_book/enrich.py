"""Enrichment team for Translate Any Book (task T4).

Generic, book- and language-neutral ports of the legacy tools:

* legacy/coverage.py   -> coverage_report(ledger, job_id, doc)
    Prove every sentence of the ORIGINAL source exists in the exported
    translation: sentence split, numbers+length signature per sentence, match
    against the translated corpus from the ledger (block/chunk ids), and report
    missing sentences with their page.
* legacy/summary.py    -> summarize_sections(book, provider)
    3-7 bullet "Summary" box per long section; accepted only when every number
    in the summary appears in that section's translated text.
* legacy/emphasize.txt -> emphasize(text, langpack) / audit_emphasis(text, langpack)
    ==highlight== dose/frequency/energy/depth number+unit spans and **bold**
    warning words from the language pack; audit rejects unhighlighted important
    numbers and empty highlights.
* legacy/cmd_polish.txt -> polish_sample(ledger, job_id, provider, n=60)
    Language-editor polish of a random sample; accepted only when
    checks.check_block on the polished text adds no new finding.

No real book text is ever printed or stored; tests use synthetic PDFs/EPUBs
generated in tmp_path. No network calls are made.
"""

from __future__ import annotations

import json
import hashlib
import re
import random
import zipfile
from difflib import SequenceMatcher
from pathlib import Path

import pymupdf

from . import checks

_NUM = re.compile(r"\d+(?:[.,]\d+)?")
# A sentence ends at ., ! or ? followed by whitespace and a non-lowercase word character (any script), and at
# CJK full stops (which are followed by no space).  The old ASCII-only lookahead split no Chinese/Japanese/
# Arabic/Cyrillic sentence at all (finding 30).
_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[^\Wa-z])")
_CJK_SENT_SPLIT = re.compile(r"(?<=[。！？])\s*")
_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af\uf900-\ufaff]")
_STRUCTURAL_STARTS = ("#", "![[", "|", "---", "*")

# Dose / frequency / energy / depth / duration: a number with its unit. Universal units live here; words for
# units (minutes, menit, jam, ...) come from the language pack's "measure_units" list.
_BASE_UNITS = ["mg", "mcg", "µg", "μg", "ug", "g", "kg", "ml", "mL", "l", "L", "dl", "mmHg", "kPa", "J", "kJ",
               "kcal", "cm", "mm", "m", "km", "IU", "mEq", "mmol", "µmol", "mol", "bpm", "%", "°C", "°F", "°",
               "mV", "ms", "s", "h", "min", "Hz", "W"]
POLISH_BATCH_SIZE = 20


def _measure_rx(units=()) -> re.Pattern:
    all_units = sorted({u for u in [*_BASE_UNITS, *units] if u}, key=len, reverse=True)
    return re.compile(
        r"(?<![\w.,])"
        r"([-+]?\d+(?:[.,]\d+)?(?:\s*[-–]\s*\d+(?:[.,]\d+)?)?)\s*"
        r"(" + "|".join(re.escape(u) for u in all_units) + r")(?![\w])",
        re.I,
    )


_MEASURE = _measure_rx(["liters", "litres", "liter", "litre", "hour", "hours", "hr", "hrs", "day", "days",
                        "minute", "minutes", "joule", "joules"])
_REFERENCE = re.compile(r"\bet al\b|\bdoi\b|https?://")


def _norm_words(text: str) -> list[str]:
    """Case-folded content words, Unicode aware (CJK characters become single tokens)."""
    text = re.sub(r"\s+", " ", text or "").casefold()
    out: list[str] = []
    for token in _WORD.findall(text):
        buf: list[str] = []
        for ch in token:
            if _CJK.match(ch):
                if buf:
                    out.append("".join(buf))
                    buf = []
                out.append(ch)
            else:
                buf.append(ch)
        if buf:
            out.append("".join(buf))
    return [w for w in out if _CJK.match(w) or len(w) > 1]


def _bigrams(words):
    return {" ".join(words[i : i + 2]) for i in range(len(words) - 1)}


def _trigrams(words):
    return {" ".join(words[i : i + 3]) for i in range(len(words) - 2)}


def _signature(sentence: str):
    """Numbers + length signature of a sentence: canonical numbers and word count.

    Kept for the report only.  It is NOT proof that text was extracted: two unrelated sentences of equal
    length with the same numbers share a signature (finding 29).
    """
    nums = tuple(sorted(m.replace(",", ".") for m in _NUM.findall(sentence or "")))
    return (nums, len(_norm_words(sentence)))


def _sentences(text: str, *, min_words: int = 8):
    """Yield content sentences (>= 8 content words/tokens) from a block of text."""
    parts: list[str] = []
    for section in (text or "").split("\u2029"):
        section = re.sub(r"\s+", " ", section)
        for part in _CJK_SENT_SPLIT.split(section):
            parts.extend(_SENT_SPLIT.split(part))
    for s in parts:
        s = s.strip()
        if len(_norm_words(s)) >= min_words:
            yield s


def _gram_positions(words: list[str]) -> dict[str, list[int]]:
    positions: dict[str, list[int]] = {}
    for i in range(len(words) - 2):
        positions.setdefault(" ".join(words[i : i + 3]), []).append(i)
    return positions


def _ordered_evidence(sentence: str, words: list[str], positions: dict[str, list[int]],
                      ratio: float = 0.9) -> bool:
    """True only when *sentence* occurs in *words* in order.

    Matching is against the document's token stream (never a global bag of words) and, when the text is not
    byte-identical, against a local window around the rarest shared trigram.  Numbers and length alone never
    count (finding 29).
    """
    w = _norm_words(sentence)
    n = len(w)
    if n == 0:
        return True
    if n < 3:
        return " ".join(w) in " ".join(words)
    grams = [(i, " ".join(w[i : i + 3])) for i in range(n - 2)]
    grams = [(i, g) for i, g in grams if g in positions]
    if not grams:
        return False
    grams.sort(key=lambda item: len(positions[item[1]]))
    i, gram = grams[0]
    checked = 0
    for pos in positions[gram][:400]:
        start = pos - i
        if start < 0:
            continue
        window = words[start : start + n]
        if tuple(window) == tuple(w):
            return True
        if abs(len(window) - n) <= max(2, n // 5):
            checked += 1
            if SequenceMatcher(None, w, window, autojunk=False).ratio() >= ratio:
                return True
            if checked >= 40:
                break
    return False


_YEAR = re.compile(r"\b(?:19|20)\d\d\b")
_REFERENCE = re.compile(r"\bet al\b|\bdoi\b|https?://", re.I)


def _is_reference_page(text: str) -> bool:
    """Bibliography/reference pages are not book content (no book-specific rules).

    One URL, DOI or ``et al`` in normal prose is not proof of a bibliography: most measurable sentences must
    look bibliographic before a page is skipped (finding 31).
    """
    text = text or ""
    if len(_YEAR.findall(text)) > 25:
        return True
    sents = list(_sentences(text))
    if sents:
        # Cite markers only: bare years are ordinary prose in history books and must not skip a page.
        ref_like = sum(1 for s in sents if _REFERENCE.search(s))
        return len(sents) >= 2 and ref_like >= 0.6 * len(sents)
    # No long sentence at all: only a dense run of citation markers is a bibliography.
    return len(_REFERENCE.findall(text)) >= 3


def _source_pages(doc):
    """Yield (label, page, text) from the ORIGINAL source file.

    pdf: page text with running headers/footers removed (lines printed on most
    pages are not book content).  epub: each xhtml document in zip order.
    """
    path = Path(doc.source_path)
    fmt = (getattr(doc, "format", "") or path.suffix.lstrip(".")).lower()
    if fmt in ("txt", "md", "markdown"):
        text = path.read_bytes().decode("utf-8-sig", errors="replace")
        if fmt != "txt":   # markup is not book text
            text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text)            # images
            text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)          # links -> their text
            text = re.sub(r"(?m)^\s{0,3}(#{1,6}|>|[-*+]|\d+[.)])\s+", "", text)
            text = re.sub(r"[*_`|]+", " ", text)
        yield path.name, None, text
        return
    if fmt in ("html", "htm"):
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(path.read_bytes(), "html.parser")
        for tag in soup(["script", "style", "head", "nav"]):
            tag.decompose()
        yield path.name, None, soup.get_text("\n")
        return
    if fmt == "docx":
        from xml.etree import ElementTree as ET
        w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        with zipfile.ZipFile(path) as z:
            root = ET.fromstring(z.read("word/document.xml"))
        paras = ["".join(t.text or "" for t in p.iter(w + "t")) for p in root.iter(w + "p")]
        yield path.name, None, "\n".join(paras)
        return
    if fmt == "pdf":
        with pymupdf.open(str(path)) as pdf:
            pages = [page.get_text() for page in pdf]
        freq: dict[str, int] = {}
        for t in pages:
            for line in set(t.split("\n")):
                line = line.strip()
                if len(line) > 20:
                    freq[line] = freq.get(line, 0) + 1
        common = {line for line, n in freq.items() if n >= max(3, len(pages) // 2)}
        for i, t in enumerate(pages):
            lines = [line for line in t.split("\n") if line.strip() not in common]
            yield f"page {i + 1}", i + 1, "\n".join(lines)
    elif fmt == "epub":
        from bs4 import BeautifulSoup
        with zipfile.ZipFile(path) as z:
            names = sorted(n for n in z.namelist() if re.search(r"\.x?html?$", n, re.I))
            for name in names:
                soup = BeautifulSoup(z.read(name), "html.parser")
                # navigation (EPUB3 nav file, and mini tables of contents INSIDE chapters) is not book content;
                # remove the elements, never the whole file (regression 2026-12-14: chapters with a mini-TOC
                # were skipped entirely)
                if re.search(r"(^|/)(nav|toc)\.x?html?$", name, re.I):
                    continue
                for tag in soup.find_all(attrs={"epub:type": re.compile(r"\b(toc|landmarks|page-list)\b")}):
                    tag.decompose()
                for tag in soup(["script", "style", "head"]):
                    tag.decompose()
                for heading in soup.find_all(re.compile(r"^h[1-6]$")):
                    # A heading without punctuation is a separate reading unit.
                    heading.insert_before("\u2029")
                    heading.insert_after("\u2029")
                yield name, None, soup.get_text("\n")


# --------------------------------------------------------------------------- #
# coverage: every sentence of the ORIGINAL source must be in the export
# --------------------------------------------------------------------------- #

def _image_gap_evidence(doc, missing: list[dict]) -> None:
    """Annotate, but never waive, missing PDF sentences whose source geometry overlaps a picture/drawing."""
    if (getattr(doc, "format", "") or Path(doc.source_path).suffix.lstrip(".")).lower() != "pdf" or not missing:
        return
    try:
        pdf = pymupdf.open(str(doc.source_path))
    except (OSError, RuntimeError):
        return
    try:
        for item in missing:
            page_no = item.get("page")
            if not page_no or not 1 <= int(page_no) <= len(pdf):
                continue
            page = pdf[int(page_no) - 1]
            source_words = _norm_words(item["sentence"])
            candidates = []
            for block in page.get_text("blocks"):
                if len(block) < 5 or not str(block[4]).strip():
                    continue
                block_words = _norm_words(str(block[4]))
                if not source_words or not block_words:
                    continue
                score = SequenceMatcher(None, source_words, block_words, autojunk=False).ratio()
                if score >= 0.62:
                    candidates.append((score, pymupdf.Rect(block[:4])))
            if not candidates:
                continue
            _score, sentence_rect = max(candidates, key=lambda pair: pair[0])
            regions = []
            for index, info in enumerate(page.get_image_info(), 1):
                rect = pymupdf.Rect(info["bbox"])
                if rect.intersects(sentence_rect):
                    regions.append({"asset_ref": f"p{page_no}-image{index}",
                                    "kind": "image", "bbox": [round(x, 2) for x in rect]})
            for index, drawing in enumerate(page.get_drawings(), 1):
                rect = pymupdf.Rect(drawing["rect"])
                if rect.get_area() > 25 and rect.intersects(sentence_rect):
                    regions.append({"asset_ref": f"p{page_no}-drawing{index}",
                                    "kind": "drawing_or_table", "bbox": [round(x, 2) for x in rect]})
            if regions:
                item["image_gap"] = {
                    "classification": "possible_text_inside_figure_or_table",
                    "sentence_bbox": [round(x, 2) for x in sentence_rect],
                    "regions": regions[:5],
                    "resolved": False,
                    "note": "Still unresolved: confirm the matching exported asset or record a human-checked exception.",
                }
    finally:
        pdf.close()


def coverage_report(
    ledger, job_id, doc, limit: int = 40, notes_dir=None,
    box_count_measured: bool = True, *, image_gap_review: bool = True,
) -> dict:
    """Prove completeness in two steps that never compare different languages.

    1. Extraction: every sentence of the ORIGINAL file (PDF page text / EPUB xhtml) is found among the
       extracted source blocks (same language: numbers+length signature or word n-gram overlap).
    2. Translation: every extracted block has a non-empty translation in the ledger, is not marked
       [UNTRANSLATED], and keeps the same numbers as its source block.
    """
    from .checks import numbers as _numbers

    src_words: list[str] = []
    blocks_on_page: dict[int, list[str]] = {}
    for b in doc.blocks:
        text = b.get("text", "") if isinstance(b, dict) else b.text
        page = b.get("page") if isinstance(b, dict) else b.page
        block_id = b.get("id", "") if isinstance(b, dict) else b.id
        src_words.extend(_norm_words(text))
        if page is not None:
            blocks_on_page.setdefault(int(page), []).append(block_id)
    gram_positions = _gram_positions(src_words)

    total = found = skipped = 0
    skipped_preserved = 0
    preserved_reference_text = [
        " ".join(_norm_words(item.get("text", "")))
        for item in (getattr(doc, "skipped_content", None) or [])
        if item.get("reason") == "bibliography/reference section"
    ]
    missing = []
    source_problem = None
    source_has_text = False
    try:
        pages = list(_source_pages(doc))
    except (OSError, zipfile.BadZipFile, KeyError) as e:   # original moved, deleted or replaced
        pages, source_problem = [], f"{type(e).__name__}: {e}"
    for where, page, text in pages:
        if (text or "").strip():
            source_has_text = True
        if _is_reference_page(text):
            skipped += 1
            continue
        sentences = list(_sentences(text))
        if not sentences and "\u2029" in text:
            # Short EPUB sections can still have enough words for ordered evidence.
            sentences = list(_sentences(text, min_words=6))
        for s in sentences:
            sentence_words = _norm_words(s)
            normalized_sentence = " ".join(sentence_words)
            if len(sentence_words) >= 3 and any(
                normalized_sentence in reference for reference in preserved_reference_text
            ):
                skipped_preserved += 1
                continue
            total += 1
            ok = _ordered_evidence(s, src_words, gram_positions)
            if ok:
                found += 1
            else:
                missing.append({"where": where, "page": page, "sentence": s, "signature": _signature(s),
                                "blocks": blocks_on_page.get(page, [])[:5] if page is not None else []})

    blocks_total = translated = 0
    untranslated, number_mismatch = [], []
    for c in ledger.chunks(job_id):
        tr = c["translation"] or {}
        for b in c["blocks"]:
            blocks_total += 1
            t = (tr.get(str(b["id"])) or "").strip()
            if not t or t.startswith("[UNTRANSLATED]"):
                untranslated.append({"block_id": b["id"], "page": b.get("page"), "chunk": c["id"]})
                continue
            translated += 1
            if _numbers(b.get("text", "")) != _numbers(t):
                number_mismatch.append({"block_id": b["id"], "page": b.get("page"), "chunk": c["id"]})

    source_box_count = sum(
        1 for block in doc.blocks
        if (block.get("kind") if isinstance(block, dict) else getattr(block, "kind", None)) == "box"
        and int((block.get("level", 0) if isinstance(block, dict)
                 else getattr(block, "level", 0)) or 0) == 0
    ) if box_count_measured else None
    notes_box_count = None
    box_count_problem = None
    if notes_dir is not None:
        from pathlib import Path
        root = Path(notes_dir)
        if root.is_dir():
            notes_box_count = 0
            for note in root.rglob("*.md"):
                relative_parts = {part.lower() for part in note.relative_to(root).parts}
                if (note.name == "00 - Layout report.md"
                        or "formats" in relative_parts or ".layout-backup" in relative_parts):
                    continue
                try:
                    content = note.read_text(encoding="utf-8")
                except OSError:
                    continue
                notes_box_count += sum(
                    1 for line in content.splitlines()
                    for match in [re.match(r"^[ \t]*>[ \t]*\[!([^\]]+)\]", line)]
                    if match
                    if match.group(1).strip().lower() == "note"
                )
        else:
            box_count_problem = "exported notes directory is unavailable"
    else:
        box_count_problem = "exported notes were not found"
    box_counts = {
        "source": source_box_count,
        "notes": notes_box_count,
        "missing": (
            max(0, source_box_count - notes_box_count)
            if notes_box_count is not None and source_box_count is not None else None
        ),
        "extra": (
            max(0, notes_box_count - source_box_count)
            if notes_box_count is not None and source_box_count is not None else None
        ),
        "problem": box_count_problem,
    }

    if image_gap_review:
        _image_gap_evidence(doc, missing)
    return {
        "source_problem": source_problem,
        "source_has_text": source_has_text,
        "source_sentences": total,
        "found_in_extraction": found,
        "skipped_reference_pages": skipped,
        "skipped_reference_sentences": skipped_preserved,
        "skipped_reference_text_blocks": len(getattr(doc, "skipped_content", None) or []),
        "extraction_coverage_percent": round(100 * found / total, 2) if total else None,   # None = not measured
        "missing_from_extraction": len(missing),
        "missing": missing[:limit],
        "image_gap_candidates": sum(bool(item.get("image_gap")) for item in missing),
        "blocks_total": blocks_total,
        "blocks_translated": translated,
        "translation_coverage_percent": round(100 * translated / max(blocks_total, 1), 2),
        "untranslated": untranslated[:limit],
        "untranslated_count": len(untranslated),
        "number_mismatch": number_mismatch[:limit],
        "number_mismatch_count": len(number_mismatch),
        "box_counts": box_counts,
    }


# --------------------------------------------------------------------------- #
# summary: 3-7 bullet "Summary" box per long section
# --------------------------------------------------------------------------- #

def _iter_sections(chapter: dict):
    """Split a chapter into sections; a new section starts at each heading."""
    cur = None
    for b in chapter.get("blocks", []):
        if b.get("kind") == "heading":
            if cur is not None:
                yield cur
            cur = {"title": b.get("text", ""), "blocks": [b]}
        else:
            if cur is None:
                cur = {"title": "(unnamed section)", "blocks": []}
            cur["blocks"].append(b)
    if cur is not None:
        yield cur


def _section_text(section: dict) -> str:
    parts = []
    for b in section["blocks"]:
        if b.get("kind") in ("paragraph", "list_item", "table", "caption"):
            parts.append(b.get("text", ""))
    return "\n".join(parts)


def _ask_summary(provider, title: str, text: str):
    prompt = (
        "<task>summary</task>\n"
        "You are a reviewer writing a short \"Summary\" box for one book section.\n"
        f"Section title: {title}\n\n"
        f"{text}\n\n"
        "Write 3-7 key points to remember: actions, numbers/doses/limits, "
        "sequence of steps, warnings. Each point one short sentence (max 25 "
        "words). Use ONLY facts in the text; copy numbers and units exactly. "
        "Do not add facts from outside the text.\n"
        'Reply with ONE JSON object only: {"points": ["...", "..."]}'
    )
    try:
        result = provider.run("summary", prompt, 60)
    except Exception:
        return None
    raw = result.text if hasattr(result, "text") else str(result)
    try:
        obj = json.loads(raw)
    except (ValueError, TypeError):
        return None
    pts = obj.get("points") if isinstance(obj, dict) else None
    if not isinstance(pts, list) or not 3 <= len(pts) <= 7:
        return None
    pts = [str(p).strip() for p in pts if str(p).strip()]
    if not 3 <= len(pts) <= 7:
        return None
    return pts


def _measure_pairs(text: str) -> set[tuple[str, str]]:
    """Normalized (number, unit) pairs, so a number from unrelated units cannot validate a dose (finding 32)."""
    pairs: set[tuple[str, str]] = set()
    for m in _MEASURE.finditer(text or ""):
        number = re.sub(r"\s+", "", m.group(1)).replace(",", ".")
        number = number.replace("\u2013", "-").replace("\u2014", "-")
        pairs.add((number, m.group(2).casefold()))
    return pairs


def _numbers_ok(points: list[str], source_text: str) -> bool:
    source_pairs = _measure_pairs(source_text)
    source_nums = {n.replace(",", ".") for n in _NUM.findall(source_text)}
    for p in points:
        point_pairs = _measure_pairs(p)
        if not point_pairs <= source_pairs:
            return False
        measured = {number for number, _unit in point_pairs}
        for n in _NUM.findall(p):
            n = n.replace(",", ".")
            if n in measured:
                continue
            if n not in source_nums:
                return False
        if _local_measure_contradiction(p, source_text):
            return False
    return True


_ABSENCE_CLAIM = re.compile(
    r"\b(?:not\s+(?:stated|specified|reported|mentioned|provided)|no\s+(?:dose|amount|limit|value|"
    r"number|duration|evidence|information)\b|none\s+(?:is|was|were)\s+(?:given|stated|reported)|"
    r"(?:tidak|belum)\s+(?:disebutkan|dinyatakan|dicantumkan|dilaporkan|tersedia)|"
    r"tidak\s+ada\s+(?:dosis|jumlah|batas|nilai|angka|durasi|bukti|informasi))\b",
    re.I,
)

_MEASURE_CONTEXT_STOP = {"with", "from", "that", "this", "they", "their", "then", "than", "into", "over",
                         "under", "give", "take", "use", "used", "daily", "each", "every", "patient",
                         "for", "per", "day", "hour", "hours", "adult", "adults", "not", "exceed",
                         "mg", "mcg", "ug", "g", "kg", "ml", "l"}


def _nearby_terms(text: str, position: int, radius: int = 32) -> set[str]:
    words = set(re.findall(r"[a-z]{3,}", (text or "")[max(0, position - radius):position + radius].casefold()))
    return words - _MEASURE_CONTEXT_STOP


def _local_measure_contradiction(point: str, source_text: str) -> bool:
    """Reject a summary number that conflicts with a nearby value for the same topic and unit."""
    for point_match in _MEASURE.finditer(point or ""):
        pnum = re.sub(r"\s+", "", point_match.group(1)).replace(",", ".")
        punit = point_match.group(2).casefold()
        topics = _nearby_terms(point, point_match.start())
        if not topics:
            continue
        for source_match in _MEASURE.finditer(source_text or ""):
            snum = re.sub(r"\s+", "", source_match.group(1)).replace(",", ".")
            if source_match.group(2).casefold() != punit or snum == pnum:
                continue
            if topics & _nearby_terms(source_text, source_match.start()):
                return True
    return False


def _absence_claims_ok(points: list[str], source_text: str) -> bool:
    """Absence claims need direct textual evidence; nearby numbers cannot silently contradict them."""
    for point in points:
        if not _ABSENCE_CLAIM.search(point):
            continue
        if not _ABSENCE_CLAIM.search(source_text or ""):
            return False
        # A summary claiming no dose/limit while the section supplies one is unsafe even
        # if the same section also discusses unrelated measurements.
        topic = re.search(r"\b(dose|amount|limit|value|number|duration)\b", point, re.I)
        if topic:
            source_topic = re.compile(
                rf"\b{re.escape(topic.group(1))}\b.{{0,50}}\d|\d.{{0,50}}\b{re.escape(topic.group(1))}\b",
                re.I | re.S,
            )
            if source_topic.search(source_text or ""):
                return False
    return True


def summarize_sections(book: dict, provider, min_chars: int = 800) -> dict:
    """Optional AI summary per long section.

    Returns {section_title: [points]}; a section maps to None when the summary
    cannot be trusted (bad shape, wrong number of points, or a number that does
    not appear in the section text).  With no provider, returns {}.
    """
    summaries: dict = {}
    if provider is None:
        return summaries
    for chapter in book.get("chapters", []) or []:
        for section in _iter_sections(chapter):
            text = _section_text(section)
            if len(text) < min_chars:
                continue
            title = section.get("title") or f"chapter {chapter.get('number')}"
            pts = _ask_summary(provider, title, text)
            # Repeated headings ("Introduction" in several chapters) must not overwrite: give each a stable
            # unique key (finding 33).
            key = title
            n = 2
            while key in summaries:
                key = f"{title} ({n})"
                n += 1
            summaries[key] = pts if (pts is not None and _numbers_ok(pts, text)
                                     and _absence_claims_ok(pts, text)) else None
    return summaries


def summary_section_report(book: dict, summaries: dict, *, provider_available: bool,
                           min_chars: int = 800) -> list[dict]:
    """Report every section, including sections skipped before a provider call."""
    report = []
    seen: dict[str, int] = {}
    for chapter in book.get("chapters", []) or []:
        for section in _iter_sections(chapter):
            title = section.get("title") or f"chapter {chapter.get('number')}"
            seen[title] = seen.get(title, 0) + 1
            key = title if seen[title] == 1 else f"{title} ({seen[title]})"
            text = _section_text(section)
            if len(text) < min_chars:
                status = "skipped_short"
            elif not provider_available:
                status = "failed_no_provider"
            elif summaries.get(key):
                status = "accepted"
            else:
                status = "rejected_or_failed"
            inputs = [b for b in section.get("blocks", []) if b.get("id")]
            report.append({
                "section": key,
                "chapter": chapter.get("number"),
                "status": status,
                "source_block_ids": [str(b["id"]) for b in inputs],
                "translation_hashes": {
                    str(b["id"]): hashlib.sha256(str(b.get("text") or "").encode("utf-8")).hexdigest()
                    for b in inputs
                },
            })
    return report


def attach_summaries(book: dict, summaries: dict) -> dict:
    """Insert accepted summaries into their sections as non-source summary blocks."""
    seen: dict[str, int] = {}
    for chapter in book.get("chapters", []) or []:
        sections = list(_iter_sections(chapter))
        blocks = chapter.get("blocks", [])
        for section in sections:
            title = section.get("title") or f"chapter {chapter.get('number')}"
            seen[title] = seen.get(title, 0) + 1
            key = title if seen[title] == 1 else f"{title} ({seen[title]})"
            points = summaries.get(key)
            if not points:
                continue
            anchor = section["blocks"][0] if section.get("blocks") else None
            if anchor is None:
                continue
            try:
                index = next(i for i, block in enumerate(blocks) if block is anchor or block.get("id") == anchor.get("id"))
            except StopIteration:
                continue
            # A section starts at its heading. Put the callout directly after it; an unnamed section
            # starts at its first body block, so put the callout before that block.
            after_heading = anchor.get("kind") == "heading"
            insert_at = index + 1 if after_heading else index
            blocks.insert(insert_at, {
                "id": f"summary-{chapter.get('number')}-{seen[title]}",
                "kind": "summary",
                "text": "Summary\n" + "\n".join(f"- {point}" for point in points),
                "source": "",
                "level": 0,
                "page": anchor.get("page"),
                "verified": anchor.get("verified", True),
                "image_path": None,
                "anchor_id": anchor.get("id"),
                "after_anchor": after_heading,
                "source_block_ids": [str(b.get("id")) for b in section["blocks"] if b.get("id")],
                "translation_hashes": {
                    str(b.get("id")): hashlib.sha256(str(b.get("text") or "").encode("utf-8")).hexdigest()
                    for b in section["blocks"] if b.get("id")
                },
            })
    return book


# --------------------------------------------------------------------------- #
# emphasis: highlight measures, bold warning words
# --------------------------------------------------------------------------- #

_PROTECTED_RX = (
    re.compile(r"`[^`\n]*`"),            # inline code
    re.compile(r"!?\[[^\]\n]*\]\([^)\n]*\)"),  # Markdown links/images
    re.compile(r"!\[\[[^\]\n]*\]\]"),    # Obsidian image embeds
    re.compile(r"https?://[^\s<>()\[\]{}]+", re.I),  # bare URLs
)
_PLACEHOLDER = re.compile("\x00(\\d+)\x00")


def _protect(line: str) -> tuple[str, list[str]]:
    stored: list[str] = []

    def stash(match):
        stored.append(match.group(0))
        return f"\x00{len(stored) - 1}\x00"

    for rx in _PROTECTED_RX:
        line = rx.sub(stash, line)
    return line, stored


def _restore(line: str, stored: list[str]) -> str:
    return _PLACEHOLDER.sub(lambda m: stored[int(m.group(1))], line)


def emphasize(text: str, langpack: dict) -> str:
    """Highlight measure spans (==...==) and bold warning words (**...**).

    ``langpack`` is a loaded language-pack dict; its ``warning_words`` list
    supplies the words to bold.  Structural lines (headings, images, tables,
    rules, bullets) and lines already containing == are left untouched.  URLs,
    inline code and Markdown link targets are protected: highlighting must never
    rewrite a link destination (finding 34).
    """
    words = [w for w in (langpack or {}).get("warning_words") or []]
    measure = _measure_rx((langpack or {}).get("measure_units") or []) if (langpack or {}).get("measure_units") \
        else _MEASURE
    warn = None
    if words:
        warn = re.compile(
            r"(?<!\*)\b(" + "|".join(re.escape(w) for w in words) + r")\b(?!\*)",
            re.I,
        )
    out = []

    def emphasize_segment(segment: str) -> str:
        if not segment or "==" in segment:
            return segment
        segment, stored = _protect(segment)
        segment = measure.sub(r"==\g<0>==", segment)
        if warn is not None:
            segment = warn.sub(r"**\1**", segment)
        return _restore(segment, stored)

    for line in (text or "").split("\n"):
        stripped = line.strip()
        if stripped.startswith(("#", "![[", "---", "```", "* ")):
            out.append(line)
            continue
        # Tables and callouts are Markdown structure, not opaque lines. Keep
        # their delimiters verbatim while applying the same protected inline
        # emphasis to the actual cell/callout text.
        quote = re.match(r"^(\s{0,3}(?:>\s*)+)", line)
        prefix = quote.group(1) if quote else ""
        body = line[len(prefix):]
        if body.startswith("|"):
            pieces = re.split(r"(?<!\\)(\|)", body)
            out.append(prefix + "".join(
                piece if piece == "|" else emphasize_segment(piece) for piece in pieces
            ))
        elif prefix:
            # Protect the callout marker but still emphasize body text when it
            # shares the same line (the common `> [!note] Give 5 mL` form).
            callout = re.match(r"(\[![\w-]+\])(\s*)(.*)$", body)
            if callout:
                marker, spacing, rest = callout.groups()
                out.append(prefix + marker + spacing + emphasize_segment(rest))
            else:
                out.append(prefix + emphasize_segment(body))
        elif stripped.startswith(("- ", "+ ")) or re.match(r"\d+[.)]\s", stripped):
            marker = re.match(r"^(\s*(?:[-+]\s+|\d+[.)]\s+))", line)
            out.append((marker.group(1) if marker else "") +
                       emphasize_segment(line[len(marker.group(1)):] if marker else line))
        else:
            out.append(emphasize_segment(line))
    return "\n".join(out)


def repair_typography(text: str) -> tuple[str, list[dict]]:
    """Apply conservative, word-preserving post-translation typography repairs."""
    out: list[str] = []
    changes: list[dict] = []
    for line_no, line in enumerate((text or "").splitlines(), 1):
        labels = list(re.finditer(r"(?<!\S)(\d{1,2}[.)]|[a-z][.)])\s+", line, re.I))
        if (len(labels) >= 2 and labels[0].start() == len(line) - len(line.lstrip())
                and re.match(r"\d+[.)]", labels[0].group(1))):
            expected = 1
            valid = True
            for label in labels:
                token = label.group(1)
                if token[0].isdigit():
                    valid = valid and int(token[:-1]) == expected
                    expected += 1
            if valid:
                pieces = []
                for index, label in enumerate(labels):
                    end = labels[index + 1].start() if index + 1 < len(labels) else len(line)
                    pieces.append(line[label.start():end].strip())
                if all(piece for piece in pieces):
                    out.extend(pieces)
                    changes.append({"line": line_no, "rule": "outline_sequence"})
                    continue
        match = re.match(r"^(\s*)(Clinical Note|Clinical Notes)\s*:\s*(\S.*)$", line, re.I)
        if match and not line.lstrip().startswith(">"):
            indent, title, body = match.groups()
            out.extend((f"{indent}> [!note] {title}", f"{indent}> {body}"))
            changes.append({"line": line_no, "rule": "clinical_note_callout"})
            continue
        # Only split short, clearly title-like colon prefixes. Keep punctuation
        # and every original word; ambiguous prose is left alone.
        match = re.match(r"^(\s*)([A-Z][^.!?\n:]{2,55}:)\s+([A-Z].*)$", line)
        if match and not line.lstrip().startswith(("#", ">", "|")):
            indent, heading, body = match.groups()
            out.extend((f"{indent}### {heading[:-1]}", f"{indent}{body}"))
            changes.append({"line": line_no, "rule": "run_in_heading"})
            continue
        out.append(line)
    return "\n".join(out), changes


def chapter_navigation(title: str, chapter: int, body: str,
                       previous: int | None, following: int | None) -> str:
    """Add local chapter metadata, contents links and neighboring chapter links."""
    def link(number):
        return f"[[{number:03d}]]" if number is not None else None

    safe_title = (title or f"Chapter {chapter}").replace('"', '\\"').replace("\n", " ").strip()
    frontmatter = ["---", f'title: "{safe_title}"', f"chapter: {chapter}"]
    if previous is not None:
        frontmatter.append(f'previous: "{link(previous)}"')
    if following is not None:
        frontmatter.append(f'next: "{link(following)}"')
    frontmatter.append("---")

    headings = []
    for line in (body or "").splitlines():
        match = re.match(r"^(#{1,6})\s+(.+?)\s*#*\s*$", line)
        if match:
            heading = match.group(2)
            anchor = re.sub(r"[^\w -]", "", heading.casefold())
            anchor = re.sub(r"\s+", "-", anchor.strip())
            headings.append(f"- [{heading}](#{anchor})")
    contents = ["## Contents", *(headings or ["- No subsections"])]
    nav = " · ".join(item for item in (link(previous), "[[00 - Index]]", link(following)) if item)
    return "\n".join([*frontmatter, "", *contents, "", body.strip(), "", nav, ""])


def _highlight_spans(text: str):
    return [(m.start(), m.end()) for m in re.finditer(r"==(.+?)==", text or "")]


def audit_emphasis(text: str, langpack: dict) -> list[dict]:
    """Reject important numbers without highlight and empty highlights.

    Returns a list of findings {rule, detail}; an empty list means accepted.
    """
    findings: list[dict] = []
    spans = _highlight_spans(text)

    for m in re.finditer(r"==\s*==", text or ""):
        findings.append(
            {"rule": "empty_highlight", "detail": f"empty highlight at char {m.start()}"}
        )

    def inside(pos: int) -> bool:
        return any(a <= pos < b for a, b in spans)

    measure = _measure_rx((langpack or {}).get("measure_units") or []) if (langpack or {}).get("measure_units") \
        else _MEASURE
    for m in measure.finditer(text or ""):
        if not inside(m.start(1)):
            findings.append(
                {
                    "rule": "number_not_highlighted",
                    "detail": f"measure {m.group(0)!r} is not wrapped in ==...==",
                }
            )
    return findings


# --------------------------------------------------------------------------- #
# polish: language editor on a random sample
# --------------------------------------------------------------------------- #

def _polish_payload(items):
    return "<<<SOURCE_JSON\n" + json.dumps(items, ensure_ascii=False) + "\nSOURCE_JSON>>>"


def _job_languages(ledger, job_id, pick, src_lang=None, tgt_lang=None) -> tuple[str, str]:
    """Source and target language packs, obtained independently (finding 28).

    The source side comes from the job settings / explicit argument, or is detected from the SOURCE text.
    It is never taken from the draft or from the detected target language, otherwise an English source and an
    Indonesian draft would both be checked as Indonesian and lost English negations would pass.
    """
    job = ledger.job(job_id) or {}
    try:
        settings = json.loads(job.get("settings_json") or "{}")
    except (TypeError, ValueError):
        settings = {}
    cfg = settings.get("translation") or {}
    target = tgt_lang or cfg.get("target_language") or job.get("target_language") or "generic"
    target = checks.pack_code(target)
    source = src_lang or cfg.get("source_language") or "auto"
    if str(source).strip().lower() not in ("", "auto"):
        source = checks.pack_code(source)
    else:
        source = checks.detect_language([p["source"] for p in pick]) if pick else "generic"
    if target == "generic" and pick:
        target = checks.detect_language([p["draft"] for p in pick])
    return source, target


def polish_sample(ledger, job_id, provider, n: int = 60, *, src_lang: str | None = None,
                  tgt_lang: str | None = None, all_paragraphs: bool = False,
                  completion_path: str | Path | None = None, batch_size: int | None = None) -> dict:
    """Language-edit a random sample of translated paragraphs.

    Accept a polished block only if checks.check_block on the polished text adds
    no new finding compared with the draft. Accepted
    translations are written back to the ledger.  Every decision is reported.
    """
    if provider is None and not all_paragraphs:
        return {"sampled": 0, "polished": [], "rejected": [], "note": "no provider"}

    chunks = ledger.chunks(job_id, states=("passed", "approved"))
    pool = []
    for c in chunks:
        tr = c["translation"] or {}
        for b in c["blocks"]:
            if b.get("kind") != "paragraph":
                continue
            draft = tr.get(b["id"], "")
            if all_paragraphs or len(draft) > 150:
                pool.append(
                    {
                        "chunk": c,
                        "block": b,
                        "id": str(b["id"]),
                        "source": b.get("text", ""),
                        "draft": draft,
                    }
                )

    completion = {}
    if all_paragraphs and completion_path:
        try:
            completion = json.loads(Path(completion_path).read_text(encoding="utf-8"))
            if not isinstance(completion, dict):
                completion = {}
        except (OSError, ValueError):
            completion = {}

    def fingerprint(source, draft):
        return (hashlib.sha256((source or "").encode("utf-8")).hexdigest(),
                hashlib.sha256((draft or "").encode("utf-8")).hexdigest())

    pending = []
    for item in pool:
        sh, th = fingerprint(item["source"], item["draft"])
        record = completion.get(item["id"]) or {}
        if not isinstance(record, dict):
            record = {}
        if record.get("source_sha256") == sh and record.get("translation_sha256") == th \
                and record.get("status") in ("accepted", "rejected", "unreviewed"):
            continue
        pending.append(item)
    if all_paragraphs:
        pick = pending if not batch_size else pending[:max(1, int(batch_size))]
    else:
        rng = random.Random(job_id)
        rng.shuffle(pending)
        pick = pending[: max(0, int(n))]

    if provider is None:
        if completion_path:
            for item in pick:
                sh, th = fingerprint(item["source"], item["draft"])
                completion[item["id"]] = {"source_sha256": sh, "translation_sha256": th,
                                          "status": "unreviewed"}
            from .safeio import atomic_write_json
            atomic_write_json(Path(completion_path), completion)
        return {"sampled": len(pick), "polished": [], "rejected": [],
                "unreviewed": [p["id"] for p in pick], "accepted_count": 0, "rejected_count": 0,
                "unreviewed_count": len(pick), "note": "no provider"} if all_paragraphs \
            else {"sampled": 0, "polished": [], "rejected": [], "note": "no provider"}
    if not pick:
        empty = {"sampled": 0, "polished": [], "rejected": [], "findings": []}
        if all_paragraphs:
            empty.update({"unreviewed": [], "accepted_count": 0, "rejected_count": 0, "unreviewed_count": 0})
        return empty

    lang, target_lang = _job_languages(ledger, job_id, pick, src_lang, tgt_lang)
    items = [{"id": p["id"], "source": p["source"], "draft": p["draft"]} for p in pick]
    prompt = (
        "<task>polish</task>\n"
        f"You are a careful language editor polishing a translation into {target_lang}.\n"
        "Rewrite stiff or unnatural phrasing so it reads naturally. Keep the meaning "
        "exactly: do not add, remove, or change facts, numbers, units, names or "
        "negations. Leave correct text unchanged.\n\n"
        + _polish_payload(items)
        + '\n\nReply with ONE JSON object only: {"translations": [{"id": "<id>", "text": "<polished>"}]}'
    )
    polished: dict[str, str] = {}
    try:
        result = provider.run("polish", prompt, 60)
        raw = result.text if hasattr(result, "text") else str(result)
        obj = json.loads(raw)
        for x in obj.get("translations") or []:
            if isinstance(x, dict) and str(x.get("id")) and x.get("text"):
                polished[str(x["id"])] = str(x["text"])
    except Exception:
        polished = {}

    def finding_keys(fs):
        return {(f["severity"], f["problem"]) for f in fs}

    report = {"sampled": len(pick), "polished": [], "rejected": [], "findings": []}
    response_ids = set(polished)
    report["unreviewed"] = [p["id"] for p in pick if p["id"] not in response_ids]
    eligible: list[tuple[dict, str, list[dict]]] = []
    for p in pick:
        new_text = polished.get(p["id"])
        if not new_text:
            continue
        before = checks.check_block(p["block"], p["draft"], src_lang=lang, tgt_lang=target_lang)
        after = checks.check_block(p["block"], new_text, src_lang=lang, tgt_lang=target_lang)
        new_findings = finding_keys(after) - finding_keys(before)
        if new_findings:
            report["rejected"].append(
                {
                    "id": p["id"],
                    "block_id": p["id"],
                    "page": p["block"].get("page"),
                    "detail": "new finding(s): "
                    + ", ".join(sorted(problem for _, problem in new_findings)),
                }
            )
            continue
        eligible.append((p, new_text, after))

    changed = [(p, new_text, after) for p, new_text, after in eligible if new_text != p["draft"]]
    approved: set[str] = set()
    if changed:
        review_items = [
            {"id": p["id"], "source": p["source"], "original_translation": p["draft"],
             "polished_translation": new_text}
            for p, new_text, _ in changed
        ]
        review_prompt = (
            "<task>polish-semantic-review</task>\n"
            f"You are an independent semantic reviewer for translations into {target_lang}.\n"
            "For every item, compare the source, original translation, and polished translation. "
            "Approve only if the polished translation preserves the original translation's full meaning, "
            "including claims, negation, uncertainty, conditions, quantities, units, and who did what. "
            "When uncertain or when any meaning may have changed, reject it. Do not edit the text.\n\n"
            + _polish_payload(review_items)
            + '\n\nReply with JSON only: {"reviews": [{"id": "<id>", "equivalent": true|false}]}'
        )
        try:
            result = provider.run("polish-review", review_prompt, 60)
            raw = result.text if hasattr(result, "text") else str(result)
            review_obj = json.loads(raw)
            reviews = review_obj.get("reviews") or []
            if isinstance(reviews, list):
                review_by_id = {}
                duplicates = set()
                for item in reviews:
                    if not isinstance(item, dict) or not item.get("id"):
                        continue
                    item_id = str(item["id"])
                    if item_id in review_by_id:
                        duplicates.add(item_id)
                    review_by_id[item_id] = item
                approved = {
                    p["id"] for p, _, _ in changed
                    if p["id"] in review_by_id
                    and p["id"] not in duplicates
                    and review_by_id[p["id"]].get("equivalent") is True
                }
        except Exception:
            approved = set()

    for p, new_text, after in eligible:
        if new_text != p["draft"] and p["id"] not in approved:
            report["rejected"].append({
                "id": p["id"],
                "block_id": p["id"],
                "page": p["block"].get("page"),
                "detail": "semantic review did not confirm equivalence; original translation retained",
            })
            continue
        tr = p["chunk"]["translation"] or {}
        tr[p["id"]] = new_text
        ledger.update_chunk(job_id, p["chunk"]["id"], translation=tr)
        report["polished"].append({"id": p["id"], "page": p["block"].get("page")})
        report["findings"].extend(after)
    if all_paragraphs and completion_path:
        results = {x["id"]: "accepted" for x in report["polished"]}
        results.update({x["id"]: "rejected" for x in report["rejected"]})
        results.update({x: "unreviewed" for x in report["unreviewed"]})
        current = {p["id"]: p for p in pick}
        accepted = {x["id"] for x in report["polished"]}
        translations = {}
        for chunk in ledger.chunks(job_id, states=("passed", "approved")):
            translations.update(chunk["translation"] or {})
        for block_id, status in results.items():
            item = current[block_id]
            final_draft = translations.get(block_id, item["draft"]) if block_id in accepted else item["draft"]
            sh, th = fingerprint(item["source"], final_draft)
            completion[block_id] = {"source_sha256": sh, "translation_sha256": th, "status": status}
        from .safeio import atomic_write_json
        atomic_write_json(Path(completion_path), completion)
        report["accepted_count"] = len(report["polished"])
        report["rejected_count"] = len(report["rejected"])
        report["unreviewed_count"] = len(report["unreviewed"])
    return report


def polish_all(ledger, job_id, provider, completion_path: str | Path) -> dict:
    """Polish every eligible translated paragraph once per source/translation fingerprint."""
    combined = {"sampled": 0, "polished": [], "rejected": [], "unreviewed": [], "findings": [],
                "accepted_count": 0, "rejected_count": 0, "unreviewed_count": 0}
    while True:
        report = polish_sample(ledger, job_id, provider, n=0, all_paragraphs=True,
                               completion_path=completion_path, batch_size=POLISH_BATCH_SIZE)
        if report.get("sampled", 0) == 0:
            break
        for key in ("sampled", "accepted_count", "rejected_count", "unreviewed_count"):
            combined[key] += report.get(key, 0)
        for key in ("polished", "rejected", "unreviewed", "findings"):
            combined[key].extend(report.get(key) or [])
        if report.get("note"):
            combined["note"] = report["note"]
    return combined
