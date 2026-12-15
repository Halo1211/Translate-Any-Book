"""Tests for the layout team (deterministic audit/fixes, AI guard, vault run)."""
import json
import re
import sys
from collections import Counter
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from translate_any_book import layout_team as lt  # noqa: E402
from translate_any_book.providers import Result  # noqa: E402

WORD = re.compile(r"\w+")
EMBED = re.compile(r"!\[\[[^\]]*\]\]")

CLEAN = """\
# Clean note

Intro paragraph with words.

## Section

- first item
- second item

Paragraph after the list.

| a | b |
| --- | --- |
| 1 | 2 |

![[assets/fig.png]]

*Figure 1.1 - caption*
"""


def words(text):
    """Word multiset, ignoring image embeds (they are not words)."""
    return Counter(w.lower() for w in WORD.findall(EMBED.sub(" ", text)))


def ids(md, **kwargs):
    return [finding["rule_id"] for finding in lt.audit_markdown(md, **kwargs)]


class StubProvider:
    """FakeProvider-like stub: returns queued JSON answers and records calls."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = 0
        self.prompts = []

    def run(self, model, prompt, timeout):
        self.calls += 1
        self.prompts.append(prompt)
        answer = self.answers.pop(0) if self.answers else ""
        return Result(json.dumps({"md": answer}))


@pytest.fixture(autouse=True)
def _fresh_ai_cache():
    lt.clear_ai_cache()
    yield
    lt.clear_ai_cache()


# --------------------------------------------------------------------------------------------- audit

def test_clean_note_has_no_findings():
    assert lt.audit_markdown(CLEAN) == []


@pytest.mark.parametrize("rule,md", [
    ("LAY001", "- one\n\n- two\n"),
    ("LAY002", "## Section\n\n###\n\nText.\n"),
    ("LAY003", "### Abses otak\n\nAbses otak akibat infeksi.\n"),
    ("LAY004", "![[assets/a.png]]\n\n![[assets/a.png]]\n"),
    ("LAY006", "| a | b |\n| --- | --- |\n| 1 |\n"),
    ("LAY007", "Paragraph.\n\n    accidental code\n"),
    ("LAY008", "# Title\n\n### Jump\n"),
    ("LAY009", "*Figure 1.1 - caption*\n"),
    ("LAY010", "- " + "kata " * 150 + "\n"),
    ("LAY011", "> [!note]\n"),
    ("LAY011", "> [!note] Box title\n<!-- src:c001-b0001 -->\n"),
    ("LAY011", "> [!note] Box title\nEscaped member text.\n"),
])
def test_each_rule_detects_its_case(rule, md):
    found = ids(md)
    assert rule in found, found
    assert rule not in ids(CLEAN)


def test_lay003_detects_same_line_duplicate():
    assert "LAY003" in ids("Abses otak Abses otak akibat infeksi.\n")


def test_lay005_needs_an_assets_dir(tmp_path):
    md = "![[assets/missing.png]]\n"
    assert "LAY005" not in ids(md)
    (tmp_path / "assets").mkdir()
    assert "LAY005" in ids(md, assets_dir=tmp_path)
    (tmp_path / "assets" / "missing.png").write_bytes(b"png")
    assert "LAY005" not in ids(md, assets_dir=tmp_path)


def test_findings_have_shape_and_line_numbers():
    finding = lt.audit_markdown("- one\n\n- two\n")[0]
    assert set(finding) == {"rule_id", "line", "detail"}
    assert finding["rule_id"] == "LAY001"
    assert finding["line"] == 2
    assert finding["detail"]


# ---------------------------------------------------------------------------------------------- fixes

@pytest.mark.parametrize("rule,md,expected", [
    ("LAY001", "- one\n\n- two\n", "- one\n- two\n"),
    ("LAY002", "## Keep\n\n###\n\nText.\n", "## Keep\n\nText.\n"),
    ("LAY004", "![[assets/a.png]]\n\n![[assets/a.png]]\n", "![[assets/a.png]]\n"),
    ("LAY007", "Paragraph.\n\n    accidental code\n", "Paragraph.\n\naccidental code\n"),
])
def test_safe_fixes(rule, md, expected):
    fixed, applied = lt.fix_markdown(md)
    assert rule in applied
    assert fixed == expected
    assert words(fixed) == words(md)


def test_lay003_fix_leaves_heading_prefix_in_prose():
    # Finding 54: a paragraph may legitimately start with the words of its
    # heading; deleting them silently changed the book's prose.
    md = "### Abses otak\n\nAbses otak akibat infeksi.\n"
    fixed, applied = lt.fix_markdown(md)
    assert "LAY003" not in applied
    assert fixed == md
    assert words(fixed) == words(md)
    # still reported so a human can look at it
    assert "LAY003" in ids(md)


def test_lay003_same_line_duplicate_is_reported_not_deleted():
    md = "Abses otak Abses otak akibat infeksi.\n"
    fixed, applied = lt.fix_markdown(md)
    assert "LAY003" not in applied and fixed == md
    assert "LAY003" in ids(md)


def test_lay011_safe_fix_titles_empty_box_and_keeps_member_inside():
    md = "> [!note]\n<!-- src:c001-b0001 -->\n"
    fixed, applied = lt.fix_markdown(md)
    assert "LAY011" in applied
    assert "> [!note] Note" in fixed
    assert "> <!-- src:c001-b0001 -->" in fixed
    assert not (words(md) - words(fixed))
    assert "LAY011" not in ids(fixed)


def test_lay011_safe_fix_requotes_plain_member_without_losing_words():
    md = "> [!note] Box title\nEscaped member text.\n"
    fixed, applied = lt.fix_markdown(md)
    assert "LAY011" in applied
    assert "> Escaped member text." in fixed
    assert words(fixed) == words(md)


def test_clean_note_needs_no_fix():
    fixed, applied = lt.fix_markdown(CLEAN)
    assert fixed == CLEAN
    assert applied == []


# ------------------------------------------------------------------------------------------------- AI

def test_ai_rejects_answer_that_changes_a_word():
    stub = StubProvider(["- one\n- three"])
    assert lt.ai_fix("- one\n- two", stub, "m", 10) == "- one\n- two"
    assert stub.calls == 1


def test_ai_accepts_answer_that_only_reindents():
    stub = StubProvider(["- parent\n    - child"])
    assert lt.ai_fix("- parent\n- child", stub, "m", 10) == "- parent\n    - child"


def test_ai_rejects_removal_of_a_heading_prefix():
    # Finding 54/55: "### X" + paragraph starting with "X" is indistinguishable
    # from prose, so the AI may not delete those words.
    chunk = "### Abses otak\n\nAbses otak akibat infeksi."
    answer = "### Abses otak\n\nakibat infeksi."
    assert lt.ai_fix(chunk, StubProvider([answer]), "m", 10) == chunk


def test_ai_rejects_removal_even_of_a_same_line_duplicate():
    # The repeated phrase is inside one line: that is structural evidence.
    chunk = "Abses otak Abses otak akibat infeksi."
    answer = "Abses otak akibat infeksi."
    assert lt.ai_fix(chunk, StubProvider([answer]), "m", 10) == chunk   # layout never deletes words


def test_ai_rejects_touching_a_protected_line():
    chunk = "![[assets/a.png]]\n\n- one"
    answer = "![[assets/b.png]]\n\n- one"
    assert lt.ai_fix(chunk, StubProvider([answer]), "m", 10) == chunk


def test_ai_rejects_bad_json():
    class BadProvider:
        def run(self, model, prompt, timeout):
            return Result("not json at all")

    assert lt.ai_fix("- one\n- two", BadProvider(), "m", 10) == "- one\n- two"


def test_ai_cache_avoids_repeat_calls():
    stub = StubProvider(["- parent\n    - child"])
    assert lt.ai_fix("- parent\n- child", stub, "m", 10) == "- parent\n    - child"
    assert lt.ai_fix("- parent\n- child", stub, "m", 10) == "- parent\n    - child"
    assert stub.calls == 1


# ---------------------------------------------------------------------------------------------- vault

def test_run_layout_team_report_and_backup(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    original = "# Chapter\n\n- one\n\n- two\n\n###\n\nText.\n"
    note = vault / "01 - Chapter.md"
    note.write_text(original, encoding="utf-8")
    bad = vault / "02 - Table.md"
    bad.write_text("| a | b |\n| --- | --- |\n| 1 |\n", encoding="utf-8")

    report = lt.run_layout_team(vault)

    fixed = note.read_text(encoding="utf-8")
    assert "- one\n- two" in fixed
    assert "###" not in fixed
    backup = vault / lt.BACKUP_DIR / "01 - Chapter.md"
    assert backup.read_text(encoding="utf-8") == original

    report_path = vault / lt.REPORT_NOTE
    assert report_path.exists()
    text = report_path.read_text(encoding="utf-8")
    assert "01 - Chapter.md" in text and "02 - Table.md" in text
    assert "LAY006" in text
    assert report["totals"]["notes"] == 2
    assert report["totals"]["remaining"] >= 1


def test_layout_report_compares_source_and_note_box_counts(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "001.md").write_text(
        "> [!note] First box\n> first member\n\n> [!note] Second box\n> second member\n",
        encoding="utf-8",
    )

    report = lt.run_layout_team(vault, source_box_count=3)

    assert report["box_count"] == {
        "measured": True, "source": 3, "notes": 2, "missing": 1, "extra": 0
    }
    text = (vault / "00 - Layout report.md").read_text(encoding="utf-8")
    assert "Boxes in source: 3" in text
    assert "Boxes in notes: 2" in text
    assert "Missing boxes: 1" in text


def test_run_layout_team_ai_fixes_remaining_chunk(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    note = vault / "01 - Note.md"
    note.write_text("# Title\n\n### Jump\n\nText.\n", encoding="utf-8")
    stub = StubProvider(["# Title\n\n## Jump\n\nText."])

    report = lt.run_layout_team(vault, ai={"provider": stub, "model": "m", "timeout": 5})

    assert stub.calls == 1
    assert "## Jump" in note.read_text(encoding="utf-8")
    assert report["notes"][0]["ai_chunks"] == 1
    assert report["notes"][0]["remaining"] == []


def test_run_layout_team_ai_budget_zero(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    note = vault / "01 - Note.md"
    note.write_text("# Title\n\n### Jump\n\nText.\n", encoding="utf-8")
    stub = StubProvider(["# Title\n\n## Jump\n\nText."])

    lt.run_layout_team(vault, ai={"provider": stub, "model": "m"}, max_ai_chunks=0)

    assert stub.calls == 0
    assert "### Jump" in note.read_text(encoding="utf-8")
def test_layout_caption_can_follow_markdown_image_or_introduce_table():
    note = "![Diagram](assets/diagram.png)\n\n*Figure 1. Diagram*\n\n"
    note += "*Table 1. Values*\n\n<!-- src:b1 -->\n\n| Name | Value |\n| --- | --- |\n| A | 1 |\n"
    assert not any(finding["rule_id"] == "LAY009" for finding in lt.audit_markdown(note))
