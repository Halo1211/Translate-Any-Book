import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
"""Tests for checks.py — port of legacy_checks.py behaviours plus the new checks.

Each test drives check_block with a small source/draft pair and asserts on the
specific finding it should (or should not) produce.
"""
from collections import Counter

from translate_any_book import checks


def check(block_text, draft, kind="text", **kw):
    return checks.check_block({"id": "b", "kind": kind, "text": block_text}, draft, **kw)


def problems(block_text, draft, **kw):
    return [f["problem"] for f in check(block_text, draft, **kw)]


def severities(block_text, draft, **kw):
    return [f["severity"] for f in check(block_text, draft, **kw)]


# --- 1. empty --------------------------------------------------------------

def test_empty_translation_critical():
    assert check("hello world", "") == [
        {"severity": "critical", "problem": "translation missing or empty",
         "fix": "translate this block"}
    ]


def test_none_translation_critical():
    assert check("hello world", None)[0]["severity"] == "critical"


# --- 2. too short ----------------------------------------------------------

def test_too_short_high():
    src = "word " * 60          # 300 chars
    draft = "kata " * 10        # 50 chars (< 0.6 * 300)
    fs = check(src, draft)
    assert any(f["severity"] == "high" and "shorter" in f["problem"] for f in fs)


def test_not_too_short():
    src = "word " * 60
    draft = "kata " * 60
    assert not any("shorter" in f["problem"] for f in check(src, draft))


# --- 3. numbers ------------------------------------------------------------

def test_number_missing_high():
    fs = check("Give 12 mg", "Berikan 13 mg")
    assert any(f["severity"] == "high" and "numbers in source not found" in f["problem"] for f in fs)


def test_number_added_high():
    fs = check("Give 12 mg", "Berikan 12 dan 13 mg")
    assert any("numbers in translation not in source" in f["problem"] for f in fs)


def test_comma_decimal_equal():
    assert not any("numbers" in f["problem"] for f in check("Give 1.5 mg", "Berikan 1,5 mg"))


def test_thousands_separator_equal():
    assert not any("numbers" in f["problem"] for f in check("Give 1,000 mg", "Berikan 1000 mg"))


def test_thousands_dot_equal():
    assert checks.numbers("1.000") == checks.numbers("1000")


def test_paco2_allowance():
    fs = check("PaCO 2 is 40", "PaCO2 adalah 40")
    assert not any("numbers" in f["problem"] for f in fs)


def test_range_dash_equal():
    assert checks.numbers("5-10 mg") == checks.numbers("5–10 mg")


def test_subscript_digit_normalised():
    assert checks.numbers("₂") == checks.numbers("2")


# --- 4. negation -----------------------------------------------------------

def test_negation_missing_critical():
    fs = check("Do not give aspirin", "Berikan aspirin")
    assert any(f["severity"] == "critical" and f["problem"] == "negation missing" for f in fs)


def test_negation_added_high():
    fs = check("Give aspirin", "Jangan berikan aspirin")
    assert any(f["severity"] == "high" and f["problem"] == "negation added" for f in fs)


def test_soft_negation_not_flagged():
    fs = check("The patient is pulseless", "Pasien tidak ada denyut nadi")
    assert not any("negation added" in f["problem"] for f in fs)


def test_not_negation_no_matter():
    fs = check("No matter the cause, start CPR", "Apapun penyebabnya, mulai RJP")
    assert not any("negation" in f["problem"] for f in fs)


# --- 5. threshold operators -------------------------------------------------

def test_over_duration_not_limit():
    fs = check("Compress over 20 minutes", "Kompresi selama 20 menit")
    assert not any("operator" in f["problem"] for f in fs)


def test_at_least_needs_ge():
    fs = check("At least 2 compressions", "Sekitar 2 kompresi")
    assert any("threshold operator lost" in f["problem"] and "≥" in f["problem"] for f in fs)


# --- 6. untranslated text ---------------------------------------------------

def test_english_left_in_draft():
    fs = check("Basic life support saves lives",
               "The patient is stable and you can give the dose now")
    assert any("untranslated" in f["problem"] for f in fs)


# --- 7. glossary / keep-terms ----------------------------------------------

def test_glossary_mapping_medium():
    fs = check("Give epinephrine", "Berikan epinefrin", glossary={"epinephrine": "adrenalin"})
    assert any(f["severity"] == "medium" and "glossary" in f["problem"] for f in fs)


def test_keep_terms_medium():
    fs = check("CPR is vital", "RJP itu penting", terms=("CPR",))
    assert any(f["severity"] == "medium" and "identical" in f["problem"] for f in fs)


# --- 8. risk scoring --------------------------------------------------------

def test_risk_english():
    assert checks.is_risky("Give 12 mg epinephrine", "en") is True
    assert isinstance(checks.risk_score("Give 12 mg epinephrine", "en"), int)
    assert checks.risk_score("Give 12 mg epinephrine", "en") > 0


def test_risk_zero_generic():
    assert checks.is_risky("bonjour le monde", "fr") is False
    assert checks.risk_score("bonjour le monde", "fr") == 0


# --- 9. ocr_junk ------------------------------------------------------------

def test_ocr_junk_true():
    text = "Do not use a table. " * 900
    assert checks.ocr_junk(text) is True


def test_ocr_junk_false_short():
    assert checks.ocr_junk("short") is False


def test_ocr_junk_false_varied():
    text = ". ".join(f"sentence number {i}" for i in range(100)) + "."
    assert checks.ocr_junk(text) is False


# --- 10. units / dosage -----------------------------------------------------

def test_unit_mg_to_mcg_critical():
    fs = check("Give 12 mg", "Berikan 12 mcg")
    assert any(f["severity"] == "critical" and "unit changed" in f["problem"] for f in fs)


def test_unit_ml_to_l_critical():
    fs = check("Give 10 mL", "Berikan 10 L")
    assert any(f["severity"] == "critical" and "unit changed" in f["problem"] for f in fs)


def test_unit_preserved_no_finding():
    assert not any("unit" in f["problem"] for f in check("Give 12 mg", "Berikan 12 mg"))


def test_unit_lost_high():
    fs = check("Give 12 mg", "Berikan 12")
    assert any(f["severity"] == "high" and "unit lost" in f["problem"] for f in fs)


# --- 10. duplicated sentence ------------------------------------------------

def test_duplicated_sentence_medium():
    draft = "Ini kalimat yang panjang dan berisi. Ini kalimat yang panjang dan berisi."
    fs = check("Some source text here", draft)
    assert any(f["severity"] == "medium" and "duplicated" in f["problem"] for f in fs)


# --- 10. markdown structure -------------------------------------------------

def test_markdown_bold_changed_low():
    fs = check("**Note** this", "Catat ini")
    assert any(f["severity"] == "low" and "bold" in f["problem"] for f in fs)


def test_markdown_link_changed_low():
    fs = check("See [link](https://x.com)", "Lihat link")
    assert any("links" in f["problem"] for f in fs)


def test_footnote_marker_changed_low():
    fs = check("See note [1] for details", "Lihat catatan 1 untuk detail")
    assert any("footnote" in f["problem"] for f in fs)


# --- 10. table --------------------------------------------------------------

def test_table_rows_high():
    fs = checks.check_block({"id": "t", "kind": "table", "text": "a|b\nc|d\ne|f"}, "a|b\nc|d")
    assert any(f["severity"] == "high" and "row" in f["problem"] for f in fs)


# --- 10. URL/email ----------------------------------------------------------

def test_url_missing_high():
    fs = check("See https://example.com/page for more", "Lihat untuk informasi lebih lanjut")
    assert any(f["severity"] == "high" and "URL" in f["problem"] for f in fs)


def test_email_missing_high():
    address = "@".join(("help", "example.test"))
    fs = check(f"Contact {address} for help", "Hubungi kami")
    assert any("email" in f["problem"] for f in fs)


# --- generic pack -----------------------------------------------------------

def test_generic_numbers_checked():
    fs = check("Donnez 12 mg", "Geben Sie 13 mg", src_lang="fr", tgt_lang="de")
    assert any("numbers in source not found" in f["problem"] for f in fs)


def test_generic_no_negation():
    fs = check("do not give", "geben", src_lang="fr", tgt_lang="de")
    assert not any("negation" in f["problem"] for f in fs)


# --- public API -------------------------------------------------------------

def test_numbers_returns_counter():
    c = checks.numbers("12 mg and 5 mg")
    assert isinstance(c, Counter)
    assert c == Counter({"12": 1, "5": 1})


def test_check_chunk():
    blocks = [
        {"id": "a", "kind": "text", "text": "Give 12 mg"},
        {"id": "b", "kind": "text", "text": "Avoid aspirin"},
    ]
    translation = {"a": "Berikan 12 mg", "c": "extra"}
    res = checks.check_chunk(blocks, translation)
    assert "b" in res          # missing translation -> critical
    assert "c" in res          # unexpected id -> medium
    assert "a" not in res      # clean


def test_symbol_at_end_of_yaml_block_pattern_is_detected():
    """Regression 2026-12-14 live run: '≥ 6 bulan' was reported as 'operator lost' because the YAML block scalar
    left a newline after the last alternative (≥)."""
    from translate_any_book import checks as c
    assert c._operator_symbols("Catatan harus disimpan selama ≥ 6 bulan.", c._pack("id")["operators"]) == {"≥"}
    assert c._operator_symbols("Gunakan maksimal 2 tablet.", c._pack("id")["operators"]) == {"≤"}


def test_prompts_name_the_target_language_in_full():
    from translate_any_book import prompts
    for p in (prompts.translate([], "id", "natural", [], {}), prompts.review([], "id", True),
              prompts.judge([], "id")):
        assert "Indonesian (Bahasa Indonesia)" in p
