"""Tests for Task T2: deterministic text/structure repair.

Only synthetic PDFs/EPUBs are built here (pymupdf + zipfile in tmp_path); no
real book text is used or stored.

Run from the worktree root::

    ./.venv-tab/Scripts/python.exe -m pytest -q test_text_repair.py
"""

import sys
import zipfile
from pathlib import Path

import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from translate_any_book import text_repair  # noqa: E402
from translate_any_book.extraction import Block, Document  # noqa: E402


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def make_doc(blocks, fmt="pdf", chapters=None, warnings=None):
    return Document(
        title="Synthetic",
        source_path="synthetic.pdf",
        source_sha256="0" * 64,
        format=fmt,
        blocks=list(blocks),
        warnings=list(warnings or []),
        chapters=list(chapters or [""]),
    )


def b(id, text, kind="paragraph", page=1, level=0, chapter=1):
    return Block(id=id, chapter=chapter, kind=kind, text=text, page=page, level=level)


def make_pdf(path, build):
    doc = pymupdf.open()
    try:
        build(doc)
        doc.save(str(path))
    finally:
        doc.close()


def flat_content(document):
    return "".join("".join(x.text.split()) for x in document.blocks)


# --------------------------------------------------------------------------- #
# Symbol fonts
# --------------------------------------------------------------------------- #


def test_symbol_font_glyphs_are_remapped(tmp_path):
    pdf = tmp_path / "symbol.pdf"

    def build(doc):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 120), "abg", fontname="symb", fontsize=12)

    make_pdf(pdf, build)
    doc = make_doc([b("c001-b0001", "abg", page=1)])

    out, report = text_repair.repair_text(doc, pdf)

    assert [x.text for x in out.blocks] == ["\u03b1\u03b2\u03b3"]
    assert report["counts"].get("symbol_font") == 1
    assert report["repairs"][0]["rule"] == "symbol_font"


def test_symbol_unknown_code_points_are_flagged():
    mapped, unknown = text_repair.map_symbol_text("Symbol", "~\u2603")
    assert mapped == "\u223c\u2603"
    assert unknown == ["\u2603"]

    assert text_repair.map_symbol_text("Wingdings", "l") == ("\u25cf", [])
    assert text_repair.map_symbol_text("Helvetica", "abc") == ("abc", [])


# --------------------------------------------------------------------------- #
# Reading order
# --------------------------------------------------------------------------- #


def test_reading_order_restores_column_order(tmp_path):
    pdf = tmp_path / "columns.pdf"

    def build(doc):
        page = doc.new_page(width=595, height=842)
        for text, x, y in [
            ("Left first", 72, 120),
            ("Right first", 330, 120),
            ("Left second", 72, 160),
            ("Right second", 330, 160),
        ]:
            page.insert_text((x, y), text, fontsize=11)

    make_pdf(pdf, build)
    doc = make_doc(
        [
            b("c001-b0001", "Left first"),
            b("c001-b0002", "Right first"),
            b("c001-b0003", "Left second"),
            b("c001-b0004", "Right second"),
        ]
    )

    out, report = text_repair.repair_text(doc, pdf)

    assert [x.text for x in out.blocks] == [
        "Left first",
        "Left second",
        "Right first",
        "Right second",
    ]
    assert report["counts"].get("reading_order") == 2


# --------------------------------------------------------------------------- #
# Restore content dropped as header/footer
# --------------------------------------------------------------------------- #


def test_restores_content_dropped_as_header_footer(tmp_path):
    pdf = tmp_path / "running.pdf"

    def build(doc):
        for n in range(3):
            page = doc.new_page(width=595, height=842)
            page.insert_text((72, 60), f"Body text page {n + 1}.", fontsize=11)
            page.insert_text((72, 20), f"Chapter One {n + 12}", fontsize=9)
            if n == 1:
                page.insert_text((72, 790), "Fig. 2.1: Synthetic caption kept.", fontsize=9)

    make_pdf(pdf, build)
    doc = make_doc(
        [
            b("c001-b0001", "Body text page 1.", page=1),
            b("c001-b0002", "Body text page 2.", page=2),
            b("c001-b0003", "Body text page 3.", page=3),
        ]
    )

    out, report = text_repair.repair_text(doc, pdf)

    texts = [x.text for x in out.blocks]
    assert "Fig. 2.1: Synthetic caption kept." in texts
    assert not any("Chapter One" in t for t in texts)
    assert report["counts"].get("restore_dropped") == 1
    # Every original block is still there.
    assert [x.text for x in out.blocks if x.text.startswith("Body text")] == [
        "Body text page 1.",
        "Body text page 2.",
        "Body text page 3.",
    ]


# --------------------------------------------------------------------------- #
# Missing source sentences
# --------------------------------------------------------------------------- #


def test_recovers_missing_source_sentence(tmp_path):
    pdf = tmp_path / "missing.pdf"

    def build(doc):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 120), "The first synthetic sentence stays here.", fontsize=11)
        page.insert_text((72, 150), "The second synthetic sentence vanished from extraction.", fontsize=11)

    make_pdf(pdf, build)
    doc = make_doc([b("c001-b0001", "The first synthetic sentence stays here.", page=1)])

    out, report = text_repair.repair_text(doc, pdf)

    texts = [x.text for x in out.blocks]
    assert "The first synthetic sentence stays here." in texts
    assert "The second synthetic sentence vanished from extraction." in texts
    assert report["counts"].get("recover_sentence") == 1


# --------------------------------------------------------------------------- #
# Lists
# --------------------------------------------------------------------------- #


def test_splits_bullet_paragraph_with_nesting(tmp_path):
    pdf = tmp_path / "bullets.pdf"

    def build(doc):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 120), "\u2022 Top item one", fontsize=11)
        page.insert_text((86, 150), "\u2022 Nested item", fontsize=11)
        page.insert_text((72, 180), "\u2022 Top item two", fontsize=11)

    make_pdf(pdf, build)
    original = "\u2022 Top item one \u2022 Nested item \u2022 Top item two"
    doc = make_doc([b("c001-b0001", original, page=1)])

    out, report = text_repair.repair_text(doc, pdf)

    items = [x for x in out.blocks if x.kind == "list_item"]
    assert [x.text for x in items] == ["Top item one", "Nested item", "Top item two"]
    assert [x.level for x in items] == [1, 2, 1]
    assert report["counts"].get("list_split") == 1


def test_splits_paragraph_on_drawn_bullets(tmp_path):
    pdf = tmp_path / "circles.pdf"

    def build(doc):
        page = doc.new_page(width=595, height=842)
        for text, x, y in [
            ("Alpha item", 72, 120),
            ("Beta item", 72, 150),
            ("Gamma item", 80, 180),
        ]:
            page.insert_text((x, y), text, fontsize=11)
            rect = page.search_for(text)[0]
            page.draw_circle((rect.x0 - 6, rect.y0 + 3), 2, color=(0, 0, 0))

    make_pdf(pdf, build)
    doc = make_doc([b("c001-b0001", "Alpha item Beta item Gamma item", page=1)])

    out, report = text_repair.repair_text(doc, pdf)

    items = [x for x in out.blocks if x.kind == "list_item"]
    assert [x.text for x in items] == ["Alpha item", "Beta item", "Gamma item"]
    assert [x.level for x in items] == [1, 1, 2]
    assert report["counts"].get("list_split") == 1


# --------------------------------------------------------------------------- #
# Boxes
# --------------------------------------------------------------------------- #


def test_epub_box_becomes_box_with_members(tmp_path):
    epub = tmp_path / "book.epub"
    xhtml = (
        "<html><body>"
        '<div class="box"><p>Box Title</p><p>First member</p><p>Second member</p></div>'
        "<p>After box</p>"
        "</body></html>"
    )
    with zipfile.ZipFile(epub, "w") as archive:
        archive.writestr("ch1.xhtml", xhtml)

    doc = make_doc(
        [
            b("c001-b0001", "Box Title", page=None),
            b("c001-b0002", "First member", page=None),
            b("c001-b0003", "Second member", page=None),
            b("c001-b0004", "After box", page=None),
        ],
        fmt="epub",
    )

    out, report = text_repair.repair_text(doc, epub)

    assert [x.kind for x in out.blocks] == ["box", "box", "box", "paragraph"]
    assert [x.level for x in out.blocks] == [0, 1, 1, 0]
    assert report["counts"].get("box") == 1


def test_pdf_box_members_and_swallowed_body_text_split(tmp_path):
    pdf = tmp_path / "box.pdf"

    def build(doc):
        page = doc.new_page(width=595, height=842)
        page.draw_rect(pymupdf.Rect(60, 60, 400, 300), color=(0.8, 0.1, 0.1), width=1)
        page.insert_text((70, 90), "Box Heading", fontsize=11)
        page.insert_text((70, 120), "Inside member text", fontsize=11)
        page.insert_text((70, 150), "Inside tail", fontsize=11)
        page.insert_text((70, 350), "Outside paragraph text", fontsize=11)

    make_pdf(pdf, build)
    doc = make_doc(
        [
            b("c001-b0001", "Box Heading"),
            b("c001-b0002", "Inside member text"),
            b("c001-b0003", "Inside tail Outside paragraph text"),
        ]
    )

    out, report = text_repair.repair_text(doc, pdf)

    by_text = {x.text: x for x in out.blocks}
    assert by_text["Box Heading"].kind == "box"
    assert by_text["Box Heading"].level == 0
    assert by_text["Inside member text"].kind == "box"
    assert by_text["Inside member text"].level == 1
    outside = [x for x in out.blocks if x.kind == "paragraph" and "Outside" in x.text]
    assert [x.text for x in outside] == ["Outside paragraph text"]
    assert report["counts"].get("box_split") == 1
    assert flat_content(out) == flat_content(doc)


# --------------------------------------------------------------------------- #
# Figure labels that are really body text
# --------------------------------------------------------------------------- #


def test_restores_body_text_joined_into_a_caption(tmp_path):
    pdf = tmp_path / "labels.pdf"

    def build(doc):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 120), "Figure 1.2 Real caption", fontsize=8)
        page.insert_text((72, 150), "Body sentence that is content", fontsize=12)

    make_pdf(pdf, build)
    joined = "Figure 1.2 Real caption \u00b7 Body sentence that is content"
    doc = make_doc([b("c001-b0001", joined, kind="caption")])

    out, report = text_repair.repair_text(doc, pdf)

    pairs = [(x.kind, x.text) for x in out.blocks]
    assert ("caption", "Figure 1.2 Real caption") in pairs
    assert ("paragraph", "Body sentence that is content") in pairs
    assert report["counts"].get("label_body") == 1


# --------------------------------------------------------------------------- #
# Text-only fixes and report contract
# --------------------------------------------------------------------------- #


def test_glued_words_and_stray_char_fixed_without_source():
    doc = make_doc(
        [
            b("c001-b0001", "T"),
            b("c001-b0002", "he patient andthe nurse arrived."),
            b("c001-b0003", "theatre"),
            b("c001-b0004", "The doctor and the nurse checked the chart and the dose."),
        ],
        fmt="txt",
    )

    out, report = text_repair.repair_text(doc, None)

    texts = [x.text for x in out.blocks]
    assert texts[0].startswith("The patient")
    assert "and the nurse" in texts[0]
    assert "theatre" in texts
    assert report["counts"].get("glued_words") == 1
    assert report["counts"].get("stray_char") == 1


def test_report_shape_and_input_not_mutated():
    doc = make_doc([b("c001-b0001", "\u2022 one \u2022 two")], fmt="txt")
    before = [(x.id, x.text, x.kind, x.level) for x in doc.blocks]

    out, report = text_repair.repair_text(doc, None)

    assert [(x.id, x.text, x.kind, x.level) for x in doc.blocks] == before
    assert [x.kind for x in out.blocks] == ["list_item", "list_item"]
    for entry in report["repairs"]:
        assert set(entry) == {"rule", "block_id", "page", "detail"}
        assert entry["rule"] and entry["detail"]
    assert sum(report["counts"].values()) == len(report["repairs"])
    assert report["unchanged"] is False


def test_clean_document_is_unchanged():
    doc = make_doc([b("c001-b0001", "A complete sentence.")], fmt="txt")

    out, report = text_repair.repair_text(doc, None)

    assert [x.text for x in out.blocks] == ["A complete sentence."]
    assert report["unchanged"] is True
    assert report["repairs"] == []


def test_real_words_made_of_function_words_are_never_split():
    """Regression 2026-12-14 (synthetic-PDF live run): "within" became "with in" in the SOURCE text."""
    from translate_any_book.extraction import Block, Document
    from translate_any_book.text_repair import _repair_text_fixes, _Report
    text = ("Use it within 24 hours. Pour it into a cup. You cannot store it upon a shelf. "
            "Mix the salt and the sugar, then add the water and the lemon. Stir andthe drink is ready.")
    doc = Document(title="t", source_path="x.txt", source_sha256="0", format="txt",
                   blocks=[Block(id="c001-b0001", chapter=1, kind="paragraph", text=text, page=None)],
                   warnings=[], chapters=["t"])
    out = _repair_text_fixes(doc, "en", _Report())
    t = out.blocks[0].text
    for w in ("within", "into", "cannot", "upon"):
        assert w in t, t
    assert "and the drink" in t
