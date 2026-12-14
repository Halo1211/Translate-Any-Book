"""Tables that continue on the next page are joined into one table, without losing any cell."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from translate_any_book.extraction import Block, Document  # noqa: E402
from translate_any_book.tables import join_page_break_tables  # noqa: E402


def _doc(*blocks):
    return Document("T", "t.pdf", "sha", "pdf", list(blocks), [], [])


def test_preparation_preserves_repeated_space_separated_pdf_rows_as_a_table(tmp_path):
    import pymupdf
    from translate_any_book.prepare import prepare_document

    path = tmp_path / "borderless.pdf"
    rows = [("Supply", "Quantity", "Bin"),
            ("Paper rolls", "12", "North"),
            ("Ink bottles", "3", "South")]
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((50, 70), "Keep this separate paragraph.")
        for index, row in enumerate(rows):
            page.insert_text((50, 100 + index * 16), "      ".join(row), fontsize=10)
        page.insert_text((50, 180), "Preserve this line too.")
        pdf.save(path)

    document = prepare_document(path, ocr=False)

    tables = [block.text for block in document.blocks if block.kind == "table"]
    assert tables == ["\n".join(" | ".join(row) for row in rows)]
    prose = " ".join(block.text for block in document.blocks if block.kind != "table")
    assert "Keep this separate paragraph." in prose
    assert "Preserve this line too." in prose
    assert all(cell not in prose for row in rows for cell in row)


def test_continued_table_with_repeated_header_becomes_one_table():
    a = Block("c001-b0001", 1, "table", "Drug | Dose\nAmoxicillin | 500 mg\nIbuprofen | 400 mg", 3)
    b = Block("c001-b0002", 1, "table", "Drug | Dose\nParacetamol | 1 g\nAspirin | 100 mg", 4)
    doc = _doc(a, b)
    notes = join_page_break_tables(doc)
    assert len(doc.blocks) == 1 and notes and "repeated header" in notes[0]
    assert doc.blocks[0].text == "Drug | Dose\nAmoxicillin | 500 mg\nIbuprofen | 400 mg\nParacetamol | 1 g\nAspirin | 100 mg"


def test_continued_table_without_header_keeps_every_row():
    a = Block("c001-b0001", 1, "table", "Drug | Dose\nAmoxicillin | 500 mg", 3)
    b = Block("c001-b0002", 1, "table", "Paracetamol | 1 g", 4)
    doc = _doc(a, b)
    join_page_break_tables(doc)
    assert [x.text for x in doc.blocks] == ["Drug | Dose\nAmoxicillin | 500 mg\nParacetamol | 1 g"]


def test_table_running_over_three_pages_is_joined_once():
    pages = [Block(f"c001-b000{i}", 1, "table", f"Item | Qty\nrow{i} | {i}", i) for i in range(1, 4)]
    doc = _doc(*pages)
    join_page_break_tables(doc)
    assert len(doc.blocks) == 1 and doc.blocks[0].text.count("Item | Qty") == 1
    assert all(f"row{i} | {i}" in doc.blocks[0].text for i in range(1, 4))


def test_not_joined_without_clear_evidence():
    cases = [
        # text between the two tables
        [Block("a", 1, "table", "A | B\n1 | 2", 3), Block("p", 1, "paragraph", "Some text.", 4),
         Block("b", 1, "table", "A | B\n3 | 4", 4)],
        # different number of columns
        [Block("a", 1, "table", "A | B\n1 | 2", 3), Block("b", 1, "table", "A | B | C\n3 | 4 | 5", 4)],
        # same page (two separate tables)
        [Block("a", 1, "table", "A | B\n1 | 2", 3), Block("b", 1, "table", "C | D\n3 | 4", 3)],
        # next chapter
        [Block("a", 1, "table", "A | B\n1 | 2", 3), Block("b", 2, "table", "A | B\n3 | 4", 4)],
    ]
    for blocks in cases:
        doc = _doc(*blocks)
        assert join_page_break_tables(doc) == [] and len(doc.blocks) == len(blocks)


def _ruled_table(page, y, rows):
    xs = [72, 250, 400]
    for r, row in enumerate(rows):
        yy = y + r * 22
        for c, cell in enumerate(row):
            page.insert_text((xs[c] + 4, yy + 15), cell, fontsize=10)
        page.draw_line((xs[0], yy), (xs[-1], yy))
    yy = y + len(rows) * 22
    page.draw_line((xs[0], yy), (xs[-1], yy))
    for x in xs:
        page.draw_line((x, y), (x, yy))


def test_real_pdf_table_split_over_a_page_break_is_one_table(tmp_path):
    import pymupdf
    from translate_any_book.prepare import prepare_document
    pdf = pymupdf.open()
    p1 = pdf.new_page()
    p1.insert_text((72, 60), "Chapter 1 Doses", fontsize=16)
    p1.insert_text((72, 100), "The table below lists common adult doses for reference only.", fontsize=11)
    first = [["Drug", "Dose"]] + [[f"Medicine{i}", f"{i}0 mg"] for i in range(1, 10)]
    _ruled_table(p1, 560, first)
    p2 = pdf.new_page()
    _ruled_table(p2, 60, [["Drug", "Dose"], ["Paracetamol", "1 g"], ["Aspirin", "100 mg"]])
    p2.insert_text((72, 200), "Always check the label before giving any medicine.", fontsize=11)
    path = tmp_path / "split.pdf"
    pdf.save(path)

    doc = prepare_document(path)
    tables = [b for b in doc.blocks if b.kind == "table"]
    assert len(tables) == 1
    text = tables[0].text
    assert text.count("Drug | Dose") == 1
    assert all(f"Medicine{i} | {i}0 mg" in text for i in range(1, 10))
    assert "Paracetamol | 1 g" in text and "Aspirin | 100 mg" in text
    assert any("joined" in w for w in doc.warnings)
    assert any("Always check the label" in b.text for b in doc.blocks if b.kind == "paragraph")
