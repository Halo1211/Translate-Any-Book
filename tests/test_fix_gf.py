import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from translate_any_book import cli, config  # noqa: E402
from translate_any_book.ledger import Ledger  # noqa: E402
from translate_any_book.pipeline import export_job, plan_chunks  # noqa: E402


class Doc:
    def __init__(self, path, blocks, title="GF test"):
        import hashlib
        self.title = title
        self.source_path = str(path)
        self.source_sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
        self.format = "txt"
        self.blocks = blocks
        self.warnings = []
        self.chapters = [1]


def _settings(tmp_path, **overrides):
    data = config.deep_merge(config.DEFAULTS, {
        "workspace": str(tmp_path / "workspace"),
        "translation": {"target_language": "en", "profile": "potato"},
        "providers": {"fake": {"kind": "fake", "enabled": True}},
        "roles": {
            "translator": {"route": "fake:echo", "fallbacks": []},
            "reviewer_1": {"route": "fake:echo", "fallbacks": []},
        },
        **overrides,
    })
    path = tmp_path / "settings.yaml"
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return config.Settings(data, path)


def _job(tmp_path, db, blocks, target="en"):
    source = tmp_path / "book.txt"
    source.write_text("Synthetic source content.", encoding="utf-8")
    doc = Doc(source, blocks)
    settings = config.deep_merge(config.DEFAULTS, {"translation": {"target_language": target}})
    chunks = plan_chunks(doc, 10000)
    job = db.create_job(doc, chunks, target, settings)
    for chunk in chunks:
        db.update_chunk(job, chunk["id"], state="passed",
                        translation={b["id"]: b["text"] for b in chunk["blocks"]})
    return job, source, chunks


class SummaryProvider:
    def __init__(self):
        self.calls = 0

    def run(self, model, prompt, timeout):
        self.calls += 1
        if "Section title: 5 mg Limits" in prompt:
            return json.dumps({"points": ["The limit is 999 mg.", "Follow the stated sequence.",
                                          "Review the complete section."]})
        return json.dumps({"points": ["Follow the stated sequence.", "Keep the guidance in mind.",
                                      "Review the complete section."]})


def test_export_pipeline_adds_summaries_and_emphasis_findings(tmp_path):
    db = Ledger(tmp_path / "tab.sqlite3")
    try:
        long_text = ("Follow the stated sequence and keep the guidance in mind. " * 18)
        job, _, _ = _job(tmp_path, db, [
            {"id": "h1", "chapter": 1, "kind": "heading", "text": "Procedure", "level": 1},
            {"id": "p1", "chapter": 1, "kind": "paragraph", "text": long_text, "level": 0},
            {"id": "h2", "chapter": 1, "kind": "heading", "text": "5 mg Limits", "level": 2},
            {"id": "p2", "chapter": 1, "kind": "paragraph",
             "text": "Take 5 mg daily and follow the instructions carefully. " * 20, "level": 0},
        ])
        provider = SummaryProvider()
        result = export_job(db, job, tmp_path / "output", summary=True, summary_ai=provider, highlight=True)
        chapter = (Path(result["path"]) / "001.md").read_text(encoding="utf-8")
        report = (Path(result["path"]) / "00 - Layout report.md").read_text(encoding="utf-8")
        manifest = json.loads((Path(result["path"]) / "manifest.json").read_text(encoding="utf-8"))
        assert provider.calls == 2
        assert "> [!summary] Summary" in chapter
        assert manifest["summaries"]["accepted"] == 1
        assert manifest["summaries"]["rejected"] == ["5 mg Limits"]
        assert "EMPH-number_not_highlighted" in report
    finally:
        db.close()


def test_cli_plan_reports_book_override_and_polish_is_a_real_command(tmp_path, monkeypatch, capsys):
    settings = _settings(tmp_path)
    book = tmp_path / "plan.txt"
    book.write_text("A simple sentence used only for planning.", encoding="utf-8")
    override = book.with_name(book.name + ".tab.yaml")
    override.write_text("export:\n  summary: true\n", encoding="utf-8")
    settings.path.write_text(yaml.safe_dump(settings.data, sort_keys=False), encoding="utf-8")
    code = cli.main(["--settings", str(settings.path), "--json", "plan", str(book)])
    assert code == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["book_override"] == str(override)

    workspace = settings.workspace
    workspace.mkdir(parents=True, exist_ok=True)
    db = Ledger(workspace / "state" / "tab.sqlite3")
    try:
        long_text = "A sufficiently long translated paragraph. " * 8
        jid, _, chunks = _job(tmp_path, db, [
            {"id": "p1", "chapter": 1, "kind": "paragraph", "text": long_text, "level": 0},
        ])
        # The job is loaded from the CLI's configured ledger; its source remains a local synthetic file.
        assert db.job(jid)

        class FakePolisher:
            def run(self, model, prompt, timeout):
                import re
                payload = json.loads(re.search(r"<<<SOURCE_JSON\n(.*?)\nSOURCE_JSON>>>", prompt, re.S).group(1))
                if "<task>polish-semantic-review</task>" in prompt:
                    return json.dumps({"reviews": [{"id": item["id"], "equivalent": True} for item in payload]})
                return json.dumps({"translations": [
                    {"id": item["id"], "text": item["draft"] + " naturally"} for item in payload
                ]})

        monkeypatch.setattr(cli, "_ledger", lambda _s: db)
        monkeypatch.setattr(cli, "_role_ai", lambda _s, _role: {"provider": FakePolisher(), "model": "fake",
                                                                  "timeout": 10})
        from translate_any_book import enrich
        monkeypatch.setattr(enrich.checks, "check_block", lambda *a, **k: [])
        code = cli.main(["--settings", str(settings.path), "--json", "polish", jid, "--sample", "1"])
        assert code == 0
        result = json.loads(capsys.readouterr().out)
        assert result["sampled"] == 1
        assert result["polished"] == [{"id": "p1", "page": None}]
        assert "naturally" in db.chunks(jid)[0]["translation"]["p1"]
    finally:
        db.close()


def test_cli_start_and_export_apply_book_overrides(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    book = tmp_path / "per-book.txt"
    book.write_text("A sentence with enough words to make a small translated book.", encoding="utf-8")
    book.with_name(book.name + ".tab.yaml").write_text(
        "translation:\n  target_language: ja\nexport:\n  summary: true\n", encoding="utf-8")
    db = Ledger(settings.workspace / "state" / "tab.sqlite3")
    captured = {}

    class EngineSpy:
        def __init__(self, effective_settings, ledger, **kwargs):
            captured["target"] = effective_settings.data["translation"]["target_language"]
            self.db = ledger

        def run(self, jid, limit=None):
            self.db.set_job_state(jid, "translated")
            return {"counts": {"passed": 1}}

    monkeypatch.setattr(cli, "_ledger", lambda _s: db)
    from translate_any_book import pipeline
    monkeypatch.setattr(pipeline, "Engine", EngineSpy)
    try:
        code = cli.main(["--settings", str(settings.path), "start", str(book), "--yes"])
        assert code == 0
        assert captured["target"] == "ja"
        job_id = db.jobs()[0]["id"]

        exported = {}

        def export_spy(_db, jid, _out, *args, **kwargs):
            exported.update(kwargs)
            return {"path": "synthetic-output", "status": "reviewed", "manifest": {}}

        monkeypatch.setattr(pipeline, "export_job", export_spy)
        code = cli.main(["--settings", str(settings.path), "--json", "export", job_id])
        assert code == 0
        assert exported["summary"] is True
        assert exported["summary_ai"] is not None
    finally:
        db.close()
