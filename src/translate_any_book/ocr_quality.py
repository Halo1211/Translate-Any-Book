"""OCR quality team: clean hallucinated OCR text, cross-check it with an
independent engine, patch numbers only when a third read agrees, and read the
text inside figures with a vision provider.

The ideas are ported from the legacy OCR scripts, made generic and English:

* a model that loses its place repeats a line or a short cycle until the page
  is full, emits runs of symbols where no text is, or leaves its own
  instructions ("Here is the text") in the answer;
* two independent engines disagree on the numbers of a page (doses,
  laboratory values, limits) exactly where a silent error is most dangerous;
* a number may only be changed when the second engine and a third read agree,
  otherwise a human has to look at it - never invent a value;
* figure labels, axis ticks and algorithm boxes only exist inside the picture,
  so a vision provider has to read them.

Nothing here throws text away silently: every removed line and every number
change is listed in the returned report.
"""
from __future__ import annotations

import difflib
import importlib
import re
import zlib
from collections import Counter
from pathlib import Path

from .providers import ProviderError

__all__ = [
    "clean_ocr",
    "cross_check",
    "patch_numbers",
    "figure_text",
    "render_figure_text",
    "read_numbers",
    "rapidocr_engine",
    "FIGURE_PROMPT",
    "NUMBERS_PROMPT",
]

# --------------------------------------------------------------------------- #
# Small shared helpers
# --------------------------------------------------------------------------- #

_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
_WORD = re.compile(r"[^\W\d_]{2,}", re.UNICODE)
_BLANK = re.compile(r"^\s*$")


def _norm_number(token: str) -> str:
    """Canonical form of a number token: ``3,5`` and ``03.50`` stay comparable."""
    return token.replace(",", ".").lstrip("0") or "0"


def _numbers(text: str) -> list[str]:
    return [_norm_number(m.group(0)) for m in _NUMBER.finditer(text or "")]


def _words(text: str) -> list[str]:
    return [w.lower() for w in _WORD.findall(text or "")]


def _norm_line(line: str) -> str:
    return re.sub(r"\s+", " ", line or "").strip().casefold()


def _counter_dict(counter: Counter) -> dict:
    return {key: counter[key] for key in sorted(counter)}


def _engine_text(out, min_score: float = 0.5) -> str:
    """Plain text from whatever a second engine returns.

    Accepted shapes: a string; a RapidOCR style object with ``txts``/``scores``;
    a ``(result, elapsed)`` tuple; or a list of ``[box, text, score]`` rows.
    Low-confidence rows are dropped so one noisy box does not flag a page.
    """
    if out is None:
        return ""
    if isinstance(out, str):
        return out
    if hasattr(out, "txts"):
        texts = list(out.txts or [])
        scores = list(getattr(out, "scores", None) or [])
        scores += [1.0] * (len(texts) - len(scores))
        return "\n".join(str(t) for t, s in zip(texts, scores) if str(t).strip() and (s or 0) >= min_score)
    if isinstance(out, tuple) and out:
        return _engine_text(out[0], min_score)
    if isinstance(out, (list, tuple)):
        parts: list[str] = []
        for item in out:
            if isinstance(item, (list, tuple)) and len(item) >= 2 and isinstance(item[1], str):
                score = item[2] if len(item) > 2 and isinstance(item[2], (int, float)) else 1.0
                if score >= min_score and item[1].strip():
                    parts.append(item[1])
            else:
                text = _engine_text(item, min_score)
                if text:
                    parts.append(text)
        return "\n".join(parts)
    return str(out)


# --------------------------------------------------------------------------- #
# 1. clean_ocr - hallucination filter
# --------------------------------------------------------------------------- #

# Lines a vision/OCR model writes about its own answer instead of the page.
_CHATTER = (
    re.compile(r"^\s*(?:sure|certainly|of course)[,.!]?\s*here\b.*$", re.I),
    re.compile(r"^\s*here(?:'s| is| are)\s+(?:the\s+)?(?:extracted\s+|recogni[sz]ed\s+|transcribed\s+|ocr\s+)?"
               r"(?:text|transcription|content|result)\b"
               r"(?:\s*(?:from|of)\s+(?:the\s+)?(?:image|page|scan|document|figure))?[:.]?\s*$", re.I),
    re.compile(r"^\s*(?:the\s+)?following\s+is\s+the\s+(?:extracted\s+|recogni[sz]ed\s+|transcribed\s+|ocr\s+)?"
               r"(?:text|transcription|content|extraction)\b"
               r"(?:\s*(?:from|of)\s+(?:the\s+)?(?:image|page|scan|document|figure))?[:.]?\s*$", re.I),
    # Apologies/refusals only when they are clearly about the picture being read
    # ("I'm sorry, but I can't read this").  Ordinary dialogue that merely starts
    # with the same words ("I'm sorry, Dave. I cannot come.") is book text.
    re.compile(r"^\s*i(?:'m| am)\s+(?:sorry|afraid)\b[^.!?]{0,40}?"
               r"\b(?:can(?:no|')t|am unable|am not able)\b[^.!?]{0,20}?"
               r"\b(?:read|see|extract|recogni[sz]e|transcribe|access)\b"
               r"\s+(?:this|it|the\s+(?:image|picture|page|scan|document|text|content|figure))\b.*$",
               re.I),
    re.compile(r"^\s*(?:as an ai|i am an ai|i'm an ai)\b.*$", re.I),
    re.compile(r"^\s*(?:i|we)\s+(?:can(?:no|')t|am unable to|are unable to)\s+"
               r"(?:read|see|extract|recogni[sz]e|access|transcribe)\s+"
               r"(?:this|it|the\s+(?:image|picture|page|scan|document|text|content|figure))\b.*$",
               re.I),
    re.compile(r"^\s*below is the (?:extracted |recogni[sz]ed |transcribed )?text\b"
               r"(?:\s*(?:from|of)\s+(?:the\s+)?(?:image|page|scan|document|figure))?[:.]?\s*$", re.I),
)

# A markdown table separator is punctuation only but it carries structure.
_TABLE_SEPARATOR = re.compile(r"^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?\s*$")
_REPEATED_CHUNK = re.compile(r"(\S.{0,5}?)\1{11,}")


def _is_chatter(line: str) -> bool:
    return any(pattern.match(line) for pattern in _CHATTER)


# A row of maths operators ("+ - × ÷ = ≠") carries meaning, an OCR noise run
# ("~~~~ ~~~", "|||||") does not.
_MATH_SYMBOLS = re.compile(r"[=<>≤≥≈±×÷√∑∫≠−+\-*/^%]")


def _is_junk_symbols(line: str) -> bool:
    """Mostly punctuation/boxes with almost no letter or digit (legacy rule)."""
    if _TABLE_SEPARATOR.match(line):
        return False
    packed = re.sub(r"\s+", "", line)
    if len(packed) < 6:
        return False
    alnum = sum(1 for char in packed if char.isalnum())
    if alnum / len(packed) >= 0.15:
        return False
    # A short row of operators is a formula line, not a symbol blob.
    if (len(packed) <= 20 and _MATH_SYMBOLS.search(packed)
            and not re.search(r"(.)\1{3,}", packed)):
        return False
    return True


def _is_runaway(line: str) -> bool:
    """A line that is a short chunk repeated far too often, or compresses to nothing."""
    if len(line) < 30:
        return False
    data = line.encode("utf-8")
    if len(data) > 240 and len(zlib.compress(data)) / len(data) < 0.12:
        return True
    return bool(_REPEATED_CHUNK.search(line))


def _line_reason(line: str) -> str | None:
    if _is_chatter(line):
        return "model_chatter"
    if _is_junk_symbols(line):
        return "junk_symbols"
    if _is_runaway(line):
        return "runaway_repetition"
    return None


def _drop_loops(items: list[tuple[int, str]], removed: list[dict]) -> list[tuple[int, str]]:
    """Drop repeated cycles (1..4 lines repeated many times), keep one copy.

    A model stuck in a loop writes the same line or the same two/three lines over
    and over; the first copy is kept so a real heading is not lost.  A single
    repeated line needs five copies before it is treated as a loop: three equal
    lines can easily be deliberate book content (three short answers, three
    "Yes.", a refrain), and deleting them is worse than keeping them.
    """
    out: list[tuple[int, str]] = []
    i = 0
    while i < len(items):
        matched = 0
        for size in (1, 2, 3, 4):
            repeats = 5 if size == 1 else 3
            if i + repeats * size > len(items):
                continue
            cycle = [_norm_line(items[i + t][1]) for t in range(size)]
            if not all(cycle):
                continue
            if all([_norm_line(items[i + k * size + t][1]) for t in range(size)] == cycle
                   for k in range(1, repeats)):
                matched = size
                break
        if not matched:
            out.append(items[i])
            i += 1
            continue
        cycle = [_norm_line(items[i + t][1]) for t in range(matched)]
        j = i + matched
        while j + matched <= len(items) and [_norm_line(items[j + t][1]) for t in range(matched)] == cycle:
            for t in range(matched):
                line_no, raw = items[j + t]
                removed.append({"line": line_no,
                                "reason": "repeated_lines" if matched == 1 else "repeated_loop",
                                "text": raw.rstrip("\r\n")[:300],
                                "chars": len(raw)})
            j += matched
        out.extend(items[i:i + matched])
        i = j
    return out


def clean_ocr(text: str) -> tuple[str, dict]:
    """Filter hallucinated OCR text and report every removed line.

    Removes leaked model chatter, junk symbol runs, runaway repetition and
    repeated line/cycle loops.  Returns ``(cleaned_text, report)`` where the
    report holds ``removed`` (``{line, reason, text, chars}`` per line),
    ``counts`` per reason, ``removed_chars`` and ``changed``.
    """
    original = text or ""
    items = list(enumerate(original.splitlines(keepends=True), 1))
    removed: list[dict] = []

    kept: list[tuple[int, str]] = []
    for line_no, raw in items:
        content = raw.rstrip("\r\n")
        if _BLANK.match(content):
            kept.append((line_no, raw))
            continue
        reason = _line_reason(content)
        if reason is None:
            kept.append((line_no, raw))
        else:
            removed.append({"line": line_no, "reason": reason, "text": content[:300],
                            "chars": len(raw)})

    kept = _drop_loops(kept, removed)

    cleaned = "".join(raw for _, raw in kept)
    counts = Counter(entry["reason"] for entry in removed)
    report = {
        "removed": removed,
        "counts": dict(counts),
        "removed_chars": sum(entry["chars"] for entry in removed),
        "input_chars": len(original),
        "output_chars": len(cleaned),
        "changed": bool(removed),
    }
    return cleaned, report


# --------------------------------------------------------------------------- #
# 2. cross_check - independent second engine
# --------------------------------------------------------------------------- #

def rapidocr_package_info() -> dict:
    """Describe the preferred local RapidOCR package, without loading models."""
    try:
        module = importlib.import_module("rapidocr")
        types = importlib.import_module("rapidocr.utils.typings")
        try:
            _rapidocr_latin_options(module, types)
            importlib.import_module("onnxruntime")
        except (ImportError, FileNotFoundError, OSError):
            ready = False
        else:
            ready = True
        if ready:
            return {"installed": True, "package": "rapidocr", "model": "English/Latin (LangRec.EN)",
                    "model_present": True}
        incomplete = {"installed": True, "package": "rapidocr", "model": "English/Latin (LangRec.EN)",
                      "model_present": False}
    except Exception:  # noqa: BLE001 - optional dependency or one of its imports is absent
        incomplete = {"installed": False, "package": None, "model": None, "model_present": False}
    try:
        importlib.import_module("rapidocr_onnxruntime")
        return {"installed": True, "package": "rapidocr_onnxruntime",
                "model": "legacy default (Chinese + English)", "model_present": True}
    except Exception:  # noqa: BLE001 - optional dependency or one of its imports is absent
        return incomplete


def _rapidocr_latin_options(module, typings):
    models = Path(module.__file__).resolve().parent / "models"
    local_files = {
        "Det.model_path": models / "ch_PP-OCRv4_det_infer.onnx",
        "Cls.model_path": models / "ch_ppocr_mobile_v2.0_cls_infer.onnx",
        "Rec.model_path": models / "en_PP-OCRv4_rec_infer.onnx",
        "Rec.rec_keys_path": models / "en_dict.txt",
    }
    if not all(path.is_file() for path in local_files.values()):
        raise FileNotFoundError("RapidOCR Latin models must be installed locally before inference")
    return {
        **{key: str(path) for key, path in local_files.items()},
        "Det.ocr_version": typings.OCRVersion.PPOCRV4,
        "Cls.ocr_version": typings.OCRVersion.PPOCRV4,
        "Rec.ocr_version": typings.OCRVersion.PPOCRV4,
        "Rec.lang_type": typings.LangRec.EN,
    }


def _rapidocr_instance():
    """Create RapidOCR v3 with its Latin recognizer, falling back to the old package."""
    try:
        module = importlib.import_module("rapidocr")
        typings = importlib.import_module("rapidocr.utils.typings")
        engine = module.RapidOCR(params=_rapidocr_latin_options(module, typings))
        package = "rapidocr"
    except Exception:  # noqa: BLE001 - v3 is optional and its runtime may be incomplete
        try:
            module = importlib.import_module("rapidocr_onnxruntime")
            return module.RapidOCR(), "rapidocr_onnxruntime"
        except Exception:  # noqa: BLE001 - both optional implementations are unavailable
            return None, None

    def run(image):
        nonlocal engine, package
        try:
            return engine(image)
        except Exception:
            if package != "rapidocr":
                raise
            legacy = importlib.import_module("rapidocr_onnxruntime")
            engine = legacy.RapidOCR()
            package = "rapidocr_onnxruntime"
            run.package = package
            return engine(image)

    run.package = package
    return run, package


def _as_points(box):
    """Normalize RapidOCR's polygon or xyxy box into numeric point pairs."""
    if hasattr(box, "tolist"):
        box = box.tolist()
    if not isinstance(box, (list, tuple)):
        return None
    if len(box) == 4 and all(isinstance(value, (int, float)) for value in box):
        x0, y0, x1, y1 = map(float, box)
        return [(x0, y0), (x1, y1)]
    points = []
    for point in box:
        if hasattr(point, "tolist"):
            point = point.tolist()
        if isinstance(point, (list, tuple)) and len(point) >= 2:
            try:
                points.append((float(point[0]), float(point[1])))
            except (TypeError, ValueError):
                return None
    return points or None


def _rapidocr_rows(output):
    """Return (box, text, score) rows from v3 objects and legacy result tuples."""
    if output is None:
        return []
    if isinstance(output, tuple) and len(output) == 2 and isinstance(output[1], (int, float)):
        output = output[0]
    if hasattr(output, "txts"):
        raw_texts = output.txts
        texts = list(raw_texts) if raw_texts is not None else []
        raw_boxes = getattr(output, "boxes", None)
        raw_scores = getattr(output, "scores", None)
        boxes = list(raw_boxes) if raw_boxes is not None else []
        scores = list(raw_scores) if raw_scores is not None else []
        scores += [None] * (len(texts) - len(scores))
        boxes += [None] * (len(texts) - len(boxes))
        return [(box, str(text), score) for box, text, score in zip(boxes, texts, scores)
                if str(text).strip()]
    if isinstance(output, (list, tuple)):
        rows = []
        for item in output:
            if isinstance(item, (list, tuple)) and len(item) >= 2 and isinstance(item[1], str):
                rows.append((item[0], item[1], item[2] if len(item) > 2 else None))
        return [(box, text, score) for box, text, score in rows if text.strip()]
    return []


def rapidocr_text(output, *, repair_reading_order: bool = True) -> tuple[str, dict]:
    """Read every recognized row and optionally order two-column output by boxes.

    Scores are reported but never used to discard text. If boxes are incomplete,
    the engine's original row order is retained rather than guessing.
    """
    rows = _rapidocr_rows(output)
    if not rows:
        return _engine_text(output, min_score=0), {"ordered": False, "low_confidence": 0}
    low_confidence = sum(
        1 for _box, _text, score in rows
        if isinstance(score, (int, float)) and score < 0.5
    )
    if not repair_reading_order:
        return "\n".join(text for _box, text, _score in rows), {
            "ordered": False, "low_confidence": low_confidence}
    points = [_as_points(box) for box, _text, _score in rows]
    if any(point is None for point in points):
        return "\n".join(text for _box, text, _score in rows), {
            "ordered": False, "low_confidence": low_confidence,
            "warning": "some RapidOCR rows had no usable boxes; original row order was retained"}

    positioned = []
    for row, polygon in zip(rows, points):
        xs, ys = [point[0] for point in polygon], [point[1] for point in polygon]
        positioned.append((row[1], min(xs), max(xs), min(ys)))

    centers = sorted((x0 + x1) / 2 for _text, x0, x1, _y in positioned)
    gaps = [(centers[i + 1] - centers[i], i) for i in range(len(centers) - 1)]
    width = max((x1 for _text, _x0, x1, _y in positioned), default=0)
    split = max(gaps, default=(0, 0), key=lambda item: item[0])
    threshold = (centers[split[1]] + centers[split[1] + 1]) / 2 if centers else 0
    left_rows = [row for row in positioned if (row[1] + row[2]) / 2 < threshold]
    right_rows = [row for row in positioned if (row[1] + row[2]) / 2 >= threshold]
    gutter = min((row[1] for row in right_rows), default=0) - max(
        (row[2] for row in left_rows), default=0)
    is_columns = (len(positioned) >= 4 and split[0] >= max(24.0, width * 0.12)
                  and gutter >= max(12.0, width * 0.02))
    if is_columns:
        left = sorted((row for row in positioned if (row[1] + row[2]) / 2 < threshold),
                      key=lambda row: (row[3], row[1]))
        right = sorted((row for row in positioned if (row[1] + row[2]) / 2 >= threshold),
                       key=lambda row: (row[3], row[1]))
        ordered = left + right
    else:
        ordered = sorted(positioned, key=lambda row: (row[3], row[1]))
    return "\n".join(row[0] for row in ordered), {
        "ordered": True, "columns": 2 if is_columns else 1, "low_confidence": low_confidence}


def rapidocr_engine(*, repair_reading_order: bool = True):
    """Return a callable backed by RapidOCR v3 or the legacy package, or ``None``."""
    engine, package = _rapidocr_instance()
    if engine is None:
        return None

    def run(png):
        output = engine(str(png))
        run.package = getattr(engine, "package", package)
        run.__name__ = run.package
        return rapidocr_text(output, repair_reading_order=repair_reading_order)[0]

    run.__name__ = package
    run.package = package
    return run


def cross_check(page_png, primary_text: str, second_engine=None) -> dict:
    """Compare the primary OCR with an independent second engine.

    ``second_engine`` is a ``callable(png) -> text``; when it is ``None`` the
    guarded RapidOCR adapter is tried.  Numbers are compared as counters and
    words as a multiset.  A page whose numbers differ is ``flagged`` and lists
    the ``differing_numbers``.  Never raises for a missing or failing engine.
    """
    auto = second_engine is None
    if auto:
        second_engine = rapidocr_engine()
    if second_engine is None:
        return {"checked": False, "reason": "no second engine"}
    try:
        secondary = _engine_text(second_engine(page_png), min_score=0.5)
    except Exception as exc:  # noqa: BLE001 - one bad engine must not stop the book
        return {"checked": False, "reason": f"second engine failed: {type(exc).__name__}: {exc}"}

    primary = primary_text or ""
    p_nums, s_nums = Counter(_numbers(primary)), Counter(_numbers(secondary))
    only_primary = sorted(set(p_nums) - set(s_nums))
    only_secondary = sorted(set(s_nums) - set(p_nums))
    count_mismatch = sorted(n for n in set(p_nums) & set(s_nums) if p_nums[n] != s_nums[n])
    differing = sorted(set(only_primary) | set(only_secondary) | set(count_mismatch))

    p_words, s_words = Counter(_words(primary)), Counter(_words(secondary))
    missing = s_words - p_words
    extra = p_words - s_words
    total = sum(s_words.values())
    recall = 1.0 if not total else 1 - sum(missing.values()) / total
    intersection = sum((p_words & s_words).values())
    union = sum((p_words | s_words).values())
    overlap = 1.0 if not union else intersection / union
    engine_name = getattr(second_engine, "__name__", "custom") if not auto else "rapidocr_onnxruntime"

    return {
        "checked": True,
        "engine": engine_name,
        "secondary_text": secondary,
        "flagged": bool(differing),
        "differing_numbers": differing,
        "numbers": {
            "primary": _counter_dict(p_nums),
            "secondary": _counter_dict(s_nums),
            "only_in_primary": only_primary,
            "only_in_secondary": only_secondary,
            "count_mismatch": count_mismatch,
        },
        "word_recall": round(recall, 3),
        "word_overlap": round(overlap, 3),
        "missing_words": [w for w, _ in missing.most_common(40)],
        "missing_word_count": sum(missing.values()),
        "extra_word_count": sum(extra.values()),
    }


# --------------------------------------------------------------------------- #
# 3. patch_numbers - only with a third read
# --------------------------------------------------------------------------- #

def _as_number(value) -> str | None:
    found = _numbers(str(value))
    return found[0] if found else None


def _flag_numbers(flags) -> set[str]:
    """Numbers carried by a cross-check report, a list, or a plain string."""
    if flags is None:
        return set()
    if isinstance(flags, str):
        return set(_numbers(flags))
    if isinstance(flags, dict):
        for key in ("differing_numbers", "flagged_numbers", "numbers"):
            value = flags.get(key)
            if isinstance(value, (list, tuple, set)):
                return {n for n in (_as_number(v) for v in value) if n}
        nested = flags.get("numbers")
        if isinstance(nested, dict):
            out: set[str] = set()
            for key in ("differing", "only_in_primary", "only_in_secondary", "count_mismatch"):
                value = nested.get(key)
                if isinstance(value, (list, tuple, set)):
                    out |= {n for n in (_as_number(v) for v in value) if n}
            return out
        return set()
    try:
        return {n for n in (_as_number(v) for v in flags) if n}
    except TypeError:
        return set()


def _third_read(flags) -> str | None:
    if isinstance(flags, dict):
        for key in ("third_read", "third_text", "third", "vision_numbers", "numbers_text"):
            value = flags.get(key)
            if isinstance(value, str) and value.strip():
                return value
    return None


def _agreed_positions(secondary: list[str], third: list[str]) -> list[bool]:
    """Which secondary numbers the third read confirms at the same position."""
    agreed = [False] * len(secondary)
    if not third:
        return agreed
    matcher = difflib.SequenceMatcher(a=secondary, b=third, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for offset in range(i2 - i1):
                agreed[i1 + offset] = True
        elif tag == "replace":
            for offset in range(min(i2 - i1, j2 - j1)):
                if secondary[i1 + offset] == third[j1 + offset]:
                    agreed[i1 + offset] = True
    return agreed


def patch_numbers(primary: str, secondary: str, flags) -> tuple[str, dict]:
    """Apply a number fix only when the second engine and a third read agree.

    ``flags`` is a cross-check report (or a list of numbers).  A third read can
    be carried in it as ``third_read`` (see :func:`read_numbers`); without one
    every difference goes to human review.  Only one-to-one substitutions are
    applied: inserting or deleting a number is always sent to a human because
    its position or existence cannot be confirmed.  Returns ``(text, report)``
    with ``applied``, ``review`` and ``changed``.
    """
    primary = primary or ""
    secondary = secondary or ""
    flagged = _flag_numbers(flags)
    third = _third_read(flags) or ""
    p_matches = list(_NUMBER.finditer(primary))
    s_matches = list(_NUMBER.finditer(secondary))
    p_norm = [_norm_number(m.group(0)) for m in p_matches]
    s_norm = [_norm_number(m.group(0)) for m in s_matches]
    t_norm = _numbers(third)
    agreed = _agreed_positions(s_norm, t_norm)
    has_third = bool(t_norm)

    applied: list[dict] = []
    review: list[dict] = []
    accounted: set[str] = set()
    edits: dict[int, int] = {}

    matcher = difflib.SequenceMatcher(a=p_norm, b=s_norm, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        a, b = p_norm[i1:i2], s_norm[j1:j2]
        if tag == "replace" and len(a) == len(b):
            for offset in range(len(a)):
                old, new = a[offset], b[offset]
                if old == new or (old not in flagged and new not in flagged):
                    continue
                accounted |= {old, new}
                if not agreed[j1 + offset]:
                    review.append({
                        "numbers": [old, new],
                        "reason": "second engine and third read disagree" if has_third else "no third read",
                    })
                    continue
                edits[i1 + offset] = j1 + offset
                applied.append({
                    "from": p_matches[i1 + offset].group(0),
                    "to": s_matches[j1 + offset].group(0),
                    "normalized_from": old,
                    "normalized_to": new,
                    "offset": p_matches[i1 + offset].start(),
                    "reason": "second engine and third read agree",
                })
            continue
        involved = sorted(set(a) | set(b))
        if not any(n in flagged for n in involved):
            continue
        accounted |= {n for n in involved if n in flagged}
        if tag == "insert":
            reason = "number appears only in the second engine; a human must place it"
        elif tag == "delete":
            reason = "number appears only in the primary OCR; a human must decide"
        else:
            reason = "the engines read a different number of tokens"
        review.append({"numbers": involved, "reason": reason})

    for number in sorted(flagged - accounted):
        review.append({"numbers": [number], "reason": "flagged number was not found in the reads"})

    text = primary
    for p_index in sorted(edits, reverse=True):
        match = p_matches[p_index]
        text = text[:match.start()] + s_matches[edits[p_index]].group(0) + text[match.end():]

    return text, {
        "applied": applied,
        "review": review,
        "changed": text != primary,
        "third_read": has_third,
        "flagged_numbers": sorted(flagged),
    }


# --------------------------------------------------------------------------- #
# 4. figure text - what is written inside the picture
# --------------------------------------------------------------------------- #

FIGURE_PROMPT = (
    "Read the text inside this figure or diagram: labels, axis ticks, legend entries, "
    "boxes and arrows, table cells and algorithm/pseudocode boxes. "
    "Return the text only, in reading order, one line per text line. "
    "Do not describe the picture, do not add text that is not visible and do not translate. "
    "If there is no readable text, return an empty answer."
)

NUMBERS_PROMPT = (
    "Read this page image and reply with ONLY the numbers, exactly as printed, in reading "
    "order, one number per line. Include numbers in tables, figures, captions, doses and "
    "limits. Do not write words, do not explain, do not translate and do not correct: "
    "if a number is unclear, skip it."
)

_FENCE = re.compile(r"^\s*```[\w-]*\s*\n?(.*?)\n?\s*```\s*$", re.S)


def _provider_text(result) -> str:
    text = getattr(result, "text", result)
    return text if isinstance(text, str) else str(text or "")


def figure_text(asset_png, provider, model: str, timeout: int = 120) -> dict:
    """Read the text inside a figure with a vision provider.

    ``provider`` is a :class:`~translate_any_book.providers` adapter (or a stub
    with ``run(model, prompt, timeout, images=[png])``).  Returns
    ``{"text": ..., "lines": [...]}``; an unavailable provider, or one that
    fails, returns an empty result instead of breaking the export.
    """
    try:
        result = provider.run(model, FIGURE_PROMPT, timeout, images=[asset_png])
    except ProviderError:
        return {"text": "", "lines": []}
    raw = _provider_text(result)
    match = _FENCE.match(raw)
    if match:
        raw = match.group(1)
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    return {"text": "\n".join(lines), "lines": lines}


def render_figure_text(text: str, lang_label: str = "") -> str:
    """Render figure text as an Obsidian collapsible callout.

    ``lang_label`` is the language of the text and is only shown in the title,
    e.g. ``> [!info]- Text in picture (English)``.  Empty text renders as an
    empty string so the exporter can embed the helper unconditionally.
    """
    lines = [line.rstrip() for line in str(text or "").splitlines()]
    while lines and not lines[-1].strip():
        lines.pop()
    if not any(line.strip() for line in lines):
        return ""
    title = "Text in picture" + (f" ({lang_label})" if lang_label else "")
    body = [f"> {line}" if line.strip() else ">" for line in lines]
    return "\n".join([f"> [!info]- {title}", *body])


def read_numbers(page_png, provider, model: str, timeout: int = 120) -> str:
    """Ask a vision provider for the numbers of a page only (third read).

    Feed the answer to :func:`patch_numbers` as ``flags["third_read"]``.
    An unavailable provider returns an empty string, which means "no third
    read" and sends every difference to human review.
    """
    try:
        result = provider.run(model, NUMBERS_PROMPT, timeout, images=[page_png])
    except ProviderError:
        return ""
    return _provider_text(result).strip()
