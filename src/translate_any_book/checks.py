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
from collections import Counter
from pathlib import Path

import yaml

_PACK_DIR = Path(__file__).parent / "langpacks"
_PACKS: dict[str, dict] = {}
_RX_CACHE: dict[str, re.Pattern] = {}

# --- number normalisation --------------------------------------------------

_SUP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻", "0123456789+-")
_SUB = str.maketrans("₀₁₂₃₄₅₆₇₈₉₊₋", "0123456789+-")

# Universal gas symbols whose trailing subscript "2" OCR often splits off
# (PaCO2 -> "PaCO" + "2"). Chemistry is not language-specific, so kept in code.
GAS_SUBSCRIPT = re.compile(r"(?:PaCO|PaO|SpO|SaO|ScvO|EtCO|ETCO|CO|O|N|H)2", re.I)

_NUM = re.compile(r"(?<![\w.,])[-+]?\d+(?:[.,\u202f\u00a0 ]\d{3})*(?:[.,]\d+)?(?![\w])")


def _normalize_text(text: str) -> str:
    """Superscript/subscript digits and dash/± variants -> plain ASCII."""
    return (
        (text or "")
        .translate(_SUP)
        .translate(_SUB)
        .replace("−", "-")
        .replace("–", "-")
        .replace("—", "-")
        .replace("±", "+")
    )


def _canonical(s: str) -> str:
    """Canonical numeric value string: decimal comma/dot and thousands
    separators resolved, leading/trailing zeros stripped, sign kept only if
    negative."""
    s = _normalize_text(s)
    sign = ""
    if s[:1] in "+-":
        if s[0] == "-":
            sign = "-"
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
    elif comma:
        if comma > 1:
            s = s.replace(",", "")
        else:
            i, f = s.split(",", 1)
            if len(f) == 3 and i.lstrip("0"):
                s = i + f            # "1,000" -> 1000
            else:
                s = i + "." + f      # "1,5" -> 1.5
    elif dot:
        if dot > 1:
            s = s.replace(".", "")
        else:
            i, f = s.split(".", 1)
            if len(f) == 3 and i.lstrip("0"):
                s = i + f            # "1.000" -> 1000
            else:
                s = i + "." + f      # "0.005", "1.5" -> decimal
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
        rx = _rx(rf"(?:{pattern})\s*\d+(?:[.,]\d+)?")
        if rx and rx.search(low):
            found.add(op.get("symbol"))
    return found


def _untranslated(text: str, src_fw: list, tgt_fw: list) -> bool:
    words = re.findall(r"[a-z]+", text.lower())
    src_set = set(src_fw)
    tgt_set = set(tgt_fw)
    src_hits = sum(w in src_set for w in words)
    tgt_hits = sum(w in tgt_set for w in words)
    return len(words) >= 6 and src_hits >= 3 and src_hits > tgt_hits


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
    frozenset({"ml", "l"}),
    frozenset({"mmhg", "kpa"}),
}
_CRITICAL_UNITS = {"mg", "mcg", "ml", "l", "mmhg", "kpa"}
_UNIT_WORD = r"(?:mcg|µg|μg|ug|mg|mmhg|ml|kpa|grams|gram|litres|liters|litre|liter|l|g)"
_DOSE_RE = re.compile(
    rf"(?<![\w.,])([-+]?\d+(?:[.,\u202f\u00a0 ]\d{3})*(?:[.,]\d+)?)\s*({_UNIT_WORD})\b",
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


def _unit_check(src: str, draft: str, dft_n: Counter) -> list[dict]:
    out = []
    src_doses = _dosages(src)
    dft_doses = _dosages(draft)
    dft_units_for: dict[str, set] = {}
    for n, u in dft_doses:
        dft_units_for.setdefault(n, set()).add(u)
    flagged: set = set()
    for n, u in src_doses:
        du = dft_units_for.get(n, set())
        for v in du:
            if v != u and frozenset((u, v)) in _CONFUSABLE:
                key = (n, u, v)
                if key not in flagged:
                    flagged.add(key)
                    out.append({
                        "severity": "critical",
                        "problem": f"unit changed next to the same number: {n} {u} → {n} {v}",
                        "fix": f"keep the unit {u} with the number {n}",
                    })
        if u in _CRITICAL_UNITS and u not in du and not any(
            frozenset((u, v)) in _CONFUSABLE for v in du
        ):
            if n in dft_n:
                out.append({
                    "severity": "high",
                    "problem": f"dosage unit lost for number {n}: expected {u}",
                    "fix": f"keep the unit {u} next to the number",
                })
    return out


def _duplicated_sentences(text: str) -> list[str]:
    parts = [p.strip().casefold() for p in re.split(r"(?<=[.!?])\s+|\n+", text) if p.strip()]
    seen: dict[str, int] = {}
    for p in parts:
        if len(p.split()) >= 4:
            seen[p] = seen.get(p, 0) + 1
    return [p for p, c in seen.items() if c > 1]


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


def _url_check(src: str, draft: str) -> list[dict]:
    out = []
    for url in _URL.findall(src):
        url = url.rstrip(".,;:!?")
        if url and url not in draft:
            out.append({"severity": "high", "problem": f"URL not preserved: {url}", "fix": "keep the URL verbatim"})
    for em in _EMAIL.findall(src):
        em = em.rstrip(".,;:!?")
        if em and em not in draft:
            out.append({"severity": "high", "problem": f"email not preserved: {em}", "fix": "keep the email verbatim"})
    return out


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

    # 2. too short (ratio per target pack)
    ratio = tgt_pack.get("short_ratio", 0.45)
    if len(src) > 150 and len(draft) < ratio * len(src):
        out.append({"severity": "high",
                    "problem": "translation much shorter than source (possible omission)",
                    "fix": "translate the full block"})

    # 3. numbers (multiset, with gas-subscript "2" allowance)
    src_n = numbers(src)
    dft_n = numbers(draft)
    missing = src_n - dft_n
    added = dft_n - src_n
    if missing or added:
        gas = len(GAS_SUBSCRIPT.findall(_normalize_text(draft)))
        missing = missing - Counter({"2": gas})
    if missing:
        out.append({"severity": "high",
                    "problem": "numbers in source not found in translation: " + ", ".join(sorted(missing)),
                    "fix": "keep every number exactly as in the source"})
    if added:
        out.append({"severity": "high",
                    "problem": "numbers in translation not in source: " + ", ".join(sorted(added)),
                    "fix": "do not add or change numbers"})

    # 4. negation
    src_neg_rx = _rx(src_pack.get("negation"))
    tgt_neg_rx = _rx(tgt_pack.get("negation"))
    if src_neg_rx and tgt_neg_rx:
        plain = src
        not_neg_rx = _rx(src_pack.get("not_negation"))
        if not_neg_rx:
            plain = not_neg_rx.sub(" ", plain)
        src_neg = bool(src_neg_rx.search(plain))
        dft_neg = bool(tgt_neg_rx.search(draft))
        if src_neg and not dft_neg:
            out.append({"severity": "critical", "problem": "negation missing",
                        "fix": "preserve the negative / prohibition wording"})
        elif dft_neg and not src_neg:
            soft_rx = _rx(src_pack.get("soft_negation"))
            if not (soft_rx and soft_rx.search(src)):
                out.append({"severity": "high", "problem": "negation added",
                            "fix": "remove the added negation"})

    # 5. threshold operators
    src_ops = src_pack.get("operators") or []
    tgt_ops = tgt_pack.get("operators") or []
    if src_ops and tgt_ops:
        src_for_ops = src
        dur_rx = _rx(src_pack.get("duration"))
        if dur_rx:
            src_for_ops = dur_rx.sub(" ", src_for_ops)
        lost = _operator_symbols(src_for_ops, src_ops) - _operator_symbols(draft, tgt_ops)
        if lost:
            out.append({"severity": "high",
                        "problem": "threshold operator lost: " + " ".join(sorted(lost)),
                        "fix": "preserve the ≤/≥/</> comparison"})

    # 6. untranslated source-language text
    src_fw = src_pack.get("function_words")
    tgt_fw = tgt_pack.get("function_words")
    if src_fw and tgt_fw and _untranslated(draft, src_fw, tgt_fw):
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

    # 10. duplicated sentence
    if _duplicated_sentences(draft):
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
