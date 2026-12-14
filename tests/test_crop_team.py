"""Crop team (port of legacy tim_crop/cek_gambar/figfix). Synthetic PDFs only, no real AI."""
import json
import sys
from pathlib import Path

import pymupdf
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from translate_any_book import crop_team as ct  # noqa: E402
from translate_any_book.providers import CliProvider, ProviderError, Result  # noqa: E402


def _png(path: Path, w=120, h=90, pattern=True, seed=0):
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, w, h), False)
    pix.clear_with(255)
    if pattern:
        for x in range(w):
            for y in range(h):
                if ((x // (10 + seed)) + (y // 10)) % 2 == 0:
                    pix.set_pixel(x, y, (20, 60 + seed * 30, 160))
    pix.save(str(path))
    return path


def _entry(i, file, page=1, bbox=(50, 50, 200, 150)):
    return {"id": f"a{i}", "kind": "image", "page": page, "bbox": list(bbox), "file": file}


def test_duplicate_blank_and_strip_are_detected(tmp_path):
    _png(tmp_path / "a.png")
    _png(tmp_path / "b.png")                       # same picture
    _png(tmp_path / "c.png", pattern=False)        # blank
    _png(tmp_path / "d.png", w=400, h=20)          # header band
    _png(tmp_path / "e.png", seed=3)               # different picture
    m = [_entry(1, "a.png"), _entry(2, "b.png"), _entry(3, "c.png"), _entry(4, "d.png"), _entry(5, "e.png")]
    f = {x["asset_id"]: x for x in ct.deterministic_checks(m, tmp_path)}
    assert f["a2"]["kind"] == "duplicate" and f["a2"]["same_as"] == "a1"
    assert f["a3"]["kind"] == "blank"
    assert f["a4"]["kind"] == "strip"
    assert "a1" not in f and "a5" not in f


def _pdf_with_wide_picture(tmp_path):
    pdf = tmp_path / "src.pdf"
    d = pymupdf.open()
    p = d.new_page(width=400, height=400)
    p.draw_rect(pymupdf.Rect(50, 50, 300, 150), color=(0, 0, 0), fill=(0.1, 0.3, 0.7))   # the real picture
    p.insert_textbox(pymupdf.Rect(50, 200, 350, 300), "Body text paragraph that is not part of the figure. " * 4,
                     fontsize=9)
    d.save(pdf)
    d.close()
    return pdf


def test_possibly_cut_found_and_crop_grows_until_background(tmp_path):
    pdf = _pdf_with_wide_picture(tmp_path)
    doc = pymupdf.open(pdf)
    entry = _entry(1, "crop.png", bbox=(50, 50, 200, 150))          # cut: picture goes on to x=300
    doc[0].get_pixmap(clip=pymupdf.Rect(entry["bbox"])).save(str(tmp_path / "crop.png"))
    doc.close()
    findings = ct.deterministic_checks([entry], tmp_path, pdf)
    assert any(f["kind"] == "possibly_cut" and f["side"] == "right" for f in findings), findings
    rep = ct.run_crop_team(pdf, [entry], tmp_path)
    assert rep["applied"]["grown"] >= 1
    assert entry["fixed_from"] == "crop.png" and entry["file"] == "crop-fix.png"
    assert 300 <= entry["bbox"][2] <= 300 + 2 * ct._STEP          # stopped at the background after the edge
    assert (tmp_path / "crop.png").exists() and (tmp_path / "crop-fix.png").exists()   # original kept


def test_complete_picture_is_not_flagged_as_cut(tmp_path):
    pdf = _pdf_with_wide_picture(tmp_path)
    doc = pymupdf.open(pdf)
    entry = _entry(1, "ok.png", bbox=(46, 46, 304, 154))
    doc[0].get_pixmap(clip=pymupdf.Rect(entry["bbox"])).save(str(tmp_path / "ok.png"))
    doc.close()
    assert not [f for f in ct.deterministic_checks([entry], tmp_path, pdf) if f["kind"] == "possibly_cut"]


def test_text_crop_shrinks_to_the_picture(tmp_path):
    pdf = _pdf_with_wide_picture(tmp_path)
    doc = pymupdf.open(pdf)
    entry = _entry(1, "big.png", bbox=(40, 40, 360, 310))           # picture + body paragraph
    doc[0].get_pixmap(clip=pymupdf.Rect(entry["bbox"])).save(str(tmp_path / "big.png"))
    with pymupdf.open(pdf) as d:
        assert ct.shrink_to_picture(d, entry, tmp_path)
    assert entry["bbox"][3] < 200                                   # body text (y>=200) removed
    assert entry["bbox"][0] <= 50 and entry["bbox"][2] >= 300       # whole picture kept


def test_sheets_are_numbered_and_sized(tmp_path):
    m = []
    for i in range(18):
        _png(tmp_path / f"p{i}.png", seed=i % 5)
        m.append(_entry(i, f"p{i}.png"))
    sheets = ct.make_sheets(m, tmp_path, tmp_path / "sheets", per_sheet=16, cell=100)
    assert len(sheets) == 2
    first = pymupdf.Pixmap(str(sheets[0]))
    assert (first.width, first.height) == (400, 400)                # 4 columns x 4 rows
    second = pymupdf.Pixmap(str(sheets[1]))
    assert (second.width, second.height) == (400, 100)              # 2 crops -> one row


class _Vision:
    def __init__(self, answer):
        self.answer, self.calls, self.images = answer, 0, []

    def run(self, model, prompt, timeout, images=None):
        self.calls += 1
        self.images.append(images)
        assert images and Path(images[0]).is_file()
        return Result(json.dumps(self.answer), {})


def test_vision_junk_excluded_and_cache_avoids_second_call(tmp_path):
    _png(tmp_path / "a.png")
    _png(tmp_path / "b.png", seed=2)
    m = [_entry(1, "a.png"), _entry(2, "b.png")]
    v = _Vision({"bad": [{"n": 2, "k": "junk"}]})
    rep = ct.run_crop_team(None, m, tmp_path, ai={"provider": v, "model": "x"})
    assert v.calls == 1 and m[1]["excluded"] is True and not m[0].get("excluded")
    assert rep["applied"]["excluded"] == 1
    m2 = [_entry(1, "a.png"), _entry(2, "b.png")]
    ct.run_crop_team(None, m2, tmp_path, ai={"provider": v, "model": "x"})
    assert v.calls == 1                                             # cached by sha256
    assert m2[1]["excluded"] is True


def test_legacy_indonesian_verdicts_are_understood(tmp_path):
    _png(tmp_path / "a.png")
    v = _Vision({"bad": [{"n": 1, "k": "sampah"}]})
    assert ct.review_with_ai([_entry(1, "a.png")], tmp_path, v, "x")[0]["kind"] == "junk"


def test_provider_without_vision_is_reported_not_fatal(tmp_path):
    _png(tmp_path / "a.png")

    class NoVision:
        def run(self, model, prompt, timeout, images=None):
            raise ProviderError("unavailable", "no images")
    rep = ct.run_crop_team(None, [_entry(1, "a.png")], tmp_path, ai={"provider": NoVision(), "model": "x"})
    assert "no images" in rep["ai_error"]


@pytest.mark.parametrize("kind,flag", [("codex", "-i"), ("opencode", "--file")])
def test_cli_adapters_attach_images(tmp_path, monkeypatch, kind, flag):
    _png(tmp_path / "s.png")
    seen = {}

    def fake_run(argv, **kw):
        seen["argv"] = argv
        class P:
            returncode, stdout, stderr = 0, '{"bad": []}', ""
        return P()
    monkeypatch.setattr("translate_any_book.providers.resolve_exe", lambda exe, override=None: [exe])
    monkeypatch.setattr("translate_any_book.providers.subprocess.run", fake_run)
    CliProvider("p", {"kind": kind}).run("m", "look", 10, images=[tmp_path / "s.png"])
    argv = seen["argv"]
    i = argv.index(flag, argv.index(flag) + 1) if kind == "opencode" else argv.index(flag)
    assert argv[i + 1].endswith("image-1.png")
    if kind == "codex":
        assert argv[-1] == "-"                                       # prompt still on stdin


def test_cli_without_image_support_raises_unavailable(tmp_path):
    with pytest.raises(ProviderError) as e:
        CliProvider("p", {"kind": "hermes"}).run("m", "look", 10, images=[tmp_path / "s.png"])
    assert e.value.kind == "unavailable"


def _drawing(path: Path, variant: int):
    """Line drawing on white (like an ECG complex): different drawings share almost the same average hash."""
    d = pymupdf.open()
    p = d.new_page(width=300, height=150)
    pts = [(20, 100), (80, 100), (95, 100 - 10 * variant), (110, 100), (130, 20 + 5 * variant), (145, 120),
           (160, 100), (220 + 10 * variant, 100 - 15 * variant), (280, 100)]
    for a, b in zip(pts, pts[1:]):
        p.draw_line(a, b, width=2)
    p.insert_text((20 + 40 * variant, 140), "QRS"[variant % 3], fontsize=12)
    p.get_pixmap().save(str(path))
    d.close()
    return path


def test_different_line_drawings_are_not_duplicates(tmp_path):
    """Regression 2026-12-14 (predecessor book): 59 different ECG figures were excluded as duplicates."""
    m = []
    for v in range(4):
        _drawing(tmp_path / f"d{v}.png", v)
        m.append(_entry(v, f"d{v}.png"))
    assert not [f for f in ct.deterministic_checks(m, tmp_path) if f["kind"] == "duplicate"]


def test_true_duplicate_rendered_twice_is_found(tmp_path):
    _drawing(tmp_path / "x.png", 1)
    _drawing(tmp_path / "y.png", 1)                                   # same figure, rendered again
    f = ct.deterministic_checks([_entry(1, "x.png"), _entry(2, "y.png")], tmp_path)
    assert [x["kind"] for x in f] == ["duplicate"]
