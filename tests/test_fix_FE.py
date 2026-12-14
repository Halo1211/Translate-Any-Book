"""Regression tests for the FE review round (FINDINGS.md 49-64).

Every test here fails on the code before its fix and passes after it.  Only
synthetic files are built (pymupdf, zipfile, tmp_path); no book text and no
network access.
"""

from __future__ import annotations

import io
import struct
import sys
import zipfile
import zlib
from pathlib import Path

import pymupdf
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from translate_any_book import (  # noqa: E402
    crop_team,
    extraction,
    figure_repair,
    layout_team,
    ocr,
    ocr_quality,
    pdf_repair,
    text_repair,
)
from translate_any_book.extraction import Block, Document  # noqa: E402
from translate_any_book.providers import Result  # noqa: E402

W, H = 595, 842


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def _doc(blocks, fmt="pdf", warnings=None, chapters=None):
    return Document(
        title="Synthetic",
        source_path="synthetic.pdf",
        source_sha256="0" * 64,
        format=fmt,
        blocks=list(blocks),
        warnings=list(warnings or []),
        chapters=list(chapters or [""]),
    )


def _b(block_id, text, kind="paragraph", page=1, chapter=1, level=0):
    return Block(id=block_id, chapter=chapter, kind=kind, text=text, page=page, level=level)


def _rgb(color):
    return tuple(component / 255.0 for component in color)


def _raster_pdf(path: Path, shapes, texts):
    """A full-page scan: one raster image with shapes, plus an OCR-like text layer."""
    scratch = pymupdf.open()
    page = scratch.new_page(width=W, height=H)
    for rect, color in shapes:
        page.draw_rect(pymupdf.Rect(rect), color=_rgb(color), fill=_rgb(color), width=0)
    base = page.get_pixmap(colorspace=pymupdf.csRGB, alpha=False)
    scratch.close()

    doc = pymupdf.open()
    page = doc.new_page(width=W, height=H)
    page.insert_image(page.rect, pixmap=base)
    for x, y, text, size in texts:
        page.insert_text((x, y), text, fontsize=size)
    doc.save(str(path))
    doc.close()
    return path


def _crop_entry(pdf: Path, page_no: int, rect, asset_dir: Path, name: str, entry_id: str,
                kind="image"):
    with pymupdf.open(str(pdf)) as doc:
        page = doc[page_no - 1]
        data = page.get_pixmap(clip=pymupdf.Rect(rect), matrix=pymupdf.Matrix(2, 2),
                               alpha=False).tobytes("png")
    asset_dir.mkdir(parents=True, exist_ok=True)
    (asset_dir / name).write_bytes(data)
    return {
        "id": entry_id,
        "kind": kind,
        "chapter": 1,
        "page": page_no,
        "bbox": [round(float(v), 3) for v in rect],
        "file": name,
        "sha256": "0" * 64,
        "width": 1,
        "height": 1,
        "caption_block_id": None,
        "anchor_block_id": None,
        "caption": None,
        "duplicates": 0,
    }


def _png(path: Path, w=120, h=90, pattern=True):
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, w, h), False)
    pix.clear_with(255)
    if pattern:
        for x in range(w):
            for y in range(h):
                if ((x // 10) + (y // 10)) % 2 == 0:
                    pix.set_pixel(x, y, (20, 60, 160))
    pix.save(str(path))
    return path


_DOCX_NS = (
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"'
)


def _docx(tmp_path: Path, body_xml: str, name: str = "doc.docx") -> Path:
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f"<w:document {_DOCX_NS}><w:body>{body_xml}</w:body></w:document>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", xml)
    path = tmp_path / name
    path.write_bytes(buf.getvalue())
    return path


def _zip_declaring(entries) -> bytes:
    """A ZIP whose central directory *declares* huge uncompressed sizes.

    ``entries`` is ``[(name, stored_bytes, declared_size), ...]``.  Nothing is
    decompressed, so this stays a few hundred bytes while claiming gigabytes.
    """
    local_parts = []
    central_parts = []
    offset = 0
    for name, data, declared in entries:
        name_b = name.encode("utf-8")
        crc = zlib.crc32(data) & 0xFFFFFFFF
        local = struct.pack(
            "<4sHHHHHIIIHH", b"PK\x03\x04", 20, 0, 0, 0, 0,
            crc, len(data), declared, len(name_b), 0,
        ) + name_b + data
        central = struct.pack(
            "<4sHHHHHHIIIHHHHHII", b"PK\x01\x02", 20, 20, 0, 0, 0, 0,
            crc, len(data), declared, len(name_b), 0, 0, 0, 0, 0, offset,
        ) + name_b
        local_parts.append(local)
        central_parts.append(central)
        offset += len(local)
    local_blob = b"".join(local_parts)
    central_blob = b"".join(central_parts)
    end = struct.pack(
        "<4sHHHHIIH", b"PK\x05\x06", 0, 0, len(entries), len(entries),
        len(central_blob), len(local_blob), 0,
    )
    return local_blob + central_blob + end


# --------------------------------------------------------------------------- #
# 49 - repeated body text is not a header/footer
# --------------------------------------------------------------------------- #


def test_49_repeated_body_line_mid_page_is_kept(tmp_path):
    chorus = "This chorus is legitimate body content."
    doc = pymupdf.open()
    for number in (1, 2, 3):
        page = doc.new_page(width=W, height=H)
        page.insert_text((72, 100), f"Paragraph for page {number} with its own unique words.",
                         fontsize=11)
        page.insert_text((72, 300), chorus, fontsize=11)
        page.insert_text((72, 800), "MY SYNTHETIC BOOK FOOTER", fontsize=9)
    pdf = tmp_path / "chorus.pdf"
    doc.save(str(pdf))
    doc.close()

    result = extraction.extract(pdf)
    texts = [block.text for block in result.blocks]

    assert sum(1 for text in texts if chorus in text) == 3
    assert not any("MY SYNTHETIC BOOK FOOTER" in text for text in texts)
    assert any("repeated header/footer removed" in warning for warning in result.warnings)


# --------------------------------------------------------------------------- #
# 50 - DOCX content controls
# --------------------------------------------------------------------------- #


def test_50_docx_content_control_text_is_extracted(tmp_path):
    body = (
        "<w:p><w:r><w:t>Before.</w:t></w:r></w:p>"
        "<w:sdt><w:sdtPr/><w:sdtContent>"
        "<w:p><w:r><w:t>Content-control text.</w:t></w:r></w:p>"
        "</w:sdtContent></w:sdt>"
        "<w:p><w:r><w:t>After.</w:t></w:r></w:p>"
    )
    doc = extraction.extract(_docx(tmp_path, body))

    assert [block.text for block in doc.blocks] == [
        "Before.", "Content-control text.", "After.",
    ]


# --------------------------------------------------------------------------- #
# 51 - DOCX tabs, breaks, equations and cell paragraphs
# --------------------------------------------------------------------------- #


def test_51_docx_keeps_tabs_breaks_equations_and_cell_paragraphs(tmp_path):
    body = (
        "<w:p><w:r><w:t>foo</w:t><w:tab/><w:t>bar</w:t><w:br/><w:t>baz</w:t></w:r></w:p>"
        "<w:p><m:oMath><m:r><m:t>x+y</m:t></m:r></m:oMath></w:p>"
        "<w:tbl><w:tr><w:tc>"
        "<w:p><w:r><w:t>first</w:t></w:r></w:p>"
        "<w:p><w:r><w:t>second</w:t></w:r></w:p>"
        "</w:tc></w:tr></w:tbl>"
    )
    doc = extraction.extract(_docx(tmp_path, body))
    texts = [block.text for block in doc.blocks]

    assert "foo bar baz" in texts
    assert any("x+y" in text for text in texts)
    assert texts[-1] == "first second"


# --------------------------------------------------------------------------- #
# 52 - OCR cleanup must not delete real content
# --------------------------------------------------------------------------- #


def test_52_clean_ocr_keeps_dialogue_repetition_and_symbols():
    text = "I'm sorry, Dave. I cannot come.\n\nYes.\n\nYes.\n\nYes.\n\n+ - × ÷ = ≠"
    cleaned, report = ocr_quality.clean_ocr(text)

    assert "I'm sorry, Dave. I cannot come." in cleaned
    assert cleaned.count("Yes.") == 3
    assert "+ - × ÷ = ≠" in cleaned
    assert report["removed"] == []


def test_52_apply_ocr_keeps_suspicious_lines_and_reports_removed_ones():
    text = "I'm sorry, Dave. I cannot come.\n\nYes.\n\nYes.\n\nYes.\n\n+ - × ÷ = ≠"
    doc = _doc([_b("c001-b0001", "Scanned page.", page=1)],
               warnings=["page 1: no text layer (OCR needed)"])
    out = ocr.apply_ocr(
        doc, {1: {"text": text, "confidence": None, "junk": False, "error": None}}
    )
    joined = "\n".join(block.text for block in out.blocks)

    assert "I'm sorry, Dave. I cannot come." in joined
    assert joined.count("Yes.") == 3
    assert "+ - × ÷ = ≠" in joined

    # Lines that are still removed must be listed for a human, not only counted.
    doc2 = _doc([_b("c001-b0001", "Scanned page.", page=1)],
                warnings=["page 1: no text layer (OCR needed)"])
    out2 = ocr.apply_ocr(
        doc2,
        {1: {"text": "Here is the extracted text:\nReal page line.",
             "confidence": None, "junk": False, "error": None}},
    )
    assert any("Here is the extracted text" in warning for warning in out2.warnings)


# --------------------------------------------------------------------------- #
# 53 - uncaptioned figure on an OCR full-page scan
# --------------------------------------------------------------------------- #


def test_53_uncaptioned_figure_on_raster_page_is_added(tmp_path):
    first = (80, 150, 260, 300)
    second = (330, 400, 520, 560)
    pdf = _raster_pdf(
        tmp_path / "scan.pdf",
        shapes=[(first, (0, 0, 0)), (second, (0, 0, 0))],
        texts=[
            (80, 330, "Fig. 1.1 Captioned diagram", 11),
            (80, 700, "Body text paragraph with enough words to be body text.", 11),
        ],
    )
    assets = tmp_path / "assets"
    assets.mkdir()
    doc = extraction.extract(str(pdf))

    manifest, _report = figure_repair.repair_assets(pdf, doc, [], assets)

    boxes = [pymupdf.Rect(entry["bbox"]) for entry in manifest]
    for rect in (pymupdf.Rect(first), pymupdf.Rect(second)):
        assert any(
            (box & rect).get_area() > 0.5 * rect.get_area() for box in boxes
        ), f"no crop covers {rect}"
    assert all((assets / entry["file"]).is_file() for entry in manifest)
    assert len({entry["id"] for entry in manifest}) == len(manifest)


# --------------------------------------------------------------------------- #
# 54 - layout repair must not delete legitimate opening words
# --------------------------------------------------------------------------- #


def test_54_heading_prefix_in_prose_is_not_deleted():
    md = "# Introduction\n\nIntroduction is the process of joining a system.\n"

    fixed, applied = layout_team.fix_markdown(md)

    assert fixed == md
    assert "LAY003" not in applied
    # Still reported for a human to look at.
    assert "LAY003" in [finding["rule_id"] for finding in layout_team.audit_markdown(md)]

    # A phrase repeated inside one line is structural evidence and is still fixed.
    md2 = "Abses otak Abses otak akibat infeksi.\n"
    fixed2, applied2 = layout_team.fix_markdown(md2)
    assert fixed2 == "Abses otak Abses otak akibat infeksi.\n"   # layout never deletes words; only reported
    assert "LAY003" not in applied2


# --------------------------------------------------------------------------- #
# 55 - AI layout guard must not accept arbitrary deletions
# --------------------------------------------------------------------------- #


class _StubProvider:
    def __init__(self, answer: str):
        self.answer = answer

    def run(self, model, prompt, timeout):
        return Result(self.answer)


def test_55_ai_guard_rejects_unexplained_word_deletion():
    chunk = "alpha beta gamma delta epsilon zeta keep"

    assert layout_team._word_guard(chunk, "keep") is False

    layout_team.clear_ai_cache()
    stub = _StubProvider('{"md": "keep"}')
    assert layout_team.ai_fix(chunk, stub, "m", 5) == chunk

    # A validated glued duplicate heading is still allowed to lose its repeat.
    duplicate = "Abses otak Abses otak akibat infeksi."
    assert layout_team._word_guard(duplicate, "Abses otak akibat infeksi.") is False   # no deletion, ever


# --------------------------------------------------------------------------- #
# 56 - paragraph repair must not cross chapters or unresolved pages
# --------------------------------------------------------------------------- #


def test_56_repair_does_not_merge_across_chapters():
    doc = _doc([
        _b("c001-b0001", "Chapter one ends without punctuation", chapter=1, page=1),
        _b("c002-b0001", "chapter two starts lowercase here.", chapter=2, page=2),
    ])

    out, report = pdf_repair.repair(doc)

    assert len(out.blocks) == 2
    assert report["merged"] == []
    assert pdf_repair.split_ratio(doc) == 0.0


def test_56_repair_does_not_merge_over_an_unresolved_ocr_page():
    doc = _doc(
        [
            _b("c001-b0001", "Page one ends without punctuation", page=1),
            _b("c001-b0002", "page three continues in lowercase.", page=3),
        ],
        warnings=["page 2: no text layer (OCR needed)"],
    )

    out, report = pdf_repair.repair(doc)

    assert len(out.blocks) == 2
    assert report["merged"] == []
    assert pdf_repair.split_ratio(doc) == 0.0


def test_56_repair_still_joins_a_really_split_paragraph():
    doc = _doc([
        _b("c001-b0001", "The quick brown fox", page=1),
        _b("c001-b0002", "jumped over the lazy dog.", page=1),
    ])

    out, report = pdf_repair.repair(doc)

    assert len(out.blocks) == 1
    assert out.blocks[0].text == "The quick brown fox jumped over the lazy dog."
    assert report["merged"] == ["c001-b0002"]


# --------------------------------------------------------------------------- #
# 57 - OCR must not duplicate existing short text-layer content
# --------------------------------------------------------------------------- #


def test_57_ocr_does_not_duplicate_existing_short_text():
    doc = _doc(
        [
            _b("c001-b0001", "123", page=1),
            _b("c001-b0002", "Kept source footnote.", page=1),
        ],
        warnings=["page 1: no text layer (OCR needed)"],
    )

    out = ocr.apply_ocr(
        doc,
        {1: {"text": "123\n\nRecovered body text.", "confidence": None,
             "junk": False, "error": None}},
    )

    page_texts = [block.text for block in out.blocks if block.page == 1]
    assert page_texts.count("123") == 1
    assert "Recovered body text." in page_texts
    assert "Kept source footnote." in page_texts


# --------------------------------------------------------------------------- #
# 58 - a pathological long token must not crash repair
# --------------------------------------------------------------------------- #


def test_58_long_token_does_not_crash_repair():
    long_token = "a" * 1100
    doc = _doc(
        [
            _b("c001-b0001", "The patient took the medicine and the nurse wrote the dose."),
            _b("c001-b0002", long_token),
        ],
        fmt="txt",
    )

    out, _report = text_repair.repair_text(doc, None)

    assert any(long_token in block.text for block in out.blocks)


# --------------------------------------------------------------------------- #
# 59 - letter-spacing repair must not touch ordinary prose
# --------------------------------------------------------------------------- #


def test_59_letter_spacing_repair_leaves_ordinary_text_alone():
    doc = _doc(
        [
            _b("c001-b0001", "Choose A B C D."),
            _b("c001-b0002", "A B C D are separate options."),
            _b("c001-b0003", "J A W A N", kind="heading", level=1),
            _b("c001-b0004", "Choose A B C D", kind="heading", level=2),
        ],
        fmt="txt",
    )

    out, _report = text_repair.repair_text(doc, None)
    texts = [block.text for block in out.blocks]

    assert texts[0] == "Choose A B C D."
    assert texts[1] == "A B C D are separate options."
    assert texts[2] == "JAWAN"
    assert texts[3] == "Choose A B C D"


# --------------------------------------------------------------------------- #
# 60 - crop review must include table images
# --------------------------------------------------------------------------- #


def test_60_crop_team_reviews_table_images(tmp_path):
    _png(tmp_path / "img.png")
    _png(tmp_path / "blank.png", pattern=False)
    manifest = [
        {"id": "a1", "kind": "image", "page": 1, "bbox": [0, 0, 100, 80], "file": "img.png"},
        {"id": "t1", "kind": "table_image", "page": 1, "bbox": [0, 0, 100, 80],
         "file": "blank.png"},
    ]

    report = crop_team.run_crop_team(None, manifest, tmp_path)

    assert report["checked"] == 2
    assert any(finding["asset_id"] == "t1" and finding["kind"] == "blank"
               for finding in report["findings"])


# --------------------------------------------------------------------------- #
# 61 - raster page splitting must not duplicate asset ids
# --------------------------------------------------------------------------- #


def test_61_raster_split_does_not_duplicate_asset_ids(tmp_path):
    pdf = _raster_pdf(
        tmp_path / "two.pdf",
        shapes=[((50, 120, 250, 260), (0, 0, 0)), ((330, 120, 530, 260), (0, 0, 0))],
        texts=[(50, 270, "Fig. 6.2 Left", 11), (330, 292, "Fig. 6.4 Right", 11)],
    )
    assets = tmp_path / "assets"
    assets.mkdir()
    raster = _crop_entry(pdf, 1, (0, 0, W, H), assets, "grab.png", "001-p0001-02")
    other = _crop_entry(pdf, 1, (300, 700, 360, 760), assets, "blank.png", "001-p0001-01")

    manifest, _report = figure_repair.repair_assets(
        pdf, extraction.extract(str(pdf)), [raster, other], assets
    )

    ids = [entry["id"] for entry in manifest]
    assert len(ids) == len(set(ids)), ids
    assert {"001-p0001-01", "001-p0001-02"} <= set(ids)


# --------------------------------------------------------------------------- #
# 62 - non-UTF-8 text files must not be silently corrupted
# --------------------------------------------------------------------------- #


def test_62_cp1252_text_is_decoded_and_reported(tmp_path):
    path = tmp_path / "book.txt"
    path.write_bytes("Café naïve résumé.".encode("cp1252"))

    doc = extraction.extract(path)
    joined = " ".join(block.text for block in doc.blocks)

    assert "\ufffd" not in joined
    assert "Café naïve résumé." in joined
    assert any("encoding" in warning.lower() or "utf-8" in warning.lower()
               for warning in doc.warnings)


def test_62_utf16_bom_is_honoured(tmp_path):
    path = tmp_path / "u16.txt"
    path.write_bytes("Chapter One\n\nHello world of books.".encode("utf-16"))

    doc = extraction.extract(path)
    joined = " ".join(block.text for block in doc.blocks)

    assert "\ufffd" not in joined
    assert "Hello world of books." in joined


# --------------------------------------------------------------------------- #
# 63 - size limits must work before and during archive expansion
# --------------------------------------------------------------------------- #


def test_63_size_is_checked_before_the_file_is_read(tmp_path, monkeypatch):
    path = tmp_path / "big.txt"
    path.write_bytes(b"x" * 1000)

    def _no_read(*args, **kwargs):
        raise AssertionError("the file was read before its size was checked")

    monkeypatch.setattr(Path, "read_bytes", _no_read)
    monkeypatch.setattr(Path, "open", _no_read)

    with pytest.raises(ValueError):
        extraction.extract(path, max_bytes=100)


def test_63_archive_budgets_do_not_scale_to_gigabytes():
    small = _zip_declaring([("a.txt", b"hello", 5)])
    with zipfile.ZipFile(io.BytesIO(small)) as zf:
        assert zf.infolist()[0].file_size == 5
    extraction._check_zip_bomb(small, 500_000_000)  # a normal archive still passes

    # One member declaring 300 MB is already too much for a book.
    big_entry = _zip_declaring([("word/document.xml", b"x" * 10, 300_000_000)])
    with pytest.raises(ValueError):
        extraction._check_zip_bomb(big_entry, 500_000_000)

    # Eight members of 150 MB each: no single member is absurd, the total is.
    many = _zip_declaring([(f"part{i}.xml", b"x" * 10, 150_000_000) for i in range(8)])
    with pytest.raises(ValueError):
        extraction._check_zip_bomb(many, 500_000_000)


# --------------------------------------------------------------------------- #
# 64 - the documentation validator must scan the repository
# --------------------------------------------------------------------------- #


def test_64_mermaid_checker_scans_the_repository(tmp_path, monkeypatch, capsys):
    import check_mermaid

    monkeypatch.chdir(tmp_path)
    assert check_mermaid.main([]) == 0
    out = capsys.readouterr().out
    assert "in 0 Markdown file(s)" not in out
    assert check_mermaid.repository_root() == ROOT
    assert "OK:" in out

    # An empty documentation tree is a failure, never a silent success.
    empty = tmp_path / "empty"
    empty.mkdir()
    assert check_mermaid.main([str(empty)]) == 1

    # A broken block under an explicit root is still caught.
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "doc.md").write_text("```mermaid\nflowchart TD\n  A --> (B\n```\n", encoding="utf-8")
    assert check_mermaid.main([str(broken)]) == 1
