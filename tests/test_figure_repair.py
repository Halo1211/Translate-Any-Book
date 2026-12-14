"""Tests for figure_repair (synthetic PDFs only; no book text or network)."""

from __future__ import annotations

import hashlib
import sys
import types
from pathlib import Path

import pymupdf
import pytest

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "src"))

from translate_any_book import extraction  # noqa: E402
from translate_any_book import figure_repair as fr  # noqa: E402

W, H = 595, 842


# --------------------------------------------------------------------------- #
# Synthetic PDF builders
# --------------------------------------------------------------------------- #


def _rgb(color):
    """Accept 0..255 tuples from the tests and convert to PyMuPDF floats."""
    if max(color) > 1:
        return tuple(component / 255.0 for component in color)
    return tuple(color)


def _solid_pixmap(width: int, height: int, color=(0, 0, 0)):
    doc = pymupdf.open()
    page = doc.new_page(width=width, height=height)
    page.draw_rect(page.rect, color=_rgb(color), fill=_rgb(color), width=0)
    pix = page.get_pixmap(colorspace=pymupdf.csRGB, alpha=False)
    doc.close()
    return pix


def _build_pdf(path: Path, *, raster_shapes=(), texts=(), small_images=(),
               page_shapes=(), raster=False):
    if raster:
        scratch = pymupdf.open()
        sp = scratch.new_page(width=W, height=H)
        for rect, color in raster_shapes:
            sp.draw_rect(pymupdf.Rect(rect), color=_rgb(color), fill=_rgb(color), width=0)
        base = sp.get_pixmap(colorspace=pymupdf.csRGB, alpha=False)
        scratch.close()

    doc = pymupdf.open()
    page = doc.new_page(width=W, height=H)
    if raster:
        page.insert_image(page.rect, pixmap=base)
    for rect, color in page_shapes:
        page.draw_rect(pymupdf.Rect(rect), color=_rgb(color), fill=_rgb(color), width=0)
    for rect, pix in small_images:
        page.insert_image(pymupdf.Rect(rect), pixmap=pix)
    for x, y, text, size in texts:
        page.insert_text((x, y), text, fontsize=size)
    doc.save(str(path))
    doc.close()
    return path


def _crop(pdf: Path, page_no: int, rect, asset_dir: Path, name: str):
    with pymupdf.open(str(pdf)) as doc:
        page = doc[page_no - 1]
        pix = page.get_pixmap(clip=pymupdf.Rect(rect), matrix=pymupdf.Matrix(2, 2), alpha=False)
        data = pix.tobytes("png")
    asset_dir.mkdir(parents=True, exist_ok=True)
    (asset_dir / name).write_bytes(data)
    return {
        "id": f"c001-p{page_no:04d}-01",
        "kind": "image",
        "chapter": 1,
        "page": page_no,
        "bbox": [round(float(v), 3) for v in rect],
        "file": name,
        "sha256": hashlib.sha256(data).hexdigest(),
        "width": pix.width,
        "height": pix.height,
        "caption_block_id": None,
        "anchor_block_id": None,
        "caption": None,
        "duplicates": 0,
    }


def _run(pdf: Path, manifest, asset_dir: Path):
    doc = extraction.extract(str(pdf))
    return fr.repair_assets(pdf, doc, manifest, asset_dir), doc


def _rules(report):
    return [item["rule"] for item in report]


def _texts(doc):
    return [(block.id, block.kind, block.page, block.text) for block in doc.blocks]


def _crop_rect(entry):
    return pymupdf.Rect(entry["bbox"])


# --------------------------------------------------------------------------- #
# Figure detection on a full-page raster
# --------------------------------------------------------------------------- #


def test_full_page_raster_replaced_by_caption_anchored_figure(tmp_path):
    pdf = _build_pdf(
        tmp_path / "raster.pdf",
        raster=True,
        raster_shapes=[((80, 150, 260, 300), (0, 0, 0))],
        texts=[
            (80, 330, "Fig. 1.1 Synthetic caption", 11),
            (80, 500, "Synthetic body paragraph with enough words to be body text.", 11),
        ],
    )
    assets = tmp_path / "assets"
    original = _crop(pdf, 1, (0, 0, W, H), assets, "page-grab.png")
    orig_file = original["file"]
    manifest = [original]
    before_bytes = (assets / orig_file).read_bytes()
    before_texts = _texts(extraction.extract(str(pdf)))

    (repaired, report), doc = _run(pdf, manifest, assets)
    assert len(repaired) == 1
    entry = repaired[0]
    assert entry["file"] != orig_file
    assert entry["file"].endswith("-fix.png")
    assert entry["fixed_from"] == orig_file
    assert (assets / entry["file"]).is_file()
    assert _crop_rect(entry).height < H * 0.6
    assert entry["caption_block_id"] == "c001-b0001"
    assert _crop_rect(entry).y1 < 320  # caption stays outside the crop
    assert fr.R_FIGURE_RASTER in _rules(report)
    # the original crop is byte-for-byte untouched
    assert (assets / orig_file).read_bytes() == before_bytes
    # text blocks are untouched
    assert _texts(doc) == before_texts
    # report shape
    assert set(report[0]) == {"rule", "block_id", "page", "detail"}


def test_full_page_raster_with_two_captions_splits_per_caption(tmp_path):
    pdf = _build_pdf(
        tmp_path / "two-raster.pdf",
        raster=True,
        raster_shapes=[
            ((50, 120, 250, 260), (0, 0, 0)),
            ((330, 120, 530, 260), (0, 0, 0)),
        ],
        texts=[
            (50, 270, "Fig. 6.2 Left", 11),
            (330, 292, "Fig. 6.4 Right", 11),
        ],
    )
    assets = tmp_path / "assets"
    original = _crop(pdf, 1, (0, 0, W, H), assets, "grab.png")
    orig_file = original["file"]
    before = (assets / orig_file).read_bytes()

    (repaired, report), _doc = _run(pdf, [original], assets)
    assert len(repaired) == 2
    assert {entry["caption_block_id"] for entry in repaired} == {"c001-b0001", "c001-b0002"}
    assert len({entry["file"] for entry in repaired}) == 2
    assert all((assets / entry["file"]).is_file() for entry in repaired)
    assert all(entry.get("fixed_from") == orig_file for entry in repaired)
    assert fr.R_PAGE_SPLIT in _rules(report)
    assert (assets / orig_file).read_bytes() == before


def test_raster_page_without_any_entry_adds_figure(tmp_path):
    pdf = _build_pdf(
        tmp_path / "raster-no-entry.pdf",
        raster=True,
        raster_shapes=[((80, 180, 300, 330), (0, 0, 0))],
        texts=[(80, 360, "Figure 2.3 Caption only", 11)],
    )
    assets = tmp_path / "assets"
    assets.mkdir()
    (repaired, report), _doc = _run(pdf, [], assets)
    assert len(repaired) == 1
    entry = repaired[0]
    assert entry["file"].endswith("-fix.png")
    assert (assets / entry["file"]).is_file()
    assert entry["caption_block_id"] == "c001-b0001"
    assert fr.R_FIGURE_ADDED in _rules(report)


# --------------------------------------------------------------------------- #
# Splits
# --------------------------------------------------------------------------- #


def test_side_by_side_wide_crop_split_at_whitespace_gutter(tmp_path):
    pdf = _build_pdf(
        tmp_path / "wide.pdf",
        page_shapes=[
            ((50, 100, 240, 250), (0, 0, 0)),
            ((330, 100, 520, 250), (0, 0, 0)),
        ],
        texts=[
            (50, 270, "Fig. 3.31 Left panel", 11),
            (330, 292, "Fig. 3.33 Right panel", 11),
        ],
    )
    assets = tmp_path / "assets"
    original = _crop(pdf, 1, (50, 100, 520, 250), assets, "wide.png")
    orig_file = original["file"]
    before = (assets / orig_file).read_bytes()

    (repaired, report), _doc = _run(pdf, [original], assets)
    assert len(repaired) == 2
    left, right = sorted(repaired, key=lambda entry: entry["bbox"][0])
    assert left["caption_block_id"] == "c001-b0001"
    assert right["caption_block_id"] == "c001-b0002"
    assert left["file"].endswith("-fix-left.png")
    assert right["file"].endswith("-fix-right.png")
    assert left["fixed_from"] == right["fixed_from"] == orig_file
    assert left["bbox"][2] < right["bbox"][0] + 2
    assert (assets / orig_file).read_bytes() == before
    assert fr.R_SIDE_SPLIT in _rules(report)


def test_whole_page_grab_with_several_pictures_is_split(tmp_path):
    pdf = _build_pdf(
        tmp_path / "panels.pdf",
        raster=True,
        raster_shapes=[
            ((80, 120, 300, 260), (0, 0, 0)),
            ((80, 340, 300, 480), (0, 0, 0)),
            ((80, 560, 300, 700), (0, 0, 0)),
        ],
    )
    assets = tmp_path / "assets"
    original = _crop(pdf, 1, (0, 0, W, H), assets, "grab.png")

    (repaired, report), _doc = _run(pdf, [original], assets)
    assert len(repaired) >= 2
    assert all((assets / entry["file"]).is_file() for entry in repaired)
    assert all(_crop_rect(entry).get_area() < 0.5 * W * H for entry in repaired)
    assert fr.R_PAGE_SPLIT in _rules(report)


# --------------------------------------------------------------------------- #
# Page furniture
# --------------------------------------------------------------------------- #


def test_running_header_is_trimmed(tmp_path):
    pdf = _build_pdf(
        tmp_path / "header.pdf",
        page_shapes=[((100, 120, 300, 300), (0, 0, 0))],
        texts=[
            (50, 30, "Synthetic running header", 10),
            (540, 30, "42", 10),
            (100, 330, "Fig. 2.1 Caption", 11),
        ],
    )
    assets = tmp_path / "assets"
    entry = _crop(pdf, 1, (0, 0, 400, 310), assets, "header-crop.png")
    orig_file = entry["file"]
    before = (assets / orig_file).read_bytes()

    (repaired, report), _doc = _run(pdf, [entry], assets)
    assert repaired[0]["bbox"][1] >= 30
    assert repaired[0]["file"].endswith("-fix.png")
    assert repaired[0]["fixed_from"] == orig_file
    assert (assets / orig_file).read_bytes() == before
    assert fr.R_HEADER_TRIM in _rules(report)


def test_page_number_strip_is_excluded(tmp_path):
    pdf = _build_pdf(
        tmp_path / "pagenum.pdf",
        texts=[(10, 200, "42", 10)],
    )
    assets = tmp_path / "assets"
    entry = _crop(pdf, 1, (0, 180, 35, 400), assets, "strip.png")

    (repaired, report), _doc = _run(pdf, [entry], assets)
    assert repaired[0]["drop"] == "page_number_strip"
    assert repaired[0].get("excluded") is True
    assert fr.R_PAGE_NUMBER in _rules(report)


def test_colour_thumb_tab_strip_is_trimmed(tmp_path):
    pdf = _build_pdf(
        tmp_path / "tab.pdf",
        page_shapes=[
            ((0, 80, 25, 280), (200, 20, 20)),
            ((70, 100, 300, 250), (0, 0, 0)),
        ],
    )
    assets = tmp_path / "assets"
    entry = _crop(pdf, 1, (0, 80, 400, 280), assets, "tabbed.png")
    orig_file = entry["file"]
    before = (assets / orig_file).read_bytes()

    (repaired, report), _doc = _run(pdf, [entry], assets)
    assert repaired[0]["bbox"][0] > 45
    assert repaired[0]["file"].endswith("-fix.png")
    assert repaired[0]["fixed_from"] == orig_file
    assert (assets / orig_file).read_bytes() == before
    assert fr.R_EDGE_STRIP in _rules(report)


def test_header_only_table_crop_is_extended_down(tmp_path):
    pdf = _build_pdf(
        tmp_path / "table.pdf",
        texts=[
            (70, 100, "Table 4.1 Synthetic values", 11),
            (70, 145, "Alpha 1", 10),
            (70, 170, "Beta 2", 10),
            (70, 195, "Gamma 3", 10),
        ],
    )
    assets = tmp_path / "assets"
    entry = _crop(pdf, 1, (60, 85, 500, 125), assets, "table-head.png")
    entry["kind"] = "table_image"
    entry["caption_block_id"] = "c001-b0001"
    orig_file = entry["file"]

    (repaired, report), _doc = _run(pdf, [entry], assets)
    assert repaired[0]["bbox"][3] > 150
    assert repaired[0]["file"].endswith("-fix.png")
    assert repaired[0]["fixed_from"] == orig_file
    assert fr.R_TABLE_EXTEND in _rules(report)


# --------------------------------------------------------------------------- #
# Crops that are not figures
# --------------------------------------------------------------------------- #


def test_body_text_crop_is_excluded_without_losing_text(tmp_path):
    lines = [f"Synthetic source sentence number {i} with enough words for body text." for i in range(8)]
    pdf = _build_pdf(
        tmp_path / "body.pdf",
        raster=True,
        texts=[(50, 100 + 20 * i, text, 10) for i, text in enumerate(lines)],
    )
    assets = tmp_path / "assets"
    entry = _crop(pdf, 1, (45, 85, 555, 255), assets, "text-only.png")
    before_texts = _texts(extraction.extract(str(pdf)))

    (repaired, report), doc = _run(pdf, [entry], assets)
    assert repaired[0]["drop"] == "body_text"
    assert fr.R_TEXT_CROP in _rules(report)
    assert _texts(doc) == before_texts  # no text block was removed


def test_chapter_opener_artwork_is_excluded(tmp_path):
    pdf = _build_pdf(
        tmp_path / "opener.pdf",
        page_shapes=[((0, 0, W, 210), (170, 200, 225))],
        texts=[(60, 60, "Chapter 7 Synthetic Systems", 28)],
    )
    assets = tmp_path / "assets"
    entry = _crop(pdf, 1, (0, 0, W, 210), assets, "opener.png")

    (repaired, report), _doc = _run(pdf, [entry], assets)
    assert repaired[0]["drop"] == "decoration"
    assert repaired[0].get("excluded") is True
    assert fr.R_DECORATION in _rules(report)


# --------------------------------------------------------------------------- #
# Orphan pictures and plugin hook
# --------------------------------------------------------------------------- #


def test_picture_without_a_covering_entry_is_added(tmp_path):
    image = _solid_pixmap(100, 100, (40, 40, 40))
    pdf = _build_pdf(
        tmp_path / "orphan.pdf",
        small_images=[((100, 100, 220, 220), image)],
        texts=[(100, 245, "Fig. 5.2 Installed component", 11)],
    )
    assets = tmp_path / "assets"
    assets.mkdir()
    before_texts = _texts(extraction.extract(str(pdf)))

    (repaired, report), doc = _run(pdf, [], assets)
    assert len(repaired) == 1
    entry = repaired[0]
    assert entry["caption_block_id"] == "c001-b0001"
    assert entry["anchor_block_id"] == "c001-b0001"
    assert (assets / entry["file"]).is_file()
    assert fr.R_ORPHAN in _rules(report)
    assert _texts(doc) == before_texts


def test_caption_labels_are_language_neutral():
    # Figure/table captions are recognised in several scripts; a sentence that
    # merely starts with the label word is not a caption.
    assert fr.is_figure_caption("Fig. 1.1 Synthetic caption")
    assert fr.is_figure_caption("図 2.3 説明")
    assert fr.is_figure_caption("Рис. 3.1 Пример")
    assert fr.is_figure_caption("Şekil 3.2 Gösterge")
    assert fr.is_table_caption("جدول 4.1 القيم")
    assert not fr.is_figure_caption("Figure 3 shows the synthetic result")
    assert not fr.is_table_caption("Table 4 lists synthetic values")


def test_detect_layout_skips_absent_plugin_and_uses_installed_one(monkeypatch):
    import importlib.machinery

    monkeypatch.setitem(sys.modules, "doclayout_yolo", None)
    assert fr.detect_layout(b"not-a-real-png") == []

    fake = types.ModuleType("doclayout_yolo")
    fake.__spec__ = importlib.machinery.ModuleSpec("doclayout_yolo", loader=None)
    fake.detect = lambda png, model=None: [[1, 2, 30, 40], {"bbox": [5, 6, 7, 8]}, "bad"]
    monkeypatch.setitem(sys.modules, "doclayout_yolo", fake)
    assert fr.detect_layout(b"png") == [[1, 2, 30, 40], [5, 6, 7, 8]]


# --------------------------------------------------------------------------- #
# Manifest contract / idempotence
# --------------------------------------------------------------------------- #


def test_manifest_dict_is_preserved_and_second_run_is_stable(tmp_path):
    pdf = _build_pdf(
        tmp_path / "stable.pdf",
        raster=True,
        raster_shapes=[((80, 150, 260, 300), (0, 0, 0))],
        texts=[(80, 330, "Fig. 9.1 Stable", 11)],
    )
    assets = tmp_path / "assets"
    entry = _crop(pdf, 1, (0, 0, W, H), assets, "page.png")
    orig_file = entry["file"]
    manifest = {"version": 7, "assets": [entry]}

    (first, first_report), _doc = _run(pdf, manifest, assets)
    assert first is manifest
    assert first["version"] == 7
    assert first_report

    (second, second_report), _doc = _run(pdf, manifest, assets)
    assert second is manifest
    assert second_report == []
    assert first["assets"][0]["fixed_from"] == orig_file
