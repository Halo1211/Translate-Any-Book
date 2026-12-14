"""Tests for exporters.py (Task X-1)."""

from __future__ import annotations

import sys
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

import pymupdf
import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from translate_any_book import exporters  # noqa: E402

FORMATS = exporters.FORMATS
DRAFT_NOTICE = exporters.DRAFT_NOTICE

XML_SUFFIXES = (".xml", ".rels", ".xhtml", ".opf", ".ncx")


@pytest.fixture()
def image_path(tmp_path: Path) -> Path:
    path = tmp_path / "figure.png"
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 80, 50), False)
    pix.clear_with(180)
    pix.save(str(path))
    return path


def _book(image_path: Path, *, status: str = "reviewed", title: str = "Sample Book") -> dict:
    return {
        "title": title,
        "language": "id",
        "source_language": "en",
        "status": status,
        "source_sha256": "a" * 64,
        "generator": "Translate Any Book 0.1.0a1",
        "chapters": [
            {
                "number": 1,
                "title": "Chapter One",
                "blocks": [
                    {
                        "id": "c001-b0001",
                        "kind": "heading",
                        "text": "Introduction",
                        "source": "Pendahuluan",
                        "level": 1,
                        "page": 1,
                        "verified": True,
                        "image_path": None,
                    },
                    {
                        "id": "c001-b0002",
                        "kind": "paragraph",
                        "text": "A translated paragraph with \u2264 and \u2265 and \u00b5g units \u2013 dash \u2014 em.",
                        "source": "Paragraf asli dengan satuan \u2264 dan \u2265 dan \u00b5g \u2013 tanda \u2014 pisah.",
                        "level": None,
                        "page": 1,
                        "verified": True,
                        "image_path": None,
                    },
                    {
                        "id": "c001-b0003",
                        "kind": "list_item",
                        "text": "First item",
                        "source": "Item pertama",
                        "level": None,
                        "page": 1,
                        "verified": True,
                        "image_path": None,
                    },
                    {
                        "id": "c001-b0004",
                        "kind": "table",
                        "text": "Name | Value\nAlpha | 1\nBeta | 2",
                        "source": "Nama | Nilai\nAlpha | 1\nBeta | 2",
                        "level": None,
                        "page": 2,
                        "verified": True,
                        "image_path": None,
                    },
                    {
                        "id": "c001-b0005",
                        "kind": "caption",
                        "text": "Table caption",
                        "source": "Keterangan tabel",
                        "level": None,
                        "page": 2,
                        "verified": True,
                        "image_path": None,
                    },
                    {
                        "id": "c001-b0006",
                        "kind": "image",
                        "text": "Figure",
                        "source": "Gambar",
                        "level": None,
                        "page": 2,
                        "verified": True,
                        "image_path": str(image_path),
                    },
                    {
                        "id": "c001-b0007",
                        "kind": "paragraph",
                        "text": "Danger <script>alert(1)</script> text",
                        "source": "Bahaya <script>alert(1)</script> teks",
                        "level": None,
                        "page": 2,
                        "verified": True,
                        "image_path": None,
                    },
                ],
            },
            {
                "number": 2,
                "title": "Chapter Two",
                "blocks": [
                    {
                        "id": "c002-b0001",
                        "kind": "heading",
                        "text": "Details",
                        "source": "Rincian",
                        "level": 2,
                        "page": 3,
                        "verified": True,
                        "image_path": None,
                    },
                    {
                        "id": "c002-b0002",
                        "kind": "paragraph",
                        "text": "Unverified content here.",
                        "source": "Konten belum diverifikasi.",
                        "level": None,
                        "page": 3,
                        "verified": False,
                        "image_path": None,
                    },
                    {
                        "id": "c002-b0003",
                        "kind": "paragraph",
                        "text": "Final paragraph.",
                        "source": "Paragraf akhir.",
                        "level": None,
                        "page": 3,
                        "verified": True,
                        "image_path": None,
                    },
                ],
            },
        ],
    }


def _inside(path: Path, directory: Path) -> bool:
    resolved = path.resolve()
    base = directory.resolve()
    return resolved == base or base in resolved.parents


def _zip_text(path: Path) -> str:
    with zipfile.ZipFile(path) as archive:
        chunks = []
        for name in archive.namelist():
            try:
                chunks.append(archive.read(name).decode("utf-8", "ignore"))
            except Exception:  # pragma: no cover - binary entries
                pass
        return "\n".join(chunks)


def test_formats_constant() -> None:
    assert FORMATS == ["obsidian", "markdown", "docx", "pdf", "epub", "html", "txt"]


@pytest.mark.parametrize("fmt", FORMATS)
@pytest.mark.parametrize("split", ["book", "chapter"])
def test_every_format_and_split(tmp_path: Path, image_path: Path, fmt: str, split: str) -> None:
    out = tmp_path / "out"
    paths = exporters.export(_book(image_path), out, [fmt], split=split)

    assert paths
    for path in paths:
        assert path.exists(), path
        assert path.is_file(), path
        assert path.stat().st_size > 0, path
        assert _inside(path, out), path

    if fmt != "obsidian":
        expected = 1 if split == "book" else 2
        assert len(paths) == expected
        for path in paths:
            assert len(path.name) <= 80


@pytest.mark.parametrize("fmt", ["docx", "epub"])
def test_zip_formats_are_well_formed_and_contain_content(
    tmp_path: Path, image_path: Path, fmt: str
) -> None:
    out = tmp_path / "out"
    paths = exporters.export(_book(image_path), out, [fmt])
    assert len(paths) == 1
    path = paths[0]

    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        for name in names:
            if name.endswith(XML_SUFFIXES):
                ET.fromstring(archive.read(name))  # raises on malformed XML
        blob = b"".join(archive.read(name) for name in names)

    assert b"Alpha" in blob and b"Beta" in blob
    if fmt == "docx":
        assert any(name.startswith("word/media/") for name in names)
        assert any(name.startswith("word/") and name.endswith("styles.xml") for name in names)
    else:
        assert any(name.startswith("EPUB/images/") for name in names)
        assert any(name.endswith("toc.ncx") for name in names)
        assert any(name.endswith("nav.xhtml") for name in names)


def test_docx_has_required_ooxml_parts(tmp_path: Path, image_path: Path) -> None:
    path = exporters.export(_book(image_path), tmp_path / "out", ["docx"])[0]
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
    for required in [
        "word/document.xml",
        "[Content_Types].xml",
        "_rels/.rels",
        "word/_rels/document.xml.rels",
        "word/styles.xml",
    ]:
        assert required in names
    styles = _zip_text(path)
    for style in ["Heading1", "Title", "ListBullet", "Caption", "TableGrid"]:
        assert style in styles


def test_pdf_opens_and_contains_translated_text(tmp_path: Path, image_path: Path) -> None:
    path = exporters.export(_book(image_path), tmp_path / "out", ["pdf"])[0]
    document = pymupdf.open(path)
    try:
        text = "\n".join(page.get_text() for page in document)
        assert document.page_count >= 1
    finally:
        document.close()
    assert "translated paragraph" in text
    assert "Final paragraph" in text
    for character in ["\u2264", "\u2265", "\u00b5g", "\u2013", "\u2014"]:
        assert character in text, f"PDF text lost {character!r}"


def test_html_escapes_script_text(tmp_path: Path, image_path: Path) -> None:
    path = exporters.export(_book(image_path), tmp_path / "out", ["html"])[0]
    content = path.read_text(encoding="utf-8")
    assert "&lt;script&gt;" in content
    assert "<script>" not in content


def test_bilingual_adds_source_but_not_for_headings(tmp_path: Path, image_path: Path) -> None:
    path = exporters.export(_book(image_path), tmp_path / "out", ["markdown"], bilingual=True)[0]
    content = path.read_text(encoding="utf-8")
    assert "Paragraf asli" in content
    assert "Paragraf akhir" in content
    # Headings stay translated only.
    assert "Pendahuluan" not in content


def test_box_blocks_are_visible_in_every_exporter_and_bilingual(tmp_path: Path, image_path: Path) -> None:
    book = _book(image_path)
    book["chapters"][0]["blocks"][1:1] = [
        {"id": "box-title", "kind": "box", "text": "Box title", "source": "Judul kotak",
         "level": 0, "verified": True},
        {"id": "box-member", "kind": "box", "text": "Box member text.", "source": "Teks anggota kotak.",
         "level": 1, "verified": True},
    ]
    out = tmp_path / "boxes"
    written = exporters.export(book, out, FORMATS, bilingual=True)

    markdown = next(path for path in written if path.suffix == ".md" and path.parent == out)
    markdown_text = markdown.read_text(encoding="utf-8")
    assert "> [!note] Box title" in markdown_text
    assert "> Box member text." in markdown_text
    assert "> *Judul kotak*" in markdown_text and "> *Teks anggota kotak.*" in markdown_text

    obsidian_note = out / "Sample Book" / "01 - Chapter One.md"
    obsidian_text = obsidian_note.read_text(encoding="utf-8")
    assert "> [!note] Box title" in obsidian_text and "> Box member text." in obsidian_text

    html_path = next(path for path in written if path.suffix == ".html")
    html_text = html_path.read_text(encoding="utf-8")
    assert '<aside class="box">' in html_text
    assert "Box title" in html_text and "Judul kotak" in html_text and "Box member text." in html_text

    txt_path = next(path for path in written if path.suffix == ".txt")
    txt_text = txt_path.read_text(encoding="utf-8")
    assert "+---" in txt_text and "Box title" in txt_text and "| Box member text." in txt_text
    assert "Teks anggota kotak." in txt_text

    docx_path = next(path for path in written if path.suffix == ".docx")
    with zipfile.ZipFile(docx_path) as archive:
        docx_xml = archive.read("word/document.xml").decode("utf-8")
    assert "Box title" in docx_xml and "Box member text." in docx_xml
    assert "<w:pBdr>" in docx_xml and '<w:shd w:val="clear"' in docx_xml
    assert "Teks anggota kotak." in docx_xml

    epub_path = next(path for path in written if path.suffix == ".epub")
    epub_text = _zip_text(epub_path)
    assert '<aside class="box">' in epub_text and "Box member text." in epub_text
    assert "aside.box" in epub_text and "Judul kotak" in epub_text

    pdf_path = next(path for path in written if path.suffix == ".pdf")
    pdf = pymupdf.open(pdf_path)
    try:
        pdf_text = "\n".join(page.get_text() for page in pdf)
    finally:
        pdf.close()
    assert "Box title" in pdf_text and "Box member text." in pdf_text and "Teks anggota kotak." in pdf_text


@pytest.mark.parametrize("fmt", ["markdown", "html", "txt", "docx", "epub", "pdf"])
def test_draft_notice_present(tmp_path: Path, image_path: Path, fmt: str) -> None:
    out = tmp_path / "out"
    path = exporters.export(_book(image_path, status="draft_unverified"), out, [fmt])[0]
    if fmt in ("markdown", "html", "txt"):
        content = path.read_text(encoding="utf-8")
    elif fmt == "pdf":
        document = pymupdf.open(path)
        try:
            content = "\n".join(page.get_text() for page in document)
        finally:
            document.close()
    else:
        content = _zip_text(path)
    assert DRAFT_NOTICE in content


def test_unverified_marker_present(tmp_path: Path, image_path: Path) -> None:
    content = exporters.export(_book(image_path), tmp_path / "out", ["markdown"])[0].read_text(
        encoding="utf-8"
    )
    assert "[unverified]" in content


def test_obsidian_folder_structure(tmp_path: Path, image_path: Path) -> None:
    paths = exporters.export(_book(image_path), tmp_path / "out", ["obsidian"])
    index_path = next(path for path in paths if path.name == "00 - Index.md")
    folder = index_path.parent
    assert folder.is_dir()

    index_text = index_path.read_text(encoding="utf-8")
    assert index_text.startswith("---\n")
    front = yaml.safe_load(index_text.split("---", 2)[1])
    for key in ["title", "language", "status", "source_sha256", "chapter"]:
        assert key in front
    assert "[[01 - Chapter One]]" in index_text
    assert "[[02 - Chapter Two]]" in index_text

    note = (folder / "01 - Chapter One.md").read_text(encoding="utf-8")
    note_front = yaml.safe_load(note.split("---", 2)[1])
    assert note_front["chapter"] == 1
    assert "![[assets/" in note

    assets = list((folder / "assets").iterdir())
    assert assets and all(asset.stat().st_size > 0 for asset in assets)


def test_path_traversal_in_title_stays_inside_out_dir(tmp_path: Path, image_path: Path) -> None:
    out = tmp_path / "out"
    book = _book(image_path, title="../evil")
    paths = exporters.export(book, out, FORMATS)

    assert paths
    for path in paths:
        assert _inside(path, out), path
    assert not (tmp_path / "evil.md").exists()
    assert not (tmp_path.parent / "evil.md").exists()


def test_path_traversal_in_chapter_title_stays_inside_out_dir(
    tmp_path: Path, image_path: Path
) -> None:
    out = tmp_path / "out"
    book = _book(image_path)
    book["chapters"][0]["title"] = "../../escape"
    paths = exporters.export(book, out, ["markdown", "docx", "epub"], split="chapter")
    for path in paths:
        assert _inside(path, out), path


def test_long_and_unsafe_title_is_bounded(tmp_path: Path, image_path: Path) -> None:
    out = tmp_path / "out"
    book = _book(image_path, title='A' * 200 + '/../ bad:name?')
    paths = exporters.export(book, out, ["markdown", "docx"])
    for path in paths:
        assert path.parent == out
        assert len(path.name) <= 80


def test_unknown_format_raises(tmp_path: Path, image_path: Path) -> None:
    with pytest.raises(ValueError):
        exporters.export(_book(image_path), tmp_path / "out", ["nope"])


def test_config_export_formats_match_exporters():
    from translate_any_book import config
    assert config.EXPORT_FORMATS == exporters.FORMATS
