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
    checks.check_block on the polished text adds no new high/critical finding.

No real book text is ever printed or stored; tests use synthetic PDFs/EPUBs
generated in tmp_path. No network calls are made.
"""

from __future__ import annotations

import json
import re
import random
import zipfile
from pathlib import Path

import pymupdf

from . import checks

_NUM = re.compile(r"\d+(?:[.,]\d+)?")
_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"\'\(])")
_STRUCTURAL_STARTS = ("#", "![[", "|", "---", "*")

# Dose / frequency / energy / depth / duration: a number with its unit. Universal units live here; words for
# units (minutes, menit, jam, ...) come from the language pack's "measure_units" list.
_BASE_UNITS = ["mg", "mcg", "µg", "μg", "ug", "g", "kg", "ml", "mL", "l", "L", "dl", "mmHg", "kPa", "J", "kJ",
               "kcal", "cm", "mm", "m", "km", "IU", "mEq", "mmol", "µmol", "mol", "bpm", "%", "°C", "°F", "°",
               "mV", "ms", "s", "h", "min", "Hz", "W"]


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
    text = re.sub(r"\s+", " ", text or "").casefold()
    return [w for w in re.findall(r"[a-z0-9]+", text) if len(w) > 1]


def _bigrams(words):
    return {" ".join(words[i : i + 2]) for i in range(len(words) - 1)}


def _trigrams(words):
    return {" ".join(words[i : i + 3]) for i in range(len(words) - 2)}


def _signature(sentence: str):
    """Numbers + length signature of a sentence: canonical numbers and word count."""
    nums = tuple(sorted(m.replace(",", ".") for m in _NUM.findall(sentence or "")))
    return (nums, len(_norm_words(sentence)))


def _sentences(text: str):
    """Yield content sentences (>= 8 content words) from a block of text."""
    text = re.sub(r"\s+", " ", text or "")
    for s in _SENT_SPLIT.split(text):
        s = s.strip()
        if len(_norm_words(s)) >= 8:
            yield s


def _is_reference_page(text: str) -> bool:
    """Bibliography/reference pages are not book content (no book-specific rules)."""
    if len(re.findall(r"\b(?:19|20)\d\d\b", text)) > 25:
        return True
    return _REFERENCE.search(text) is not None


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
                yield name, None, soup.get_text("\n")


# --------------------------------------------------------------------------- #
# coverage: every sentence of the ORIGINAL source must be in the export
# --------------------------------------------------------------------------- #

def coverage_report(ledger, job_id, doc, limit: int = 40) -> dict:
    """Prove completeness in two steps that never compare different languages.

    1. Extraction: every sentence of the ORIGINAL file (PDF page text / EPUB xhtml) is found among the
       extracted source blocks (same language: numbers+length signature or word n-gram overlap).
    2. Translation: every extracted block has a non-empty translation in the ledger, is not marked
       [UNTRANSLATED], and keeps the same numbers as its source block.
    """
    from .checks import numbers as _numbers

    src_words: list[str] = []
    src_signatures: set = set()
    blocks_on_page: dict[int, list[str]] = {}
    for b in doc.blocks:
        src_words.extend(_norm_words(b.text))
        for s in _sentences(b.text):
            src_signatures.add(_signature(s))
        if b.page is not None:
            blocks_on_page.setdefault(int(b.page), []).append(b.id)
    vocab = set(src_words)
    have2 = _bigrams(src_words)
    have3 = _trigrams(src_words)

    total = found = skipped = 0
    missing = []
    source_problem = None
    try:
        pages = list(_source_pages(doc))
    except (OSError, zipfile.BadZipFile, KeyError) as e:   # original moved, deleted or replaced
        pages, source_problem = [], f"{type(e).__name__}: {e}"
    for where, page, text in pages:
        if _is_reference_page(text):
            skipped += 1
            continue
        for s in _sentences(text):
            w = _norm_words(s)
            grams = _trigrams(w)
            if not grams:
                continue
            total += 1
            ok = (_signature(s) in src_signatures
                  or len(grams & have3) >= 0.8 * len(grams)
                  or len(_bigrams(w) & have2) >= 0.9 * len(_bigrams(w))
                  or (len(w) >= 6 and sum(x in vocab for x in w) >= 0.97 * len(w)))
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

    return {
        "source_problem": source_problem,
        "source_sentences": total,
        "found_in_extraction": found,
        "skipped_reference_pages": skipped,
        "extraction_coverage_percent": round(100 * found / total, 2) if total else None,   # None = not measured
        "missing_from_extraction": len(missing),
        "missing": missing[:limit],
        "blocks_total": blocks_total,
        "blocks_translated": translated,
        "translation_coverage_percent": round(100 * translated / max(blocks_total, 1), 2),
        "untranslated": untranslated[:limit],
        "untranslated_count": len(untranslated),
        "number_mismatch": number_mismatch[:limit],
        "number_mismatch_count": len(number_mismatch),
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


def _numbers_ok(points: list[str], source_text: str) -> bool:
    source_nums = {n.replace(",", ".") for n in _NUM.findall(source_text)}
    for p in points:
        for n in _NUM.findall(p):
            if n.replace(",", ".") not in source_nums:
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
            summaries[title] = pts if (pts is not None and _numbers_ok(pts, text)) else None
    return summaries


# --------------------------------------------------------------------------- #
# emphasis: highlight measures, bold warning words
# --------------------------------------------------------------------------- #

def emphasize(text: str, langpack: dict) -> str:
    """Highlight measure spans (==...==) and bold warning words (**...**).

    ``langpack`` is a loaded language-pack dict; its ``warning_words`` list
    supplies the words to bold.  Structural lines (headings, images, tables,
    rules, bullets) and lines already containing == are left untouched.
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
    for line in (text or "").split("\n"):
        stripped = line.strip()
        if stripped.startswith(_STRUCTURAL_STARTS) or "==" in line:
            out.append(line)
            continue
        line = measure.sub(r"==\g<0>==", line)
        if warn is not None:
            line = warn.sub(r"**\1**", line)
        out.append(line)
    return "\n".join(out)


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


def polish_sample(ledger, job_id, provider, n: int = 60) -> dict:
    """Language-edit a random sample of translated paragraphs.

    Accept a polished block only if checks.check_block on the polished text adds
    no new high/critical finding compared with the draft.  Accepted
    translations are written back to the ledger.  Every decision is reported.
    """
    if provider is None:
        return {"sampled": 0, "polished": [], "rejected": [], "note": "no provider"}

    chunks = ledger.chunks(job_id, states=("passed", "approved"))
    pool = []
    for c in chunks:
        tr = c["translation"] or {}
        for b in c["blocks"]:
            if b.get("kind") != "paragraph":
                continue
            draft = tr.get(b["id"], "")
            if len(draft) > 150:
                pool.append(
                    {
                        "chunk": c,
                        "block": b,
                        "id": str(b["id"]),
                        "source": b.get("text", ""),
                        "draft": draft,
                    }
                )

    rng = random.Random(job_id)
    rng.shuffle(pool)
    pick = pool[: max(0, int(n))]

    lang = checks.detect_language([p["draft"] for p in pick]) if pick else "generic"
    items = [{"id": p["id"], "source": p["source"], "draft": p["draft"]} for p in pick]
    prompt = (
        "<task>polish</task>\n"
        f"You are a careful language editor polishing a translation into {lang}.\n"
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

    def severe(fs):
        return {(f["severity"], f["problem"]) for f in fs if f["severity"] in ("critical", "high")}

    report = {"sampled": len(pick), "polished": [], "rejected": [], "findings": []}
    for p in pick:
        new_text = polished.get(p["id"])
        if not new_text:
            continue
        before = checks.check_block(p["block"], p["draft"], src_lang=lang, tgt_lang=lang)
        after = checks.check_block(p["block"], new_text, src_lang=lang, tgt_lang=lang)
        new_sev = severe(after) - severe(before)
        if new_sev:
            report["rejected"].append(
                {
                    "id": p["id"],
                    "block_id": p["id"],
                    "page": p["block"].get("page"),
                    "detail": "new high/critical finding(s): "
                    + ", ".join(sorted(problem for _, problem in new_sev)),
                }
            )
            continue
        tr = p["chunk"]["translation"] or {}
        tr[p["id"]] = new_text
        ledger.update_chunk(job_id, p["chunk"]["id"], translation=tr)
        report["polished"].append({"id": p["id"], "page": p["block"].get("page")})
        report["findings"].extend(after)
    return report
