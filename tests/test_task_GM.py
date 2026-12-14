import json
import re
import sys
import zipfile
from pathlib import Path

import pymupdf
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from translate_any_book import cli, config  # noqa: E402
from translate_any_book.extraction import Block, Document  # noqa: E402
from translate_any_book.ledger import Ledger  # noqa: E402
from translate_any_book.pipeline import plan_chunks  # noqa: E402


def _settings(tmp_path, **overrides):
    base = {
        "workspace": str(tmp_path / "workspace"),
        "translation": {"target_language": "en", "source_language": "en", "profile": "potato"},
        "providers": {"fake": {"kind": "fake", "enabled": True}},
        "roles": {
            "translator": {"route": "fake:echo", "fallbacks": []},
            "reviewer_1": {"route": "fake:echo", "fallbacks": []},
        },
        "export": {"figures": False, "highlight": False, "layout_fix": False},
    }
    data = config.deep_merge(config.deep_merge(config.DEFAULTS, base), overrides)
    path = tmp_path / "settings.yaml"
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return config.Settings(data, path)


def _job(db, tmp_path, chapters, settings=None):
    source = tmp_path / "source.txt"
    source.write_text("Synthetic local source text.", encoding="utf-8")
    blocks = []
    for chapter, paragraphs in enumerate(chapters, 1):
        blocks.append(Block(f"c{chapter:03d}-b0001", chapter, "heading", f"Chapter {chapter}", None, 1))
        for i, text in enumerate(paragraphs, 2):
            blocks.append(Block(f"c{chapter:03d}-b{i:04d}", chapter, "paragraph", text, None))
    doc = Document("GM synthetic", str(source), "a" * 64, "txt", blocks, [], [f"Chapter {i+1}" for i in range(len(chapters))])
    chunks = plan_chunks(doc, 10000)
    jid = db.create_job(doc, chunks, "en", settings or config.DEFAULTS)
    for chunk in chunks:
        db.update_chunk(jid, chunk["id"], state="passed",
                        translation={b["id"]: b["text"] for b in chunk["blocks"]})
    return jid


def test_lesson_12_start_export_keeps_single_cell_multiline_pdf_table(tmp_path, monkeypatch):
    settings = _settings(tmp_path, export={"formats": ["obsidian", "markdown", "html", "txt", "docx", "pdf"]})
    pdf = tmp_path / "one-cell.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((80, 110), "Medication", fontsize=11)
    page.insert_text((80, 130), "500 mg", fontsize=11)
    doc.save(pdf)
    doc.close()

    class CellTable:
        bbox = (60, 80, 300, 180)

        @staticmethod
        def extract():
            return [["Medication\n500 mg"]]

    monkeypatch.setattr(pymupdf.Page, "find_tables", lambda _page: type("Finder", (), {"tables": [CellTable()]})())
    db = Ledger(settings.workspace / "state" / "tab.sqlite3")

    class StartEngine:
        def __init__(self, _settings, db, **_kwargs):
            self.db = db

        def run(self, jid, limit=None):
            for chunk in self.db.chunks(jid):
                self.db.update_chunk(jid, chunk["id"], state="passed",
                                     translation={b["id"]: b["text"] for b in chunk["blocks"]})
            self.db.set_job_state(jid, "translated")
            return {"counts": {"passed": 1}, "limit_reached": False, "errors": 0}

    monkeypatch.setattr(cli, "_ledger", lambda _s: db)
    from translate_any_book import pipeline
    monkeypatch.setattr(pipeline, "Engine", StartEngine)
    try:
        assert cli.main(["--settings", str(settings.path), "start", str(pdf), "--export", "--yes"]) == 0
        exported = next((settings.workspace / "output").glob("*/001.md"))
        text = exported.read_text(encoding="utf-8")
        assert "| Medication<br>500 mg |" in text
        assert "Medication" in text and "500 mg" in text
        out_dir = exported.parent / "formats"
        assert "Medication<br>500 mg" in next(out_dir.glob("*.md")).read_text(encoding="utf-8")
        assert "<th>Medication<br>500 mg</th>" in next(out_dir.glob("*.html")).read_text(encoding="utf-8")
        txt = next(out_dir.glob("*.txt")).read_text(encoding="utf-8")
        assert "Medication\n500 mg" in txt
        docx = next(out_dir.glob("*.docx"))
        with zipfile.ZipFile(docx) as archive:
            assert "<w:br/>" in archive.read("word/document.xml").decode("utf-8")
        pdf = pymupdf.open(next(out_dir.glob("*.pdf")))
        try:
            pdf_text = "\n".join(page.get_text() for page in pdf)
            assert "Medication" in pdf_text and "500 mg" in pdf_text
        finally:
            pdf.close()
    finally:
        db.close()


def test_lesson_24_start_and_export_keeps_paragraph_inside_epub_list_item(tmp_path):
    from ebooklib import epub

    settings = _settings(tmp_path)
    body = "Keep this entire sentence in its own bullet."
    chapter = epub.EpubHtml(title="Chapter", file_name="chapter.xhtml", lang="en")
    chapter.content = f"<h1>Chapter</h1><ul><li><p>{body}</p></li></ul>"
    book = epub.EpubBook()
    book.set_identifier("nested-list-fixture")
    book.set_title("Synthetic list")
    book.set_language("en")
    book.add_item(chapter)
    book.add_item(epub.EpubNav())
    book.add_item(epub.EpubNcx())
    book.spine = [chapter]
    source = tmp_path / "list.epub"
    epub.write_epub(str(source), book)
    common = ["--settings", str(settings.path)]

    assert cli.main([*common, "start", str(source), "--yes"]) == cli.EXIT_OK
    db = cli._ledger(settings)
    try:
        job_id = db.jobs()[0]["id"]
    finally:
        db.close()
    assert cli.main([*common, "export", job_id]) == cli.EXIT_OK
    text = next((settings.workspace / "output").glob("*/001.md")).read_text(encoding="utf-8")
    assert text.splitlines().count(f"- [en] {body}") == 1
    assert text.count(body) == 1


def test_lesson_14_table_dose_cells_are_exempt_but_prose_cells_are_checked():
    from translate_any_book.checks import check_block

    block = {"id": "t1", "kind": "table",
             "text": "Aspirin 500 mg | Give a dose every day and record the medication carefully"}
    findings = check_block(block, "Aspirin 500 mg | Give a dose every day and record the medication carefully",
                           src_lang="en", tgt_lang="id")
    untranslated = [f for f in findings if "untranslated" in f["problem"]]
    assert untranslated
    assert "dose" not in untranslated[0]["problem"]


def test_lesson_14_pipeline_repairs_untranslated_table_prose_not_dose_cell(tmp_path, monkeypatch):
    settings = _settings(tmp_path, translation={"target_language": "id"},
                         quality={"reviewers": 1})
    db = Ledger(settings.workspace / "state" / "tab.sqlite3")
    source = tmp_path / "table.txt"
    source.write_text("Aspirin dose and directions.", encoding="utf-8")
    block = Block("t1", 1, "table",
                  "Aspirin 500 mg | The patient should take the medication every day and record each dose in the chart",
                  None)
    doc = Document("Table", str(source), "b" * 64, "txt", [block], [], ["Table"])
    chunks = plan_chunks(doc, 10000)
    jid = db.create_job(doc, chunks, "id", settings.data)
    chunk = db.chunks(jid)[0]
    initial = {block.id: "Aspirin 500 mg | The patient should take the medication every day and record each dose in the chart"}
    db.update_chunk(jid, chunk["id"], translation=initial)
    chunk = db.chunks(jid)[0]
    from translate_any_book.pipeline import Engine
    engine = Engine(settings, db)

    def fake_call(_job_id, _chunk_id, role, prompt, _revision, validate=None):
        if role == "translator":
            return {"translations": [{"id": "t1",
                                      "text": "Aspirin 500 mg | Minum obat sesuai petunjuk setiap hari dan catat dosis"}]}
        return {"reviewed_ids": ["t1"], "issues": []}

    monkeypatch.setattr(engine, "call", fake_call)
    try:
        assert engine.process_chunk(jid, chunk) == "passed"
        findings = db.findings(jid)
        assert any(f["problem"] == "untranslated source-language text remains" for f in findings)
        assert db.chunks(jid)[0]["translation"]["t1"].startswith("Aspirin 500 mg | Minum obat")
    finally:
        db.close()


class _Text:
    def __init__(self, text):
        self.text = text
        self.usage = {}


class _AuditProvider:
    def __init__(self, block_id, semantic_ok=True):
        self.block_id = block_id
        self.semantic_ok = semantic_ok

    def run(self, _model, prompt, _timeout):
        if "<task>language_audit</task>" in prompt:
            return _Text(json.dumps({"issues": [{"id": self.block_id, "severity": "medium", "problem": "awkward phrasing",
                                                 "fix": "make natural"}]}))
        if "<task>audit-repair</task>" in prompt:
            return _Text(json.dumps({"translations": [{"id": self.block_id, "text": "A natural, complete sentence."}]}))
        if "<task>audit-repair-semantic-review</task>" in prompt:
            return _Text(json.dumps({"reviews": [{"id": self.block_id, "equivalent": self.semantic_ok}]}))
        return _Text(json.dumps({}))


@pytest.mark.parametrize("semantic_ok", [True, False])
def test_lesson_22_cli_audit_repairs_only_after_both_guards(tmp_path, monkeypatch, capsys, semantic_ok):
    settings = _settings(tmp_path, quality={"reviewers": 1, "audit_repair_enabled": True},
                         roles={"reviewer_2": {"route": "fake:echo", "fallbacks": []}})
    db = Ledger(settings.workspace / "state" / "tab.sqlite3")
    jid = _job(db, tmp_path, [["A natural complete sentence."]], settings.data)
    monkeypatch.setattr(cli, "_ledger", lambda _s: db)
    from translate_any_book import pipeline
    block_id = db.chunks(jid)[0]["blocks"][1]["id"]
    provider = _AuditProvider(block_id, semantic_ok)
    monkeypatch.setattr(pipeline, "make", lambda *_args, **_kwargs: provider)
    try:
        code = cli.main(["--settings", str(settings.path), "--json", "audit", jid,
                         "--sample", "1", "--repair", "--yes"])
        captured = capsys.readouterr()
        assert captured.out, captured.err
        result = json.loads(captured.out)
        translation = db.chunks(jid)[0]["translation"][block_id]
        if semantic_ok:
            assert code == 0
            assert translation == "A natural, complete sentence."
            assert result["repair"]["accepted"] == [block_id]
            assert result["repair"]["unresolved"] == []
        else:
            assert code == 0
            assert translation == "A natural complete sentence."
            assert result["repair"]["accepted"] == []
            assert result["repair"]["unresolved"]
    finally:
        db.close()


class _PolishProvider:
    def __init__(self, approve=True):
        self.approve = approve
        self.calls = 0

    def run(self, _model, prompt, _timeout):
        self.calls += 1
        match = re.search(r"<<<SOURCE_JSON\n(.*?)\nSOURCE_JSON>>>", prompt, re.S)
        items = json.loads(match.group(1)) if match else []
        if "<task>polish-semantic-review</task>" in prompt:
            return json.dumps({"reviews": [{"id": item["id"], "equivalent": self.approve} for item in items]})
        return json.dumps({"translations": [{"id": item["id"], "text": item["draft"] + " polished"}
                                             for item in items]})


def test_lesson_26_cli_polish_all_covers_short_blocks_and_safe_reruns(tmp_path, monkeypatch, capsys):
    settings = _settings(tmp_path, quality={"reviewers": 1, "polish_all_enabled": True})
    db = Ledger(settings.workspace / "state" / "tab.sqlite3")
    jid = _job(db, tmp_path, [["Short but meaningful."], ["Another short paragraph."]], settings.data)
    monkeypatch.setattr(cli, "_ledger", lambda _s: db)
    provider = _PolishProvider()
    monkeypatch.setattr(cli, "_role_ai", lambda *_args: {"provider": provider, "model": "fake", "timeout": 30})
    try:
        assert cli.main(["--settings", str(settings.path), "--json", "polish", jid, "--all", "--yes"]) == 0
        first = json.loads(capsys.readouterr().out)
        assert first["sampled"] == 2
        assert first["accepted_count"] == 2
        assert first["rejected_count"] == first["unreviewed_count"] == 0
        assert provider.calls == 2
        completion = settings.workspace / "jobs" / jid / "polish-completion.json"
        records = json.loads(completion.read_text(encoding="utf-8"))
        assert {r["status"] for r in records.values()} == {"accepted"}
        assert all(r["source_sha256"] and r["translation_sha256"] for r in records.values())
        assert cli.main(["--settings", str(settings.path), "--json", "polish", jid, "--all", "--yes"]) == 0
        second = json.loads(capsys.readouterr().out)
        assert second["sampled"] == 0
        assert provider.calls == 2
    finally:
        db.close()


def test_lesson_28_export_records_failed_whole_book_polish_in_manifest(tmp_path, monkeypatch, capsys):
    settings = _settings(tmp_path, export={"polish_all": True},
                         quality={"reviewers": 1, "polish_all_enabled": True})
    db = Ledger(settings.workspace / "state" / "tab.sqlite3")
    jid = _job(db, tmp_path, [["A complete translation."], ["Another complete translation."]], settings.data)
    jid2 = _job(db, tmp_path, [["A third translated paragraph."]], settings.data)
    monkeypatch.setattr(cli, "_ledger", lambda _s: db)
    provider = _PolishProvider(approve=False)
    monkeypatch.setattr(cli, "_role_ai", lambda *_args: {"provider": provider, "model": "fake", "timeout": 30})
    from translate_any_book import pipeline

    class FinishedEngine:
        def __init__(self, _settings, ledger, **_kwargs):
            self.db = ledger

        def run(self, job_id, limit=None):
            self.db.set_job_state(job_id, "translated")
            return {"counts": self.db.counts(job_id), "limit_reached": False, "errors": 0, "stop_reason": None}

    monkeypatch.setattr(pipeline, "Engine", FinishedEngine)
    try:
        assert cli.main(["--settings", str(settings.path), "start", jid, "--export", "--yes"]) == 4
        assert cli.main(["--settings", str(settings.path), "start", jid2, "--export", "--yes"]) == 4
        output = capsys.readouterr()
        assert "2 whole-book polish/review call(s)" in output.err
        manifests = [json.loads(p.read_text(encoding="utf-8"))
                     for p in (settings.workspace / "output").glob("*/manifest.json")]
        own = {m["job"]: m for m in manifests}
        assert own[jid]["status"] == own[jid2]["status"] == "enrichment_incomplete"
        assert own[jid]["whole_book_polish"]["rejected_count"] == 2
        assert own[jid2]["whole_book_polish"]["rejected_count"] == 1
        assert provider.calls == 4
        # Rejected proposals never overwrite the existing translation.
        assert db.chunks(jid)[0]["translation"]["c001-b0002"] == "A complete translation."
    finally:
        db.close()


class _SummaryProvider:
    def __init__(self, points):
        self.points = points
        self.calls = 0

    def run(self, _model, _prompt, _timeout):
        self.calls += 1
        return json.dumps({"points": self.points})


def test_lesson_35_summary_opt_in_keeps_full_text_and_reports_provenance(tmp_path, monkeypatch, capsys):
    text = "The complete section remains readable and must not be replaced by a summary. " * 16
    settings = _settings(tmp_path, export={"summary": True})
    db = Ledger(settings.workspace / "state" / "tab.sqlite3")
    jid = _job(db, tmp_path, [[text]], settings.data)
    jid_off = _job(db, tmp_path, [[text + " A distinct final sentence remains in the full section."]], settings.data)
    monkeypatch.setattr(cli, "_ledger", lambda _s: db)
    provider = _SummaryProvider(["Keep the section complete.", "Compare the full guidance.", "Retain every detail."])
    monkeypatch.setattr(cli, "_role_ai", lambda *_args: {"provider": provider, "model": "fake", "timeout": 30})
    try:
        assert cli.main(["--settings", str(settings.path), "export", jid, "--yes"]) == 0
        output = capsys.readouterr()
        assert "summary call(s)" in output.err
        manifest = json.loads(next((settings.workspace / "output").glob("*/manifest.json"))
                              .read_text(encoding="utf-8"))
        chapter = next((settings.workspace / "output").glob("*/001.md")).read_text(encoding="utf-8")
        assert provider.calls == 1
        assert manifest["summaries"]["accepted"] == 1
        provenance = manifest["summaries"]["provenance"][0]
        assert "c001-b0002" in provenance["source_block_ids"]
        assert provenance["translation_hashes"]["c001-b0002"]
        assert text.rstrip() in chapter.replace("**", "").replace("==", "")
        assert "> [!summary] Summary" in chapter
        settings.data["export"]["summary"] = False
        settings.path.write_text(yaml.safe_dump(settings.data, sort_keys=False), encoding="utf-8")
        assert cli.main(["--settings", str(settings.path), "export", jid_off, "--yes"]) == 0
        capsys.readouterr()
        no_summary_manifest = json.loads(next(
            p for p in (settings.workspace / "output").glob("*/manifest.json")
            if json.loads(p.read_text(encoding="utf-8"))["job"] == jid_off
        ).read_text(encoding="utf-8"))
        no_summary_chapter = next(
            p for p in (settings.workspace / "output").glob("*/001.md")
            if "GM synthetic" in p.parent.name and
            json.loads((p.parent / "manifest.json").read_text(encoding="utf-8"))["job"] == jid_off
        ).read_text(encoding="utf-8")
        assert "summaries" not in no_summary_manifest
        assert "> [!summary] Summary" not in no_summary_chapter
        assert "distinct final sentence" in no_summary_chapter
        assert provider.calls == 1
    finally:
        db.close()


def test_lesson_47_tab_export_rejects_stale_absence_claim_after_repair(tmp_path, monkeypatch, capsys):
    settings = _settings(tmp_path, export={"summary": True})
    db = Ledger(settings.workspace / "state" / "tab.sqlite3")
    repaired = "After the continuation repair, the patient receives 5 mg each day. " * 20
    jid = _job(db, tmp_path, [[repaired]], settings.data)
    monkeypatch.setattr(cli, "_ledger", lambda _s: db)
    provider = _SummaryProvider(["No dose was stated.", "Follow the full section.", "Keep all instructions."])
    monkeypatch.setattr(cli, "_role_ai", lambda *_args: {"provider": provider, "model": "fake", "timeout": 30})
    try:
        assert cli.main(["--settings", str(settings.path), "export", jid, "--yes"]) == 4
        capsys.readouterr()
        manifest = json.loads(next((settings.workspace / "output").glob("*/manifest.json"))
                              .read_text(encoding="utf-8"))
        assert manifest["summaries"]["accepted"] == 0
        assert manifest["summaries"]["rejected"]
        assert manifest["summaries"]["failed"][0]["status"] == "rejected_or_failed"
        chapter = next((settings.workspace / "output").glob("*/001.md")).read_text(encoding="utf-8")
        assert repaired.rstrip() in chapter.replace("**", "").replace("==", "")
    finally:
        db.close()
