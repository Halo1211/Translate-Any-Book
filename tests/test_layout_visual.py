"""Tests for the visual layout check (rendering, sampling, vision cache, rules, vault run).

Synthetic notes and PNGs only; every provider is a stub, no network.
"""
import json
import re
import sys
from pathlib import Path

import pymupdf
import pytest

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "src"))

from translate_any_book import layout_visual as lv  # noqa: E402
from translate_any_book.providers import ProviderError, Result  # noqa: E402

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


# --------------------------------------------------------------------------------------------- helpers

@pytest.fixture(autouse=True)
def _fresh_cache():
    lv.clear_cache()
    yield
    lv.clear_cache()


def _png(path: Path, width: int = 40, height: int = 30, gray: int = 120) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, width, height), False)
    pixmap.clear_with(gray)
    pixmap.save(str(path))
    return path


def _is_png(path: Path) -> bool:
    return path.read_bytes()[:8] == PNG_MAGIC


def _note(vault: Path, name: str, body: str) -> Path:
    path = vault / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


class StubVision:
    """Vision-provider stub: queued answers (dict/str), records every call."""

    def __init__(self, answers=None, error=None):
        self.answers = list(answers or [])
        self.error = error
        self.calls = 0
        self.images = []
        self.prompts = []

    def run(self, model, prompt, timeout, images=None):
        self.calls += 1
        self.prompts.append(prompt)
        self.images.append(list(images or []))
        if self.error is not None:
            raise self.error
        answer = self.answers.pop(0) if self.answers else {"findings": []}
        return Result(answer if isinstance(answer, str) else json.dumps(answer))


SAMPLE_MD = """\
---
status: exported
---

# Chapter

Intro with ==highlight== and **bold** text and a [[Target|wiki link]].

## Section

- first
  - nested one
  - nested two
- second

| A | B |
| --- | --- |
| ![[assets/pic.png|220]] | value |

> [!note] Careful
> Body line with a list:
> - one
> - two

![[assets/pic.png]]

*Figure 1. A caption.*

> [!warning]
> watch out

Missing: ![[assets/none.png|120]] inline.
"""


def _sample_vault(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    _png(vault / "assets" / "pic.png", 90, 60)
    _note(vault, "01 - Note.md", SAMPLE_MD)
    return vault


# ------------------------------------------------------------------------------------------- rendering

def test_markdown_subset_to_html(tmp_path):
    _png(tmp_path / "assets" / "pic.png")
    html = lv.markdown_to_html(SAMPLE_MD, assets_dir=tmp_path)
    assert "status: exported" not in html                     # front matter is not rendered
    assert "<h1>Chapter</h1>" in html and "<h2>Section</h2>" in html
    assert "<mark>highlight</mark>" in html and "<b>bold</b>" in html
    assert '<span class="wikilink">wiki link</span>' in html
    assert "<ul><li>first<ul><li>nested one</li><li>nested two</li></ul></li>" in html
    assert "<table>" in html and "<th>A</th>" in html
    assert '<div class="callout callout-note">' in html and "Careful" in html
    assert '<div class="callout callout-warning">' in html
    assert "<figure><img" in html and "<figcaption>Figure 1. A caption.</figcaption>" in html
    assert '<span class="missing-image">[missing image: assets/none.png]</span>' in html


def test_table_cell_embed_keeps_one_cell_and_width(tmp_path):
    assets = tmp_path / "vault"
    _png(assets / "assets" / "pic.png")
    html = lv.markdown_to_html(SAMPLE_MD, assets_dir=assets)
    row = re.search(r"<tbody>.*?</tbody>", html, re.S).group(0)
    assert row.count("<td>") == 2                              # |220| did not split the cell
    assert 'src="assets/pic.png"' in row and "width:220px" in row
    assert "|220" not in row


def test_plain_text_is_escaped_not_treated_as_html():
    html = lv.markdown_to_html("Use <script>alert(1)</script> & compare.\n")
    assert "<script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "&amp; compare" in html


def test_render_note_writes_single_png_at_exact_path(tmp_path):
    vault = _sample_vault(tmp_path)
    out = tmp_path / "render" / "note.png"
    paths = lv.render_note(vault / "01 - Note.md", out, vault)
    assert paths == [out]
    assert out.is_file() and _is_png(out)
    pixmap = pymupdf.Pixmap(str(out))
    assert pixmap.width > 200 and pixmap.height > 100


def test_render_note_paginates_and_numbers_pages(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    long_md = "# Long\n\n" + "\n\n".join(
        f"## Part {i}\n\n" + ("body words " * 40) for i in range(60))
    _note(vault, "01 - Long.md", long_md)
    out = tmp_path / "out" / "long.png"
    paths = lv.render_note(vault / "01 - Long.md", out, vault)
    assert len(paths) > 1
    assert paths[0].name == "long-01.png" and paths[1].name == "long-02.png"
    assert all(path.is_file() and _is_png(path) for path in paths)
    assert len({path.name for path in paths}) == len(paths)


def test_render_markdown_missing_asset_is_visible_placeholder(tmp_path):
    html = lv.markdown_to_html("![[assets/nope.png]]\n", assets_dir=tmp_path)
    assert "missing image: assets/nope.png" in html
    paths = lv.render_markdown("![[assets/nope.png]]\n", tmp_path / "p.png", tmp_path)
    assert len(paths) == 1 and _is_png(paths[0])


def _red_pixels(path: Path) -> int:
    pixmap = pymupdf.Pixmap(str(path))
    if pixmap.n - pixmap.alpha != 3:
        pixmap = pymupdf.Pixmap(pymupdf.csRGB, pixmap)
    data = pixmap.samples
    channels = pixmap.n
    count = 0
    for index in range(0, len(data), channels):
        if data[index] > 170 and data[index + 1] < 90 and data[index + 2] < 90:
            count += 1
    return count


def test_render_note_actually_draws_a_real_embedded_image(tmp_path):
    vault = tmp_path / "vault"
    (vault / "assets").mkdir(parents=True)
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 120, 80), False)
    pixmap.clear_with(250)
    pixmap.set_rect(pymupdf.IRect(0, 0, 120, 80), (220, 20, 20))
    pixmap.save(str(vault / "assets" / "red.png"))
    note = _note(vault, "01 - Figure.md", "# Figure\n\n![[assets/red.png|220]]\n\n*caption*\n")
    paths = lv.render_note(note, tmp_path / "figure.png", vault)
    assert len(paths) == 1
    assert _red_pixels(paths[0]) > 5000        # the picture is on the page, not a placeholder


# --------------------------------------------------------------------------------------------- sampling

def test_sample_notes_is_deterministic_and_excludes_reports(tmp_path):
    vault = tmp_path / "vault"
    for index in range(4):
        _note(vault, f"0{index + 1} - Topic.md",
              f"# Topic {index}\n\nintro\n\n## Part A\n\ntext a {index}\n\n"
              f"## Part B\n\ntext b {index}\n")
    _note(vault, "00 - Visual check.md", "# generated report\n\nnoise\n")
    _note(vault, ".layout-backup/01 - Old.md", "# Old\n\nbackup\n")
    first = lv.sample_notes(vault, 4, seed=7)
    second = lv.sample_notes(vault, 4, seed=7)
    assert first == second
    assert len(first) == 4
    notes = {note for note, _ in first}
    assert all(not note.startswith("00 - ") and ".layout-backup" not in note for note in notes)
    assert all(isinstance(chunk, str) and chunk.strip() for _, chunk in first)


def test_sample_notes_seed_changes_the_sample(tmp_path):
    vault = tmp_path / "vault"
    for index in range(8):
        _note(vault, f"{index + 1:02d} - N.md", f"## Only {index}\n\ntext {index}\n")
    samples = {tuple(note for note, _ in lv.sample_notes(vault, 2, seed=seed))
               for seed in range(10)}
    assert len(samples) > 1


def test_sample_notes_zero_and_empty(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    assert lv.sample_notes(vault, 5) == []
    _note(vault, "01 - N.md", "## H\n\ntext\n")
    assert lv.sample_notes(vault, 0) == []


# ------------------------------------------------------------------------------------------------ review

def test_visual_review_normalizes_kinds_and_attaches_metadata(tmp_path):
    png = _png(tmp_path / "page.png")
    stub = StubVision([{"findings": [
        {"kind": "tabel_rusak", "problem": "header merged into the first row"},
        {"kind": "gambar_hilang", "problem": "placeholder where the picture should be"},
        {"kind": "something new", "problem": "unclassified damage"},
    ]}])
    findings = lv.visual_review([{"png": png, "note": "01 - Note.md", "section": "Tables"}],
                                stub, "vision-model", 30)
    assert [finding["kind"] for finding in findings] == [
        "broken_table", "missing_image", "other"]
    assert all(finding["note"] == "01 - Note.md" for finding in findings)
    assert all(finding["section"] == "Tables" for finding in findings)
    assert findings[0]["problem"] == "header merged into the first row"
    assert stub.calls == 1
    assert stub.images[0] == [str(png)]
    assert "look at this rendered note like a reader" in stub.prompts[0].lower()
    assert set(findings[0]) == {"note", "section", "problem", "kind"}


def test_visual_review_accepts_legacy_answer_shape(tmp_path):
    png = _png(tmp_path / "page.png")
    stub = StubVision([{"masalah": [{"jenis": "daftar_rusak", "kutipan": "one two",
                                     "saran": "restore the list"}]}])
    finding = lv.visual_review([png], stub, "m", 5)[0]
    assert finding["kind"] == "broken_list"
    assert "one two" in finding["problem"] and "restore the list" in finding["problem"]


def test_visual_review_caches_per_png_sha(tmp_path):
    png = _png(tmp_path / "page.png")
    stub = StubVision([{"findings": [{"kind": "raw_markup", "problem": "== visible"}]}])
    lv.visual_review([png], stub, "m", 5)
    lv.visual_review([png], stub, "m", 5)
    assert stub.calls == 1
    _png(tmp_path / "page.png", gray=200)                    # new bytes -> new question
    lv.visual_review([png], stub, "m", 5)
    assert stub.calls == 2


def test_visual_review_persistent_cache_survives_memory_clear(tmp_path):
    png = _png(tmp_path / "page.png")
    cache = tmp_path / "cache.json"
    first = StubVision([{"findings": [{"kind": "broken_list", "problem": "flattened"}]}])
    assert lv.visual_review([png], first, "m", 5, cache_path=cache)[0]["kind"] == "broken_list"
    assert cache.is_file()
    lv.clear_cache()
    second = StubVision([{"findings": [{"kind": "broken_table", "problem": "wrong"}]}])
    findings = lv.visual_review([png], second, "m", 5, cache_path=cache)
    assert second.calls == 0
    assert findings[0]["kind"] == "broken_list"


def test_visual_review_unavailable_provider_is_skipped(tmp_path):
    png = _png(tmp_path / "page.png")
    stub = StubVision(error=ProviderError("unavailable", "adapter cannot attach images"))
    result = lv.visual_review([png], stub, "m", 5)
    assert isinstance(result, dict) and "skipped" in result
    assert "cannot attach images" in result["skipped"]


def test_visual_review_bad_json_becomes_an_other_finding(tmp_path):
    png = _png(tmp_path / "page.png")
    stub = StubVision(["I could not read this page, sorry."])
    findings = lv.visual_review([{"png": png, "note": "N.md", "section": "S"}], stub, "m", 5)
    assert len(findings) == 1 and findings[0]["kind"] == "other"
    assert "unreadable review answer" in findings[0]["problem"]
    assert findings[0]["note"] == "N.md" and findings[0]["section"] == "S"


def test_visual_review_missing_picture_is_reported_not_dropped(tmp_path):
    missing = tmp_path / "gone.png"
    findings = lv.visual_review([missing], StubVision(), "m", 5)
    assert len(findings) == 1 and findings[0]["kind"] == "other"
    assert "picture missing" in findings[0]["problem"]


# ------------------------------------------------------------------------------------------------- rules

def test_rule_suggestions_group_and_are_stable():
    findings = [
        {"kind": "tabel_rusak", "problem": "header merged", "note": "02 - B.md"},
        {"kind": "missing_image", "problem": "placeholder", "note": "01 - A.md"},
        {"kind": "broken_table", "problem": "row shifted", "note": "01 - A.md"},
    ]
    suggestions = lv.rule_suggestions(findings)
    assert suggestions == lv.rule_suggestions(findings)
    assert len(suggestions) == 2
    assert suggestions[0].startswith("CANDIDATE LAY-VIS-TABLE")
    assert "2 rendered finding(s)" in suggestions[0]
    assert "01 - A.md" in suggestions[0] and "02 - B.md" in suggestions[0]
    assert "header merged" in suggestions[0] and "row shifted" in suggestions[0]
    assert suggestions[1].startswith("CANDIDATE LAY-VIS-IMAGE")
    assert "notes: 01 - A.md" in suggestions[1]


def test_rule_suggestions_empty_and_skipped_input():
    assert lv.rule_suggestions([]) == []
    assert lv.rule_suggestions({"skipped": "no provider"}) == []
    assert lv.rule_suggestions(None) == []


# ------------------------------------------------------------------------------------------------- vault

def test_run_visual_check_writes_report_findings_and_cache(tmp_path):
    vault = _sample_vault(tmp_path)
    stub = StubVision([
        {"findings": [{"kind": "broken_table", "problem": "table spilled into loose text"}]},
        {"findings": []},
        {"findings": []},
    ])
    report = lv.run_visual_check(vault, ai={"provider": stub, "model": "vision", "timeout": 30},
                                 sample=1, seed=0)
    assert report["sampled"] == 1 and report["pictures"] >= 1
    assert report["skipped"] is None
    assert report["findings"] and report["findings"][0]["kind"] == "broken_table"
    assert report["suggestions"] and report["suggestions"][0].startswith("CANDIDATE")
    note = vault / lv.REPORT_NOTE
    assert note.is_file()
    text = note.read_text(encoding="utf-8")
    assert "# Visual layout check" in text
    assert "broken_table" in text and "table spilled into loose text" in text
    assert "CANDIDATE LAY-VIS-TABLE" in text
    assert (vault / lv.CACHE_NAME).is_file()
    assert not (vault / lv.REPORT_NOTE).read_bytes().startswith(PNG_MAGIC)


def test_run_visual_check_without_ai_still_writes_report(tmp_path):
    vault = _sample_vault(tmp_path)
    report = lv.run_visual_check(vault, ai=None)
    assert report["sampled"] >= 1 and report["pictures"] == 0
    assert report["findings"] == []
    assert "no AI provider" in report["skipped"]
    text = (vault / lv.REPORT_NOTE).read_text(encoding="utf-8")
    assert "skipped - no AI provider supplied" in text
    assert "No visible layout damage reported." in text


def test_run_visual_check_respects_sample_limit(tmp_path):
    vault = tmp_path / "vault"
    for index in range(8):
        _note(vault, f"{index + 1:02d} - N.md", f"## Section {index}\n\ntext {index}\n")
    stub = StubVision([{"findings": []}] * 8)
    report = lv.run_visual_check(vault, ai={"provider": stub, "model": "m"}, sample=2)
    assert report["sampled"] == 2
    assert report["pictures"] == 2
    assert stub.calls == 2


def test_run_visual_check_reports_unavailable_provider(tmp_path):
    vault = _sample_vault(tmp_path)
    stub = StubVision(error=ProviderError("unavailable", "no image support"))
    report = lv.run_visual_check(vault, ai=stub, sample=1)
    assert "no image support" in report["skipped"]
    assert report["findings"] == []
    assert "no image support" in (vault / lv.REPORT_NOTE).read_text(encoding="utf-8")


def test_run_visual_check_render_failure_is_reported(tmp_path, monkeypatch):
    vault = _sample_vault(tmp_path)

    def broken(*args, **kwargs):
        raise RuntimeError("renderer exploded")

    monkeypatch.setattr(lv, "render_markdown", broken)
    report = lv.run_visual_check(vault, ai=StubVision(), sample=1)
    assert report["pictures"] == 0
    assert report["errors"] and "renderer exploded" in report["errors"][0]["error"]
    assert report["skipped"] == "no picture could be rendered"
    assert "Render errors" in (vault / lv.REPORT_NOTE).read_text(encoding="utf-8")


def test_run_visual_check_requires_a_vault_and_a_provider(tmp_path):
    with pytest.raises(NotADirectoryError):
        lv.run_visual_check(tmp_path / "missing")
    vault = tmp_path / "vault"
    vault.mkdir()
    with pytest.raises(ValueError):
        lv.run_visual_check(vault, ai={})
