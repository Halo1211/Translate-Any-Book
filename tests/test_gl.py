import json
import hashlib
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from translate_any_book import cli, config
from translate_any_book.extraction import Block, Document
from translate_any_book.ledger import Ledger
from translate_any_book.pipeline import Engine, plan_chunks
from translate_any_book.providers import FakeProvider, ProviderError, Result


def _settings(path: Path, **overrides):
    data = config.deep_merge(config.DEFAULTS, {
        "workspace": "./workspace",
        "translation": {"target_language": "id", "profile": "potato"},
        "providers": {"fake": {"kind": "fake", "enabled": True}},
        "roles": {
            "translator": {"route": "fake:echo"},
            "reviewer_1": {"route": "fake:echo"},
        },
        "quality": {"reviewers": 1},
        "budget": {"confirm_before_start": False},
        "export": {"figures": False, "layout_fix": False, "highlight": False},
    })
    data = config.deep_merge(data, overrides)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return data


def _doc(title, source, text):
    return Document(
        title, str(source), hashlib.sha256(f"{title}\0{text}".encode()).hexdigest(), "txt",
        [Block(f"{title}-b1", 1, "paragraph", text, 1)], [], [title],
    )


def test_persistent_retry_through_engine_renews_lease_and_recovers(tmp_path, monkeypatch):
    path = tmp_path / "settings.yaml"
    data = _settings(path, orchestration={"retry_limit": 0, "retry_window_seconds": 30})
    settings = config.load(path)
    source = tmp_path / "book.txt"
    doc = _doc("Book", source, "Nilai pengukuran adalah 12 unit dan hasilnya dicatat.")
    db = Ledger(tmp_path / "ledger.sqlite3")
    job = db.create_job(doc, plan_chunks(doc, 3000), "id", data)

    class Flaky(FakeProvider):
        failures = 0

        def run(self, model, prompt, timeout, images=None):
            if "<task>translate</task>" in prompt and self.failures < 2:
                self.failures += 1
                raise ProviderError("network", "temporary connection failure")
            return super().run(model, prompt, timeout, images)

    provider = Flaky("fake", data["providers"]["fake"])
    renewals = []
    real_renew = db.renew_lease

    def renew(*args):
        renewals.append(args)
        return real_renew(*args)

    monkeypatch.setattr(db, "renew_lease", renew)
    monkeypatch.setattr("translate_any_book.pipeline.time.sleep", lambda _seconds: None)

    result = Engine(settings, db, providers={"fake": provider}).run(job)

    assert result["counts"] == {"passed": 1}
    translator_tasks = [task for task in db.tasks(job) if task["role"] == "translator"]
    assert len(translator_tasks) == 3
    assert sum(task["state"] == "failed" for task in translator_tasks) == 2
    assert len(renewals) >= 5  # heartbeat during the backoff, not only before model calls
    db.close()


def test_corpus_run_cli_discovers_skips_audits_exports_and_merges(tmp_path, monkeypatch, capsys):
    settings_path = tmp_path / "settings.yaml"
    _settings(
        settings_path,
        corpus={
            "enabled": True, "max_workers": 2, "reference_patterns": [r"refs\.txt$"], "auto_merge": True,
        },
        merge={"semantic_enabled": True},
    )
    root = tmp_path / "books"
    group = root / "cardiology"
    group.mkdir(parents=True)
    (group / "one.txt").write_text(
        "This book explains careful clinical reading and records useful observations for later review.", encoding="utf-8")
    (group / "two.txt").write_text(
        "This guide describes a different clinical approach and preserves important observations for later review.",
        encoding="utf-8")
    (group / "refs.txt").write_text("References only; this book is not translated.", encoding="utf-8")

    class SemanticProvider:
        calls = []

        def run(self, model, prompt, timeout, images=None):
            self.calls.append(prompt)
            if "TOPIC_MAP" in prompt:
                listing = json.loads(prompt.rsplit("\n", 1)[-1])
                ids = [section["id"] for section in listing]
                answer = {"topics": [{"title": "Clinical reading", "ids": ids}]}
            else:
                answer = {"md": "A concise synthesis of the shared clinical topic."}
            return Result(json.dumps(answer))

    semantic = SemanticProvider()
    monkeypatch.setattr(cli, "_role_ai", lambda _settings, _role: {
        "provider": semantic, "model": "fake", "provider_id": "fake", "timeout": 10,
    })
    monkeypatch.setenv("TAB_NO_BANNER", "1")
    code = cli.main(["--settings", str(settings_path), "--json", "corpus-run", str(root)])
    output = capsys.readouterr().out

    assert code == cli.EXIT_OK, output
    report = json.loads(output)
    assert report["discovered"] == 2
    assert report["failed"] == 0
    assert len(report["skipped"]) == 1
    assert report["skipped"][0]["path"].endswith("refs.txt")
    assert report["merges"][0]["status"] == "complete"
    assert any("TOPIC_MAP" in prompt for prompt in semantic.calls)
    assert any("TOPIC_SYNTHESIS" in prompt for prompt in semantic.calls)
    merged_note = tmp_path / "workspace" / "output" / "merged" / "cardiology" / "01 - Clinical reading.md"
    text = merged_note.read_text(encoding="utf-8")
    assert "A concise synthesis" in text
    assert "careful clinical reading" in text
    assert "different clinical approach" in text
    assert "refs.txt" not in text


def test_merge_cli_semantic_mode_keeps_all_source_blocks(tmp_path, monkeypatch, capsys):
    settings_path = tmp_path / "settings.yaml"
    data = _settings(settings_path, merge={"semantic_enabled": True})
    db = Ledger(tmp_path / "workspace" / "state" / "tab.sqlite3")
    ids = []
    for title, body in (
        ("Book A", "Use 10 mg carefully and always record the patient's response."),
        ("Book B", "Use 10 mg carefully and never exceed the prescribed amount."),
    ):
        source = tmp_path / f"{title}.txt"
        doc = _doc(title, source, body)
        chunks = plan_chunks(doc, 3000)
        job = db.create_job(doc, chunks, "id", data)
        for chunk in chunks:
            db.update_chunk(job, chunk["id"], state="passed",
                            translation={block["id"]: f"Terjemahan: {block['text']}" for block in chunk["blocks"]})
        ids.append(job)
    db.close()

    class SemanticProvider:
        calls = []

        def run(self, model, prompt, timeout, images=None):
            self.calls.append(prompt)
            if "TOPIC_MAP" in prompt:
                listing = json.loads(prompt.rsplit("\n", 1)[-1])
                return Result(json.dumps({"topics": [{"title": "Dose safety",
                                                      "ids": [section["id"] for section in listing]}]}))
            return Result(json.dumps({"md": "The shared dose is 10 mg."}))

    semantic = SemanticProvider()
    monkeypatch.setattr(cli, "_role_ai", lambda _settings, _role: {
        "provider": semantic, "model": "fake", "provider_id": "fake", "timeout": 10,
    })
    out_dir = tmp_path / "merged-output"
    code = cli.main([
        "--settings", str(settings_path), "--json", "merge", *ids, "--title", "Dose guide",
        "--format", "markdown", "--out", str(out_dir),
    ])
    output = capsys.readouterr().out

    assert code == cli.EXIT_OK, output
    report = json.loads(output)["merge_report"]
    assert report["mode"] == "semantic"
    assert report["assigned_sections"] == report["source_sections"] == 2
    assert report["source_blocks_preserved"] == 2
    assert report["warning_blocks_preserved"] == 2
    note = next(out_dir.glob("*.md")).read_text(encoding="utf-8")
    assert "Use 10 mg carefully and always record" in note
    assert "Use 10 mg carefully and never exceed" in note
    assert "The shared dose is 10 mg" in note
    assert re.search(r"\[Book A\]|\[Book B\]", note)
    calls = len(semantic.calls)
    assert cli.main([
        "--settings", str(settings_path), "--json", "merge", *ids, "--title", "Dose guide",
        "--format", "markdown", "--out", str(out_dir),
    ]) == cli.EXIT_OK
    capsys.readouterr()
    assert len(semantic.calls) == calls
