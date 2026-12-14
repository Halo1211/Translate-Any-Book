"""Regression tests for independent review findings FB 9-18 (see FINDINGS.md / TASK.md)."""
from __future__ import annotations

import http.client
import json
import os
import shutil
import subprocess
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from translate_any_book import cli, config, dashboard, enrich, pipeline, prepare, settings_tools as st, wizard  # noqa: E402
from translate_any_book.extraction import Block, Document  # noqa: E402
from translate_any_book.ledger import Ledger  # noqa: E402
from translate_any_book.watermark import strip_watermarks  # noqa: E402


# ----------------------------------------------------------------------------------------------------- helpers
def _doc(pages):
    blocks = [Block(id=f"c001-b{i:04d}", chapter=1, kind="paragraph", text=text, page=i)
              for i, text in enumerate(pages, 1)]
    return Document(title="t", source_path="x.pdf", source_sha256="0", format="pdf", blocks=blocks,
                    warnings=[], chapters=["c"])


def _settings_file(tmp_path, extra=None):
    data = config.deep_merge(config.DEFAULTS, extra or {})
    path = tmp_path / "settings.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path, config.Settings(data, path)


# ------------------------------------------------------------------------------------------- 9. watermark
def test_fb9_custom_watermark_pattern_with_digits_is_removed():
    # Two pages only: the built-in "Licensed to ..." rule needs >= 3 pages, so only the user's date-specific
    # pattern can remove these lines. Digits used to be normalised to '#', so the pattern never matched.
    pages = ["Real content 1.\nLicensed to Jane on 2024-01-01",
             "Real content 2.\nLicensed to Jane on 2024-02-02"]
    doc, rep = strip_watermarks(_doc(pages), extra_patterns=[r"Licensed to Jane on 2024-01-01"])
    assert rep["lines_removed"] == 2
    assert all("Licensed to Jane" not in b.text for b in doc.blocks)
    assert all(b.text.startswith("Real content") for b in doc.blocks)


def test_fb9_custom_watermark_pattern_with_digit_class_is_removed():
    pages = ["Text one.\nCONFIDENTIAL COPY 4711", "Text two.\nCONFIDENTIAL COPY 0815"]
    _, rep = strip_watermarks(_doc(pages), extra_patterns=[r"CONFIDENTIAL COPY \d+"])
    assert rep["lines_removed"] == 2


# ---------------------------------------------------------------------------------------- 10. reviewers
def test_fb10_invalid_reviewer_counts_are_rejected_before_saving(tmp_path):
    p = tmp_path / "settings.yaml"
    for bad in ("-2", "1.5", "0", "3", "true"):
        problems = st.set_value(p, "quality.reviewers", bad)
        assert problems, bad
        assert not p.exists(), bad


def test_fb10_invalid_reviewer_count_fails_run_validation(tmp_path):
    _, s = _settings_file(tmp_path, {"quality": {"reviewers": -2}})
    errs = config.validate(s, for_run=True)
    assert any("quality.reviewers" in e for e in errs), errs
    # A fractional count used to reach range() and raise TypeError.
    s.data["quality"]["reviewers"] = 1.5
    assert any("quality.reviewers" in e for e in config.validate(s, for_run=True))
    assert s.profile()["reviewers"] == config.PROFILES["balanced"]["reviewers"]


def test_fb10_valid_reviewer_counts_still_accepted(tmp_path):
    p = tmp_path / "settings.yaml"
    for good in ("1", "2", "null"):
        assert st.set_value(p, "quality.reviewers", good) == [], good


# ------------------------------------------------------------------------------------- 11. ambiguous jobs
class _FakeLedger:
    def __init__(self, jobs):
        self._jobs = jobs

    def jobs(self):
        return list(self._jobs)


def _job(job_id, title):
    return {"id": job_id, "title": title}


def test_fb11_ambiguous_prefix_and_title_are_rejected():
    db = _FakeLedger([_job("job-aaa222", "SameTitle"), _job("job-aaa111", "SameTitle"),
                      _job("job-bbb333", "Other Title")])
    with pytest.raises(SystemExit) as exc:
        cli._resolve_job(db, "job-aaa")
    assert "job-aaa111" in str(exc.value) and "job-aaa222" in str(exc.value)
    with pytest.raises(SystemExit) as exc:
        cli._resolve_job(db, "SameTitle")
    assert "job-aaa111" in str(exc.value) and "job-aaa222" in str(exc.value)


def test_fb11_exact_and_unique_references_still_resolve():
    db = _FakeLedger([_job("job-aaa222", "SameTitle"), _job("job-aaa111", "SameTitle"),
                      _job("job-bbb333", "Other Title")])
    assert cli._resolve_job(db, "job-aaa111") == "job-aaa111"
    assert cli._resolve_job(db, "job-bbb") == "job-bbb333"
    assert cli._resolve_job(db, "other title") == "job-bbb333"


# -------------------------------------------------------------------------------------- 12. wizard target
def test_fb12_invalid_target_flag_is_rejected_in_quick_setup(tmp_path, monkeypatch, capsys):
    path = tmp_path / "settings.yaml"
    monkeypatch.setattr(wizard, "scan", lambda: {"suggested_profile": "economy", "cpu_cores": 4,
                                                 "ram_total_gb": 8, "ram_available_gb": 4,
                                                 "disk_free_gb": 10, "gpus": [], "os": "test"})
    monkeypatch.setattr(wizard, "detect_installed",
                        lambda: [{"kind": "ollama", "installed": True, "models": ["llama3.1"]}])
    monkeypatch.setattr(wizard, "_listed_models", lambda pid, entry: ["llama3.1"])
    args = SimpleNamespace(settings=str(path), quick=True, target="not a language", profile=None,
                           non_interactive=False)
    code = wizard._run_interactive(args, quick=True)
    assert code == wizard.EXIT_CONFIG
    assert not path.exists()
    assert "not a language" in capsys.readouterr().err


# ------------------------------------------------------------------------------------------ 13. presets
def test_fb13_presets_keep_reviewer_counts_and_routes_consistent(tmp_path):
    # cheap must not require a second reviewer it never configures
    cheap = tmp_path / "cheap.yaml"
    assert st.apply_preset(cheap, "cheap", []) == []
    cs = config.Settings(config.deep_merge(config.DEFAULTS, yaml.safe_load(cheap.read_text())), cheap)
    cs.data["privacy"]["cloud_document_transfer"] = True
    assert config.validate(cs, for_run=True) == []
    assert cs.profile()["reviewers"] == 1

    # local over a two-reviewer cloud/judge setup must leave a consistent, fully local set
    local = tmp_path / "local.yaml"
    seed = config.deep_merge(config.DEFAULTS, {
        "translation": {"profile": "balanced"},
        "quality": {"reviewers": 2},
        "providers": {"codex": {"kind": "codex", "enabled": True},
                      "opencode": {"kind": "opencode", "enabled": True}},
        "roles": {"translator": {"route": "codex:default", "fallbacks": []},
                  "reviewer_1": {"route": "opencode:free", "fallbacks": []},
                  "reviewer_2": {"route": "opencode:free", "fallbacks": []},
                  "judge": {"route": "codex:default", "fallbacks": []}},
    })
    local.write_text(yaml.safe_dump(seed), encoding="utf-8")
    assert st.apply_preset(local, "local", [{"kind": "ollama", "installed": True,
                                             "models": ["qwen3:8b"]}]) == []
    ls = config.Settings(config.deep_merge(config.DEFAULTS, yaml.safe_load(local.read_text())), local)
    assert config.validate(ls, for_run=True) == []
    assert ls.profile()["reviewers"] == 1
    for role in ("reviewer_2", "judge", "vision", "layout"):
        assert ls.route(role) is None, role

    # quality after an explicit one-reviewer override must really use two reviewers
    quality = tmp_path / "quality.yaml"
    quality.write_text(yaml.safe_dump(config.deep_merge(config.DEFAULTS, {"quality": {"reviewers": 1}})),
                       encoding="utf-8")
    assert st.apply_preset(quality, "quality", []) == []
    qs = config.Settings(config.deep_merge(config.DEFAULTS, yaml.safe_load(quality.read_text())), quality)
    qs.data["privacy"]["cloud_document_transfer"] = True
    assert qs.profile()["reviewers"] == 2
    assert config.validate(qs, for_run=True) == []


# --------------------------------------------------------------------------------------- 14. api_key_env
def test_fb14_api_key_env_can_be_set_and_is_validated(tmp_path):
    p = tmp_path / "settings.yaml"
    assert st.set_value(p, "providers.openrouter.api_key_env", "OPENROUTER_API_KEY") == []
    data = yaml.safe_load(p.read_text(encoding="utf-8"))
    assert data["providers"]["openrouter"]["api_key_env"] == "OPENROUTER_API_KEY"
    before = p.read_text(encoding="utf-8")
    for bad in ("not a name!", "123", "sk-abcdef1234567890"):
        assert st.set_value(p, "providers.openrouter.api_key_env", bad), bad
        assert p.read_text(encoding="utf-8") == before
    # actual secret fields are still refused
    assert st.set_value(p, "providers.openrouter.api_key", "OPENROUTER_API_KEY")
    assert p.read_text(encoding="utf-8") == before


# ------------------------------------------------------------------------------------ 15. start exit code
def _start_job(tmp_path, monkeypatch, result, limit=None):
    s = config.Settings(config.deep_merge(config.DEFAULTS, {
        "translation": {"profile": "economy", "target_language": "id"},
        "providers": {"fake": {"kind": "fake", "enabled": True}},
        "roles": {"translator": {"route": "fake:default", "fallbacks": []},
                  "reviewer_1": {"route": "fake:default", "fallbacks": []}},
    }), tmp_path / "settings.yaml")
    db = Ledger(s.workspace / "state" / "tab.sqlite3")
    doc = SimpleNamespace(title="Book", source_path=str(tmp_path / "b.txt"), source_sha256="sha",
                          format="txt", warnings=[])
    chunks = [{"id": "k1", "chapter": 1, "blocks": [{"id": "b1", "text": "one"}]},
              {"id": "k2", "chapter": 1, "blocks": [{"id": "b2", "text": "two"}]}]
    jid = db.create_job(doc, chunks, "id", {})
    db.update_chunk(jid, "k1", state="passed")
    db.set_job_state(jid, "partial")

    class FakeEngine:
        def __init__(self, settings, ledger, log=None):
            self.db = ledger

        def run(self, job_id, limit=None):
            self.db.set_job_state(job_id, "partial")
            return {"counts": self.db.counts(job_id), "stop_reason": None, "usage": {},
                    **result}

    monkeypatch.setattr(pipeline, "Engine", FakeEngine)
    monkeypatch.setattr(cli, "_settings", lambda args: s)
    args = SimpleNamespace(book=jid, limit=limit, yes=True, export=False, json=False,
                           settings=None, chapters=None)
    try:
        return cli.cmd_start(args)
    finally:
        db.close()


def test_fb15_full_run_with_unfinished_chunks_is_not_success(tmp_path, monkeypatch, capsys):
    code = _start_job(tmp_path, monkeypatch, {"errors": 0, "limit_reached": False})
    assert code == cli.EXIT_PAUSED
    capsys.readouterr()


def test_fb15_clean_limit_run_is_success(tmp_path, monkeypatch, capsys):
    code = _start_job(tmp_path, monkeypatch, {"errors": 0, "limit_reached": True}, limit=1)
    assert code == cli.EXIT_OK
    capsys.readouterr()


def test_fb15_limit_run_with_a_failure_is_not_success(tmp_path, monkeypatch, capsys):
    code = _start_job(tmp_path, monkeypatch, {"errors": 1, "limit_reached": True}, limit=1)
    assert code == cli.EXIT_PAUSED
    capsys.readouterr()


# --------------------------------------------------------------------------------------- 16. coverage
def _coverage_args():
    return SimpleNamespace(job=None, json=False)


def test_fb16_coverage_with_unreadable_source_is_a_gate_failure(tmp_path, monkeypatch, capsys):
    db = SimpleNamespace(jobs=lambda: [{"id": "job-x"}], job=lambda jid: {"source_path": "gone.pdf"})
    monkeypatch.setattr(cli, "_settings", lambda args: SimpleNamespace(workspace=tmp_path))
    monkeypatch.setattr(cli, "_ledger", lambda s: db)
    monkeypatch.setattr(prepare, "load_document", lambda path: SimpleNamespace())
    report = {"source_problem": "FileNotFoundError: gone.pdf", "extraction_coverage_percent": None,
              "source_sentences": 0, "missing_from_extraction": 0, "blocks_total": 1,
              "translation_coverage_percent": 100.0, "untranslated_count": 0,
              "number_mismatch_count": 0}
    monkeypatch.setattr(enrich, "coverage_report", lambda ledger, jid, doc: dict(report))
    assert cli.cmd_coverage(_coverage_args()) == cli.EXIT_GATE
    assert "NOT CHECKED" in capsys.readouterr().out


def test_fb16_clean_coverage_still_succeeds(tmp_path, monkeypatch, capsys):
    db = SimpleNamespace(jobs=lambda: [{"id": "job-x"}], job=lambda jid: {"source_path": "book.pdf"})
    monkeypatch.setattr(cli, "_settings", lambda args: SimpleNamespace(workspace=tmp_path))
    monkeypatch.setattr(cli, "_ledger", lambda s: db)
    monkeypatch.setattr(prepare, "load_document", lambda path: SimpleNamespace())
    report = {"source_problem": None, "extraction_coverage_percent": 100.0,
              "source_sentences": 10, "missing_from_extraction": 0, "blocks_total": 5,
              "translation_coverage_percent": 100.0, "untranslated_count": 0,
              "number_mismatch_count": 0}
    monkeypatch.setattr(enrich, "coverage_report", lambda ledger, jid, doc: dict(report))
    assert cli.cmd_coverage(_coverage_args()) == cli.EXIT_OK
    capsys.readouterr()


# ---------------------------------------------------------------------------------- 17. web dashboard
@pytest.fixture()
def web_server(tmp_path):
    db = Ledger(tmp_path / "l.sqlite3")
    doc = Document("B", str(tmp_path / "b.txt"), "sha", "txt",
                   [Block("b1", 1, "paragraph", "Hi.", None)], [], ["C"])
    jid = db.create_job(doc, [{"id": "k1", "chapter": 1, "blocks": [{"id": "b1", "text": "Hi."}]}],
                        "id", {})
    handler = dashboard._handler_class(db, SimpleNamespace(workspace=tmp_path / "ws"), "TOKEN123",
                                       dashboard._EventTail())
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1], jid, db
    srv.shutdown()
    db.close()


def _call(port, method, path, token=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {"Host": f"127.0.0.1:{port}"}
    if token:
        headers["X-TAB-Token"] = token
    c.request(method, path, headers=headers)
    r = c.getresponse()
    return r.status, r.read()


def test_fb17_web_resume_never_regresses_a_completed_job(web_server):
    port, jid, db = web_server
    db.set_job_state(jid, "translated")
    status, body = _call(port, "POST", f"/api/job/{jid}/resume-request", token="TOKEN123")
    assert status == 409
    assert db.job(jid)["state"] == "translated"
    assert b"translated" in body


def test_fb17_web_resume_points_to_the_real_command(web_server):
    port, jid, db = web_server
    db.set_job_state(jid, "paused")
    status, body = _call(port, "POST", f"/api/job/{jid}/resume-request", token="TOKEN123")
    assert status == 200
    payload = json.loads(body)
    assert payload["state"] == "paused"
    assert f"tab resume {jid}" in payload["resume_command"]
    assert db.job(jid)["state"] == "paused"


# ------------------------------------------------------------------------------------- 18. install.sh
@pytest.mark.skipif(shutil.which("sh") is None, reason="a POSIX shell is needed to run install.sh")
def test_fb18_installer_fails_when_wrapper_cannot_be_created(tmp_path):
    repo = Path(__file__).resolve().parents[1]
    (tmp_path / "install.sh").write_bytes((repo / "install.sh").read_bytes())
    # Pretend the private environment already exists; its python is a no-op so only the wrapper step can fail.
    (tmp_path / ".venv" / "bin").mkdir(parents=True)
    (tmp_path / ".venv" / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
    fake_python = tmp_path / ".venv" / "bin" / "python"
    fake_python.write_text("#!/bin/sh\nexit 0\n", encoding="ascii", newline="\n")
    fake_python.chmod(0o755)
    (tmp_path / "tab").mkdir()          # `cat > ./tab` must fail: a directory is in the way
    env = dict(os.environ)
    env.pop("TAB_SETTINGS", None)
    result = subprocess.run([shutil.which("sh"), "install.sh", "--no-wizard"], cwd=tmp_path,
                            capture_output=True, text=True, timeout=120, env=env)
    assert result.returncode != 0, result.stdout
    assert "Done." not in result.stdout
    assert "./tab" in (result.stdout + result.stderr)
