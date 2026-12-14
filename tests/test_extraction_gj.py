import sys
from types import SimpleNamespace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pymupdf
from ebooklib import epub

from translate_any_book import config, extraction, prepare
from translate_any_book.extraction import Block, Document
from translate_any_book.ledger import Ledger
from translate_any_book.pipeline import Engine, export_job, plan_chunks


def _write_epub(path: Path):
    book = epub.EpubBook()
    book.set_identifier("gj-fixture")
    book.set_title("GJ fixture")
    book.set_language("en")
    chapter = epub.EpubHtml(title="Chapter one", file_name="chapter1.xhtml", lang="en")
    chapter.content = (
        '<html><body><h1>Chapter one</h1><p>Read the guide<sup>1</sup>.</p>'
        '<div data-long-description="algorithm.xhtml">Algorithm details</div></body></html>'
    )
    second = epub.EpubHtml(title="Chapter two", file_name="chapter2.xhtml", lang="en")
    second.content = "<html><body><h1>Chapter two</h1><p>Next chapter.</p></body></html>"
    algorithm = epub.EpubHtml(title="Algorithm", file_name="algorithm.xhtml", lang="en")
    algorithm.content = "<html><body><h2>Algorithm details</h2><p>Step alpha precedes step beta.</p></body></html>"
    for item in (chapter, second, algorithm, epub.EpubNav(), epub.EpubNcx()):
        book.add_item(item)
    book.toc = (chapter, second)
    book.spine = ["nav", chapter, second]
    epub.write_epub(str(path), book)
    return path


def test_prepare_epub_follows_off_spine_description_and_preserves_superscript(tmp_path):
    path = _write_epub(tmp_path / "linked.epub")

    doc = prepare.prepare_document(path, {"repair_text": False}, ocr=False)

    assert doc.chapters == ["Chapter one", "Chapter two"]
    first_chapter_text = " ".join(block.text for block in doc.blocks if block.chapter == 1)
    assert "¹" in first_chapter_text
    assert "Step alpha precedes step beta." in first_chapter_text
    assert doc.superscript_count == 1


def test_prepare_epub_settings_can_disable_link_following_and_superscripts(tmp_path):
    path = _write_epub(tmp_path / "disabled.epub")

    doc = prepare.prepare_document(
        path,
        {"repair_text": False, "follow_epub_links": False, "preserve_superscripts": False},
        ocr=False,
    )

    text = " ".join(block.text for block in doc.blocks)
    assert "Step alpha precedes step beta." not in text
    assert "Read the guide 1 ." in text
    assert doc.superscript_count == 0


def test_epub_superscripts_survive_translation_and_export(tmp_path):
    path = _write_epub(tmp_path / "export-sup.epub")
    doc = prepare.prepare_document(path, {"repair_text": False}, ocr=False)
    data = config.deep_merge(config.DEFAULTS, {
        "workspace": str(tmp_path / "workspace"),
        "providers": {"fake": {"kind": "fake", "enabled": True}},
        "roles": {
            "translator": {"route": "fake:echo", "fallbacks": []},
            "reviewer_1": {"route": "fake:echo", "fallbacks": []},
        },
        "quality": {"reviewers": 1},
    })
    settings = config.Settings(data, None)
    ledger = Ledger(tmp_path / "ledger.sqlite3")
    try:
        chunks = plan_chunks(doc, 2000)
        job_id = ledger.create_job(doc, chunks, "id", data)
        Engine(settings, ledger).run(job_id)
        result = export_job(
            ledger, job_id, tmp_path / "output", document=doc,
            with_figures=False, layout_fix=False, highlight=False,
        )
        out = Path(result["path"])
        manifest = __import__("json").loads((out / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["superscripts"] == {"source_marks": 1, "exported_marks": 1, "preserved": True}
        assert "¹" in (out / "001.md").read_text(encoding="utf-8")
    finally:
        ledger.close()


def test_prepare_pdf_uses_deeper_contents_and_reports_skipped_references(tmp_path):
    pdf = pymupdf.open()
    for _ in range(10):
        pdf.new_page()
    pdf.load_page(0).insert_text((72, 90), "Front matter text for the beginning.", fontsize=11)
    pdf.load_page(2).insert_text((72, 70), "Chapter A", fontsize=22)
    pdf.load_page(2).insert_text((72, 110), "Chapter A body remains in the first chapter.", fontsize=11)
    pdf.load_page(3).insert_text((72, 70), "References", fontsize=22)
    pdf.load_page(3).insert_text((72, 110), "Smith J. et al. 2020; 12: 30-45.", fontsize=11)
    pdf.load_page(3).insert_text((340, 150), "Clinical prose in the other column remains important.", fontsize=11)
    pdf.load_page(4).insert_text((72, 70), "An ordinary section heading", fontsize=17)
    pdf.load_page(7).insert_text((72, 70), "Chapter B", fontsize=22)
    pdf.load_page(7).insert_text((72, 110), "Chapter B body remains in the second chapter.", fontsize=11)
    pdf.set_toc([
        [1, "Front", 1],
        [1, "Contents", 2],
        [2, "Chapter A", 3],
        [2, "Chapter B", 8],
        [1, "Appendix", 10],
    ])
    path = tmp_path / "toc.pdf"
    pdf.save(path)
    pdf.close()

    doc = prepare.prepare_document(
        path,
        {"repair_text": False, "repair_pdf_reading_order": False, "repair_tables": False},
        ocr=False,
    )

    assert doc.chapters == ["Chapter A", "Chapter B"]
    assert any("Smith J. et al." in item["text"] for item in doc.skipped_content)
    assert any(item["text"] == "References" for item in doc.skipped_content)
    assert any("Clinical prose in the other column" in block.text for block in doc.blocks), (
        [block.text for block in doc.blocks], doc.skipped_content
    )
    assert any("intentionally skipped" in warning for warning in doc.warnings)


def test_prepare_pdf_can_split_a_large_book_at_printed_chapter_openers(tmp_path):
    pdf = pymupdf.open()
    for _ in range(200):
        pdf.new_page()
    pdf.load_page(0).insert_text((72, 90), "Preliminary text.", fontsize=11)
    for number, page_no in enumerate((10, 30, 50, 70, 90), 1):
        page = pdf.load_page(page_no - 1)
        page.insert_text((72, 100), str(number), fontsize=32)
        page.insert_text((72, 145), f"Chapter {number} title", fontsize=20)
        page.insert_text((72, 190), f"Body for chapter {number} with enough content.", fontsize=11)
    pdf.set_toc([[1, "Contents", 1]])
    path = tmp_path / "big.pdf"
    pdf.save(path)
    pdf.close()

    doc = prepare.prepare_document(
        path,
        {"repair_text": False, "repair_pdf_reading_order": False, "repair_tables": False},
        ocr=False,
    )

    assert len(doc.chapters) == 6
    assert doc.chapters[0] == "Prelims"
    assert doc.chapters[1].startswith("Chapter 1")
    assert max(block.chapter for block in doc.blocks) == 6


def test_prepare_pdf_applies_only_explicitly_approved_missing_glyph_repairs(tmp_path, monkeypatch):
    path = tmp_path / "glyph.pdf"
    pdf = pymupdf.open()
    pdf.new_page()
    pdf.save(path)
    pdf.close()
    original = Document(
        "Glyph test", str(path), "sha", "pdf",
        [Block("c001-b0001", 1, "paragraph", "The in ammatory response was observed.", 1)],
        [], ["Chapter"],
    )

    monkeypatch.setattr(prepare, "extract", lambda _path, options=None: original)
    doc = prepare.prepare_document(
        path,
        {"repair_text": False, "repair_pdf_glyphs": True, "glyph_vocabulary": ["inflammatory"]},
        ocr=False,
    )

    assert doc.blocks[0].text == "The inflammatory response was observed."
    assert any("approved word 'inflammatory'" in warning for warning in doc.warnings)


def test_prepare_pdf_wires_table_symbol_repair_setting(tmp_path, monkeypatch):
    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_text((72, 72), "A PDF page with enough text for extraction.", fontsize=11)
    path = tmp_path / "table-setting.pdf"
    pdf.save(path)
    pdf.close()

    calls = []
    actual = extraction._pdf_tables

    def observe(page, repair_symbols=True):
        calls.append(repair_symbols)
        return actual(page, repair_symbols=repair_symbols)

    monkeypatch.setattr(extraction, "_pdf_tables", observe)
    prepare.prepare_document(
        path,
        {"repair_text": False, "repair_pdf_reading_order": False, "repair_tables": False,
         "repair_pdf_table_symbols": False},
        ocr=False,
    )

    assert calls == [False]


def test_prepare_pdf_repairs_symbol_font_table_cells_through_pipeline(tmp_path, monkeypatch):
    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_text((60, 100), "P 5 .05", fontsize=11)
    page.insert_text((220, 100), "Value", fontsize=11)
    page.insert_text((60, 130), "x", fontsize=11)
    page.insert_text((220, 130), "1", fontsize=11)
    page.insert_text((60, 180), "Additional ordinary text to keep this a text PDF.", fontsize=11)
    path = tmp_path / "symbol-table.pdf"
    pdf.save(path)
    pdf.close()

    cells = [(50, 80, 190, 115), (200, 80, 300, 115),
             (50, 115, 190, 145), (200, 115, 300, 145)]
    rows = [SimpleNamespace(cells=cells[:2]), SimpleNamespace(cells=cells[2:])]
    table = SimpleNamespace(
        bbox=(50, 80, 300, 145),
        rows=rows,
        extract=lambda: [["P 5 .05", "Value"], ["x", "1"]],
    )
    monkeypatch.setattr(
        pymupdf.Page,
        "find_tables",
        lambda _page: SimpleNamespace(tables=[table]),
    )
    get_text = pymupdf.Page.get_text

    def clipped_spans(page, option="text", *args, **kwargs):
        clip = kwargs.get("clip")
        if clip is not None and abs(clip.x0 - 50) < 1 and abs(clip.y0 - 80) < 1:
            return {"blocks": [{
                "type": 0,
                "lines": [{
                    "spans": [
                        {"text": "P 5 ", "font": "MathematicalPi"},
                        {"text": ".05", "font": "Helvetica"},
                    ],
                }],
            }]}
        return get_text(page, option, *args, **kwargs)

    monkeypatch.setattr(pymupdf.Page, "get_text", clipped_spans)
    with pymupdf.open(path) as check_pdf:
        assert extraction._pdf_table_cell_text(check_pdf[0], cells[0]) == ("P = .05", True, ["05"])
    pdf_tables = extraction._pdf_tables
    table_results = []

    def observe_tables(page, repair_symbols=True):
        result = pdf_tables(page, repair_symbols=repair_symbols)
        table_results.append(result)
        return result

    monkeypatch.setattr(extraction, "_pdf_tables", observe_tables)
    doc = prepare.prepare_document(
        path,
        {"repair_text": False, "repair_pdf_reading_order": False, "repair_tables": False,
         "repair_pdf_table_symbols": True},
        ocr=False,
    )

    table_block = next((block for block in doc.blocks if block.kind == "table"), None)
    assert table_block is not None, ([block.text for block in doc.blocks], doc.warnings, table_results)
    assert "P = .05" in table_block.text
    assert any("known symbol-font glyph mapping" in warning for warning in doc.warnings)
