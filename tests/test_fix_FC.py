"""Regression tests for review findings 19-27 (task FC).

Each test drives the deterministic checks or prompts with the concrete source
/ draft pair from FINDINGS.md and asserts the finding is (or is not) emitted.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from translate_any_book import checks, prompts


def check(src, draft, kind="text", **kw):
    return checks.check_block({"id": "b", "kind": kind, "text": src}, draft, **kw)


def problems(src, draft, **kw):
    return [f["problem"] for f in check(src, draft, **kw)]


# --- 19. gram <-> milligram and gram loss -----------------------------------

def test_fc19_gram_to_milligram_unit_change_critical():
    fs = check("Give 12 g now.", "Give 12 mg now.")
    assert any(f["severity"] == "critical" and "unit changed" in f["problem"] for f in fs)


def test_fc19_gram_unit_loss_high():
    fs = check("Give 12 g now.", "Give 12 now.")
    assert any(f["severity"] == "high" and "unit lost" in f["problem"] for f in fs)


def test_fc19_gram_to_microgram_unit_change_critical():
    fs = check("Give 12 grams now.", "Give 12 mcg now.")
    assert any(f["severity"] == "critical" and "unit changed" in f["problem"] for f in fs)


# --- 20. attached doses, CJK adjacency, Unicode digits ----------------------

def test_fc20_attached_dose_number_change_detected():
    fs = check("Give 10mg now.", "Give 20mg now.")
    assert any("numbers in source not found" in f["problem"] for f in fs)


def test_fc20_digits_adjacent_to_han_are_counted():
    assert not any("numbers" in p for p in problems("Give 12 mg.", "给予12 mg。"))


def test_fc20_arabic_indic_digits_are_equal():
    # Correct Arabic text (digits and localised unit) must produce no findings.
    assert problems("Give 12 mg.", "أعطِ ١٢ ملغ.") == []


def test_fc20_arabic_decimal_separator_is_normalised():
    assert checks.numbers("Dose 1٫5 mg") == checks.numbers("Dose 1.5 mg")


def test_fc20_attached_unit_number_scanned():
    assert checks.numbers("Give 10mg") == checks.numbers("Give 10 mg")


# --- 21. ambiguous separators and the plus/minus sign ----------------------

def test_fc21_ambiguous_three_digit_separator_not_collapsed():
    fs = check("Give 1.234 mg now.", "Give 1234 mg now.")
    assert any("numbers" in f["problem"] for f in fs)


def test_fc21_plus_minus_tolerance_not_rounded_off():
    fs = check("Allowed error ±5 mg.", "Allowed error 5 mg.")
    assert any("numbers" in f["problem"] for f in fs)


def test_fc21_plus_minus_preserved_when_kept():
    assert not any("numbers" in p for p in problems("Allowed error ±5 mg.", "Toleransi ±5 mg."))


# --- 22. gas subscript must not hide an unrelated missing dose -------------

def test_fc22_gas_symbol_does_not_hide_missing_dose():
    fs = check("PaCO2 is normal. Give 2 tablets.", "PaCO2 normal. Give tablets.")
    assert any("numbers in source not found" in f["problem"] for f in fs)


def test_fc22_gas_split_to_fused_still_allowed():
    assert not any("numbers" in p for p in problems("PaCO 2 is 40", "PaCO2 adalah 40"))


# --- 23. negation scope per sentence/clause --------------------------------

def test_fc23_omitted_prohibition_detected():
    fs = check("Do not take aspirin. Do not take ibuprofen.",
               "Jangan minum aspirin. Minum ibuprofen.")
    assert any(f["severity"] == "critical" and "negation" in f["problem"] for f in fs)


def test_fc23_moved_negation_detected():
    fs = check("Do not take aspirin. Take ibuprofen.",
               "Take aspirin. Do not take ibuprofen.", tgt_lang="en")
    assert any("negation" in f["problem"] for f in fs)


def test_fc23_each_negation_kept_no_finding():
    assert not any("negation" in p for p in problems(
        "Do not take aspirin. Do not take ibuprofen.",
        "Jangan minum aspirin. Jangan minum ibuprofen."))


# --- 24. URL / email exact token comparison --------------------------------

def test_fc24_changed_url_host_flagged():
    fs = check("See https://example.com for more", "See https://example.com.evil.com for more")
    assert any("URL" in f["problem"] for f in fs)


def test_fc24_changed_email_flagged():
    source = "@".join(("help", "example.test"))
    changed = "@".join(("other", "example.test"))
    fs = check(f"Contact {source} for help", f"Hubungi {changed} untuk bantuan")
    assert any("email" in f["problem"] for f in fs)


def test_fc24_url_preserved_no_finding():
    assert not any("URL" in p for p in problems("See https://example.com/x for more",
                                                "Lihat https://example.com/x untuk detail"))


# --- 25. compact scripts and the character ratio ---------------------------

def test_fc25_compact_script_translation_not_flagged_short():
    src = "word " * 40 + "endx"         # 204 characters
    draft = "字" * 48                   # 48 characters
    assert len(src) == 204 and len(draft) == 48
    assert not any("shorter" in p for p in problems(src, draft, tgt_lang="zh"))


# --- 26. intentional source repetition is not a defect ---------------------

def test_fc26_intentional_repetition_not_flagged():
    sentence = "This sentence repeats for emphasis."
    assert not any("duplicated" in p for p in problems(sentence + " " + sentence,
                                                       "Kalimat ini diulang untuk penekanan. "
                                                       "Kalimat ini diulang untuk penekanan."))


def test_fc26_extra_draft_repetition_still_flagged():
    fs = check("Some source text here.",
               "Ini kalimat yang panjang dan berisi. Ini kalimat yang panjang dan berisi.")
    assert any("duplicated" in f["problem"] for f in fs)


# --- 27. repair prompt keeps keep-terms and glossary ------------------------

def test_fc27_repair_prompt_includes_keep_terms_and_glossary():
    p = prompts.repair([], "id", "natural", [], ["CPR"], {"epinephrine": "adrenalin"})
    assert "CPR" in p
    assert "adrenalin" in p


def test_fc27_translate_prompt_keeps_them_too():
    p = prompts.translate([], "id", "natural", ["CPR"], {"epinephrine": "adrenalin"})
    assert "CPR" in p and "adrenalin" in p


def test_threshold_with_words_between_operator_and_number():
    # found in a real run: "at least 1 minute" -> "setidaknya selama 1 menit" is correct Indonesian
    block = {"text": "Boil water for at least 1 minute before drinking.", "kind": "paragraph"}
    found = checks.check_block(block, "Rebus air setidaknya selama 1 menit sebelum diminum.")
    assert not [f for f in found if "threshold" in f["problem"]]
    lost = checks.check_block(block, "Rebus air selama 1 menit sebelum diminum.")
    assert [f for f in lost if "threshold" in f["problem"]]
