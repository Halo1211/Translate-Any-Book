"""GH parity wiring: exercise the new gates through TAB's actual CLI entry point."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pymupdf
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from translate_any_book import cli, config  # noqa: E402
from translate_any_book.extraction import Block, Document  # noqa: E402
from translate_any_book.ledger import Ledger  # noqa: E402
from translate_any_book.pipeline import export_job, plan_chunks  # noqa: E402
from translate_any_book.prepare import save_document  # noqa: E402


def _settings(tmp_path, **overrides):
    data = {
        "workspace": "./workspace",
        "translation": {"target_language": "id", "source_language": "en", "profile": "potato"},
        "providers": {"fake": {"kind": "fake", "enabled": True}},
        "roles": {
            "translator": {"route": "fake:echo", "fallbacks": []},
            "reviewer_1": {"route": "fake:echo", "fallbacks": []},
            "reviewer_2": {"route": None, "fallbacks": []},
            "judge": {"route": None, "fallbacks": []},
        },
        "quality": {"reviewers": 1, "book_repair_pass": True},
        "orchestration": {"max_workers": 1, "timeout_seconds": 10, "retry_limit": 0,
                          "max_repair_iterations": 0, "lease_seconds": 60},
        "budget": {"confirm_before_start": False},
    }
    for key, value in overrides.items():
        data.setdefault(key, {}).update(value)
    path = tmp_path / "settings.yaml"
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return config.load(path)


def _job(settings, path, text, *, fmt="txt", translation=None, state="passed", kind="paragraph"):
    source = Path(path)
    if fmt == "pdf":
        if not source.exists():
            pdf = pymupdf.open()
            page = pdf.new_page()
            page.insert_text((50, 80), text, fontsize=11)
            pdf.save(source)
            pdf.close()
    else:
        source.write_text(text, encoding="utf-8")
    db = Ledger(settings.workspace / "state" / "tab.sqlite3")
    block = Block("b1", 1, kind, text, 1)
    doc = Document(source.stem, str(source), "a" * 64, fmt, [block], [], ["Chapter"])
    chunks = plan_chunks(doc, 10000)
    jid = db.create_job(doc, chunks, "id", settings.data)
    db.update_chunk(jid, chunks[0]["id"], translation={"b1": translation or f"[id] {text}"}, state=state)
    job_dir = settings.workspace / "jobs" / jid
    job_dir.mkdir(parents=True, exist_ok=True)
    save_document(doc, job_dir / "document.json")
    return db, jid, doc, chunks


def test_audit_book_cli_writes_report_and_checks_saved_export(tmp_path, capsys):
    settings = _settings(tmp_path)
    source = tmp_path / "book.txt"
    db, jid, doc, _ = _job(settings, source, "The patient should rest after taking medicine each day.",
                           translation="Pasien sebaiknya beristirahat setelah minum obat setiap hari.")
    try:
        export = export_job(db, jid, settings.workspace / "output", document=doc,
                            layout_fix=False, highlight=False)
        code = cli.main(["--settings", str(settings.path), "--no-banner", "--json", "audit-book", jid])
        result = json.loads(capsys.readouterr().out)
        assert code == cli.EXIT_OK
        assert result["gate"]["passed"] is True
        assert (Path(export["path"]) / "00 - Book audit.md").is_file()
    finally:
        db.close()


def test_audit_book_reports_gate_failure_when_saved_document_and_source_are_unavailable(tmp_path, capsys):
    settings = _settings(tmp_path)
    source = tmp_path / "book.txt"
    db, jid, doc, _ = _job(settings, source, "The instructions describe a careful review.")
    try:
        (settings.workspace / "jobs" / jid / "document.json").unlink()
        source.rename(source.with_name("moved.txt"))

        code = cli.main(["--settings", str(settings.path), "--no-banner", "--json", "audit-book", jid])

        assert code == cli.EXIT_GATE
        result = json.loads(capsys.readouterr().out)
        assert "could not read original source" in result["coverage"]["source_problem"]
        assert not result["gate"]["passed"]
        assert Path(result["report_path"]).is_file()
    finally:
        db.close()


def test_start_split_ratio_gate_stops_before_job_creation(tmp_path, monkeypatch, capsys):
    settings = _settings(tmp_path)
    pdf = tmp_path / "split.pdf"
    pdf.write_bytes(b"placeholder")
    blocks = [Block(f"b{i}", 1, "paragraph", f"fragment {i} continues", i) for i in range(1, 13)]
    doc = Document("Split", str(pdf), "b" * 64, "pdf", blocks, [], ["Chapter"])
    monkeypatch.setattr(cli, "_prepare", lambda _args, _settings: (doc, [], {}))
    code = cli.main(["--settings", str(settings.path), "--no-banner", "start", str(pdf), "--yes"])
    err = capsys.readouterr().err
    db = Ledger(settings.workspace / "state" / "tab.sqlite3")
    try:
        assert code == cli.EXIT_PAUSED
        assert "split-ratio safety gate" in err.casefold()
        assert "page" in err
        assert db.jobs() == []
    finally:
        db.close()


def test_coverage_cli_classifies_but_does_not_waive_text_inside_source_drawing(tmp_path, capsys):
    settings = _settings(tmp_path)
    source = tmp_path / "image-text.pdf"
    pdf = pymupdf.open()
    page = pdf.new_page()
    rect = pymupdf.Rect(40, 40, 520, 200)
    page.draw_rect(rect, color=(0, 0, 0), width=2)
    sentence = "The complete missing sentence appears inside this illustrated source panel."
    page.insert_textbox(pymupdf.Rect(55, 70, 500, 140), sentence, fontsize=12)
    pdf.save(source)
    pdf.close()
    db, jid, doc, _ = _job(settings, source, "Only a short extracted phrase.", fmt="pdf")
    # Keep a prepared document with a real source path but without the panel text.
    doc.source_path = str(source)
    save_document(doc, settings.workspace / "jobs" / jid / "document.json")
    try:
        code = cli.main(["--settings", str(settings.path), "--no-banner", "--json", "coverage", jid])
        result = json.loads(capsys.readouterr().out)
        assert code == cli.EXIT_GATE
        assert result["missing_from_extraction"] >= 1
        assert result["image_gap_candidates"] >= 1
        assert result["missing"][0]["image_gap"]["resolved"] is False
    finally:
        db.close()


def test_export_cli_gates_unchanged_english_block(tmp_path, capsys):
    settings = _settings(tmp_path, export={"audit_book_gate": False, "output_checks": True})
    source = tmp_path / "unchanged.txt"
    text = "The patient should take the medicine every day after meals."
    db, jid, doc, _ = _job(settings, source, text, translation=text)
    db.close()
    try:
        code = cli.main(["--settings", str(settings.path), "--no-banner", "export", jid])
        capsys.readouterr()
        assert code == cli.EXIT_GATE
        manifest_path = settings.workspace / "output" / "unchanged" / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        assert manifest["output_checks"]["unresolved"] >= 1
        assert manifest["status"] == "unverified"
    finally:
        pass


def test_exported_note_layout_audit_reports_residual_without_deleting_text(tmp_path, capsys):
    settings = _settings(tmp_path, export={"audit_book_gate": False, "output_checks": False,
                                           "finished_note_audit": True})
    source = tmp_path / "paren.txt"
    db, jid, doc, _ = _job(settings, source, "A simple example sentence.", translation="Contoh sederhana (")
    db.close()
    code = cli.main(["--settings", str(settings.path), "--no-banner", "export", jid])
    capsys.readouterr()
    out = settings.workspace / "output" / "paren"
    text = (out / "001.md").read_text(encoding="utf-8")
    report = (out / "00 - Layout report.md").read_text(encoding="utf-8")
    assert code == cli.EXIT_OK
    assert "Contoh sederhana (" in text
    assert "FIN008" in report


def test_audit_book_rechecks_real_manifest_and_reports_missing_crop(tmp_path, capsys):
    settings = _settings(tmp_path)
    source = tmp_path / "asset-check.txt"
    db, jid, doc, _ = _job(settings, source, "A simple paragraph about an image.", kind="caption")
    export = export_job(db, jid, settings.workspace / "output", document=doc,
                        layout_fix=False, highlight=False)
    vault = Path(export["path"])
    manifest_path = vault / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["asset_inventory"] = [{"id": "missing-crop", "file": "missing.png", "page": 1,
                                    "caption_block_id": "b1", "anchor_block_id": "b1"}]
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    note = vault / "001.md"
    note.write_text(note.read_text(encoding="utf-8") + "\n![[assets/not-on-disk.png]]\n", encoding="utf-8")
    db.event(jid, "exported", path=str(vault), status="reviewed")
    db.close()
    code = cli.main(["--settings", str(settings.path), "--no-banner", "--json", "audit-book", jid])
    result = json.loads(capsys.readouterr().out)
    assert code == cli.EXIT_GATE
    assert any(f["rule_id"] == "ASSET002" for f in result["asset_recheck"]["findings"])
    assert any(f["rule_id"] == "ASSET001" for f in result["asset_recheck"]["findings"])
    assert (vault / "00 - Asset audit.md").is_file()


def test_export_book_audit_matches_the_placed_raster_to_its_source_region(tmp_path, capsys):
    from io import BytesIO
    from PIL import Image, ImageDraw

    settings = _settings(tmp_path)
    source = tmp_path / "illustrated.pdf"
    paragraph = "The illustration shows three distinct shaded shapes."
    image = Image.new("RGB", (240, 140), "white")
    drawing = ImageDraw.Draw(image)
    drawing.rectangle((15, 15, 100, 125), fill="blue")
    drawing.ellipse((110, 15, 225, 125), fill="orange")
    payload = BytesIO()
    image.save(payload, format="PNG")
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((50, 80), paragraph)
        page.insert_image(pymupdf.Rect(50, 200, 290, 340), stream=payload.getvalue())
        pdf.save(source)
    db, jid, _, _ = _job(settings, source, paragraph, fmt="pdf",
                         translation="Ilustrasi ini menampilkan tiga bentuk dengan arsiran berbeda.")
    db.close()

    code = cli.main(["--settings", str(settings.path), "--no-banner", "--json", "export", jid])

    assert code == cli.EXIT_OK
    result = json.loads(capsys.readouterr().out)
    manifest = result["manifest"]
    assert manifest["asset_inventory"][0]["bbox"]
    assert manifest["book_audit"]["passed"] is True


def test_reexport_does_not_treat_generated_audit_updates_as_user_edits(tmp_path, capsys):
    settings = _settings(tmp_path)
    source = tmp_path / "summary.txt"
    text = "This is a synthetic example about a careful review."
    db, jid, _, _ = _job(settings, source, text, translation="Contoh sintetis ini menjelaskan tinjauan yang teliti.")
    db.close()
    common = ["--settings", str(settings.path), "--no-banner", "--json"]
    assert cli.main([*common, "export", jid]) == cli.EXIT_OK
    first = json.loads(capsys.readouterr().out)
    vault = Path(first["path"])
    manifest_path = vault / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["output_checks"] = {"unresolved": 1}
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    assert cli.main([*common, "audit-book", jid]) == cli.EXIT_GATE
    capsys.readouterr()
    assert "Status: **unverified**" in (vault / "00 - Index.md").read_text(encoding="utf-8")

    assert cli.main([*common, "export", jid]) == cli.EXIT_OK
    result = json.loads(capsys.readouterr().out)
    carried = result["manifest"]["preserved_user_content"]
    assert not carried["conflicts"]
    assert "00 - Book audit.md" not in carried["carried_forward"]
    assert "Status: **reviewed**" in (vault / "00 - Index.md").read_text(encoding="utf-8")


def test_check_notes_cli_saves_sampled_second_opinion_without_rewriting(tmp_path, capsys):
    settings = _settings(tmp_path, export={"note_second_opinion": False, "note_check_sample": 1})
    source = tmp_path / "notes.txt"
    db, jid, doc, _ = _job(settings, source, "A simple paragraph about a safe topic.")
    export = export_job(db, jid, settings.workspace / "output", document=doc,
                        layout_fix=False, highlight=False)
    note = Path(export["path"]) / "001.md"
    before = note.read_text(encoding="utf-8")
    db.close()
    code = cli.main(["--settings", str(settings.path), "--no-banner", "--json", "check-notes", jid])
    result = json.loads(capsys.readouterr().out)
    assert code == cli.EXIT_OK
    assert result["sampled"] == ["001.md"]
    assert note.read_text(encoding="utf-8") == before
    assert (note.parent / "00 - Note second opinion.json").is_file()


def test_retry_without_chunk_runs_targeted_book_wide_second_pass(tmp_path, capsys):
    settings = _settings(tmp_path)
    source = tmp_path / "retry.txt"
    db, jid, _doc, chunks = _job(settings, source, "A simple source sentence.", state="blocked")
    db.add_finding(jid, chunks[0]["id"], "b1", 0, "review", "reviewer_1", "high",
                   "old unresolved finding", "check this block")
    db.close()
    code = cli.main(["--settings", str(settings.path), "--no-banner", "retry", jid])
    capsys.readouterr()
    db = Ledger(settings.workspace / "state" / "tab.sqlite3")
    try:
        assert code == cli.EXIT_OK
        assert db.job(jid)["state"] == "translated"
        assert any(f["status"] == "superseded" for f in db.findings(jid))
        events = [event for event in db.events(jid, limit=1000) if event["type"] == "book_repair_queued"]
        assert events and events[0]["data"]["blocks"] == ["b1"]
    finally:
        db.close()
