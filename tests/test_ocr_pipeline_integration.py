"""Integration seams for local OCR and layout detection (all engines are faked)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pymupdf
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from translate_any_book import cli, config, extraction, figure_repair, ocr_engines, prepare  # noqa: E402


def _doc(tmp_path, *, text="", warnings=None):
    return extraction.Document(
        title="Synthetic", source_path=str(tmp_path / "scan.pdf"), source_sha256="a" * 64,
        format="pdf", blocks=[], warnings=list(warnings or ["page 1: no text layer (OCR needed)"]),
        chapters=["Synthetic"],
    )


def test_read_scanned_pages_runs_engine_and_keeps_table_and_review_flags(tmp_path, monkeypatch):
    pdf = tmp_path / "scan.pdf"
    pdf_doc = pymupdf.open()
    pdf_doc.new_page()
    pdf_doc.save(pdf)
    pdf_doc.close()
    doc = _doc(tmp_path)
    calls = []

    def run_ocr(path, pages, cfg):
        calls.append((Path(path), pages, cfg["engine"]))
        return {1: {"text": "| Drug | Dose |\n| --- | --- |\n| A | 5 mg |", "error": None,
                    "junk": False, "confidence": None}}, {
                        "engine": "mineru", "reason": "GPU has 8 GB and MinerU is installed", "warnings": []}

    def quality_check(path, pages, results, engine, cfg):
        assert pages == [1] and engine == "mineru"
        results[1]["quality"] = {"patch_numbers": {"review": [{"numbers": ["5", "6"]}]}}
        return results

    monkeypatch.setattr(ocr_engines, "run_ocr", run_ocr)
    monkeypatch.setattr(ocr_engines, "quality_check", quality_check)
    result = prepare.read_scanned_pages(
        doc, pdf, {"ocr": {"enabled": True, "engine": "auto"}, "layout_detector": {}}, [1])

    assert calls == [(pdf, [1], "auto")]
    assert [(block.kind, block.text) for block in result.blocks] == [
        ("table", "| Drug | Dose |\n| --- | --- |\n| A | 5 mg |")]
    assert "page 1: OCR text (verify)" in result.warnings
    assert any("human review required" in warning for warning in result.warnings)
    assert any(warning.startswith("OCR engine: mineru") for warning in result.warnings)


def test_read_scanned_pages_crosschecks_and_only_patches_with_third_read(tmp_path, monkeypatch):
    from translate_any_book import ocr_quality

    pdf = tmp_path / "numbers.pdf"
    pdf_doc = pymupdf.open()
    pdf_page = pdf_doc.new_page()
    pdf_page.insert_text((50, 80), "Dose 35 mg.", fontsize=12)
    pdf_doc.save(pdf)
    pdf_doc.close()
    monkeypatch.setattr(ocr_engines, "run_ocr", lambda *args, **kwargs: (
        {1: {"text": "Dose 35 mg.", "error": None, "junk": False, "confidence": None}},
        {"engine": "ollama", "model": "local-vision", "reason": "configured", "warnings": []},
    ))
    monkeypatch.setattr(ocr_quality, "rapidocr_engine", lambda: lambda image: "Dose 3.5 mg.")
    monkeypatch.setattr(ocr_quality, "read_numbers", lambda *args, **kwargs: "3.5")
    doc = _doc(tmp_path)

    result = prepare.read_scanned_pages(
        doc, pdf, {"ocr": {"enabled": True, "engine": "ollama", "model": "local-vision"},
                   "layout_detector": {}}, [1])

    assert [block.text for block in result.blocks] == ["Dose 3.5 mg."]
    assert any("numeric OCR correction applied only after independent reads agreed" in warning
               for warning in result.warnings)


def test_junk_ocr_is_not_translated_and_page_stays_reported():
    from translate_any_book.ocr import apply_ocr

    text = "Repeated OCR noise. " * 120
    doc = extraction.Document("Synthetic", "scan.pdf", "a" * 64, "pdf", [], [
        "page 1: no text layer (OCR needed)"], ["Synthetic"])
    result = apply_ocr(doc, {1: {"text": text, "junk": True, "error": None}})

    assert not any(text[:80] in block.text for block in result.blocks)
    assert "page 1: no text layer (OCR needed)" in result.warnings
    assert any("was junk" in warning for warning in result.warnings)


def test_repair_assets_runs_layout_helper_subprocess_and_maps_pixel_boxes(tmp_path, monkeypatch):
    pdf_path = tmp_path / "layout.pdf"
    pdf = pymupdf.open()
    page = pdf.new_page(width=595, height=842)
    page.draw_rect(pymupdf.Rect(100, 120, 300, 320), color=(0, 0, 0), fill=(0, 0, 0))
    page.insert_text((50, 400), "Synthetic text block for the layout detection test.", fontsize=11)
    pdf.save(pdf_path)
    pdf.close()
    calls = []

    class Proc:
        returncode = 0
        stderr = ""
        stdout = json.dumps([{"bbox": [100, 120, 300, 320], "label": "figure", "conf": 0.9}])

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        return Proc()

    monkeypatch.setattr(figure_repair.subprocess, "run", fake_run)
    document = extraction.extract(pdf_path)
    assets, report = figure_repair.repair_assets(
        pdf_path, document, [], tmp_path / "assets",
        layout_detector={"enabled": True, "python": "fake-ocr-python", "device": "cpu", "conf": 0.25})

    assert calls and calls[0][0][0] == "fake-ocr-python"
    assert str(Path("helpers") / "doclayout_runner.py") in calls[0][0][1]
    assert len(assets) == 1
    assert assets[0]["bbox"] == [100.0, 120.0, 300.0, 320.0]
    assert assets[0]["layout_detector"]["label"] == "figure"
    assert (tmp_path / "assets" / assets[0]["file"]).is_file()
    assert report


def test_mineru_adapter_invokes_pages_range_and_keeps_markdown_table(tmp_path, monkeypatch):
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"synthetic pdf placeholder")
    calls = []
    monkeypatch.setattr(ocr_engines, "inspect_engines", lambda **kwargs: {
        "mineru": {"installed": True, "available": True},
        "ollama": {"available": False, "models": [], "vision_models": []},
        "rapidocr": {"installed": False, "available": False},
        "gpu_gb": 10,
    })
    monkeypatch.setattr(ocr_engines, "_mineru_executable", lambda cfg=None: "mineru")

    class Proc:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(argv, **kwargs):
        calls.append(argv)
        outdir = Path(argv[argv.index("--output-dir") + 1])
        target = outdir / "page_2.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("| A | B |\n| --- | --- |\n| 1 | 2 |", encoding="utf-8")
        return Proc()

    monkeypatch.setattr(ocr_engines.subprocess, "run", fake_run)
    pages, report = ocr_engines.run_ocr(pdf, [2], {"engine": "mineru", "dpi": 200})

    assert calls[0][1:5] == ["parse", str(pdf), "--pages", "2-2"]
    assert pages[2]["text"].startswith("| A | B |")
    assert report["engine"] == "mineru"


def test_auto_engine_choice_requires_eight_gb_for_mineru():
    available = {
        "mineru": {"installed": True},
        "ollama": {"available": True},
        "rapidocr": {"installed": True},
    }
    assert ocr_engines.recommend_engine(
        status={**available, "gpu_gb": 8})["engine"] == "mineru"
    assert ocr_engines.recommend_engine(
        status={**available, "gpu_gb": 7.9})["engine"] == "ollama"
    assert ocr_engines.recommend_engine(
        status={"mineru": {"installed": True}, "ollama": {"available": False},
                "rapidocr": {"installed": True}, "gpu_gb": 7.9})["engine"] == "rapidocr"
    assert ocr_engines.recommend_engine(
        status={"mineru": {"installed": True}, "ollama": {"available": False},
                "rapidocr": {"installed": False}, "gpu_gb": 7.9})["engine"] == "none"


def test_export_job_adds_text_in_picture_from_local_vision(tmp_path, monkeypatch):
    from translate_any_book import assets, crop_team, ocr_quality
    from translate_any_book.pipeline import export_job

    source = tmp_path / "figure.pdf"
    pdf = pymupdf.open()
    pdf.new_page()
    pdf.save(source)
    pdf.close()
    block = {"id": "b1", "chapter": 1, "kind": "paragraph", "text": "Source paragraph.",
             "page": 1, "level": 0}
    settings_json = json.dumps({
        "translation": {"source_language": "en"},
        "extraction": {"ocr": {"figure_text": True, "model": "local-vision",
                               "endpoint": "http://127.0.0.1:11434"}},
    })

    class Ledger:
        def job(self, _job_id):
            return {"title": "Figure book", "target_language": "id", "source_sha256": "b" * 64,
                    "source_path": str(source), "settings_json": settings_json}

        def chunks(self, _job_id):
            return [{"id": "chunk", "chapter": 1, "state": "passed",
                     "translation": {"b1": "Paragraf sumber."}, "blocks": [block]}]

        def counts(self, _job_id):
            return {"passed": 1}

        def usage_totals(self, _job_id):
            return {}

        def findings(self, _job_id):
            return []

        def event(self, *args, **kwargs):
            pass

    def fake_extract_assets(_source, _doc, out_dir):
        out_dir.mkdir(parents=True, exist_ok=True)
        image_doc = pymupdf.open()
        image_page = image_doc.new_page(width=40, height=30)
        image_page.draw_rect(image_page.rect, color=(0, 0, 0), fill=(0, 0, 0))
        image_page.get_pixmap().save(str(out_dir / "figure.png"))
        image_doc.close()
        return [{"id": "figure-1", "kind": "image", "chapter": 1, "page": 1, "bbox": [10, 10, 50, 40],
                 "file": "figure.png", "anchor_block_id": "b1", "caption_block_id": None}]

    monkeypatch.setattr(assets, "extract_assets", fake_extract_assets)
    monkeypatch.setattr(figure_repair, "repair_assets", lambda source, doc, manifest, out, **kw: (manifest, []))
    monkeypatch.setattr(crop_team, "run_crop_team", lambda *args, **kwargs: {
        "checked": 1, "counts": {}, "applied": {}, "ai_error": None})
    monkeypatch.setattr(ocr_quality, "figure_text", lambda image, provider, model, timeout: {
        "text": "Axis label 5", "lines": ["Axis label 5"]})

    result = export_job(
        Ledger(), "job", tmp_path / "output", document=_doc(tmp_path, warnings=[]),
        layout_fix=False, highlight=False,
    )

    note = Path(result["path"]) / "001.md"
    assert "> [!info]- Text in picture" in note.read_text(encoding="utf-8")
    assert "> Axis label 5" in note.read_text(encoding="utf-8")
    assert result["manifest"]["crop_team"]["figure_text"]["read"] == 1


def test_doctor_reports_ocr_engine_recommendation_via_cli_main(tmp_path, capsys, monkeypatch):
    settings_path = tmp_path / "settings.yaml"
    settings_path.write_text(yaml.safe_dump(config.DEFAULTS), encoding="utf-8")
    monkeypatch.setattr(cli, "_settings", lambda args: config.load(settings_path))
    monkeypatch.setattr("translate_any_book.hardware.scan", lambda: {
        "cpu_cores": 4, "ram_total_gb": 16, "gpus": [{"name": "GPU", "vram_gb": 10}],
        "suggested_profile": "local_gpu", "why": "synthetic"})
    monkeypatch.setattr("translate_any_book.providers.detect_installed", lambda: [])
    monkeypatch.setattr("translate_any_book.ocr_engines.inspect_engines", lambda **kwargs: {
        "mineru": {"installed": True, "model_present": None, "gpu_gb": 10},
        "ollama": {"installed": False, "model_present": False, "gpu_gb": 10},
        "rapidocr": {"installed": False, "model_present": None, "gpu_gb": 10},
        "recommended": "mineru", "reason": "GPU has 10 GB and MinerU is installed",
    })

    assert cli.main(["--settings", str(settings_path), "--json", "doctor"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ocr_engines"]["recommended"] == "mineru"
    assert report["ocr_engines"]["mineru"]["installed"] is True
