"""Regression tests for task FD (findings 28-40, 44-48).

Every test here fails on the code before the FD fixes and passes afterwards.
All fixtures are synthetic; no network, no real book text.
"""

from __future__ import annotations

import json
import re
import sys
import time
import zipfile
from pathlib import Path

import pymupdf
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from translate_any_book import cli, exporters, safeio, tables
from translate_any_book.enrich import (
    _is_reference_page,
    _numbers_ok,
    coverage_report,
    emphasize,
    polish_sample,
    summarize_sections,
)
from translate_any_book.extraction import Block, Document, extract
from translate_any_book.ledger import Ledger
from translate_any_book.merge import merge_books
from translate_any_book.pipeline import plan_chunks


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #

@pytest.fixture()
def db(tmp_path):
    ledger = Ledger(tmp_path / "tab.sqlite3")
    yield ledger
    ledger.close()


def _blocks(chapters):
    """chapters: [(title, [(kind, text, level), ...])] -> list[Block] with stable ids."""
    out = []
    for ch_no, (title, items) in enumerate(chapters, 1):
        out.append(Block(f"c{ch_no:03d}-b0001", ch_no, "heading", title, 1, 1))
        for n, item in enumerate(items, 2):
            kind, text, level = (item + (0,))[:3] if len(item) == 2 else item
            out.append(Block(f"c{ch_no:03d}-b{n:04d}", ch_no, kind, text, 1, level))
    return out


def _document(tmp_path, chapters, *, name="book.txt", body="", sha="x" * 64):
    path = tmp_path / name
    if not path.exists():
        path.write_text(body or "Synthetic source.\n", encoding="utf-8")
    return Document(
        title="Synthetic", source_path=str(path), source_sha256=sha, format=path.suffix.lstrip("."),
        blocks=_blocks(chapters), warnings=[], chapters=[c[0] for c in chapters],
    )


def _job(db, doc, target="id", settings=None):
    chunks = plan_chunks(doc, max_chars=100000)
    return db.create_job(doc, chunks, target, settings or {}), chunks


def _identity(db, job_id, chunks):
    for c in chunks:
        db.update_chunk(job_id, c["id"], translation={str(b["id"]): b.get("text", "") for b in c["blocks"]})


def _write_translation(db, job_id, chunks, fn):
    for c in chunks:
        db.update_chunk(job_id, c["id"], translation={str(b["id"]): fn(b) for b in c["blocks"]})


class _Result:
    def __init__(self, text):
        self.text = text


class _Provider:
    def __init__(self, responder):
        self.responder = responder
        self.prompts = []

    def run(self, model, prompt, timeout):
        self.prompts.append(prompt)
        return _Result(json.dumps(self.responder(prompt)))


def _image(tmp_path):
    path = tmp_path / "figure.png"
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 40, 30), False)
    pix.clear_with(90)
    pix.save(str(path))
    return path


def _book(blocks, *, title="FD Book", status="reviewed", image_path=None):
    return {
        "title": title,
        "language": "id",
        "source_language": "en",
        "status": status,
        "source_sha256": "a" * 64,
        "generator": "Translate Any Book",
        "chapters": [{
            "number": 1,
            "title": "Chapter One",
            "blocks": [
                {"id": f"c001-b{n:04d}", "kind": kind, "text": text, "source": "",
                 "level": level, "page": 1, "verified": verified, "image_path": image_path}
                for n, (kind, text, level, verified) in enumerate(blocks, 1)
            ],
        }],
    }


def _markdown(book, tmp_path):
    return exporters.export(book, tmp_path / "md", ["markdown"])[0].read_text(encoding="utf-8")


# --------------------------------------------------------------------------- #
# 28 - polish must use the job's SOURCE language for the source-side checks
# --------------------------------------------------------------------------- #

def test_fd28_polish_rejects_negation_lost_from_english_source(tmp_path, db):
    from translate_any_book.pipeline import plan_chunks as _plan

    source = "Patients must not take more than 4 g of this medicine every day."
    doc = _document(tmp_path, [("Chapter One", [("paragraph", source)])])
    assert _plan(doc, max_chars=100000)
    job_id, chunks = _job(db, doc, "id", {"translation": {"source_language": "en", "target_language": "id"}})
    draft = ("Jangan minum obat ini lebih dari 4 g setiap hari karena dosis yang terlalu tinggi dapat "
             "menyebabkan pendarahan yang berbahaya pada hati dan ginjal untuk waktu yang lama.")
    for c in chunks:
        db.update_chunk(job_id, c["id"],
                        translation={str(b["id"]): draft for b in c["blocks"]}, state="passed")

    def responder(prompt):
        items = json.loads(re.search(r"<<<SOURCE_JSON\n(.*?)\nSOURCE_JSON>>>", prompt, re.S).group(1))
        return {"translations": [{"id": it["id"], "text": it["draft"].replace("Jangan ", "", 1)}
                                 for it in items]}

    report = polish_sample(db, job_id, _Provider(responder), n=5)
    assert report["sampled"] == 1
    assert report["polished"] == [], report
    assert report["rejected"], report
    assert "negation missing" in report["rejected"][0]["detail"]
    # the harmful polish was never written back to the ledger
    stored = [v for c in db.chunks(job_id) for v in (c["translation"] or {}).values()]
    assert stored and all(v.startswith("Jangan ") for v in stored)


# --------------------------------------------------------------------------- #
# 29 - unrelated equal-length text must not prove extraction coverage
# --------------------------------------------------------------------------- #

def test_fd29_unrelated_equal_length_sentence_is_reported_missing(tmp_path, db):
    first = "Alpha beta gamma delta epsilon zeta eta theta."
    second = "Purple orange silver cotton velvet tunnel basket window."
    doc = _document(tmp_path, [("Chapter One", [("paragraph", second)])], body=first + "\n" + second + "\n")
    job_id, _chunks = _job(db, doc)
    report = coverage_report(db, job_id, doc)
    assert report["source_sentences"] == 2, report
    assert report["missing_from_extraction"] == 1, report
    assert report["extraction_coverage_percent"] == 50.0


def test_fd29_shuffled_shared_vocabulary_is_reported_missing(tmp_path, db):
    sentence = "Alpha beta gamma delta epsilon zeta eta theta."
    shuffled = "theta eta zeta epsilon delta gamma beta alpha."
    doc = _document(tmp_path, [("Chapter One", [("paragraph", shuffled)])], body=sentence + "\n")
    job_id, _chunks = _job(db, doc)
    report = coverage_report(db, job_id, doc)
    assert report["missing_from_extraction"] == 1, report
    assert report["extraction_coverage_percent"] == 0.0


# --------------------------------------------------------------------------- #
# 30 - non-Latin prose must be measurable (and never silently "0 missing")
# --------------------------------------------------------------------------- #

def test_fd30_chinese_source_sentences_are_measured(tmp_path, db):
    first = "请每天按时服用这种药物并记录所有不良反应。"
    second = "这种药物不能与酒精一起服用并且必须饭后服用。"
    doc = _document(tmp_path, [("第一章", [("paragraph", first)])], body=first + "\n" + second + "\n")
    job_id, _chunks = _job(db, doc)
    report = coverage_report(db, job_id, doc)
    assert report["source_sentences"] >= 2, report
    assert report["missing_from_extraction"] >= 1, report
    assert report["extraction_coverage_percent"] is not None
    assert report["extraction_coverage_percent"] < 100.0


def test_fd30_cyrillic_and_arabic_sentences_are_split():
    from translate_any_book.enrich import _sentences

    ru = ("Этот пациент должен принимать это лекарство каждый день без пропусков. "
          "Не превышайте дозу лекарства больше чем указано в инструкции.")
    ar = ("يجب على المريض تناول الدواء كل يوم بانتظام شديد. "
          "لا تتجاوز الجرعة المقررة للشخص البالغ في أي وقت.")
    assert len(list(_sentences(ru))) == 2
    assert len(list(_sentences(ar))) == 2


def test_fd30_nonempty_source_without_measurable_sentences_is_a_gate(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TAB_NO_BANNER", "1")
    (tmp_path / "s.yaml").write_text(
        "schema_version: 1\nworkspace: ./ws\n"
        "translation: {target_language: id, mode: natural, profile: economy}\n"
        "providers: {fake: {kind: fake, enabled: true}}\n"
        "roles: {translator: {route: 'fake:default'}, reviewer_1: {route: 'fake:default'}, reviewer_2: {route: null},"
        " judge: {route: null}}\n"
        "export: {formats: [txt], split: book}\n", encoding="utf-8")
    book = tmp_path / "tiny.txt"
    book.write_text("Hi there.\n\nGood day.\n", encoding="utf-8")
    run = lambda *a: cli.main(["--settings", str(tmp_path / "s.yaml"), "--no-banner", *a])
    assert run("start", str(book), "--yes") in (0, 3)
    capsys.readouterr()
    code = run("coverage")
    output = capsys.readouterr().out
    assert code == cli.EXIT_GATE, output
    assert "NOT CHECKED" in output


# --------------------------------------------------------------------------- #
# 31 - one URL must not turn a content page into a bibliography
# --------------------------------------------------------------------------- #

def test_fd31_one_url_does_not_skip_a_content_page(tmp_path, db):
    text = ("Water is important for every human body and must be drunk daily. "
            "The nurse records the amount for each patient in the chart. "
            "More information is available at https://example.com/water for the team.")
    assert _is_reference_page(text) is False
    doc = _document(tmp_path, [("Chapter One", [("paragraph", text)])], body=text + "\n")
    job_id, _chunks = _job(db, doc)
    report = coverage_report(db, job_id, doc)
    assert report["skipped_reference_pages"] == 0, report
    assert report["source_sentences"] == 3, report
    assert report["extraction_coverage_percent"] == 100.0


def test_fd31_real_bibliography_page_is_still_skipped():
    text = "\n".join([
        "Smith et al found that water is good for the human body and the mind.",
        "Jones et al found that air is good for the human body and the mind.",
        "Brown et al found that sleep is good for the human body and the mind.",
        "Green et al found that food is good for the human body and the mind.",
    ])
    assert _is_reference_page(text) is True


# --------------------------------------------------------------------------- #
# 32 - summary numbers must keep their unit
# --------------------------------------------------------------------------- #

def test_fd32_summary_number_unit_must_match_source():
    section = "Give 10 mg every 6 hours for adults and monitor the patient closely every day."
    assert _numbers_ok(["Give 6 mg now."], section) is False
    assert _numbers_ok(["Give 10 mg every 6 hours."], section) is True


# --------------------------------------------------------------------------- #
# 33 - repeated section titles must not overwrite earlier summaries
# --------------------------------------------------------------------------- #

def test_fd33_repeated_section_titles_keep_both_summaries():
    section = ("Give 10 mg every 6 hours for adults and record the time. "
               "Never give more than 4 g in one day. " * 15)
    book = {"chapters": [
        {"number": 1, "title": "One", "blocks": [
            {"id": "a1", "kind": "heading", "text": "Introduction", "level": 1},
            {"id": "a2", "kind": "paragraph", "text": section}]},
        {"number": 2, "title": "Two", "blocks": [
            {"id": "b1", "kind": "heading", "text": "Introduction", "level": 1},
            {"id": "b2", "kind": "paragraph", "text": section.replace("10 mg", "20 mg")}]},
    ]}
    points = ["Give 10 mg every 6 hours.", "Never give more than 4 g.", "Record the time for every patient."]
    responses = iter([{"points": points}, {"points": [p.replace("10 mg", "20 mg") for p in points]}])
    provider = _Provider(lambda prompt: next(responses))
    summaries = summarize_sections(book, provider)
    assert len(summaries) == 2, summaries
    assert len(set(map(str, summaries.values()))) == 2


# --------------------------------------------------------------------------- #
# 34 - highlighting must not touch URLs or inline code
# --------------------------------------------------------------------------- #

def test_fd34_emphasize_protects_urls_and_inline_code():
    pack = {"warning_words": ["warning", "caution"], "measure_units": ["mg"]}
    text = ("Read https://example.com/warning and https://example.com/10mg before you give 10 mg now. "
            "The command `give 5 mg` stays code.")
    out = emphasize(text, pack)
    assert "https://example.com/warning" in out
    assert "https://example.com/10mg" in out
    assert "`give 5 mg`" in out
    assert "==10 mg==" in out
    assert "**warning**" not in out


# --------------------------------------------------------------------------- #
# 35 - non-Latin chapter titles are not all the same empty title
# --------------------------------------------------------------------------- #

def test_fd35_non_latin_titles_do_not_merge_unrelated_chapters(tmp_path, db):
    a = _document(tmp_path, [("序論", [("paragraph", "First book content about water and health.")])],
                  name="a.txt", sha="a" * 64)
    b = _document(tmp_path, [("付録", [("paragraph", "Second book content about air and health.")])],
                  name="b.txt", sha="b" * 64)
    ja, ca = _job(db, a)
    jb, cb = _job(db, b)
    _identity(db, ja, ca)
    _identity(db, jb, cb)
    merged = merge_books([ja, jb], db, "Merged")
    assert len(merged["chapters"]) == 2, [c["title"] for c in merged["chapters"]]
    for chapter in merged["chapters"]:
        texts = " ".join(bl["text"] for bl in chapter["blocks"])
        assert ("water" in texts) != ("air" in texts), texts


def test_fd35_genuinely_empty_titles_are_kept_per_source(tmp_path, db):
    a = Document("a", str(tmp_path / "a.txt"), "c" * 64, "txt",
                 [Block("c001-b0002", 1, "paragraph", "First empty title content here and more words.", 1)],
                 [], [""])
    b = Document("b", str(tmp_path / "b.txt"), "d" * 64, "txt",
                 [Block("c001-b0002", 1, "paragraph", "Second empty title content here and more words.", 1)],
                 [], [""])
    ja, ca = _job(db, a)
    jb, cb = _job(db, b)
    _identity(db, ja, ca)
    _identity(db, jb, cb)
    merged = merge_books([ja, jb], db, "Merged")
    assert len(merged["chapters"]) == 2


# --------------------------------------------------------------------------- #
# 36 - source labels must not corrupt code or table data
# --------------------------------------------------------------------------- #

def test_fd36_merge_does_not_label_code_or_table_text(tmp_path, db):
    doc = _document(tmp_path, [("Chapter One", [
        ("code", 'print("ok") = 1', 0),
        ("table", "Item | Count\nA | 2", 0),
        ("paragraph", "Normal prose stays labelled.", 0),
    ])], name="a.txt", sha="e" * 64)
    job_id, chunks = _job(db, doc)
    _identity(db, job_id, chunks)
    merged = merge_books([job_id], db, "Merged")
    by_kind = {b["kind"]: b for b in merged["chapters"][0]["blocks"]}
    assert by_kind["code"]["text"] == 'print("ok") = 1'
    assert by_kind["table"]["text"] == "Item | Count\nA | 2"
    assert by_kind["paragraph"]["text"].endswith("[Synthetic]")
    assert by_kind["code"]["book"] == "Synthetic"


# --------------------------------------------------------------------------- #
# 37 - table repair must preserve text and numeric zero
# --------------------------------------------------------------------------- #

def test_fd37_ai_table_repair_rejects_text_deletion():
    original = [["Item", "Count"], ["A", "12"]]
    assert tables.review_table_with_ai(b"png", original, lambda *_: [["", ""], ["", "12"]]) is None
    assert tables.review_table_with_ai(b"png", original, lambda *_: original) == original


def test_fd37_numeric_zero_cell_is_not_emptied(tmp_path):
    block = Block("t", 1, "table", "Count", 1)
    block.meta = {"rows": [["Count"], [0]]}
    doc = Document("x", "x.pdf", "0" * 64, "pdf", [block], [], ["x"])
    result = tables.repair_tables(doc, None)
    assert result.rows["t"] == [["Count"], ["0"]]


# --------------------------------------------------------------------------- #
# 38 - different same-width tables must not be merged
# --------------------------------------------------------------------------- #

def test_fd38_distinct_same_width_tables_stay_separate(tmp_path):
    pdf = tmp_path / "two.pdf"
    document = pymupdf.open()
    document.new_page()
    document.new_page()
    document.save(str(pdf))
    document.close()
    a = Block("ta", 1, "table", "Head A | Value\n1 | 2", 1)
    a.meta = {"rows": [["Head A", "Value"], ["1", "2"]]}
    b = Block("tb", 1, "table", "Different | Value\n3 | 4", 2)
    b.meta = {"rows": [["Different", "Value"], ["3", "4"]]}
    doc = Document("x", str(pdf), "0" * 64, "pdf", [a, b], [], ["x"])
    result = tables.repair_tables(doc, str(pdf))
    assert result.rows["ta"] == [["Head A", "Value"], ["1", "2"]]
    assert result.rows["tb"] == [["Different", "Value"], ["3", "4"]]


def test_fd38_joined_continuation_is_consumed_once(tmp_path):
    pdf = tmp_path / "two.pdf"
    document = pymupdf.open()
    document.new_page()
    document.new_page()
    document.save(str(pdf))
    document.close()
    a = Block("ta", 1, "table", "Head | Value\n1 | 2", 1)
    a.meta = {"rows": [["Head", "Value"], ["1", "2"]]}
    b = Block("tb", 1, "table", "Head | Value\n3 | 4", 2)
    b.meta = {"rows": [["Head", "Value"], ["3", "4"]]}
    doc = Document("x", str(pdf), "0" * 64, "pdf", [a, b], [], ["x"])
    result = tables.repair_tables(doc, str(pdf))
    assert result.rows["ta"] == [["Head", "Value"], ["1", "2"], ["3", "4"]]
    assert "tb" not in result.rows


# --------------------------------------------------------------------------- #
# 39 - column clustering must stay near-linear in the number of words
# --------------------------------------------------------------------------- #

def test_fd39_column_clustering_is_not_quadratic():
    def runtime(n):
        words = [(0.0, float(i % 500), "", "", "w") for i in range(n)]
        started = time.perf_counter()
        tables._cluster_columns(words)
        return time.perf_counter() - started

    small, large = runtime(12000), runtime(24000)
    ratio = large / max(small, 0.002)
    assert ratio < 3.5, f"doubling the input multiplied the runtime by {ratio:.1f}"


# --------------------------------------------------------------------------- #
# 40 - PDF export must not silently corrupt non-BMP characters
# --------------------------------------------------------------------------- #

def test_fd40_pdf_safe_text_rejects_non_bmp():
    with pytest.raises(ValueError, match=r"U\+FFFF|U\+1F600"):
        exporters._pdf_safe_text("A happy face \U0001F600 here.")


def test_fd40_pdf_export_fails_clearly_for_emoji(tmp_path):
    book = _book([("paragraph", "A happy face \U0001F600 here.", 0, True)])
    with pytest.raises(ValueError, match=r"U\+FFFF|U\+1F600"):
        exporters.export(book, tmp_path / "out", ["pdf"])


# --------------------------------------------------------------------------- #
# 44 - nested list levels survive every format
# --------------------------------------------------------------------------- #

def test_fd44_markdown_and_txt_keep_list_levels(tmp_path):
    book = _book([
        ("list_item", "Parent step", 1, True),
        ("list_item", "Child step", 2, True),
    ])
    md = _markdown(book, tmp_path)
    assert re.search(r"(?m)^- Parent step$", md), md
    assert re.search(r"(?m)^  - Child step$", md), md
    txt = exporters.export(book, tmp_path / "txt", ["txt"])[0].read_text(encoding="utf-8")
    assert re.search(r"(?m)^- Parent step$", txt), txt
    assert re.search(r"(?m)^  - Child step$", txt), txt


def test_fd44_html_keeps_nested_list_containers(tmp_path):
    book = _book([
        ("list_item", "Parent step", 1, True),
        ("list_item", "Child step", 2, True),
    ])
    html = exporters.export(book, tmp_path / "html", ["html"])[0].read_text(encoding="utf-8")
    assert html.count("<ul>") == 2, html
    assert html.index("Parent step") < html.index("<ul>", html.index("Parent step")) < html.index("Child step")


def test_fd44_docx_keeps_list_levels(tmp_path):
    book = _book([
        ("list_item", "Parent step", 1, True),
        ("list_item", "Child step", 2, True),
    ])
    path = exporters.export(book, tmp_path / "docx", ["docx"])[0]
    with zipfile.ZipFile(path) as archive:
        document = archive.read("word/document.xml").decode("utf-8")
    assert 'w:ilvl w:val="0"' in document
    assert 'w:ilvl w:val="1"' in document


# --------------------------------------------------------------------------- #
# 45 - code fences and unverified markers stay well-formed
# --------------------------------------------------------------------------- #

def test_fd45_markdown_code_fence_is_longer_than_code(tmp_path):
    code = "Use ``` to open a fence.\nprint('ok')"
    book = _book([("code", code, 0, True)])
    md = _markdown(book, tmp_path)
    assert "````\n" + code + "\n````" in md, md


def test_fd45_unverified_code_marker_is_separate_markdown_paragraph(tmp_path):
    book = _book([("code", "print('ok')", 0, False)])
    md = _markdown(book, tmp_path)
    assert "``` [unverified]" not in md
    assert md.rstrip().endswith("[unverified]"), md


def test_fd45_txt_marks_unverified_code(tmp_path):
    book = _book([("code", "print('ok')", 0, False)])
    txt = exporters.export(book, tmp_path / "txt", ["txt"])[0].read_text(encoding="utf-8")
    assert "[unverified]" in txt


# --------------------------------------------------------------------------- #
# 46 - literal pipes in cells must not create extra columns
# --------------------------------------------------------------------------- #

def test_fd46_escaped_pipe_is_one_cell_in_markdown_and_html():
    text = r"a\|b | c" + "\n" + "1 | 2"
    md = exporters._md_table(text)
    assert md.split("\n")[0] == r"| a\|b | c |", md
    html = exporters._html_table(text)
    assert "<th>a|b</th><th>c</th>" in html, html


def test_fd46_txt_shows_cell_without_escape_backslash(tmp_path):
    book = _book([("table", r"a\|b | c" + "\n" + "1 | 2", 0, True)])
    txt = exporters.export(book, tmp_path / "txt", ["txt"])[0].read_text(encoding="utf-8")
    assert "a|b | c" in txt
    assert "a\\|b" not in txt


def test_fd46_html_extraction_escapes_literal_pipes(tmp_path):
    page = tmp_path / "table.html"
    page.write_text("<html><body><table><tr><td>a|b</td><td>c</td></tr>"
                    "<tr><td>1</td><td>2</td></tr></table></body></html>", encoding="utf-8")
    doc = extract(page)
    block = next(b for b in doc.blocks if b.kind == "table")
    assert block.text == r"a\|b | c" + "\n1 | 2", block.text
    assert exporters._md_table(block.text).split("\n")[0] == r"| a\|b | c |"


# --------------------------------------------------------------------------- #
# 47 - filenames are bounded by bytes, not only characters
# --------------------------------------------------------------------------- #

def test_fd47_unicode_filename_fits_filesystem_bytes():
    name = exporters._compose_filename("", "\U0001F600" * 80, ".md")
    assert name.endswith(".md")
    assert len(name.encode("utf-8")) <= 240, len(name.encode("utf-8"))


def test_fd47_safe_slug_is_bounded_in_bytes():
    slug = safeio.safe_slug("\U00010400" * 80)
    assert len(slug.encode("utf-8")) <= 240, len(slug.encode("utf-8"))


# --------------------------------------------------------------------------- #
# 48 - DOCX export streams images instead of keeping whole-book copies
# --------------------------------------------------------------------------- #

def test_fd48_docx_streams_media_without_writestr(tmp_path, monkeypatch):
    image = _image(tmp_path)
    book = _book([("paragraph", "Before the figure.", 0, True),
                  ("image", "Figure", 0, True),
                  ("paragraph", "After the figure.", 0, True)], image_path=str(image))
    written = []
    original = zipfile.ZipFile.writestr

    def record(self, name, data, *args, **kwargs):
        written.append(str(name))
        return original(self, name, data, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "writestr", record)
    path = exporters.export(book, tmp_path / "out", ["docx"])[0]
    assert not any(name.startswith("word/media/") for name in written), written
    with zipfile.ZipFile(path) as archive:
        assert any(name.startswith("word/media/") for name in archive.namelist())
        assert "Before the figure." in archive.read("word/document.xml").decode("utf-8")
