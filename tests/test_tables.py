import sys
from pathlib import Path

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "src"))

import pymupdf as fitz
from pathlib import Path

from translate_any_book.extraction import Block, Document
from translate_any_book.tables import repair_tables, review_table_with_ai, render_colspan


def _doc(blocks):
    return Document("synthetic", "synthetic.pdf", "0" * 64, "pdf", blocks, [], [""])


def _pdf(path: Path, pages):
    pdf = fitz.open()
    for content in pages:
        page = pdf.new_page(width=600, height=800)
        for y, x, text in content:
            page.insert_text((x, y), text, fontsize=10)
    pdf.save(path)
    pdf.close()


def test_rebuilds_loose_table_words_by_x_positions(tmp_path):
    path = tmp_path / "synthetic.pdf"
    _pdf(path, [[(100, 80, "Name"), (100, 300, "Value"),
                 (130, 80, "alpha"), (130, 300, "12")]])
    table = Block("t1", 1, "table", "Name | Value", 1)
    table.meta = {"bbox": [60, 70, 500, 150], "rows": [["Name", "Value"]]}
    result = repair_tables(_doc([table]), str(path))
    assert result.rows["t1"] == [["Name", "Value"], ["alpha", "12"]]
    assert any(r["rule"] == "rebuild_from_word_positions" for r in result.reports)


def test_joins_same_width_continuation_and_keeps_all_text(tmp_path):
    path = tmp_path / "synthetic.pdf"
    _pdf(path, [[], []])
    a = Block("t1", 1, "table", "Head | Value\nFirst | 1", 1)
    a.meta = {"rows": [["Head", "Value"], ["First", "1"]]}
    b = Block("t2", 1, "table", "Head | Value\nSecond | 2", 2)
    b.meta = {"rows": [["Head", "Value"], ["Second", "2"]]}
    result = repair_tables(_doc([a, b]), str(path))
    assert result.rows["t1"] == [["Head", "Value"], ["First", "1"], ["Second", "2"]]
    assert any(r["rule"] == "join_continued_table" for r in result.reports)


def test_colspan_marker_becomes_empty_cell(tmp_path):
    path = tmp_path / "synthetic.pdf"
    _pdf(path, [[]])
    block = Block("t", 1, "table", "Group | ← same", 1)
    block.meta = {"rows": [["Group", "← same"]]}
    result = repair_tables(_doc([block]), str(path))
    assert result.rows["t"] == [["Group", ""]]


def test_vision_rejects_new_numbers_and_accepts_number_safe_structure():
    rows = [["Item", "Count"], ["A", "12"]]
    assert review_table_with_ai(b"png", rows, lambda *_: [["Item", "Count"], ["A", "99"]]) is None
    assert review_table_with_ai(b"png", rows, lambda *_: {"rows": rows}) == rows


def test_loose_text_remains_when_no_geometry_confirms_repair(tmp_path):
    path = tmp_path / "synthetic.pdf"
    _pdf(path, [[]])
    loose = Block("p", 1, "paragraph", "Do not discard this synthetic sentence.", 1)
    loose.meta = {"bbox": [50, 50, 400, 80]}
    result = repair_tables(_doc([loose]), str(path))
    assert not result.paragraphs
    assert loose.text == "Do not discard this synthetic sentence."


def test_continuation_header_is_only_emitted_once(tmp_path):
    path = tmp_path / "synthetic.pdf"
    _pdf(path, [[], []])
    a = Block("ta", 1, "table", "Head | Value\nOne | 1", 1)
    a.meta = {"rows": [["Head", "Value"], ["One", "1"]]}
    b = Block("tb", 1, "table", "Head | Value\nTwo | 2", 2)
    b.meta = {"rows": [["Head", "Value"], ["Two", "2"]]}
    result = repair_tables(_doc([a, b]), str(path))
    assert result.rows["ta"].count(["Head", "Value"]) == 1


def test_colspan_renderer_uses_empty_exporter_cell():
    assert render_colspan([["Group", "← same"], ["A", "B"]]) == [["Group", ""], ["A", "B"]]


def test_ai_repair_rejects_invented_number_and_accepts_same_numbers():
    original = [["Measure", "Value"], ["Pulse", "12"]]
    assert review_table_with_ai(b"synthetic", original,
                                lambda *_: [["Measure", "Value"], ["Pulse", "13"]]) is None
    assert review_table_with_ai(b"synthetic", original,
                                lambda *_: [["Value", "Measure"], ["12", "Pulse"]]) == [
                                    ["Value", "Measure"], ["12", "Pulse"]]


def test_neighbor_column_prose_moves_out_of_table(tmp_path):
    path = tmp_path / "synthetic.pdf"
    pdf = fitz.open()
    page = pdf.new_page(width=600, height=800)
    page.insert_text((350, 110), "A long sentence in the right page column.")
    page.insert_text((350, 140), "Another extended sentence in the right page column.")
    pdf.save(path)
    pdf.close()
    block = Block("wide-table", 1, "table", "Code | Detail | Notes", 1)
    block.meta = {"bbox": [40, 80, 180, 180], "rows": [
        ["Code", "Detail", "Notes"], ["A", "Short value", "A long sentence in the right page column."],
        ["B", "Other value", "Another extended sentence in the right page column."]]}
    result = repair_tables(_doc([block]), str(path))
    assert "wide-table" in result.paragraphs
    assert "long sentence" in result.paragraphs["wide-table"]
    assert all(len(row) == 2 for row in result.rows["wide-table"])


def test_cell_picture_is_cropped_to_declared_table_cell(tmp_path):
    path = tmp_path / "synthetic.pdf"
    pdf = fitz.open()
    page = pdf.new_page(width=300, height=240)
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 24, 12), False)
    pix.clear_with(0x336699)
    page.insert_image(fitz.Rect(110, 100, 134, 112), pixmap=pix)
    pdf.save(path)
    pdf.close()
    table = Block("image-table", 1, "table", "Row | Signal", 1)
    table.meta = {"rows": [["Row", "Signal"]], "cell_boxes": [
        {"row": 0, "col": 1, "bbox": [100, 90, 150, 125]}], "asset_dir": str(tmp_path / "assets")}
    result = repair_tables(_doc([table]), str(path))
    images = result.cell_images["image-table"]
    assert len(images) == 1
    assert Path(images[0]["path"]).is_file()
    with fitz.open(images[0]["path"]) as crop:
        assert crop.page_count == 1
        assert crop[0].rect.width > 0


def test_repair_report_has_expected_fields(tmp_path):
    path = tmp_path / "synthetic.pdf"
    _pdf(path, [[], []])
    a = Block("ra", 1, "table", "Head | Value", 1)
    a.meta = {"rows": [["Head", "Value"]]}
    b = Block("rb", 1, "table", "Head | Value", 2)
    b.meta = {"rows": [["Head", "Value"]]}
    report = repair_tables(_doc([a, b]), str(path)).reports[0]
    assert set(report) == {"rule", "block_id", "page", "detail"}

