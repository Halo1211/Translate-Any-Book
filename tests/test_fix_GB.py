"""Regression tests for the GB senior-review findings."""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path

import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from translate_any_book.assets import extract_assets  # noqa: E402
from translate_any_book import crop_team  # noqa: E402
from translate_any_book import exporters  # noqa: E402
from translate_any_book.extraction import extract  # noqa: E402
from translate_any_book.pipeline import export_job  # noqa: E402


def _image():
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 80, 60), False)
    pix.clear_with(255)
    pix.set_rect(pymupdf.IRect(10, 10, 70, 50), (25, 70, 180))
    return pix


def test_gb6_pdf_repeated_figure_keeps_each_page_placement(tmp_path):
    source = tmp_path / "repeated.pdf"
    pdf = pymupdf.open()
    image = _image()
    for explanation, caption in (
        ("First explanation.", "Figure one"),
        ("Second explanation.", "Figure two"),
    ):
        page = pdf.new_page(width=400, height=500)
        page.insert_text((40, 40), "Chapter One", fontsize=18)
        page.insert_text((80, 75), explanation, fontsize=11)
        page.insert_image(pymupdf.Rect(80, 100, 240, 220), pixmap=image)
        page.insert_text((80, 250), caption, fontsize=11)
    pdf.save(source)
    pdf.close()

    document = extract(source)
    for block in document.blocks:
        if block.text.startswith("Figure "):
            block.kind = "caption"
    manifest = extract_assets(source, document, tmp_path / "assets")
    images = [entry for entry in manifest if entry["kind"] == "image"]

    assert len(images) == 2, manifest
    assert [entry["page"] for entry in images] == [1, 2]
    assert len({entry["file"] for entry in images}) == 2
    assert len({entry["anchor_block_id"] for entry in images}) == 2
    assert [entry["caption"] for entry in images] == ["Figure one", "Figure two"]
    assert all((tmp_path / "assets" / entry["file"]).is_file() for entry in images)


def test_gb6_pdf_repeated_table_keeps_each_page_placement(tmp_path, monkeypatch):
    source = tmp_path / "repeated-tables.pdf"
    pdf = pymupdf.open()
    for _ in range(2):
        page = pdf.new_page(width=400, height=500)
        rect = pymupdf.Rect(80, 100, 280, 220)
        page.draw_rect(rect, color=(0, 0, 0), fill=(0.2, 0.6, 0.8), width=1)
    pdf.save(source)
    pdf.close()
    table = type("Table", (), {"bbox": (80, 100, 280, 220)})()
    found = type("Found", (), {"tables": [table]})()
    monkeypatch.setattr(pymupdf.Page, "find_tables", lambda _page: found)

    manifest = extract_assets(source, {"blocks": [], "chapters": []}, tmp_path / "assets")
    tables = [entry for entry in manifest if entry["kind"] == "table_image"]

    assert len(tables) == 2, manifest
    assert [entry["page"] for entry in tables] == [1, 2]
    assert len({entry["file"] for entry in tables}) == 2
    assert all((tmp_path / "assets" / entry["file"]).is_file() for entry in tables)


def _write_repeated_epub(path: Path):
    image_bytes = _image().tobytes("png")
    xhtml = """<?xml version="1.0" encoding="utf-8"?>
    <html xmlns="http://www.w3.org/1999/xhtml"><body>
    <h1>Chapter One</h1>
    <p>First explanation.</p><figure><img src="pic.png"/><figcaption>First figure</figcaption></figure>
    <p>Second explanation.</p><figure><img src="pic.png"/><figcaption>Second figure</figcaption></figure>
    </body></html>"""
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip")
        archive.writestr(
            "META-INF/container.xml",
            """<?xml version="1.0"?><container version="1.0"
            xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>
            <rootfile full-path="OPS/book.opf" media-type="application/oebps-package+xml"/>
            </rootfiles></container>""",
        )
        archive.writestr(
            "OPS/book.opf",
            """<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0"
            unique-identifier="id"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
            <dc:identifier id="id">book</dc:identifier><dc:title>Book</dc:title>
            <dc:language>en</dc:language></metadata><manifest>
            <item id="chapter" href="chapter.xhtml" media-type="application/xhtml+xml"/>
            <item id="picture" href="pic.png" media-type="image/png"/>
            </manifest><spine><itemref idref="chapter"/></spine></package>""",
        )
        archive.writestr("OPS/chapter.xhtml", xhtml)
        archive.writestr("OPS/pic.png", image_bytes)


def test_gb6_epub_repeated_image_keeps_each_caption_and_anchor(tmp_path):
    source = tmp_path / "repeated.epub"
    _write_repeated_epub(source)
    document = extract(source)
    manifest = extract_assets(source, document, tmp_path / "assets")
    images = [entry for entry in manifest if entry["kind"] == "image"]

    assert len(images) == 2, manifest
    assert len({entry["file"] for entry in images}) == 2
    assert len({entry["anchor_block_id"] for entry in images}) == 2
    assert [entry["caption"] for entry in images] == ["First figure", "Second figure"]
    assert all((tmp_path / "assets" / entry["file"]).is_file() for entry in images)


def test_epub_image_text_matching_does_not_jump_backwards(tmp_path, monkeypatch):
    from translate_any_book import assets

    source = tmp_path / "repeated.epub"
    _write_repeated_epub(source)
    document = extract(source)
    original = assets._epub_image_records

    def matched_out_of_order(item):
        records = original(item)
        return [(img, preceding, text, cell) for (img, preceding, _, cell), text in zip(
            records, ("Second explanation.", "First explanation."))]

    monkeypatch.setattr(assets, "_epub_image_records", matched_out_of_order)
    images = extract_assets(source, document, tmp_path / "assets")
    order = {block.id: index for index, block in enumerate(document.blocks)}
    anchors = [order[image["anchor_block_id"]] for image in images]
    assert anchors == sorted(anchors)
    assert [image["caption"] for image in images] == ["First figure", "Second figure"]


def test_gb7_extreme_aspect_ratio_is_reviewed_but_not_excluded(tmp_path):
    path = tmp_path / "timeline.png"
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 900, 100), False)
    pix.clear_with(255)
    pix.set_rect(pymupdf.IRect(30, 30, 870, 70), (20, 90, 160))
    pix.save(str(path))
    entry = {
        "id": "timeline",
        "kind": "image",
        "page": 1,
        "bbox": [0, 0, 900, 100],
        "file": path.name,
    }

    report = crop_team.run_crop_team(None, [entry], tmp_path)

    assert any(item["kind"] == "strip" for item in report["findings"])
    assert not entry.get("excluded")
    assert report["applied"]["excluded"] == 0
    assert path.is_file()


def test_gb8_pdf_render_error_fails_without_ascii_replacement(tmp_path, monkeypatch):
    seen = []

    def fail_render(html_text, path):
        seen.append(html_text)
        raise RuntimeError("unrelated layout failure")

    monkeypatch.setattr(exporters, "_render_pdf", fail_render)
    book = {
        "title": "French book",
        "language": "fr",
        "status": "reviewed",
        "chapters": [
            {
                "number": 1,
                "title": "Chapter",
                "blocks": [
                    {
                        "kind": "paragraph",
                        "text": "Café résumé",
                        "source": "Café résumé",
                        "verified": True,
                    }
                ],
            }
        ],
    }

    try:
        exporters._export_pdf(book, tmp_path, tmp_path / "book.pdf", book["chapters"], False)
    except RuntimeError as error:
        assert str(error) == "unrelated layout failure"
    else:
        raise AssertionError("PDF rendering errors must not be hidden by replacing book text")

    assert len(seen) == 1
    assert "Café résumé" in seen[0]
    assert not (tmp_path / "book.pdf").exists()


def test_gb11_obsidian_code_block_uses_a_long_enough_fence(tmp_path):
    source = "Example:\n```\nprint('still code')"

    class LedgerStub:
        def job(self, job_id):
            return {
                "title": "Fence test",
                "target_language": "en",
                "source_sha256": "a" * 64,
                "source_path": "",
            }

        def chunks(self, job_id):
            return [
                {
                    "id": "chunk",
                    "chapter": 1,
                    "state": "passed",
                    "translation": {"code-block": source},
                    "blocks": [
                        {
                            "id": "code-block",
                            "kind": "code",
                            "text": source,
                            "page": None,
                            "level": 0,
                        }
                    ],
                }
            ]

        def counts(self, job_id):
            return {"passed": 1}

        def usage_totals(self, job_id):
            return {}

        def findings(self, job_id):
            return []

        def event(self, *args, **kwargs):
            pass

    result = export_job(
        LedgerStub(),
        "job",
        tmp_path / "output",
        with_figures=False,
        highlight=False,
        layout_fix=False,
    )
    markdown = (Path(result["path"]) / "001.md").read_text(encoding="utf-8")

    assert "````\n" + source + "\n````" in markdown
