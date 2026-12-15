import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
"""Tests for extraction.py (Task D-1).

All fixtures are generated programmatically in ``tmp_path``; nothing is read
from disk.
"""

import hashlib
import io
import zipfile

import pytest

from translate_any_book.extraction import extract


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def _write(tmp_path, name: str, data: bytes):
    p = tmp_path / name
    p.write_bytes(data)
    return p


# --------------------------------------------------------------------------- #
# Markdown / TXT
# --------------------------------------------------------------------------- #


def test_md_headings_lists_table_code(tmp_path):
    content = (
        "# Chapter One\n\n"
        "Intro paragraph here.\n\n"
        "- first item\n"
        "- second item\n\n"
        "| Name | Value |\n"
        "|------|-------|\n"
        "| a    | 1     |\n"
        "| b    | 2     |\n\n"
        "```python\n"
        'print("hi")\n'
        "```\n"
    )
    p = tmp_path / "doc.md"
    p.write_text(content, encoding="utf-8")

    doc = extract(p)

    assert doc.format == "md"
    assert doc.title == "Chapter One"
    assert doc.chapters == ["Chapter One"]
    assert [b.kind for b in doc.blocks] == [
        "heading", "paragraph", "list_item", "list_item", "table", "code",
    ]
    assert doc.blocks[0].text == "Chapter One"
    assert doc.blocks[0].level == 1
    assert doc.blocks[1].text == "Intro paragraph here."
    assert doc.blocks[2].text == "first item"
    assert doc.blocks[2].level == 1
    assert doc.blocks[3].text == "second item"
    assert doc.blocks[4].text == "Name | Value\na | 1\nb | 2"
    assert doc.blocks[5].text == 'print("hi")'
    assert [b.id for b in doc.blocks] == [
        "c001-b0001", "c001-b0002", "c001-b0003",
        "c001-b0004", "c001-b0005", "c001-b0006",
    ]
    assert all(b.page is None for b in doc.blocks)
    assert doc.source_sha256 == hashlib.sha256(p.read_bytes()).hexdigest()


def test_txt_paragraphs_and_lists(tmp_path):
    content = (
        "First paragraph.\n\n"
        "- item one\n"
        "- item two\n\n"
        "Third paragraph.\n"
    )
    p = tmp_path / "doc.txt"
    p.write_text(content, encoding="utf-8")

    doc = extract(p)

    assert doc.format == "txt"
    assert doc.chapters == [""]
    assert [b.kind for b in doc.blocks] == [
        "paragraph", "list_item", "list_item", "paragraph",
    ]
    assert doc.blocks[0].text == "First paragraph."
    assert doc.blocks[1].text == "item one"
    assert doc.blocks[3].text == "Third paragraph."


def test_stable_ids_across_chapters(tmp_path):
    content = "# One\n\npara one\n\n# Two\n\npara two\n"
    p = tmp_path / "doc.md"
    p.write_text(content, encoding="utf-8")

    doc = extract(p)

    assert doc.chapters == ["One", "Two"]
    assert [(b.chapter, b.id) for b in doc.blocks] == [
        (1, "c001-b0001"),
        (1, "c001-b0002"),
        (2, "c002-b0001"),
        (2, "c002-b0002"),
    ]
    assert [b.text for b in doc.blocks] == ["One", "para one", "Two", "para two"]


def test_level2_headings_start_chapters(tmp_path):
    content = "## A\n\ntext one\n\n## B\n\ntext two\n"
    p = tmp_path / "doc.md"
    p.write_text(content, encoding="utf-8")

    doc = extract(p)

    assert doc.chapters == ["A", "B"]
    assert [b.kind for b in doc.blocks] == ["heading", "paragraph", "heading", "paragraph"]
    assert doc.blocks[0].level == 2
    assert doc.blocks[2].level == 2


# --------------------------------------------------------------------------- #
# HTML
# --------------------------------------------------------------------------- #


def test_html(tmp_path):
    content = (
        "<html><head><title>HTML Doc</title></head><body>"
        "<h1>Intro</h1><p>Hello world.</p>"
        "<ul><li>item a</li><li>item b</li></ul>"
        "<p>Tail paragraph.</p>"
        "</body></html>"
    )
    p = _write(tmp_path, "doc.html", content.encode("utf-8"))

    doc = extract(p)

    assert doc.format == "html"
    assert doc.title == "HTML Doc"
    assert doc.chapters == ["Intro"]
    assert [b.kind for b in doc.blocks] == [
        "heading", "paragraph", "list_item", "list_item", "paragraph",
    ]
    assert doc.blocks[0].text == "Intro"
    assert doc.blocks[1].text == "Hello world."
    assert doc.blocks[2].text == "item a"
    assert doc.blocks[4].text == "Tail paragraph."


def test_html_box_markup_extracts_title_and_members(tmp_path):
    p = _write(
        tmp_path,
        "boxed.html",
        b"<html><body><h1>Chapter</h1><div class='box-info'>"
        b"<h3>Box title</h3><p>First member.</p><p>Second member.</p>"
        b"</div><p>Outside.</p></body></html>",
    )
    doc = extract(p)
    boxes = [block for block in doc.blocks if block.kind == "box"]
    assert [(block.text, block.level) for block in boxes] == [
        ("Box title", 0), ("First member.", 1), ("Second member.", 1)
    ]
    assert [block.text for block in doc.blocks if block.kind == "paragraph"] == ["Outside."]


# --------------------------------------------------------------------------- #
# EPUB
# --------------------------------------------------------------------------- #


def test_epub(tmp_path):
    from ebooklib import epub

    book = epub.EpubBook()
    book.set_identifier("id123")
    book.set_title("Test Book")
    book.set_language("en")

    c1 = epub.EpubHtml(title="Chapter One", file_name="chap1.xhtml", lang="en")
    c1.content = (
        "<html><body><h1>Chapter One</h1>"
        "<p>Hello world.</p>"
        "<ul><li>item a</li></ul></body></html>"
    )
    c2 = epub.EpubHtml(title="Chapter Two", file_name="chap2.xhtml", lang="en")
    c2.content = (
        "<html><body><h1>Chapter Two</h1>"
        "<p>Second chapter.</p>"
        "<table><caption>Table 1</caption>"
        "<tr><td>a</td><td>b</td></tr><tr><td>1</td><td>2</td></tr></table>"
        "</body></html>"
    )

    book.add_item(c1)
    book.add_item(c2)
    book.toc = (c1, c2)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", c1, c2]

    p = tmp_path / "doc.epub"
    epub.write_epub(str(p), book)

    doc = extract(p)

    assert doc.format == "epub"
    assert doc.title == "Test Book"
    assert doc.chapters == ["Chapter One", "Chapter Two"]

    chapter_one = [b for b in doc.blocks if b.chapter == 1]
    chapter_two = [b for b in doc.blocks if b.chapter == 2]

    assert [b.kind for b in chapter_one] == ["heading", "paragraph", "list_item"]
    assert chapter_one[0].text == "Chapter One"
    assert chapter_one[0].level == 1
    assert chapter_one[1].text == "Hello world."
    assert chapter_one[2].text == "item a"

    assert [b.kind for b in chapter_two] == ["heading", "paragraph", "caption", "table"]
    assert chapter_two[2].text == "Table 1"
    assert chapter_two[3].text == "a | b\n1 | 2"

    # ids reset per chapter
    assert chapter_one[0].id == "c001-b0001"
    assert chapter_two[0].id == "c002-b0001"


def test_epub_box_markup_extracts_as_box_blocks(tmp_path):
    from ebooklib import epub

    book = epub.EpubBook()
    book.set_identifier("box-id")
    book.set_title("Box EPUB")
    book.set_language("en")
    chapter = epub.EpubHtml(title="Chapter", file_name="chapter.xhtml", lang="en")
    chapter.content = (
        "<html><body><h1>Chapter</h1><aside><h2>Safety box</h2>"
        "<p>Keep this member.</p><p>And this member.</p></aside>"
        "<p>Outside content.</p></body></html>"
    )
    book.add_item(chapter)
    book.toc = (chapter,)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", chapter]
    path = tmp_path / "boxed.epub"
    epub.write_epub(str(path), book)

    doc = extract(path)
    boxes = [block for block in doc.blocks if block.kind == "box"]
    assert [(block.text, block.level) for block in boxes] == [
        ("Safety box", 0), ("Keep this member.", 1), ("And this member.", 1)
    ]
    assert any(block.text == "Outside content." and block.kind == "paragraph" for block in doc.blocks)


# --------------------------------------------------------------------------- #
# PDF
# --------------------------------------------------------------------------- #


def test_pdf_heading_footer_empty_page(tmp_path):
    import pymupdf as fitz

    doc = fitz.open()

    page = doc.new_page()
    page.insert_text((72, 72), "Chapter One", fontsize=24)
    page.insert_text((72, 120), "This is a paragraph of text with enough characters.", fontsize=11)
    page.insert_text((72, 140), "It spans multiple lines to be safe for the parser.", fontsize=11)
    page.insert_text((72, 700), "Footer Text", fontsize=9)

    page = doc.new_page()
    page.insert_text((72, 72), "Another paragraph on the second page.", fontsize=11)
    page.insert_text((72, 90), "More content here to exceed twenty characters total.", fontsize=11)
    page.insert_text((72, 700), "Footer Text", fontsize=9)

    page = doc.new_page()
    page.insert_text((72, 72), "Third page content with plenty of text here.", fontsize=11)
    page.insert_text((72, 700), "Footer Text", fontsize=9)

    doc.new_page()  # empty page 4

    p = tmp_path / "doc.pdf"
    doc.save(str(p))
    doc.close()

    result = extract(p)

    assert result.format == "pdf"
    assert any(b.kind == "heading" and b.text == "Chapter One" for b in result.blocks)
    assert all("Footer Text" not in b.text for b in result.blocks)
    assert "page 4: no text layer (OCR needed)" not in result.warnings
    assert all(b.page is not None for b in result.blocks)
    assert all(1 <= b.page <= 4 for b in result.blocks)

    # nothing silently dropped
    joined = "\n".join(b.text for b in result.blocks)
    assert "This is a paragraph" in joined
    assert "Another paragraph" in joined
    assert "Third page content" in joined


def test_pdf_dehyphenation(tmp_path):
    import pymupdf as fitz

    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "The word hyp-\nhenation should join", fontsize=11)
    page.insert_text((72, 120), "UPPER-\ncase keeps its hyphen here", fontsize=11)
    page.insert_text((72, 160), "Some extra filler text to avoid warnings.", fontsize=11)
    p = tmp_path / "doc.pdf"
    doc.save(str(p))
    doc.close()

    result = extract(p)
    joined = "\n".join(b.text for b in result.blocks)

    assert "hyphenation" in joined
    assert "hyp- " not in joined and "hyphen- " not in joined
    # uppercase part before hyphen must NOT be dehyphenated
    assert "UPPER- case" in joined


# --------------------------------------------------------------------------- #
# DOCX
# --------------------------------------------------------------------------- #

_DOCX_CORE = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<cp:coreProperties
 xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
 xmlns:dc="http://purl.org/dc/elements/1.1/">
  <dc:title>My Document</dc:title>
</cp:coreProperties>
"""

_DOCX_DOCUMENT = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:body>
    <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Doc Heading</w:t></w:r></w:p>
    <w:p><w:r><w:t>Some paragraph text.</w:t></w:r></w:p>
    <w:p><w:pPr><w:pStyle w:val="Heading2"/></w:pPr><w:r><w:t>Sub Heading</w:t></w:r></w:p>
    <w:p><w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr><w:r><w:t>list item text</w:t></w:r></w:p>
    <w:tbl>
      <w:tr><w:tc><w:p><w:r><w:t>a</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>b</w:t></w:r></w:p></w:tc></w:tr>
      <w:tr><w:tc><w:p><w:r><w:t>1</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>2</w:t></w:r></w:p></w:tc></w:tr>
    </w:tbl>
  </w:body>
</w:document>
"""


def test_docx(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("docProps/core.xml", _DOCX_CORE)
        zf.writestr("word/document.xml", _DOCX_DOCUMENT)
    p = _write(tmp_path, "doc.docx", buf.getvalue())

    doc = extract(p)

    assert doc.format == "docx"
    assert doc.title == "My Document"
    assert doc.chapters == ["Doc Heading"]
    assert [b.kind for b in doc.blocks] == [
        "heading", "paragraph", "heading", "list_item", "table",
    ]
    assert doc.blocks[0].text == "Doc Heading"
    assert doc.blocks[0].level == 1
    assert doc.blocks[1].text == "Some paragraph text."
    assert doc.blocks[2].text == "Sub Heading"
    assert doc.blocks[2].level == 2
    assert doc.blocks[3].text == "list item text"
    assert doc.blocks[3].level == 1
    assert doc.blocks[4].text == "a | b\n1 | 2"


# --------------------------------------------------------------------------- #
# Error handling
# --------------------------------------------------------------------------- #


def test_size_limit(tmp_path):
    p = _write(tmp_path, "big.txt", b"x" * 1000)
    with pytest.raises(ValueError):
        extract(p, max_bytes=100)


def test_unknown_extension(tmp_path):
    p = _write(tmp_path, "doc.xyz", b"hello")
    with pytest.raises(ValueError):
        extract(p)


def test_zip_bomb_rejection(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("big.txt", "0" * 30_000)
    p = _write(tmp_path, "bomb.epub", buf.getvalue())

    with pytest.raises(ValueError):
        extract(p, max_bytes=1_000)


def test_docx_zip_bomb_rejection(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", "<x>" + ("0" * 30_000) + "</x>")
    p = _write(tmp_path, "bomb.docx", buf.getvalue())

    with pytest.raises(ValueError):
        extract(p, max_bytes=1_000)


def test_two_column_reading_order_and_reported_stamp(tmp_path):
    """Regression from the real synthetic-PDF test (2026-12-14): right column was read before left,
    and the per-page portal stamp vanished without a report."""
    import subprocess
    root = Path(__file__).resolve().parents[1]
    out = tmp_path / "g.pdf"
    subprocess.run([sys.executable, str(root / "scripts" / "make_synthetic_pdf.py"), str(out)], check=True,
                   capture_output=True)
    from translate_any_book.extraction import extract
    from translate_any_book.pdf_repair import repair
    d = extract(out)
    texts = [b.text for b in d.blocks]
    left = next(i for i, t in enumerate(texts) if t.startswith("Do not store boiled water"))
    right = next(i for i, t in enumerate(texts) if t.startswith("benefit of boiling"))
    assert left < right
    assert any("Downloaded from www.example-library-portal.org" in w for w in d.warnings)
    assert not any("Downloaded from" in t for t in texts)
    assert any(b.kind == "caption" and b.text.startswith("Figure 1.") for b in d.blocks)
    d2, rep = repair(d)
    assert any("the benefit of boiling" in b.text for b in d2.blocks)


def test_source_path_is_absolute(tmp_path, monkeypatch):
    """Regression 2026-12-14: a relative book path was stored in the job, so export/coverage from another
    folder could not find the book (figures silently missing)."""
    (tmp_path / "b.txt").write_text("Title\n\nHello world.", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    from translate_any_book.extraction import extract
    assert Path(extract("b.txt").source_path).is_absolute()


def test_figure_nested_in_list_item_becomes_its_own_caption(tmp_path):
    """Regression 2026-12-14 (real EPUB): <li>text<figure><img/><figcaption>Fig. 3.4 ...</figcaption></figure></li>
    produced one list item with the caption glued to its end."""
    from translate_any_book.extraction import extract
    html = ("<html><body><h1>Chapter</h1><ul><li>Second point about block."
            "<div><figure><img src='a.png'/><figcaption><div>Fig. 3.4 Second degree block</div></figcaption>"
            "</figure></div></li><li>Third point.</li></ul></body></html>")
    f = tmp_path / "c.html"
    f.write_text(html, encoding="utf-8")
    d = extract(f)
    kinds = [(b.kind, b.text) for b in d.blocks]
    assert ("list_item", "Second point about block.") in kinds
    assert ("caption", "Fig. 3.4 Second degree block") in kinds
    assert ("list_item", "Third point.") in kinds
