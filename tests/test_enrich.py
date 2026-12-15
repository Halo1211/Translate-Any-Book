"""Tests for the T4 enrichment team (pkg/translate_any_book/enrich.py, merge.py).

All fixtures are generated programmatically in tmp_path: synthetic PDFs via
PyMuPDF and synthetic EPUBs via ebooklib/zipfile. No real book text, no network.
"""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pymupdf as fitz
import pytest
from ebooklib import epub

from translate_any_book.enrich import (
    audit_emphasis,
    coverage_report,
    emphasize,
    polish_sample,
    summarize_sections,
)
from translate_any_book.merge import merge_books
from translate_any_book.extraction import Block, Document, extract
from translate_any_book.ledger import Ledger
from translate_any_book.pipeline import plan_chunks


# --------------------------------------------------------------------------- #
# fixtures and helpers
# --------------------------------------------------------------------------- #

@pytest.fixture
def db(tmp_path):
    ledger = Ledger(tmp_path / "tab.sqlite3")
    yield ledger
    ledger.close()


def _make_pdf(tmp_path, pages):
    doc = fitz.open()
    for text in pages:
        page = doc.new_page()
        y = 72
        for line in text.split("\n"):
            page.insert_text((72, y), line, fontsize=11)
            y += 16
    p = tmp_path / "source.pdf"
    doc.save(str(p))
    doc.close()
    return p


def _make_epub(tmp_path, chapters):
    book = epub.EpubBook()
    book.set_identifier("synthetic")
    book.set_title("Synthetic Book")
    book.set_language("en")
    items = []
    for i, (title, body) in enumerate(chapters):
        item = epub.EpubHtml(title=title, file_name=f"chap{i}.xhtml", lang="en")
        item.content = f"<html><body><h1>{title}</h1>{body}</body></html>"
        book.add_item(item)
        items.append(item)
    book.toc = tuple(items)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav"] + items
    p = tmp_path / "source.epub"
    epub.write_epub(str(p), book)
    return p


def _make_document(title, chapters, source="source.txt", sha256="x" * 64):
    blocks = []
    ch_no = 1
    for chap_title, paras in chapters:
        blocks.append(Block(id=f"c{ch_no:03d}-b0001", chapter=ch_no, kind="heading",
                            text=chap_title, page=1, level=1))
        for i, para in enumerate(paras, 2):
            blocks.append(Block(id=f"c{ch_no:03d}-b{i:04d}", chapter=ch_no, kind="paragraph",
                                text=para, page=1))
        ch_no += 1
    return Document(
        title=title, source_path=source, source_sha256=sha256, format="txt",
        blocks=blocks, warnings=[], chapters=[c[0] for c in chapters],
    )


def _make_job(db, doc, target_language="id"):
    chunks = plan_chunks(doc, max_chars=10000)
    job_id = db.create_job(doc, chunks, target_language, {})
    return job_id, chunks


def _set_identity(db, job_id, chunks):
    for c in chunks:
        tr = {str(b["id"]): b.get("text", "") for b in c["blocks"]}
        db.update_chunk(job_id, c["id"], translation=tr)


class _Result:
    def __init__(self, text):
        self.text = text


class SummaryProvider:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    def run(self, model, prompt, timeout):
        self.calls += 1
        resp = self.responses.pop(0) if self.responses else {"points": []}
        return _Result(json.dumps(resp))


class PolishProvider:
    def __init__(self, mode="ok"):
        self.mode = mode
        self.calls = 0

    def run(self, model, prompt, timeout):
        self.calls += 1
        if "<task>polish-semantic-review</task>" in prompt:
            m = re.search(r"<<<SOURCE_JSON\n(.*?)\nSOURCE_JSON>>>", prompt, re.S)
            items = json.loads(m.group(1)) if m else []
            return _Result(json.dumps({
                "reviews": [{"id": it["id"], "equivalent": True} for it in items]
            }))
        m = re.search(r"<<<SOURCE_JSON\n(.*?)\nSOURCE_JSON>>>", prompt, re.S)
        items = json.loads(m.group(1)) if m else []
        out = []
        for index, it in enumerate(items):
            if self.mode == "break" and index == 0:
                # change the first number -> a new high/critical finding
                text = re.sub(r"\b\d+(?:[.,]\d+)?\b", "20", it["draft"], count=1)
                out.append({"id": it["id"], "text": text})
            else:
                out.append({"id": it["id"], "text": it["draft"] + " [edited]"})
        return _Result(json.dumps({"translations": out}))


def _langpack():
    return {"warning_words": ["caution", "warn", "warning", "never", "must not",
                              "contraindicated", "critical"]}


# --------------------------------------------------------------------------- #
# coverage
# --------------------------------------------------------------------------- #

def _set_translation(db, job_id, chunks, fn):
    for c in chunks:
        db.update_chunk(job_id, c["id"], translation={str(b["id"]): fn(b) for b in c["blocks"]})




def _fake_indonesian(b):
    """A translation in ANOTHER language that keeps the numbers (regression: coverage once compared the
    English source with the translation by word overlap, which can never match across languages)."""
    nums = " ".join(re.findall(r"\d+(?:[.,]\d+)?", b.get("text", "")))
    return f"Terjemahan blok {nums}".strip()


def test_coverage_100_percent_for_a_real_foreign_translation(tmp_path, db):
    pdf = _make_pdf(tmp_path, [
        "Chapter One\n\nThe dose is 10 mg every 6 hours. Patients must not exceed 4 g per day.\n\nFluids should be given for at least 12 hours.",
        "Chapter Two\n\nRecord the time and temperature. Never copy a dose from memory.\n\nKeep records for at least 5 years.",
    ])
    doc = extract(pdf)
    job_id, chunks = _make_job(db, doc)
    _set_translation(db, job_id, chunks, _fake_indonesian)

    report = coverage_report(db, job_id, doc)
    assert report["source_sentences"] > 0
    assert report["extraction_coverage_percent"] == 100.0, report["missing"]
    assert report["translation_coverage_percent"] == 100.0, report["untranslated"]
    assert report["number_mismatch_count"] == 0


def test_coverage_reports_untranslated_and_number_mismatch(tmp_path, db):
    pdf = _make_pdf(tmp_path, [
        "Chapter One\n\nThe dose is 10 mg every 6 hours. Patients must not exceed 4 g per day.",
        "Chapter Two\n\nThe nurse must record the time and the temperature of the patient every four hours.",
    ])
    doc = extract(pdf)
    job_id, chunks = _make_job(db, doc)

    def tr(b):
        if b.get("page") == 2:
            return ""
        return "Dosisnya 100 mg" if "10 mg" in b.get("text", "") else _fake_indonesian(b)
    _set_translation(db, job_id, chunks, tr)

    report = coverage_report(db, job_id, doc)
    assert report["untranslated_count"] > 0
    assert all(u["page"] == 2 for u in report["untranslated"])
    assert report["number_mismatch_count"] == 1
    assert report["translation_coverage_percent"] < 100.0


def test_coverage_reports_sentence_lost_at_extraction(tmp_path, db):
    from dataclasses import replace
    pdf = _make_pdf(tmp_path, [
        "Chapter One\n\nThe dose is 10 mg every 6 hours. Patients must not exceed 4 g per day.",
        "Chapter Two\n\nThe nurse must record the time and the temperature of the patient every four hours.",
    ])
    doc = extract(pdf)
    lost = replace(doc, blocks=[b for b in doc.blocks if "nurse" not in b.text])
    job_id, chunks = _make_job(db, lost)
    _set_translation(db, job_id, chunks, _fake_indonesian)

    report = coverage_report(db, job_id, lost)
    assert report["missing_from_extraction"] > 0
    assert any(m["page"] == 2 for m in report["missing"])
    assert report["extraction_coverage_percent"] < 100.0
    for m in report["missing"]:
        assert "signature" in m and "sentence" in m and "page" in m


def test_coverage_epub_foreign_translation(tmp_path, db):
    epub = _make_epub(tmp_path, [
        ("Chapter One", "<p>The dose is 10 mg every 6 hours. Patients must not exceed 4 g per day.</p>"),
        ("Chapter Two", "<p>Record the time and temperature.</p>"),
    ])
    doc = extract(epub)
    job_id, chunks = _make_job(db, doc)
    _set_translation(db, job_id, chunks, _fake_indonesian)

    report = coverage_report(db, job_id, doc)
    assert report["source_sentences"] > 0
    assert report["extraction_coverage_percent"] == 100.0, report["missing"]
    assert report["translation_coverage_percent"] == 100.0


# --------------------------------------------------------------------------- #
# emphasis
# --------------------------------------------------------------------------- #

def test_epub_coverage_does_not_join_a_heading_to_a_body_sentence(tmp_path, db):
    source = _make_epub(tmp_path, [
        ("Chapter One", "<h1>A short heading</h1><p>The garden path crosses a very small stream near the fence.</p>"),
    ])
    doc = extract(source)
    job, chunks = _make_job(db, doc)
    _set_translation(db, job, chunks, _fake_indonesian)
    report = coverage_report(db, job, doc)
    assert report["source_sentences"] == 1
    assert not report["missing"]


def test_emphasize_highlights_measures_and_warnings():
    text = ("Give 10 mg every 6 hours. The depth is 20 cm and the energy is 200 joule.\n"
            "Caution: never exceed 4 g per day.")
    out = emphasize(text, _langpack())
    for span in ("==10 mg==", "==6 hours==", "==20 cm==", "==200 joule==", "==4 g=="):
        assert span in out, out
    assert "**Caution**" in out
    assert "**never**" in out


def test_emphasize_uses_real_langpack(tmp_path):
    from translate_any_book import checks
    pack = checks._load_pack("en")
    out = emphasize("Warning: give 5 mg now.", pack)
    assert "**Warning**" in out
    assert "==5 mg==" in out


def test_emphasize_leaves_structural_lines_alone():
    text = "# Heading\n![[fig.png]]\n| a | b |\n---\n* bullet line\nGive 5 mg now.\n"
    out = emphasize(text, _langpack())
    lines = out.split("\n")
    assert lines[:5] == ["# Heading", "![[fig.png]]", "| a | b |", "---", "* bullet line"]
    assert "==5 mg==" in lines[5]


def test_audit_emphasis_accepts_clean_text():
    out = emphasize("Give 10 mg every 6 hours. Caution: never exceed 4 g.", _langpack())
    assert audit_emphasis(out, _langpack()) == []


def test_audit_emphasis_rejects_unhighlighted_measure():
    findings = audit_emphasis("Take 5 mg now.", _langpack())
    assert any(f["rule"] == "number_not_highlighted" for f in findings)


def test_audit_emphasis_rejects_empty_highlight():
    findings = audit_emphasis("Lead-in == == trail.", _langpack())
    assert any(f["rule"] == "empty_highlight" for f in findings)


# --------------------------------------------------------------------------- #
# summary
# --------------------------------------------------------------------------- #

def _long_section() -> str:
    return (
        "The dose is 10 mg every 6 hours for adults. "
        "Patients must not exceed 4 g per day. "
        "Children need 15 mg per kg of body weight. "
        "Record the time, the temperature and every medicine given. " * 6
    )


def test_summarize_sections_accepts_valid_summary():
    section = _long_section()
    book = {
        "chapters": [{
            "number": 1,
            "title": "Fever",
            "blocks": [
                {"id": "b1", "kind": "heading", "text": "Fever", "level": 1},
                {"id": "b2", "kind": "paragraph", "text": section},
            ],
        }]
    }
    provider = SummaryProvider([
        {"points": [
            "Give 10 mg every 6 hours to adults.",
            "Do not exceed 4 g per day.",
            "Use 15 mg per kg for children.",
        ]},
    ])
    summaries = summarize_sections(book, provider)
    assert summaries == {
        "Fever": [
            "Give 10 mg every 6 hours to adults.",
            "Do not exceed 4 g per day.",
            "Use 15 mg per kg for children.",
        ]
    }
    assert provider.calls == 1


def test_summarize_sections_rejects_invented_number():
    section = "The dose is 10 mg every 6 hours. " * 25
    book = {
        "chapters": [{
            "number": 1, "title": "Fever",
            "blocks": [
                {"id": "b1", "kind": "heading", "text": "Fever", "level": 1},
                {"id": "b2", "kind": "paragraph", "text": section},
            ],
        }]
    }
    provider = SummaryProvider([
        {"points": [
            "Give 10 mg every 6 hours.",
            "The patient is an adult.",
            "The limit is 999 mg for everyone.",
        ]},
    ])
    summaries = summarize_sections(book, provider)
    assert summaries == {"Fever": None}  # 999 mg is not in the section text


def test_summarize_sections_no_provider():
    book = {"chapters": [{"number": 1, "title": "Fever", "blocks": []}]}
    assert summarize_sections(book, None) == {}


def test_summarize_sections_skips_short_section():
    book = {
        "chapters": [{
            "number": 1, "title": "Fever",
            "blocks": [
                {"id": "b1", "kind": "heading", "text": "Fever", "level": 1},
                {"id": "b2", "kind": "paragraph", "text": "Short."},
            ],
        }]
    }
    provider = SummaryProvider([{"points": ["a", "b", "c"]}])
    summaries = summarize_sections(book, provider)
    assert summaries == {}
    assert provider.calls == 0


# --------------------------------------------------------------------------- #
# polish
# --------------------------------------------------------------------------- #

def test_polish_sample_accepts_clean_and_rejects_number_change(tmp_path, db):
    paras = [
        "The dose is 10 mg every 6 hours for adults. " + "Patients must not exceed 4 g per day. " * 8,
        "Record the time and temperature. Wait 30 minutes before checking. Never copy a dose from memory. " * 6,
    ]
    doc = _make_document("Clinic", [("Chapter One", paras)])
    job_id, chunks = _make_job(db, doc)
    _set_identity(db, job_id, chunks)
    for c in chunks:
        db.update_chunk(job_id, c["id"], state="passed")

    provider = PolishProvider(mode="break")
    report = polish_sample(db, job_id, provider, n=10)

    assert provider.calls == 2
    assert report["sampled"] == 2
    assert len(report["rejected"]) == 1, report
    assert len(report["polished"]) == 1
    assert report["rejected"][0]["id"] != report["polished"][0]["id"]
    all_ids = {b["id"] for c in chunks for b in c["blocks"]}
    assert report["rejected"][0]["id"] in all_ids
    assert report["polished"][0]["id"] in all_ids

    translations = {}
    for c in db.chunks(job_id):
        translations.update(c["translation"] or {})
    # accepted block was written back to the ledger
    acc = report["polished"][0]["id"]
    src = next(b.get("text", "") for c in chunks for b in c["blocks"] if b["id"] == acc)
    assert translations[acc] == src + " [edited]"
    # rejected block was not overwritten
    rej = report["rejected"][0]["id"]
    src = next(b.get("text", "") for c in chunks for b in c["blocks"] if b["id"] == rej)
    assert translations[rej] == src


def test_polish_sample_no_provider(tmp_path, db):
    doc = _make_document("Clinic", [("Chapter One", ["Some long paragraph " * 20])])
    job_id, chunks = _make_job(db, doc)
    _set_identity(db, job_id, chunks)
    report = polish_sample(db, job_id, None, n=10)
    assert report == {"sampled": 0, "polished": [], "rejected": [], "note": "no provider"}


# --------------------------------------------------------------------------- #
# merge
# --------------------------------------------------------------------------- #

def test_merge_books_dedupe_chapters_and_labels(tmp_path, db):
    doc_a = _make_document("Book A", [
        ("Chapter One: Fever", ["The dose is 10 mg every 6 hours.", "Record the time."]),
        ("Chapter Two: Records", ["Keep records for 5 years."]),
    ], source="a.pdf", sha256="a" * 64)
    doc_b = _make_document("Book B", [
        ("Chapter One: Fever", ["Give 10 mg every six hours.", "Check the chart."]),
        ("Chapter Three: New", ["New chapter content here."]),
    ], source="b.pdf", sha256="b" * 64)

    job_a, chunks_a = _make_job(db, doc_a, "id")
    job_b, chunks_b = _make_job(db, doc_b, "id")
    _set_identity(db, job_a, chunks_a)
    _set_identity(db, job_b, chunks_b)

    book = merge_books([job_a, job_b], db, "Merged Handbook")

    assert book["title"] == "Merged Handbook"
    titles = [ch["title"] for ch in book["chapters"]]
    norms = [re.sub(r"[^a-z0-9]+", " ", t.casefold()).strip() for t in titles]
    assert len(titles) == 3
    assert len(set(norms)) == 3  # no duplicate chapters by normalized title

    # every block carries a source label
    for ch in book["chapters"]:
        for b in ch["blocks"]:
            assert b["text"].endswith(" [Book A]") or b["text"].endswith(" [Book B]")

    # nothing dropped: every source block text appears under its label
    for job_id in (job_a, job_b):
        for c in db.chunks(job_id):
            for b in c["blocks"]:
                text = b.get("text", "")
                assert text, "empty source block"
                assert any(text in mb["text"] for ch in book["chapters"] for mb in ch["blocks"]), text


def test_merge_books_no_duplicate_identical_blocks(tmp_path, db):
    doc = _make_document("Book A", [("Chapter One: Fever", ["The dose is 10 mg."])], source="a.pdf")
    job_a, chunks_a = _make_job(db, doc, "id")
    _set_identity(db, job_a, chunks_a)

    book = merge_books([job_a, job_a], db, "Merged")
    ch = book["chapters"][0]
    ids = [b["id"] for b in ch["blocks"]]
    assert len(ids) == len(set(ids))  # no exact duplicate blocks
    assert len(ids) == len(chunks_a[0]["blocks"])
 

def test_emphasize_uses_language_pack_units():
    """Regression 2026-12-14 live run: '1 menit', '24 jam' were not highlighted (English-only unit list)."""
    from translate_any_book.checks import _pack
    t = emphasize("Rebus air minimal 1 menit, gunakan dalam 24 jam, 2 tetes, suhu 5 °C, 10% larutan.", _pack("id"))
    for m in ("==1 menit==", "==24 jam==", "==2 tetes==", "==5 °C==", "==10%=="):
        assert m in t, t
    assert "==" not in emphasize("Bab 3 dan pasal 2.", _pack("id"))
