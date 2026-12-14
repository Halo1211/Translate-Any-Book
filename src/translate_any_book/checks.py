"""Deterministic quality gates (no AI): completeness, numbers, structure.

Language-pack driven: the same gates run for any language pair. Packs live in
``langpacks/<lang>.yaml`` next to this file; an unknown language falls back to
``langpacks/generic.yaml`` (language-independent checks only).

Public API (kept from checks_current.py):
    numbers(text) -> Counter
    check_block(block, text, *, src_lang, tgt_lang, terms, glossary) -> list[dict]
    check_chunk(blocks, translation, *, src_lang, tgt_lang, terms, glossary) -> dict

Findings are dicts ``{"severity", "problem", "fix"}`` with severity in
``critical | high | medium | low``. Blocks are dicts with ``id``, ``kind``, ``text``.
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from pathlib import Path

import yaml

_PACK_DIR = Path(__file__).parent / "langpacks"
_PACKS: dict[str, dict] = {}
_RX_CACHE: dict[str, re.Pattern] = {}

# --- number normalisation --------------------------------------------------

_SUP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻", "0123456789+-")
_SUB = str.maketrans("₀₁₂₃₄₅₆₇₈₉₊₋", "0123456789+-")

# Decimal/thousands marks used by Arabic-script locales: "1٫5" is 1.5.
_SEPARATORS = str.maketrans({"\u066b": ".", "\u066c": ",", "\u060c": ","})

# Universal gas symbols whose trailing subscript "2" OCR often splits off
# (PaCO2 -> "PaCO" + "2"). Chemistry is not language-specific, so kept in code.
_GAS_NAME = r"(?:PaCO|PaO|SpO|SaO|ScvO|EtCO|ETCO|CO|O|N|H)"
GAS_SUBSCRIPT = re.compile(_GAS_NAME + r"2", re.I)
_GAS_SPLIT = re.compile(r"(" + _GAS_NAME + r")\s+2(?!\d)", re.I)
_GAS_FUSED = re.compile(r"(" + _GAS_NAME + r")2(?!\d)", re.I)

# A number is not started inside a Latin word/identifier ("PaCO2", "B12"),
# but it may be followed by its unit ("10mg") or sit next to Han characters
# ("给予12 mg").  Unicode digits are folded to ASCII first.
_NUM = re.compile(
    r"(?<![A-Za-z_.])[-+±]?\d+(?:[.,\u202f\u00a0\u2009 ]\d{3})*(?:[.,]\d+)?(?!\d)"
)


def _ascii_digits(text: str) -> str:
    """Fold any Unicode decimal digits (Arabic-Indic, Persian, Devanagari, ...) to ASCII."""
    out = []
    for ch in text or "":
        if not ch.isascii() and ch.isdigit():
            try:
                out.append(str(unicodedata.digit(ch)))
                continue
            except (TypeError, ValueError):
                pass
        out.append(ch)
    return "".join(out)


def _normalize_text(text: str) -> str:
    """Superscript/subscript digits, Unicode digits, separators and dash variants -> plain ASCII."""
    return (
        _ascii_digits(text or "")
        .translate(_SUP)
        .translate(_SUB)
        .translate(_SEPARATORS)
        .replace("−", "-")
        .replace("–", "-")
        .replace("—", "-")
    )


def _canonical(s: str) -> str:
    """Canonical numeric value string: decimal comma/dot and thousands
    separators resolved, leading/trailing zeros stripped, sign kept only if
    negative (or "±", which is a distinct meaning and stays visible)."""
    s = _normalize_text(s)
    sign = ""
    if s[:1] in "+-±":
        if s[0] == "-":
            sign = "-"
        elif s[0] == "±":
            sign = "±"
        s = s[1:]
    s = re.sub(r"[\u202f\u00a0\u2009 ]", "", s)
    comma = s.count(",")
    dot = s.count(".")
    if comma and dot:
        # last separator is the decimal mark, the other is thousands
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif comma or dot:
        sep = "," if comma else "."
        if comma + dot > 1:
            s = s.replace(sep, "")   # "1.234.567" -> 1234567
        else:
            i, f = s.split(sep, 1)
            # Only an all-zero group is unambiguous thousands ("1,000" -> 1000).
            # "1.234" is ambiguous (1.234 or 1234): keep the decimal reading so
            # a decimal<->integer change cannot pass silently.
            if len(f) == 3 and f == "000" and i.lstrip("0"):
                s = i + f
            else:
                s = i + "." + f      # "1,5" -> 1.5, "1.234" -> 1.234
    if "." in s:
        i, f = s.split(".", 1)
        f = f.rstrip("0")
    else:
        i, f = s, ""
    i = i.lstrip("0") or "0"
    return sign + i + ("." + f if f else "")


def _scan_numbers(text: str) -> list[str]:
    t = _normalize_text(text)
    t = re.sub(r"(\d)\s*-\s*(\d)", r"\1 \2", t)  # ranges: "5-10" == "5–10"
    return [_canonical(m.group(0)) for m in _NUM.finditer(t)]


def numbers(text: str) -> Counter:
    """Canonical multiset of the numbers in `text` (commas/dots, thousands,
    ranges, superscript/subscript digits all normalised)."""
    return Counter(_scan_numbers(text))


# --- language packs --------------------------------------------------------

def _load_pack(name: str) -> dict | None:
    f = _PACK_DIR / f"{name}.yaml"
    if f.exists():
        return yaml.safe_load(f.read_text(encoding="utf-8")) or {}
    return None


def _pack(lang: str) -> dict:
    name = (lang or "generic").lower()
    if name in _PACKS:
        return _PACKS[name]
    data = _load_pack(name)
    if data is None:
        data = _load_pack("generic") or {}
    _PACKS[name] = data
    return data


def _rx(pattern: str | None) -> re.Pattern | None:
    if not pattern:
        return None
    pattern = pattern.strip()
    if not pattern:
        return None
    if pattern not in _RX_CACHE:
        _RX_CACHE[pattern] = re.compile(pattern, re.I)
    return _RX_CACHE[pattern]


# --- helper checks ---------------------------------------------------------

def _operator_symbols(text: str, ops: list) -> set[str]:
    low = text.lower()
    found = set()
    for op in ops:
        # YAML block scalars ("|") end with a newline; strip each alternative or the last one never matches
        pattern = "|".join(a.strip() for a in (op.get("pattern") or "").split("|") if a.strip())
        if not pattern:
            continue
        # up to two words may sit between the operator and its number ("setidaknya selama 1 menit",
        # "at least for 1 minute"): natural phrasing in many languages
        rx = _rx(rf"(?:{pattern})(?:\s+[^\W\d_]+){{0,2}}\s*\d+(?:[.,]\d+)?")
        if rx and rx.search(low):
            found.add(op.get("symbol"))
    return found


_COMPARISON_SYMBOLS = re.compile(r">=|<=|≥|≤|>(?!=)|<(?![=])")


def _operator_pairs(text: str, ops: list) -> Counter:
    """Return occurrences of normalized threshold-operator / number pairs."""
    pairs = Counter()
    symbol_map = {">=": "≥", "≥": "≥", "<=": "≤", "≤": "≤", ">": ">", "<": "<"}
    number_pattern = _NUM.pattern
    for match in _COMPARISON_SYMBOLS.finditer(text.lower()):
        tail = text[match.end():]
        number = re.match(
            rf"(?:\s+[^\W\d_]+){{0,2}}\s*({number_pattern})",
            tail,
            re.I,
        )
        if number:
            pairs[(symbol_map[match.group(0)], _canonical(number.group(1)))] += 1

    symbolic_alternatives = {">", ">=", "<", "<=", "≥", "≤"}
    for op in ops:
        symbol = op.get("symbol")
        if symbol not in {"≤", "≥", "<", ">"}:
            continue
        alternatives = [
            item.strip() for item in (op.get("pattern") or "").split("|")
            if item.strip() and item.strip() not in symbolic_alternatives
        ]
        if not alternatives:
            continue
        pattern = "|".join(alternatives)
        rx = _rx(
            rf"(?P<operator>(?:{pattern}))(?:\s+[^\W\d_]+){{0,2}}\s*"
            rf"(?P<number>{number_pattern})"
        )
        if not rx:
            continue
        for match in rx.finditer(text.lower()):
            pairs[(symbol, _canonical(match.group("number")))] += 1
    return pairs


def _untranslated(text: str, src_fw: list, tgt_fw: list) -> bool:
    words = re.findall(r"[a-z]+", text.lower())
    src_set = set(src_fw)
    tgt_set = set(tgt_fw)
    src_hits = sum(w in src_set for w in words)
    tgt_hits = sum(w in tgt_set for w in words)
    return len(words) >= 6 and src_hits >= 3 and src_hits > tgt_hits


def _table_cells(text: str) -> list[list[str]]:
    """Split our escaped-pipe table representation without breaking literal pipes."""
    rows = []
    for line in (text or "").splitlines():
        cells, buf, escaped = [], [], False
        for ch in line:
            if escaped:
                buf.append(ch)
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == "|":
                cells.append("".join(buf).strip())
                buf = []
            else:
                buf.append(ch)
        if escaped:
            buf.append("\\")
        cells.append("".join(buf).strip())
        rows.append(cells)
    return rows


_DOSE_ONLY_DISQUALIFIERS = {
    "give", "take", "use", "administer", "dose", "daily", "every", "for", "the", "of", "and",
    "with", "without", "do", "not", "may", "must", "should", "avoid", "patient", "patients",
}


def _dose_only_cell(text: str) -> bool:
    """A structured drug/dose value is not prose, but its numbers and units remain checked."""
    if not _DOSE_RE.search(_normalize_text(text)):
        return False
    words = {w.casefold() for w in re.findall(r"[A-Za-z]+", text)}
    return not (words & _DOSE_ONLY_DISQUALIFIERS)


_UNIT_GROUP = {
    "mg": "mg",
    "mcg": "mcg", "µg": "mcg", "μg": "mcg", "ug": "mcg",
    "g": "g", "gram": "g", "grams": "g",
    "ml": "ml",
    "l": "l", "liter": "l", "litre": "l", "liters": "l", "litres": "l",
    "mmhg": "mmhg",
    "kpa": "kpa",
}
_CONFUSABLE = {
    frozenset({"mg", "mcg"}),
    frozenset({"g", "mg"}),          # 12 g -> 12 mg is a thousandfold error
    frozenset({"g", "mcg"}),
    frozenset({"ml", "l"}),
    frozenset({"mmhg", "kpa"}),
}
_CRITICAL_UNITS = {"mg", "mcg", "g", "ml", "l", "mmhg", "kpa"}
_UNIT_WORD = r"(?:mcg|µg|μg|ug|mg|mmhg|ml|kpa|grams|gram|litres|liters|litre|liter|l|g)"
_DOSE_RE = re.compile(
    rf"(?<![A-Za-z_.])([-+±]?\d+(?:[.,\u202f\u00a0 ]\d{{3}})*(?:[.,]\d+)?)\s*({_UNIT_WORD})(?![A-Za-z])",
    re.I,
)


def _dosages(text: str) -> list[tuple[str, str]]:
    t = _normalize_text(text)
    out = []
    for m in _DOSE_RE.finditer(t):
        u = _UNIT_GROUP.get(m.group(2).casefold())
        if u is None:
            continue
        out.append((_canonical(m.group(1)), u))
    return out


_LATIN = re.compile(r"[A-Za-z]")


def _unit_check(src: str, draft: str, dft_n: Counter) -> list[dict]:
    out = []
    # A draft written entirely in another script may spell the unit in that
    # language ("ملغ", "毫克"); the Latin unit token cannot be expected there.
    unit_words_expected = bool(_LATIN.search(draft))
    src_doses = _dosages(src)
    dft_doses = _dosages(draft)
    src_remaining = Counter(src_doses)
    dft_remaining = Counter(dft_doses)
    for dose in src_remaining.keys() & dft_remaining.keys():
        matched = min(src_remaining[dose], dft_remaining[dose])
        src_remaining[dose] -= matched
        dft_remaining[dose] -= matched
    flagged: set = set()
    src_by_number: dict[str, set] = {}
    dft_by_number: dict[str, set] = {}
    for (n, u), count in src_remaining.items():
        if count:
            src_by_number.setdefault(n, set()).add(u)
    for (n, u), count in dft_remaining.items():
        if count:
            dft_by_number.setdefault(n, set()).add(u)
    for n, src_units in src_by_number.items():
        draft_units = dft_by_number.get(n, set())
        for u in src_units:
            for v in draft_units:
                if v == u:
                    continue
                if frozenset((u, v)) in _CONFUSABLE:
                    key = (n, u, v)
                    if key not in flagged:
                        flagged.add(key)
                        out.append({
                            "severity": "critical",
                            "problem": f"unit changed next to the same number: {n} {u} → {n} {v}",
                            "fix": f"keep the unit {u} with the number {n}",
                        })
            if u in _CRITICAL_UNITS and not any(
                frozenset((u, v)) in _CONFUSABLE for v in draft_units
            ):
                if n in dft_n and unit_words_expected:
                    out.append({
                        "severity": "high",
                        "problem": f"dosage unit lost for number {n}: expected {u}",
                        "fix": f"keep the unit {u} next to the number",
                    })
    source_units_by_number: dict[str, set] = {}
    for n, u in src_doses:
        source_units_by_number.setdefault(n, set()).add(u)
    for (n, v), count in dft_remaining.items():
        if not count:
            continue
        for u in source_units_by_number.get(n, set()):
            if u != v and frozenset((u, v)) in _CONFUSABLE:
                key = (n, u, v)
                if key not in flagged:
                    flagged.add(key)
                    out.append({
                        "severity": "critical",
                        "problem": f"unit changed next to the same number: {n} {u} → {n} {v}",
                        "fix": f"keep the unit {u} with the number {n}",
                    })
    return out


def _gas_allowance(src: str, draft: str) -> int:
    """How many ``PaCO 2`` -> ``PaCO2`` split/fused pairs the draft really preserves.

    Only those matched pairs justify dropping one "2" from the missing-number
    count; an unrelated fused gas symbol must not hide an omitted dose.
    """
    split = Counter(m.group(1).casefold() for m in _GAS_SPLIT.finditer(_normalize_text(src)))
    fused = Counter(m.group(1).casefold() for m in _GAS_FUSED.finditer(_normalize_text(draft)))
    return sum((split & fused).values())


def _sentence_counts(text: str) -> dict[str, int]:
    parts = [p.strip().casefold() for p in re.split(r"(?<=[.!?])\s+|\n+", text) if p.strip()]
    seen: dict[str, int] = {}
    for p in parts:
        if len(p.split()) >= 4:
            seen[p] = seen.get(p, 0) + 1
    return seen


def _duplicated_sentences(text: str, src_text: str = "") -> list[str]:
    """Sentences repeated more often than the source itself repeats them."""
    dft = _sentence_counts(text)
    allowed = max(_sentence_counts(src_text).values(), default=1)
    return [p for p, c in dft.items() if c > allowed]


_FOOTNOTE = re.compile(r"\[\^?\d+\]|\^\[\d+\]|\^\d+")


def _markdown_check(src: str, draft: str) -> list[dict]:
    out = []
    if src.count("**") != draft.count("**") and src.count("**") % 2 == 0:
        out.append({"severity": "low", "problem": "bold markup changed", "fix": "keep ** markers"})
    if len(re.findall(r"\[[^\]]*\]\([^)]*\)", src)) != len(re.findall(r"\[[^\]]*\]\([^)]*\)", draft)):
        out.append({"severity": "low", "problem": "markdown links changed", "fix": "keep [label](url) links"})
    if len(_FOOTNOTE.findall(src)) != len(_FOOTNOTE.findall(draft)):
        out.append({"severity": "low", "problem": "footnote markers changed", "fix": "keep [1] / ^1 markers"})
    return out


def _table_check(src: str, draft: str) -> list[dict]:
    out = []
    if src.count("\n") != draft.count("\n"):
        out.append({"severity": "high", "problem": "table row count changed", "fix": "keep one line per row"})
    s_cells = [r.count("|") for r in src.splitlines()]
    t_cells = [r.count("|") for r in draft.splitlines()]
    if s_cells != t_cells and len(s_cells) == len(t_cells):
        out.append({"severity": "medium", "problem": "table cell separators changed", "fix": "keep ' | '"})
    return out


_URL = re.compile(r"https?://[^\s)\]\"']+|www\.[^\s)\]\"']+")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def _token_counts(text: str, rx: re.Pattern) -> Counter:
    return Counter(t for t in (x.rstrip(".,;:!?") for x in rx.findall(text or "")) if t)


def _url_check(src: str, draft: str) -> list[dict]:
    """Compare exact URL/email tokens, never a substring test: a changed host
    ("example.com.evil.com") must not count as preserved."""
    out = []
    for url in sorted((_token_counts(src, _URL) - _token_counts(draft, _URL))):
        out.append({"severity": "high", "problem": f"URL not preserved: {url}", "fix": "keep the URL verbatim"})
    for em in sorted((_token_counts(src, _EMAIL) - _token_counts(draft, _EMAIL))):
        out.append({"severity": "high", "problem": f"email not preserved: {em}", "fix": "keep the email verbatim"})
    return out


_SENTENCE_SPLIT = re.compile(r"(?<=[.!?;])\s+|\n+")
_COMPACT_LANGS = {"zh", "ja", "ko", "yue"}      # script is many meanings per character


def _negation_flags(text: str, neg_rx: re.Pattern, not_neg_rx: re.Pattern | None) -> list[bool]:
    """Negation presence per sentence/clause, so scope is compared, not a block-wide boolean."""
    segments = [s for s in _SENTENCE_SPLIT.split(text or "") if s.strip()]
    if not segments:
        segments = [text or ""]
    flags = []
    for seg in segments:
        plain = not_neg_rx.sub(" ", seg) if not_neg_rx else seg
        flags.append(bool(neg_rx.search(plain)))
    return flags


def _compact_script(text: str) -> bool:
    chars = [c for c in (text or "") if not c.isspace()]
    if not chars:
        return False
    cjk = sum(1 for c in chars
              if "\u2e80" <= c <= "\u9fff" or "\u3040" <= c <= "\u30ff"
              or "\uac00" <= c <= "\ud7af")
    return cjk >= 0.3 * len(chars)


def _length_ratio_applies(src: str, draft: str, tgt_lang: str) -> bool:
    """Character counts are not comparable to/from compact scripts (en 204 chars -> zh 48)."""
    return not (pack_code(tgt_lang) in _COMPACT_LANGS or _compact_script(src) or _compact_script(draft))


# --- public API ------------------------------------------------------------

def check_block(block: dict, text: str | None, *, src_lang: str = "en", tgt_lang: str = "id",
                terms: tuple = (), glossary: dict | None = None) -> list[dict]:
    """Return findings for one block."""
    src_pack = _pack(src_lang)
    tgt_pack = _pack(tgt_lang)
    out: list[dict] = []
    src = block.get("text") or ""
    if not isinstance(src, str):
        src = str(src)

    if text is None or not str(text).strip():
        return [{"severity": "critical", "problem": "translation missing or empty",
                 "fix": "translate this block"}]
    draft = str(text)

    # 2. too short (ratio per target pack; disabled into/from compact scripts)
    ratio = tgt_pack.get("short_ratio", 0.45)
    if len(src) > 150 and len(draft) < ratio * len(src) and _length_ratio_applies(src, draft, tgt_lang):
        out.append({"severity": "high",
                    "problem": "translation much shorter than source (possible omission)",
                    "fix": "translate the full block"})

    # 3. numbers (multiset, with a capped gas-subscript "2" allowance)
    src_n = numbers(src)
    dft_n = numbers(draft)
    missing = src_n - dft_n
    added = dft_n - src_n
    if missing or added:
        if missing.get("2"):
            allowance = min(missing["2"], _gas_allowance(src, draft))
            if allowance:
                missing = missing - Counter({"2": allowance})
    if missing:
        out.append({"severity": "high",
                    "problem": "numbers in source not found in translation: " + ", ".join(sorted(missing)),
                    "fix": "keep every number exactly as in the source"})
    if added:
        out.append({"severity": "high",
                    "problem": "numbers in translation not in source: " + ", ".join(sorted(added)),
                    "fix": "do not add or change numbers"})

    # 4. negation, compared per sentence/clause so a moved or dropped
    #    prohibition cannot hide behind one negation elsewhere in the block
    src_neg_rx = _rx(src_pack.get("negation"))
    tgt_neg_rx = _rx(tgt_pack.get("negation"))
    if src_neg_rx and tgt_neg_rx:
        not_neg_rx = _rx(src_pack.get("not_negation"))
        src_flags = _negation_flags(src, src_neg_rx, not_neg_rx)
        dft_flags = _negation_flags(draft, tgt_neg_rx, None)
        if len(src_flags) == len(dft_flags):
            missing = sum(1 for a, b in zip(src_flags, dft_flags) if a and not b)
            added = sum(1 for a, b in zip(src_flags, dft_flags) if b and not a)
        else:
            missing = max(0, sum(src_flags) - sum(dft_flags))
            added = max(0, sum(dft_flags) - sum(src_flags))
        if missing and added:
            out.append({"severity": "critical", "problem": "negation moved to another sentence or clause",
                        "fix": "keep each prohibition on the same statement as the source"})
        elif missing:
            out.append({"severity": "critical", "problem": "negation missing",
                        "fix": "preserve the negative / prohibition wording"})
        elif added:
            soft_rx = _rx(src_pack.get("soft_negation"))
            if not (soft_rx and soft_rx.search(src)):
                out.append({"severity": "high", "problem": "negation added",
                            "fix": "remove the added negation"})
    elif src_neg_rx and not tgt_neg_rx:
        not_neg_rx = _rx(src_pack.get("not_negation"))
        if any(_negation_flags(src, src_neg_rx, not_neg_rx)):
            out.append({
                "severity": "critical",
                "problem": "negation requires semantic review: no target-language negation coverage",
                "fix": "have a qualified reviewer verify that each prohibition is preserved",
            })

    # 5. threshold operators
    src_ops = src_pack.get("operators") or []
    tgt_ops = tgt_pack.get("operators") or []
    if src_ops and tgt_ops:
        src_for_ops = src
        dur_rx = _rx(src_pack.get("duration"))
        if dur_rx:
            src_for_ops = dur_rx.sub(" ", src_for_ops)
        lost_pairs = _operator_pairs(src_for_ops, src_ops) - _operator_pairs(draft, tgt_ops)
        lost = {symbol for symbol, _ in lost_pairs}
        if lost:
            changed_pairs = ", ".join(
                f"{symbol} {number}" for symbol, number in sorted(lost_pairs)
            )
            out.append({"severity": "high",
                        "problem": "threshold operator lost or bound to a different number: " + changed_pairs,
                        "fix": "preserve each comparison operator with its number"})

    # 6. untranslated source-language text
    src_fw = src_pack.get("function_words")
    tgt_fw = tgt_pack.get("function_words")
    untranslated = False
    if src_fw and tgt_fw and block.get("kind") == "table":
        src_rows, draft_rows = _table_cells(src), _table_cells(draft)
        for r, source_row in enumerate(src_rows):
            draft_row = draft_rows[r] if r < len(draft_rows) else []
            for col, source_cell in enumerate(source_row):
                draft_cell = draft_row[col] if col < len(draft_row) else ""
                if not _dose_only_cell(source_cell) and _untranslated(draft_cell, src_fw, tgt_fw):
                    untranslated = True
                    break
            if untranslated:
                break
    elif src_fw and tgt_fw:
        untranslated = _untranslated(draft, src_fw, tgt_fw)
    if untranslated:
        out.append({"severity": "high", "problem": "untranslated source-language text remains",
                    "fix": "translate the remaining text"})

    # 7. keep-terms / glossary
    norm = lambda s: " " + re.sub(r"\W+", " ", s.casefold()) + " "
    src_norm = norm(src)
    dft_norm = norm(draft)
    missing_terms = [t for t in terms if norm(t) in src_norm and norm(t) not in dft_norm]
    if missing_terms:
        out.append({"severity": "medium",
                    "problem": "terms that must stay identical missing: " + ", ".join(missing_terms),
                    "fix": "keep these terms verbatim"})
    if glossary:
        missing_gloss = [f"{s}→{t}" for s, t in glossary.items()
                         if norm(s) in src_norm and norm(t) not in dft_norm]
        if missing_gloss:
            out.append({"severity": "medium",
                        "problem": "glossary mapping not applied: " + ", ".join(missing_gloss),
                        "fix": "apply the glossary translations"})

    # 10. units / dosage
    out.extend(_unit_check(src, draft, dft_n))

    # 10. duplicated sentence (only repetitions the source does not have)
    if _duplicated_sentences(draft, src):
        out.append({"severity": "medium", "problem": "duplicated sentence in translation",
                    "fix": "remove the duplicated sentence"})

    # 10. markdown structure
    out.extend(_markdown_check(src, draft))

    # 10. table rows/cells
    if block.get("kind") == "table":
        out.extend(_table_check(src, draft))

    # 10. URL/email
    out.extend(_url_check(src, draft))

    return out


def check_chunk(blocks: list[dict], translation: dict, *, src_lang: str = "en", tgt_lang: str = "id",
                terms: tuple = (), glossary: dict | None = None) -> dict[str, list[dict]]:
    """Return ``{block_id: [finding, ...]}`` for a whole chunk."""
    res: dict[str, list[dict]] = {}
    translation = translation or {}
    block_ids = {b["id"] for b in blocks}
    extra = set(translation) - block_ids
    for b in blocks:
        f = check_block(b, translation.get(b["id"]), src_lang=src_lang, tgt_lang=tgt_lang,
                        terms=terms, glossary=glossary)
        if f:
            res[b["id"]] = f
    for x in extra:
        res.setdefault(x, []).append({"severity": "medium", "problem": "unexpected id in output", "fix": "drop"})
    return res


def risk_score(text: str, lang: str = "en", *, extra: tuple = ()) -> int:
    """Count of risk-term matches for `text` in language `lang` (plus `extra` words)."""
    pack = _pack(lang)
    score = 0
    rx = _rx(pack.get("risk_regex"))
    if rx:
        score += len(rx.findall(text or ""))
    low = (text or "").casefold()
    for w in extra:
        if re.search(rf"\b{re.escape(w.casefold())}\b", low):
            score += 1
    return score


def is_risky(text: str, lang: str = "en", *, extra: tuple = ()) -> bool:
    return risk_score(text, lang, extra=extra) > 0


def ocr_junk(text: str) -> bool:
    """Very long and extremely repetitive text is OCR loop junk."""
    if len(text) < 1500:
        return False
    parts = [p.strip().casefold() for p in re.split(r"(?<=[.!?])\s+|\n+", text) if p.strip()]
    return len(parts) >= 20 and len(set(parts)) / len(parts) < 0.2


_LANG_ALIASES = {"indonesian": "id", "bahasa indonesia": "id", "bahasa": "id", "english": "en", "inggris": "en"}


def pack_code(lang: str | None) -> str:
    """Map a user language value ('id', 'Indonesian', 'en-US') to a language-pack name."""
    v = (lang or "").strip().lower()
    v = _LANG_ALIASES.get(v, v)
    return v.split("-")[0].split("_")[0] or "generic"


def detect_language(texts: list[str]) -> str:
    """Pick the language pack whose function words occur most often (deterministic, no AI)."""
    words = re.findall(r"[a-z]+", " ".join(texts).lower())
    best, score = "generic", 0
    for f in _PACK_DIR.glob("*.yaml"):
        fw = set((_pack(f.stem).get("function_words") or []))
        s = sum(w in fw for w in words)
        if fw and s > score:
            best, score = f.stem, s
    return best if score >= 5 else "generic"
