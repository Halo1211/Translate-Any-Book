import json
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from translate_any_book import cli, config
from translate_any_book.ledger import Ledger
from translate_any_book.pipeline import _retain_unproven_assets, export_job, plan_chunks
from translate_any_book.prepare import prepare_document, save_document


def test_crop_duplicate_requires_matching_bytes_and_placement(tmp_path):
    (tmp_path / "original.png").write_bytes(b"image")
    (tmp_path / "different.png").write_bytes(b"different image")
    original = {"id": "original", "file": "original.png", "chapter": 1, "anchor_block_id": "first"}
    candidates = [
        {"id": "second-placement", "anchor_block_id": "second"},
        {"id": "different-image", "file": "different.png"},
        {"id": "same-placement"},
    ]
    copies = [{**original, **candidate, "excluded": True, "excluded_reason": "duplicate"}
              for candidate in candidates]
    report = {"findings": [{"kind": "duplicate", "asset_id": asset["id"], "same_as": "original"}
                           for asset in copies]}

    kept, retention = _retain_unproven_assets([original, *copies], report, tmp_path)

    assert [asset["id"] for asset in kept] == ["original", "second-placement", "different-image"]
    assert [asset["asset_id"] for asset in retention["omitted_proven_duplicates"]] == ["same-placement"]


def _settings(tmp_path):
    data = config.deep_merge(config.DEFAULTS, {
        "workspace": "workspace",
        "translation": {"target_language": "id", "profile": "potato"},
        "providers": {"fake": {"kind": "fake", "enabled": True}},
        "roles": {
            "translator": {"route": "fake:echo"},
            "reviewer_1": {"route": "fake:echo"},
        },
        "quality": {"reviewers": 1},
        "budget": {"confirm_before_start": False},
        "orchestration": {"retry_limit": 0, "max_workers": 1},
    })
    path = tmp_path / "settings.yaml"
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return config.load(path)


def _complete_job(db, settings, doc, translations):
    chunks = plan_chunks(doc, settings.profile()["chunk_chars"])
    job = db.create_job(doc, chunks, "id", settings.data)
    for chunk in db.chunks(job):
        trans = {b["id"]: translations[b["id"]] for b in chunk["blocks"] if b["id"] in translations}
        db.update_chunk(job, chunk["id"], translation=trans, state="passed")
    db.set_job_state(job, "translated")
    save_document(doc, settings.workspace / "jobs" / job / "document.json")
    return job


def test_tab_upgrade_keeps_stable_translation_and_queues_added_list_item(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TAB_NO_BANNER", "1")
    settings = _settings(tmp_path)
    source = tmp_path / "lesson.md"
    source.write_text("# Lesson\n\nAn unchanged source paragraph.\n", encoding="utf-8")
    old_doc = prepare_document(source, settings.data["extraction"], ocr=False)
    stable_id = old_doc.blocks[-1].id
    db = Ledger(settings.workspace / "state" / "tab.sqlite3")
    old_translations = {b.id: ("TERJEMAHAN LAMA" if b.id == stable_id else f"[id] {b.text}")
                        for b in old_doc.blocks}
    old_job = _complete_job(db, settings, old_doc, old_translations)
    db.close()

    source.write_text("# Lesson\n\nAn unchanged source paragraph.\n\n- A newly recovered bullet.\n",
                      encoding="utf-8")
    code = cli.main(["--json", "--settings", str(settings.path), "upgrade", old_job, "--yes"])
    output = capsys.readouterr()
    assert code == cli.EXIT_OK, output.err
    report = json.loads(output.out)
    assert report["stable_blocks"] >= 2
    assert report["queued_blocks"] == 1

    db = Ledger(settings.workspace / "state" / "tab.sqlite3")
    new_job = report["job"]
    assert new_job != old_job
    new_chunks = db.chunks(new_job)
    assert any("TERJEMAHAN LAMA" in (c["translation"] or {}).values() for c in new_chunks)
    assert any("A newly recovered bullet." in b["text"] for c in new_chunks for b in c["blocks"])
    translator_tasks = [t for t in db.tasks(new_job) if t["role"] == "translator"]
    assert len(translator_tasks) == 1
    assert db.job(old_job)["source_sha256"] != db.job(new_job)["source_sha256"]
    db.close()


def test_tab_upgrade_reuses_verified_translation_after_reviewed_continuation(tmp_path, monkeypatch, capsys):
    from copy import deepcopy
    from translate_any_book.extraction import Block, Document

    settings = _settings(tmp_path)
    settings.data["extraction"]["repair_continuations"] = True
    settings.path.write_text(yaml.safe_dump(settings.data), encoding="utf-8")
    source = tmp_path / "synthetic.pdf"
    source.write_bytes(b"synthetic fixture")
    doc = Document("Synthetic", str(source), "b" * 64, "pdf", [
        Block("cut", 1, "paragraph", "The careful review should preserve every detail from the", 1),
        Block("tail", 1, "paragraph", "previously verified source.", 2),
    ], [], ["Synthetic"])
    db = cli._ledger(settings)
    old_translation = {"cut": "Peninjauan harus mempertahankan semua detail dari",
                       "tail": "sumber yang telah diperiksa."}
    old_job = _complete_job(db, settings, doc, old_translation)
    db.close()

    def reviewer(prompt):
        candidates = json.loads(prompt.split("\n", 1)[1])
        return {"joins": {candidate["key"]: "tail" for candidate in candidates}}

    monkeypatch.setattr(cli, "_continuation_reviewers", lambda _settings: (reviewer, reviewer))
    monkeypatch.setattr("translate_any_book.prepare.prepare_document", lambda *args, **kwargs: deepcopy(doc))
    code = cli.main(["--no-banner", "--json", "--settings", str(settings.path), "upgrade", old_job, "--yes"])
    output = capsys.readouterr()

    assert code == cli.EXIT_OK, output.err
    report = json.loads(output.out)
    assert report["continuation_repair"]["applied"][0]["continuation"] == "tail"
    assert report["queued_blocks"] == 0
    db = cli._ledger(settings)
    try:
        new_job = report["job"]
        assert db.chunks(new_job)[0]["translation"] == {"cut": " ".join(old_translation.values())}
        assert not any(task["role"] == "translator" for task in db.tasks(new_job))
        assert db.chunks(old_job)[0]["translation"] == old_translation
    finally:
        db.close()


def test_tab_upgrade_recovers_explicit_list_structure_from_verified_translation(tmp_path, monkeypatch, capsys):
    from translate_any_book.extraction import Block, Document

    settings = _settings(tmp_path)
    source = tmp_path / "synthetic.pdf"
    source.write_bytes(b"synthetic fixture")
    old = Document("Synthetic", str(source), "b" * 64, "pdf", [
        Block("list", 1, "paragraph", "• Keep all notes. • Check each page.", 1),
    ], [], ["Synthetic"])
    upgraded = Document("Synthetic", str(source), "b" * 64, "pdf", [
        Block("list", 1, "list_item", "Keep all notes.", 1, 1),
        Block("list-L2", 1, "list_item", "Check each page.", 1, 1),
    ], [], ["Synthetic"])
    original_translation = "- Simpan semua catatan.\n- Periksa setiap halaman."
    db = cli._ledger(settings)
    old_job = _complete_job(db, settings, old, {"list": original_translation})
    db.close()
    monkeypatch.setattr("translate_any_book.prepare.prepare_document", lambda *args, **kwargs: upgraded)

    code = cli.main(["--no-banner", "--json", "--settings", str(settings.path), "upgrade", old_job, "--yes"])
    output = capsys.readouterr()

    assert code == cli.EXIT_OK, output.err
    report = json.loads(output.out)
    assert report["recovered_translated_lists"] == 1
    assert report["queued_blocks"] == 0
    db = cli._ledger(settings)
    try:
        job = report["job"]
        assert db.chunks(job)[0]["translation"] == {
            "list": "Simpan semua catatan.", "list-L2": "Periksa setiap halaman.",
        }
        assert not any(task["role"] == "translator" for task in db.tasks(job))
        assert db.chunks(old_job)[0]["translation"] == {"list": original_translation}
    finally:
        db.close()


def test_tab_upgrade_requires_approval_for_mass_old_block_changes(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TAB_NO_BANNER", "1")
    settings = _settings(tmp_path)
    source = tmp_path / "large.md"
    old_paragraphs = [f"Original paragraph number {i}." for i in range(6)]
    source.write_text("# Chapter\n\n" + "\n\n".join(old_paragraphs), encoding="utf-8")
    old_doc = prepare_document(source, settings.data["extraction"], ocr=False)
    db = Ledger(settings.workspace / "state" / "tab.sqlite3")
    old_job = _complete_job(db, settings, old_doc, {b.id: f"[id] {b.text}" for b in old_doc.blocks})
    db.close()

    source.write_text("# Chapter\n\n" + "\n\n".join(f"Revised paragraph number {i}." for i in range(6)),
                      encoding="utf-8")
    code = cli.main(["--json", "--settings", str(settings.path), "upgrade", old_job, "--yes"])
    output = capsys.readouterr()
    assert code == cli.EXIT_PAUSED
    report = json.loads(output.out)
    assert report["approval_required"] is True
    assert report["changed_old_blocks"] == 6
    db = Ledger(settings.workspace / "state" / "tab.sqlite3")
    assert len(db.jobs()) == 1
    db.close()


def test_tab_upgrade_detects_extractor_version_change_without_source_change(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TAB_NO_BANNER", "1")
    settings = _settings(tmp_path)
    source = tmp_path / "versioned.md"
    source.write_text("# Chapter\n\nA stable paragraph.", encoding="utf-8")
    doc = prepare_document(source, settings.data["extraction"], ocr=False)
    db = Ledger(settings.workspace / "state" / "tab.sqlite3")
    old_job = _complete_job(db, settings, doc, {b.id: f"[id] {b.text}" for b in doc.blocks})
    db.close()

    document_path = settings.workspace / "jobs" / old_job / "document.json"
    saved = json.loads(document_path.read_text(encoding="utf-8"))
    saved["extractor_version"] = "previous-version"
    document_path.write_text(json.dumps(saved), encoding="utf-8")
    code = cli.main(["--json", "--settings", str(settings.path), "upgrade", old_job, "--yes"])
    output = capsys.readouterr()
    assert code == cli.EXIT_OK, output.err
    report = json.loads(output.out)
    assert report["source_changed"] is False
    assert report["job"] != old_job
    assert report["stable_blocks"] == len(doc.blocks)
    assert report["queued_blocks"] == 0


def test_export_reconciles_final_caption_correction_and_keeps_unproven_duplicate(
        tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    source = tmp_path / "figures.pdf"
    source.write_bytes(b"fake pdf used with mocked local extractors")
    doc = prepare_document_for_export(source)
    db = Ledger(settings.workspace / "state" / "tab.sqlite3")
    job = _complete_job(db, settings, doc, {
        "anchor-1": "[id] Before image",
        "anchor-2": "[id] After image",
        "caption-1": "[id] First caption",
        "caption-2": "[id] Reviewed final caption",
    })
    job_dir = settings.workspace / "jobs" / job
    job_dir.mkdir(parents=True, exist_ok=True)
    (job_dir / "caption-corrections.yaml").write_text(
        "assets:\n  asset-1:\n    caption_block_id: caption-2\n    anchor_block_id: anchor-2\n",
        encoding="utf-8",
    )

    def fake_extract_assets(_src, _doc, out_dir):
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "figure-final.png").write_bytes(b"fake crop")
        return [{"id": "asset-1", "chapter": 1, "page": 1, "bbox": [0, 0, 10, 10],
                 "file": "figure-final.png", "caption_block_id": "caption-1",
                 "anchor_block_id": "anchor-1", "caption": "First caption",
                 "excluded": True, "excluded_reason": "duplicate"}]

    monkeypatch.setattr("translate_any_book.assets.extract_assets", fake_extract_assets)
    monkeypatch.setattr("translate_any_book.figure_repair.repair_assets",
                        lambda _src, _doc, entries, _out, **_kw: (entries, []))
    monkeypatch.setattr(
        "translate_any_book.crop_team.run_crop_team",
        lambda *_a, **_kw: {"checked": 1, "counts": {"duplicate": 1},
                            "applied": {"excluded": 1, "grown": 0, "shrunk": 0}, "ai_error": None,
                            "findings": [{"asset_id": "asset-1", "kind": "duplicate",
                                          "same_as": "missing-equivalent"}]},
    )
    result = export_job(db, job, settings.workspace / "output", document=doc,
                        layout_fix=False, highlight=False, with_figures=True)
    path = Path(result["path"])
    note = (path / "001.md").read_text(encoding="utf-8")
    manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    assert "![[assets/figure-final.png]]" in note
    assert "*[id] Reviewed final caption*" in note
    final_asset = manifest["caption_alignment"]["final_assets"][0]
    assert final_asset["caption_block_id"] == "caption-2"
    assert final_asset["anchor_block_id"] == "anchor-2"
    assert manifest["asset_retention"]["retained_flagged_assets"][0]["asset_id"] == "asset-1"
    db.close()


def test_export_slug_survives_windows_device_names_and_truncation():
    from translate_any_book.safeio import safe_slug

    assert safe_slug("aux.txt") == "_aux.txt"
    assert safe_slug("LPT¹.Notes") == "_LPT¹.Notes"
    assert safe_slug("Volume . Chapter", limit=8) == "Volume"


def test_export_preserves_user_edited_notes_and_untracked_files(tmp_path):
    settings = _settings(tmp_path)
    source = tmp_path / "plain.txt"
    source.write_text("A simple source paragraph.", encoding="utf-8")
    doc = prepare_document(source, settings.data["extraction"], ocr=False)
    db = Ledger(settings.workspace / "state" / "tab.sqlite3")
    job = _complete_job(db, settings, doc, {doc.blocks[0].id: "[id] A simple source paragraph."})
    output = settings.workspace / "output"
    first = export_job(db, job, output, document=doc, with_figures=False,
                       layout_fix=False, highlight=False)
    final = Path(first["path"])
    chapter = final / "001.md"
    chapter.write_text(chapter.read_text(encoding="utf-8") + "\nUSER EDIT\n", encoding="utf-8")
    custom = final / "my-notes.txt"
    custom.write_text("Keep my file.", encoding="utf-8")

    second = export_job(db, job, output, document=doc, with_figures=False,
                        layout_fix=False, highlight=False)
    final = Path(second["path"])
    manifest = json.loads((final / "manifest.json").read_text(encoding="utf-8"))
    assert "USER EDIT" in (final / "001.md").read_text(encoding="utf-8")
    assert "USER EDIT" not in (final / "001.new.md").read_text(encoding="utf-8")
    assert (final / "my-notes.txt").read_text(encoding="utf-8") == "Keep my file."
    assert manifest["preserved_user_content"]["conflicts"][0]["path"] == "001.md"
    assert "my-notes.txt" in manifest["preserved_user_content"]["carried_forward"]
    db.close()


def prepare_document_for_export(source):
    from translate_any_book.extraction import Block, Document
    return Document(
        "Figure Book", str(source), "f" * 64, "pdf",
        [Block("anchor-1", 1, "paragraph", "Before image", 1),
         Block("caption-1", 1, "caption", "First caption", 1),
         Block("anchor-2", 1, "paragraph", "After image", 1),
         Block("caption-2", 1, "caption", "Reviewed final caption", 1)],
        [], ["Figure Book"],
    )
