"""Tests for task P-3: deterministic figure/table asset pipeline."""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "src"))

import pymupdf  # noqa: E402

from translate_any_book.assets import extract_assets, place_assets  # noqa: E402
from translate_any_book.extraction import extract  # noqa: E402


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _pixmap(width: int, height: int, color=(220, 40, 40)):
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, width, height), False)
    pix.set_rect(pix.irect, color)
    return pix


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _mark_caption(document, prefix: str):
    caption = next(b for b in document.blocks if b.text.startswith(prefix))
    caption.kind = "caption"
    return caption


def _assert_bbox_in_page(bbox, width, height):
    assert bbox is not None
    x0, y0, x1, y1 = bbox
    assert 0 <= x0 < x1 <= width
    assert 0 <= y0 < y1 <= height


# --------------------------------------------------------------------------- #
# PDF
# --------------------------------------------------------------------------- #


def _build_image_pdf(path: Path):
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.insert_text((72, 60), "Chapter One", fontsize=20)

    picture = _pixmap(120, 90)
    page.insert_image(pymupdf.Rect(72, 120, 272, 270), pixmap=picture)
    page.insert_text((72, 300), "Figure 1. A red rectangle.", fontsize=11)

    # Same image again further down the page: both placements must stay in the manifest.
    page.insert_image(pymupdf.Rect(72, 500, 272, 650), pixmap=picture)

    # 10x10 decoration: must be skipped.
    tiny = _pixmap(10, 10, (0, 0, 0))
    page.insert_image(pymupdf.Rect(330, 120, 340, 130), pixmap=tiny)

    doc.save(path)
    doc.close()


def test_pdf_crops_skips_decorations_keeps_repeated_placements_and_links_caption(tmp_path):
    pdf = tmp_path / "book.pdf"
    out = tmp_path / "assets"
    _build_image_pdf(pdf)

    document = extract(pdf)
    caption = _mark_caption(document, "Figure 1.")
    manifest = extract_assets(pdf, document, out)

    images = [entry for entry in manifest if entry["kind"] == "image"]
    assert len(images) == 2, manifest
    assert len({entry["file"] for entry in images}) == 2
    assert images[0]["duplicates"] == 1

    entry = images[0]
    assert entry["chapter"] == 1
    assert entry["page"] == 1
    assert entry["caption_block_id"] == caption.id
    assert entry["anchor_block_id"] == "c001-b0001"  # heading above the picture

    asset = out / entry["file"]
    assert asset.is_file()
    assert _sha256(asset) == entry["sha256"]
    assert entry["width"] > 0 and entry["height"] > 0

    _assert_bbox_in_page(entry["bbox"], 612, 792)
    bbox_width = entry["bbox"][2] - entry["bbox"][0]
    bbox_height = entry["bbox"][3] - entry["bbox"][1]
    # rendered at 2x (plus the 4pt margin)
    assert entry["width"] >= bbox_width * 1.9
    assert entry["height"] >= bbox_height * 1.9

    # No temporary files left behind by the atomic writer.
    assert not list(out.glob(".tmp-*"))


def test_pdf_caption_fallback_when_extractor_marks_paragraph(tmp_path):
    pdf = tmp_path / "paragraph-caption.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.insert_text((72, 60), "Chapter One", fontsize=20)
    page.insert_image(pymupdf.Rect(72, 120, 272, 270), pixmap=_pixmap(120, 90))
    page.insert_text((72, 300), "Figure 9. Still a caption.", fontsize=11)
    doc.save(pdf)
    doc.close()

    from dataclasses import replace
    document = extract(pdf)
    assert next(b for b in document.blocks if b.text.startswith("Figure 9.")).kind == "caption"
    # Simulate an extractor that missed the caption: assets.py must still recognise it.
    document = replace(document, blocks=[replace(b, kind="paragraph") if b.text.startswith("Figure 9.") else b
                                         for b in document.blocks])
    caption = next(b for b in document.blocks if b.text.startswith("Figure 9."))

    manifest = extract_assets(pdf, document, tmp_path / "assets")
    images = [entry for entry in manifest if entry["kind"] == "image"]
    assert len(images) == 1
    assert images[0]["caption_block_id"] == caption.id


def test_pdf_full_page_background_kept_only_without_text(tmp_path):
    with_text = tmp_path / "with-text.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.insert_image(pymupdf.Rect(0, 0, 612, 792), pixmap=_pixmap(612, 792, (245, 245, 245)))
    page.insert_text((72, 72), "Some text over the background.", fontsize=11)
    doc.save(with_text)
    doc.close()

    no_text = tmp_path / "no-text.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.insert_image(pymupdf.Rect(0, 0, 612, 792), pixmap=_pixmap(612, 792, (245, 245, 245)))
    doc.save(no_text)
    doc.close()

    with_manifest = extract_assets(with_text, extract(with_text), tmp_path / "a1")
    no_text_manifest = extract_assets(no_text, extract(no_text), tmp_path / "a2")

    assert [e for e in with_manifest if e["kind"] == "image"] == []
    assert len([e for e in no_text_manifest if e["kind"] == "image"]) == 1


def test_pdf_table_gets_visual_reference_crop(tmp_path):
    pdf = tmp_path / "table.pdf"
    out = tmp_path / "assets"
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.insert_text((72, 60), "Chapter One", fontsize=20)

    x0, y0, width, height, cols, rows = 72, 100, 300, 90, 3, 3
    for i in range(cols + 1):
        x = x0 + i * width / cols
        page.draw_line((x, y0), (x, y0 + height), color=(0, 0, 0), width=1)
    for j in range(rows + 1):
        y = y0 + j * height / rows
        page.draw_line((x0, y), (x0 + width, y), color=(0, 0, 0), width=1)
    values = [["Name", "Qty", "Price"], ["Apple", "2", "3.50"], ["Pear", "4", "2.25"]]
    for r in range(rows):
        for c in range(cols):
            page.insert_text(
                (x0 + c * width / cols + 5, y0 + r * height / rows + 20),
                values[r][c],
                fontsize=10,
            )
    page.insert_text((72, 215), "Table 1. Fruit prices.", fontsize=10)
    doc.save(pdf)
    doc.close()

    document = extract(pdf)
    _mark_caption(document, "Table 1.")
    manifest = extract_assets(pdf, document, out)

    tables = [entry for entry in manifest if entry["kind"] == "table_image"]
    assert len(tables) == 1, manifest
    entry = tables[0]
    assert (out / entry["file"]).is_file()
    assert entry["caption_block_id"] is not None
    _assert_bbox_in_page(entry["bbox"], 612, 792)


# --------------------------------------------------------------------------- #
# EPUB
# --------------------------------------------------------------------------- #


def _build_epub(path: Path):
    from ebooklib import epub

    book = epub.EpubBook()
    book.set_identifier("tab-p3-test")
    book.set_title("P3 Test Book")
    book.set_language("en")

    picture = _pixmap(80, 60, (30, 90, 200)).tobytes("png")
    image = epub.EpubItem(
        uid="pic1",
        file_name="images/pic1.png",
        media_type="image/png",
        content=picture,
    )
    book.add_item(image)

    chapter = epub.EpubHtml(title="Chapter One", file_name="chap1.xhtml", lang="en")
    chapter.content = (
        "<html><body>"
        "<h1>Chapter One</h1>"
        "<p>Before the picture.</p>"
        "<figure>"
        '<img src="images/pic1.png" alt="A blue picture"/>'
        "<figcaption>Figure 1. A blue picture.</figcaption>"
        "</figure>"
        "<p>After the picture.</p>"
        "</body></html>"
    )
    book.add_item(chapter)
    book.toc = (chapter,)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", chapter]
    epub.write_epub(str(path), book)
    return picture


def test_epub_image_figcaption_anchor_and_placement(tmp_path):
    epub_path = tmp_path / "book.epub"
    out = tmp_path / "assets"
    picture = _build_epub(epub_path)

    document = extract(epub_path)
    assert document.format == "epub"

    manifest = extract_assets(epub_path, document, out)
    images = [entry for entry in manifest if entry["kind"] == "image"]
    assert len(images) == 1, manifest

    entry = images[0]
    assert entry["chapter"] == 1
    assert entry["page"] == 0
    assert entry["bbox"] is None
    assert entry["anchor_block_id"] == "c001-b0002"  # paragraph before <figure>
    assert entry["caption_block_id"] == "c001-b0003"  # figcaption block
    assert entry["caption"] == "Figure 1. A blue picture."
    assert entry["width"] == 80 and entry["height"] == 60
    assert entry["sha256"] == hashlib.sha256(picture).hexdigest()
    assert (out / entry["file"]).is_file()

    lines = ["# Chapter One", "Before the picture.", "After the picture."]
    placed = place_assets(lines, manifest, 1)
    assert placed == [
        "# Chapter One",
        "Before the picture.",
        "![[assets/001-p0000-01.png]]",
        "*Figure 1. A blue picture.*",
        "After the picture.",
    ]
    assert place_assets(lines, manifest, 2) == lines


# --------------------------------------------------------------------------- #
# API guards
# --------------------------------------------------------------------------- #


def test_unsupported_source_is_rejected(tmp_path):
    plain = tmp_path / "book.txt"
    plain.write_text("hello", encoding="utf-8")
    with pytest.raises(ValueError):
        extract_assets(plain, {"blocks": [], "chapters": []}, tmp_path / "assets")


def test_epub_images_inside_table_cells_keep_their_row(tmp_path):
    """Legacy cellimg (predecessor book: one ECG strip per rhythm row). Images in <td> are anchored to the table
    and carry their [row, col]."""
    import zipfile
    png = _pixmap(40, 20).tobytes("png")
    xhtml = ("<?xml version='1.0' encoding='utf-8'?><html xmlns='http://www.w3.org/1999/xhtml'><head><title>c</title>"
             "</head><body><h1>Rhythms</h1><p>Intro text for the rhythm table.</p><table>"
             "<tr><th>Rhythm</th><th>ECG</th></tr>"
             "<tr><td>Sinus rhythm</td><td><img src='a.png'/></td></tr>"
             "<tr><td>Atrial flutter</td><td><img src='b.png'/></td></tr></table></body></html>")
    png2 = _pixmap(41, 20).tobytes("png")
    epub = tmp_path / "t.epub"
    with zipfile.ZipFile(epub, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml", "<?xml version='1.0'?><container version='1.0' "
                   "xmlns='urn:oasis:names:tc:opendocument:xmlns:container'><rootfiles><rootfile "
                   "full-path='OPS/c.opf' media-type='application/oebps-package+xml'/></rootfiles></container>")
        z.writestr("OPS/c.opf", "<?xml version='1.0'?><package xmlns='http://www.idpf.org/2007/opf' version='3.0' "
                   "unique-identifier='id'><metadata xmlns:dc='http://purl.org/dc/elements/1.1/'><dc:identifier "
                   "id='id'>x</dc:identifier><dc:title>T</dc:title><dc:language>en</dc:language></metadata><manifest>"
                   "<item id='c1' href='c1.xhtml' media-type='application/xhtml+xml'/>"
                   "<item id='a' href='a.png' media-type='image/png'/><item id='b' href='b.png' media-type='image/png'/>"
                   "</manifest><spine><itemref idref='c1'/></spine></package>")
        z.writestr("OPS/c1.xhtml", xhtml)
        z.writestr("OPS/a.png", png)
        z.writestr("OPS/b.png", png2)
    document = extract(epub)
    table = next(b for b in document.blocks if b.kind == "table")
    manifest = extract_assets(epub, document, tmp_path / "assets")
    cells = sorted((m["cell"], m["anchor_block_id"]) for m in manifest if m.get("cell"))
    assert cells == [([1, 1], table.id), ([2, 1], table.id)]
