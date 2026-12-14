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


def test_scanned_page_pipeline_runs_local_mineru_server_and_maps_absolute_pages(tmp_path, monkeypatch):
    pdf = tmp_path / "scan.pdf"
    pdf_doc = pymupdf.open()
    pdf_doc.new_page()
    pdf_doc.new_page()
    pdf_doc.save(pdf)
    pdf_doc.close()
    calls = []
    monkeypatch.setattr(ocr_engines, "inspect_engines", lambda **kwargs: {
        "mineru": {"installed": True, "available": True},
        "ollama": {"available": False, "models": [], "vision_models": []},
        "rapidocr": {"installed": False, "available": False},
        "gpu_gb": 10,
    })
    monkeypatch.setattr(ocr_engines, "_mineru_executable", lambda cfg=None: "mineru")

    server_running = False
    parse_attempts = 0

    def fake_run(argv, **kwargs):
        nonlocal server_running, parse_attempts
        calls.append((argv, kwargs))
        # Behaves like the real MinerU 4: status exits 0 even when stopped, and telemetry commands
        # need a running server.
        if argv[1:] == ["telemetry", "disable"]:
            if not server_running:
                return type("Proc", (), {"returncode": 1, "stdout": "",
                                         "stderr": "Error: Local mineru server is not running."})()
            return type("Proc", (), {"returncode": 0, "stdout": "telemetry disabled", "stderr": ""})()
        if argv[1:] == ["server", "status"]:
            return type("Proc", (), {"returncode": 0, "stderr": "",
                                     "stdout": "Server is running." if server_running else "Server is not running."})()
        if argv[1:] == ["server", "start"]:
            server_running = True
            return type("Proc", (), {"returncode": 0, "stdout": "Server started (PID 456)", "stderr": ""})()
        if argv[1:] == ["server", "stop"]:
            server_running = False
            return type("Proc", (), {"returncode": 0, "stdout": "Server stopped", "stderr": ""})()
        if argv[1] == "parse":
            parse_attempts += 1
            if parse_attempts == 1:
                payload = {"error": {"code": "quality_tier_unavailable",
                                     "message": "quality tier is still loading"}}
                return type("Proc", (), {"returncode": 1, "stdout": json.dumps(payload), "stderr": ""})()
            payload = {"parse": {"status": "done", "page_range": "2-2"},
                       "content": {"format": "markdown",
                                   "content": "<!-- page 2 of 2 -->\n| A | B |\n| --- | --- |\n| 1 | 2 |"}}
            return type("Proc", (), {"returncode": 0, "stdout": json.dumps(payload), "stderr": ""})()
        raise AssertionError(f"Unexpected MinerU command: {argv}")

    monkeypatch.setattr(ocr_engines.subprocess, "run", fake_run)
    monkeypatch.setattr(ocr_engines.time, "sleep", lambda _: None)
    monkeypatch.setattr(ocr_engines, "quality_check", lambda path, pages, results, engine, cfg: results)
    doc = _doc(tmp_path, warnings=["page 2: no text layer (OCR needed)"])

    result = prepare.read_scanned_pages(doc, pdf, {"ocr": {"enabled": True, "engine": "mineru"}}, [2])

    commands = [call[0] for call in calls]
    parse = next(command for command in commands if len(command) > 1 and command[1] == "parse")
    assert parse[:5] == ["mineru", "parse", str(pdf), "--pages", "2-2"]
    assert "--json" in parse and "--wait" in parse
    assert "--remote" not in [arg for command in commands for arg in command]
    assert "--output-dir" not in parse and "--method" not in parse
    # MinerU only accepts "telemetry disable" while its server runs (verified on a real install):
    # the server starts first, telemetry is disabled before the first parse.
    first_parse = next(i for i, c in enumerate(commands) if c[1:2] == ["parse"])
    assert commands.index(["mineru", "server", "start"]) < commands.index(["mineru", "telemetry", "disable"]) < first_parse
    assert commands.index(["mineru", "server", "stop"]) > commands.index(parse)
    assert parse_attempts == 2
    assert server_running is False
    assert result.blocks[0].text == "| A | B |\n| --- | --- |\n| 1 | 2 |"
    assert any(warning.startswith("OCR engine: mineru") for warning in result.warnings)
    if sys.platform == "win32":
        start_kwargs = calls[commands.index(["mineru", "server", "start"])][1]
        assert start_kwargs["creationflags"] & 0x10  # CREATE_NEW_CONSOLE
        startupinfo = start_kwargs["startupinfo"]
        assert startupinfo.dwFlags & 1  # STARTF_USESHOWWINDOW
        assert startupinfo.wShowWindow == 0  # SW_HIDE


def test_doclayout_uses_only_local_weights_and_disables_network_probes(tmp_path, monkeypatch):
    import socket
    from types import SimpleNamespace
    import pytest
    from translate_any_book.helpers import doclayout_runner

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    load_calls = []

    def load(path):
        load_calls.append(path)
        with pytest.raises(OSError, match="offline"):
            socket.create_connection(("192.0.2.1", 53))
        return SimpleNamespace(predict=lambda *args, **kwargs: [])

    monkeypatch.setitem(sys.modules, "doclayout_yolo", SimpleNamespace(YOLOv10=load))
    with pytest.raises(FileNotFoundError, match="Install"):
        doclayout_runner.detect("synthetic.png")
    assert load_calls == []
    weights = tmp_path / doclayout_runner._WEIGHT_NAME
    weights.touch()
    real_create_connection = socket.create_connection
    assert doclayout_runner.detect("synthetic.png") == []
    assert load_calls == [str(weights)]
    assert socket.create_connection is real_create_connection


def test_mineru_telemetry_is_disabled_in_the_server_start_environment(monkeypatch):
    monkeypatch.setenv("MINERU_TELEMETRY_DISABLED", "0")
    monkeypatch.setattr(ocr_engines, "_mineru_executable", lambda _cfg: "mineru")
    start_environments = []

    def run(argv, **kwargs):
        command = argv[1:]
        if command == ["server", "status"]:
            return ocr_engines.subprocess.CompletedProcess(argv, 0, "Server is not running.", "")
        if command == ["server", "start"]:
            start_environments.append(kwargs.get("env", {}))
            return ocr_engines.subprocess.CompletedProcess(argv, 0, "Server started (PID 42)", "")
        return ocr_engines.subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(ocr_engines.subprocess, "run", run)
    ocr_engines._run_mineru("scan.pdf", [], {})

    assert [env.get("MINERU_TELEMETRY_DISABLED") for env in start_environments] == ["1"]


def test_scanned_page_pipeline_does_not_stop_a_mineru_server_it_did_not_start(tmp_path, monkeypatch):
    pdf = tmp_path / "scan.pdf"
    pdf_doc = pymupdf.open()
    pdf_doc.new_page()
    pdf_doc.save(pdf)
    pdf_doc.close()
    calls = []
    monkeypatch.setattr(ocr_engines, "inspect_engines", lambda **kwargs: {
        "mineru": {"installed": True, "available": True},
        "ollama": {"available": False, "models": [], "vision_models": []},
        "rapidocr": {"installed": False, "available": False},
        "gpu_gb": 10,
    })
    monkeypatch.setattr(ocr_engines, "_mineru_executable", lambda cfg=None: "mineru")

    def fake_run(argv, **kwargs):
        calls.append(argv)
        if argv[1:] == ["telemetry", "disable"] or argv[1:] == ["server", "status"]:
            return type("Proc", (), {"returncode": 0, "stdout": "Server running", "stderr": ""})()
        if argv[1] == "parse":
            payload = {"parse": {"status": "done"},
                       "content": {"format": "markdown", "content": "<!-- page 1 of 1 -->\nReadable text"}}
            return type("Proc", (), {"returncode": 0, "stdout": json.dumps(payload), "stderr": ""})()
        raise AssertionError(f"Unexpected MinerU command: {argv}")

    monkeypatch.setattr(ocr_engines.subprocess, "run", fake_run)
    monkeypatch.setattr(ocr_engines, "quality_check", lambda path, pages, results, engine, cfg: results)
    doc = _doc(tmp_path)

    result = prepare.read_scanned_pages(doc, pdf, {"ocr": {"enabled": True, "engine": "mineru"}}, [1])

    assert result.blocks[0].text == "Readable text"
    assert ["mineru", "server", "stop"] not in calls


def test_scanned_page_pipeline_reports_mineru_failure_and_names_fallback(tmp_path, monkeypatch):
    from translate_any_book import ocr

    pdf = tmp_path / "scan.pdf"
    pdf_doc = pymupdf.open()
    pdf_doc.new_page()
    pdf_doc.save(pdf)
    pdf_doc.close()
    monkeypatch.setattr(ocr_engines, "inspect_engines", lambda **kwargs: {
        "mineru": {"installed": True, "available": True},
        "ollama": {"installed": True, "available": True, "running": True,
                   "models": ["local-vision"], "vision_models": ["local-vision"]},
        "rapidocr": {"installed": False, "available": False},
        "gpu_gb": 10,
    })
    monkeypatch.setattr(ocr_engines, "_mineru_executable", lambda cfg=None: "mineru")
    monkeypatch.setattr(ocr, "ocr_pages", lambda *args, **kwargs: {
        1: {"text": "fallback text", "error": None, "junk": False, "confidence": None}})
    monkeypatch.setattr(ocr_engines, "quality_check", lambda path, pages, results, engine, cfg: results)

    def fake_run(argv, **kwargs):
        if argv[1:] == ["telemetry", "disable"] or argv[1:] == ["server", "status"]:
            return type("Proc", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        if argv[1] == "parse":
            payload = {"error": {"code": "render_failed", "message": "render worker exited with code 3221225794"}}
            return type("Proc", (), {"returncode": 1, "stdout": json.dumps(payload), "stderr": ""})()
        raise AssertionError(f"Unexpected MinerU command: {argv}")

    monkeypatch.setattr(ocr_engines.subprocess, "run", fake_run)
    doc = _doc(tmp_path)

    result = prepare.read_scanned_pages(doc, pdf, {
        "ocr": {"enabled": True, "engine": "mineru", "model": "local-vision"}}, [1])

    assert result.blocks[0].text == "fallback text"
    assert any("render worker exited with code 3221225794" in warning for warning in result.warnings)
    assert any("Falling back to ollama OCR" in warning for warning in result.warnings)
    assert any("OCR engine: ollama" in warning for warning in result.warnings)


def test_failed_ocr_fallback_engines_are_attempted_once(tmp_path, monkeypatch):
    monkeypatch.setattr(ocr_engines, "inspect_engines", lambda **kwargs: {
        "gpu_gb": 8,
        "mineru": {"installed": True},
        "ollama": {"available": False},
        "rapidocr": {"installed": True},
    })
    calls = []

    def mineru(*args):
        calls.append("mineru")
        return {}, "MinerU failed"

    def rapidocr(*args, **kwargs):
        calls.append("rapidocr")
        return {1: {"text": "", "error": "RapidOCR failed"}}

    monkeypatch.setattr(ocr_engines, "_run_mineru", mineru)
    monkeypatch.setattr(ocr_engines, "_rapidocr_pages", rapidocr)
    results, report = ocr_engines.run_ocr(tmp_path / "scan.pdf", [1], {"engine": "mineru"})

    assert calls == ["mineru", "rapidocr"]
    assert results == {}
    assert report["engine"] == "mineru"
    assert any("MinerU failed" in warning for warning in report["warnings"])
    assert any("RapidOCR failed" in warning for warning in report["warnings"])


def test_ocr_recovers_blank_pages_without_rereading_successful_pages(tmp_path, monkeypatch):
    from translate_any_book import ocr

    monkeypatch.setattr(ocr_engines, "inspect_engines", lambda **kwargs: {
        "gpu_gb": 8,
        "mineru": {"installed": True},
        "ollama": {"available": True, "vision_models": ["local-vision"]},
        "rapidocr": {"installed": True},
    })
    calls = []

    def mineru(path, pages, cfg):
        calls.append(("mineru", pages))
        return {1: {"text": "First page"}, 2: {"text": ""}}, None

    def ollama(path, pages, **kwargs):
        calls.append(("ollama", pages))
        return {2: {"text": "Second page"}}

    def rapidocr(path, pages, dpi, **kwargs):
        calls.append(("rapidocr", pages))
        return {3: {"text": "Third page"}}

    monkeypatch.setattr(ocr_engines, "_run_mineru", mineru)
    monkeypatch.setattr(ocr, "ocr_pages", ollama)
    monkeypatch.setattr(ocr_engines, "_rapidocr_pages", rapidocr)
    results, report = ocr_engines.run_ocr(tmp_path / "scan.pdf", [1, 2, 3], {"engine": "mineru"})

    assert calls == [("mineru", [1, 2, 3]), ("ollama", [2, 3]), ("rapidocr", [3])]
    assert [results[p]["text"] for p in (1, 2, 3)] == ["First page", "Second page", "Third page"]
    assert report["engine"] == "mineru"
    assert report["fallback_engines"] == ["ollama", "rapidocr"]


def test_run_ocr_uses_rapidocr_boxes_for_column_order_and_keeps_low_scores(tmp_path, monkeypatch):
    from translate_any_book import ocr_quality

    pdf_path = tmp_path / "two-columns.pdf"
    pdf = pymupdf.open()
    pdf.new_page(width=600, height=800)
    pdf.save(pdf_path)
    pdf.close()

    # Engine order is interleaved by rows, as on the scanned page. The second
    # column must follow the complete first column, not alternate line by line.
    rows = [
        ([[390, 100], [560, 100], [560, 120], [390, 120]], "Right first", 0.99),
        ([[40, 100], [210, 100], [210, 120], [40, 120]], "Left first", 0.99),
        ([[390, 180], [560, 180], [560, 200], [390, 200]], "Right second", 0.99),
        ([[40, 180], [210, 180], [210, 200], [40, 200]], "Left second", 0.2),
    ]

    class FakeEngine:
        def __call__(self, _image):
            return rows, 0.01

    monkeypatch.setattr(ocr_quality, "_rapidocr_instance", lambda: (FakeEngine(), "rapidocr"))
    monkeypatch.setattr(ocr_engines, "inspect_engines", lambda **kwargs: {
        "mineru": {"installed": False, "available": False},
        "ollama": {"available": False, "models": [], "vision_models": []},
        "rapidocr": {"installed": True, "available": True, "package": "rapidocr",
                     "model": "English/Latin (LangRec.EN)"},
        "gpu_gb": 0,
    })

    results, report = ocr_engines.run_ocr(
        pdf_path, [1], {"engine": "rapidocr", "dpi": 72, "repair_reading_order": True})

    assert results[1]["text"] == "Left first\nLeft second\nRight first\nRight second"
    assert "low-confidence" in results[1]["warning"]
    assert results[1]["reading_order"]["columns"] == 2
    assert report["package"] == "rapidocr"
    assert report["model"] == "English/Latin (LangRec.EN)"


def test_quality_check_uses_rapidocr_box_order_and_setting(tmp_path, monkeypatch):
    from translate_any_book import ocr_quality

    pdf_path = tmp_path / "quality-two-columns.pdf"
    pdf = pymupdf.open()
    page = pdf.new_page(width=600, height=800)
    page.insert_text((40, 50), "Left first")
    pdf.save(pdf_path)
    pdf.close()
    rows = [
        ([[390, 100], [560, 100], [560, 120], [390, 120]], "Right first", 0.99),
        ([[40, 100], [210, 100], [210, 120], [40, 120]], "Left first", 0.99),
        ([[390, 180], [560, 180], [560, 200], [390, 200]], "Right second", 0.99),
        ([[40, 180], [210, 180], [210, 200], [40, 200]], "Left second", 0.99),
    ]

    class FakeEngine:
        def __call__(self, _image):
            return rows, 0.01

    monkeypatch.setattr(ocr_quality, "_rapidocr_instance", lambda: (FakeEngine(), "rapidocr"))
    results = {1: {"text": "Left first\nLeft second\nRight first\nRight second",
                   "error": None, "junk": False, "confidence": None}}
    out = ocr_engines.quality_check(
        pdf_path, [1], results, "ollama", {"dpi": 72, "repair_reading_order": True})

    assert out[1]["quality"]["cross_check"]["secondary_text"] == (
        "Left first\nLeft second\nRight first\nRight second")
    assert out[1]["quality"]["cross_check"]["word_recall"] == 1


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


def test_setup_ocr_offer_shows_mineru_install_models_and_telemetry_commands(capsys):
    from translate_any_book.wizard import _print_ocr_offer

    _print_ocr_offer()
    setup = capsys.readouterr().out

    assert "pip install mineru" in setup
    assert "mineru-models-download" in setup and "--tier standard" in setup
    assert "mineru telemetry disable" in setup
    assert "rapidocr==3.7.0" in setup and "English model and dictionary" in setup
    assert "OLLAMA_NO_CLOUD=1" in setup
    assert "DocLayout-YOLO" in setup and "docs/INSTALL.md#" in setup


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
        "rapidocr": {"installed": True, "model_present": None, "gpu_gb": 10,
                     "package": "rapidocr", "model": "English/Latin (LangRec.EN)"},
        "recommended": "mineru", "reason": "GPU has 10 GB and MinerU is installed",
    })

    assert cli.main(["--settings", str(settings_path), "--json", "doctor"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ocr_engines"]["recommended"] == "mineru"
    assert report["ocr_engines"]["mineru"]["installed"] is True
    assert report["ocr_engines"]["rapidocr"]["package"] == "rapidocr"
    assert report["ocr_engines"]["rapidocr"]["model"] == "English/Latin (LangRec.EN)"
    assert any("pip install mineru" in command for command in report["mineru_setup_commands"])
    assert any("mineru-models-download" in command and "--tier standard" in command
               for command in report["mineru_setup_commands"])
    assert "mineru telemetry disable" in report["mineru_setup_commands"]
    assert "rapidocr==3.7.0" in report["rapidocr_setup_command"]
    assert ".venv-ocr" not in report["rapidocr_setup_command"]

    assert cli.main(["--settings", str(settings_path), "doctor"]) == 0
    human_report = capsys.readouterr().out
    assert "mineru telemetry disable" in human_report
    assert "MinerU 4 local setup" in human_report
    assert "RapidOCR English/Latin setup" in human_report
    assert "rapidocr==3.7.0" in human_report
    assert "local English model and dictionary" in human_report
    assert "rapidocr / English/Latin (LangRec.EN)" in human_report


def test_deepseek_ocr_models_get_their_short_prompt():
    from translate_any_book.ocr import PROMPT, prompt_for
    assert prompt_for("hf.co/sabafallah/DeepSeek-OCR-2-GGUF:Q4_K_M") == "Free OCR."
    assert prompt_for("deepseek_ocr:latest") == "Free OCR."
    assert prompt_for("qwen2.5vl:7b") == PROMPT


def test_junk_page_is_read_again_with_the_second_engine(tmp_path, monkeypatch):
    pdf = tmp_path / "scan.pdf"
    doc = pymupdf.open()
    doc.new_page()
    doc.save(pdf)
    doc.close()
    looping = "Do not store boiled water in open containers.\n" * 80
    from translate_any_book import ocr_quality
    monkeypatch.setattr(ocr_quality, "rapidocr_engine", lambda: (lambda png: "Boil water for 1 minute."))
    results = {1: {"text": looping, "error": None, "junk": False, "confidence": None}}
    out = ocr_engines.quality_check(pdf, [1], results, "ollama", {"dpi": 72})
    assert out[1]["text"] == "Boil water for 1 minute."
    assert out[1]["junk"] is False
    assert "read again" in out[1]["warning"]
