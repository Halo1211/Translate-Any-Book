"""Regressions for task FA: findings 1-8 and 41-43 of FINDINGS.md (independent senior review).

Each test is written against the code as it was before the fix, so it fails on that code and passes after
the smallest correct change.  No network, no real AI: only the fake provider and injected stubs.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
from contextlib import contextmanager
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from translate_any_book import cli, config, pipeline  # noqa: E402
from translate_any_book.extraction import Block, Document  # noqa: E402
from translate_any_book.ledger import Ledger  # noqa: E402
from translate_any_book.pipeline import Engine, export_job, plan_chunks  # noqa: E402
from translate_any_book.providers import CliProvider, FakeProvider, ProviderError, Result  # noqa: E402


# ---------------------------------------------------------------------------------------------- helpers

def payload(prompt: str) -> list[dict]:
    m = re.search(r"<<<SOURCE_JSON\n(.*?)\nSOURCE_JSON>>>", prompt, re.S)
    return json.loads(m.group(1)) if m else []


def engine_settings(tmp_path, *, retry_limit=0, max_repairs=2, roles=None, reviewers=1):
    role_data = {
        "translator": {"route": "fake:echo", "fallbacks": []},
        "reviewer_1": {"route": "fake:echo", "fallbacks": []},
        "reviewer_2": {"route": None, "fallbacks": []},
        "judge": {"route": None, "fallbacks": []},
    }
    for role, extra in (roles or {}).items():
        role_data[role] = {**role_data[role], **extra}
    data = {
        "workspace": str(tmp_path / "ws"),
        "translation": {"target_language": "id", "mode": "natural", "profile": "potato"},
        "providers": {"fake": {"kind": "fake", "enabled": True}, "fake2": {"kind": "fake", "enabled": True}},
        "roles": role_data,
        "quality": {"reviewers": reviewers, "review_mode": "all"},
        "orchestration": {"max_workers": 1, "timeout_seconds": 5, "retry_limit": retry_limit,
                          "max_repair_iterations": max_repairs, "lease_seconds": 60},
        "budget": {"max_ai_calls_per_book": None},
    }
    return config.load(overrides=data)


def make_job(db, settings, blocks, max_chars=10_000):
    doc = Document("Tiny Book", "book.txt", "a" * 64, "txt", blocks, [],
                   sorted({b.chapter for b in blocks}) or ["One"])
    chunks = plan_chunks(doc, max_chars)
    job_id = db.create_job(doc, chunks, settings.data["translation"]["target_language"], settings.data)
    return job_id, chunks


def job_with(db, tmp_path, blocks, translations, *, name="book.txt", fmt="txt", max_chars=10_000, states=None):
    """A job whose translations are written directly (export tests, no engine and no AI)."""
    path = tmp_path / name
    if not path.exists():
        path.write_bytes(b"%PDF-1.4 dummy" if fmt == "pdf" else b"x")
    doc = Document("Book", str(path), "sha-" + name, fmt, blocks, [],
                   sorted({b.chapter for b in blocks}) or ["One"])
    chunks = plan_chunks(doc, max_chars)
    jid = db.create_job(doc, chunks, "id", {})
    for i, c in enumerate(chunks):
        tr = {b["id"]: translations[b["id"]] for b in c["blocks"] if b["id"] in translations}
        db.update_chunk(jid, c["id"], translation=tr, state=(states or {}).get(i, "passed"))
    return jid, chunks


@pytest.fixture(autouse=True)
def fast_retry(monkeypatch):
    monkeypatch.setenv("TAB_FAST_RETRY", "1")


@pytest.fixture
def db(tmp_path):
    ledger = Ledger(tmp_path / "tab.sqlite3")
    yield ledger
    ledger.close()


CLI_SETTINGS = """schema_version: 1
workspace: ./ws
translation: {{target_language: {lang}, mode: natural, profile: economy}}
providers:
  fake: {{kind: fake, enabled: true}}
roles:
  translator: {{route: "fake:echo"}}
  reviewer_1: {{route: "fake:echo"}}
  reviewer_2: {{route: null}}
  judge: {{route: null}}
quality: {{reviewers: 1, review_mode: all}}
"""


def write_cli_settings(tmp_path, lang="id"):
    (tmp_path / "s.yaml").write_text(CLI_SETTINGS.format(lang=lang), encoding="utf-8")


def run_tab(tmp_path, *argv):
    return cli.main(["--settings", str(tmp_path / "s.yaml"), "--no-banner", *argv])


def test_auto_translates_exports_and_checks_the_same_job(tmp_path, capsys):
    write_cli_settings(tmp_path)
    book = tmp_path / "sample.txt"
    book.write_text("This synthetic document contains a complete sentence for checking translation coverage.",
                    encoding="utf-8")

    assert run_tab(tmp_path, "--json", "auto", str(book), "--yes") == cli.EXIT_OK
    output = capsys.readouterr()
    result = json.loads(output.out)
    assert "planned chunk" in output.err
    assert result["coverage_passed"] is True
    assert result["coverage"]["translation_coverage_percent"] == 100
    assert (Path(result["export"]["path"]) / "manifest.json").is_file()


def test_auto_shows_how_to_open_the_result_after_export(tmp_path, capsys):
    write_cli_settings(tmp_path)
    book = tmp_path / "sample.txt"
    book.write_text("This synthetic document contains a complete sentence for checking translation coverage.",
                    encoding="utf-8")

    assert run_tab(tmp_path, "auto", str(book), "--yes") == cli.EXIT_OK
    output = capsys.readouterr().out
    assert output.count("Exported to ") == 1
    assert "Export with:" not in output
    job_id = output.split("tab open --job ")[1].strip()
    assert run_tab(tmp_path, "open", "--job", job_id, "--print-only") == cli.EXIT_OK
    assert "Opening " in capsys.readouterr().out


@pytest.mark.parametrize(("name", "code", "text"), [
    ("English", "en", "The garden is ready for the spring flowers."),
    ("Español", "es", "El pingüino miró las flores amarillas y después volvió al jardín."),
    ("日本語", "ja", "庭に咲いた花を見ながら、静かに朝を迎えました。"),
])
def test_target_language_survives_cli_markdown_and_pdf(tmp_path, capsys, name, code, text):
    import pymupdf

    write_cli_settings(tmp_path, lang=name)
    path = tmp_path / "s.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["export"] = {"directory": "results", "formats": ["markdown", "pdf", "html"]}
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    book = tmp_path / "sample.txt"
    book.write_text(text, encoding="utf-8")

    assert config.load(path).data["translation"]["target_language"] == code
    assert run_tab(tmp_path, "--json", "auto", str(book), "--yes") == cli.EXIT_OK
    export = json.loads(capsys.readouterr().out)["export"]
    folder = Path(export["path"])
    assert folder.parent == tmp_path / "results"
    formats = folder / "formats"
    assert text in next(formats.glob("*.md")).read_text(encoding="utf-8")
    assert f'lang="{code}"' in next(formats.glob("*.html")).read_text(encoding="utf-8")
    with pymupdf.open(next(formats.glob("*.pdf"))) as pdf:
        flags = pymupdf.TEXTFLAGS_TEXT & ~pymupdf.TEXT_PRESERVE_LIGATURES
        assert text in " ".join(page.get_text(flags=flags) for page in pdf)


def test_auto_requires_confirmation_before_starting_an_unattended_run(tmp_path, monkeypatch, capsys):
    write_cli_settings(tmp_path)
    book = tmp_path / "sample.txt"
    book.write_text("This synthetic document contains enough words to create a translation chunk.",
                    encoding="utf-8")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)

    assert run_tab(tmp_path, "auto", str(book)) == cli.EXIT_PAUSED
    assert "Add --yes" in capsys.readouterr().err
    assert not (tmp_path / "ws" / "jobs").exists()


# ------------------------------------------------------------------------------------ 1 (critical)
class ScriptedReviewer(FakeProvider):
    """The first review reports both blocks; every later review is clean. Always answers reviewed_ids."""

    def __init__(self, pid, cfg, bad=("b1", "b2")):
        super().__init__(pid, cfg)
        self.bad, self.reviews = list(bad), 0

    def run(self, model, prompt, timeout, images=None):
        if "<task>review</task>" in prompt:
            self.reviews += 1
            items = payload(prompt)
            issues = ([{"id": i, "severity": "high", "problem": "problem here", "fix": "fix it"}
                       for i in self.bad] if self.reviews == 1 else [])
            return Result(json.dumps({"reviewed_ids": [it["id"] for it in items], "issues": issues}), {})
        return super().run(model, prompt, timeout, images)


class BlockJudge(FakeProvider):
    """Verdict per block id, so one finding is repaired while another needs a human."""

    def __init__(self, pid, cfg, verdicts):
        super().__init__(pid, cfg)
        self.verdicts = verdicts

    def run(self, model, prompt, timeout, images=None):
        if "<task>judge</task>" in prompt:
            return Result(json.dumps({"decisions": [
                {"id": it["id"], "verdict": self.verdicts.get(it["block"], "repair"), "rationale": "scripted"}
                for it in payload(prompt)]}), {})
        return super().run(model, prompt, timeout, images)


def test_finding_1_human_finding_blocks_the_chunk_after_repairing_another(tmp_path, db):
    settings = engine_settings(tmp_path, roles={"judge": {"route": "fake2:judge"}})
    job_id, _ = make_job(db, settings, [Block("b1", 1, "paragraph", "First simple sentence.", None),
                                        Block("b2", 1, "paragraph", "Second simple sentence.", None)])
    reviewer = ScriptedReviewer("fake", {})
    judge = BlockJudge("fake2", {}, {"b1": "repair", "b2": "human"})

    Engine(settings, db, {"fake": reviewer, "fake2": judge}).run(job_id)

    statuses = {f["block_id"]: f["status"] for f in db.findings(job_id)}
    assert statuses == {"b1": "repaired", "b2": "human"}
    assert db.chunks(job_id)[0]["state"] == "blocked"
    assert db.job(job_id)["state"] == "needs_human"
    with pytest.raises(RuntimeError, match="book gate failed"):
        export_job(db, job_id, tmp_path / "out")


# ----------------------------------------------------------------------------------------- 2 (high)
def test_finding_2_resume_rejects_a_changed_target_language(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    write_cli_settings(tmp_path, "id")
    book = tmp_path / "book.txt"
    book.write_text("Chapter 1. Water\n\nBoil the water well.\n\nChapter 2. Food\n\nStore the food dry.\n",
                    encoding="utf-8")
    assert run_tab(tmp_path, "start", str(book), "--yes", "--limit", "1") == cli.EXIT_OK
    ledger = Ledger(tmp_path / "ws" / "state" / "tab.sqlite3")
    try:
        job_id = ledger.jobs()[0]["id"]
        assert ledger.job(job_id)["state"] == "partial"
        before = {c["id"]: c["translation"] for c in ledger.chunks(job_id)}

        write_cli_settings(tmp_path, "es")
        capsys.readouterr()
        assert run_tab(tmp_path, "resume", job_id) == cli.EXIT_CONFIG
        assert "mix two languages" in capsys.readouterr().err
        assert {c["id"]: c["translation"] for c in ledger.chunks(job_id)} == before
        assert not any("[es]" in (v or "") for c in ledger.chunks(job_id)
                       for v in (c["translation"] or {}).values())

        write_cli_settings(tmp_path, "id")
        assert run_tab(tmp_path, "resume", job_id) == cli.EXIT_OK
        assert ledger.job(job_id)["state"] == "translated"
        assert all(v.startswith("[id]") for c in ledger.chunks(job_id)
                   for v in (c["translation"] or {}).values())
    finally:
        ledger.close()


# ----------------------------------------------------------------------------------------- 3 (high)
def test_finding_3_nonzero_cli_exit_is_never_a_success(monkeypatch):
    monkeypatch.setattr("translate_any_book.providers.resolve_exe", lambda name, override=None: ["fake-cli"])
    monkeypatch.setattr("translate_any_book.providers.subprocess.run",
                        lambda argv, **kw: subprocess.CompletedProcess(argv, 7, '{"translations": []}',
                                                                       "fatal provider error"))
    with pytest.raises(ProviderError) as e:
        CliProvider("p", {"kind": "codex"}).run("m", "prompt", 5)
    assert "fatal provider error" in str(e.value)


def test_finding_3_output_file_of_a_failed_process_is_not_accepted(monkeypatch):
    monkeypatch.setattr("translate_any_book.providers.resolve_exe", lambda name, override=None: ["fake-cli"])

    def failed(argv, **kw):
        out = Path(argv[argv.index("-o") + 1])
        out.write_text('{"translations": [{"id": "b1", "text": "partial"}]}', encoding="utf-8")
        return subprocess.CompletedProcess(argv, 9, "", "quota exhausted")

    monkeypatch.setattr("translate_any_book.providers.subprocess.run", failed)
    with pytest.raises(ProviderError) as e:
        CliProvider("p", {"kind": "codex"}).run("m", "prompt", 5)
    assert e.value.kind == "quota"


def test_opencode_reports_content_filter_without_including_partial_output(monkeypatch):
    monkeypatch.setattr("translate_any_book.providers.resolve_exe", lambda *_args, **_kwargs: ["fake-cli"])
    events = "\n".join(json.dumps(event) for event in [
        {"type": "text", "part": {"text": "partial output"}},
        {"type": "step_finish", "part": {"reason": "content-filter"}},
    ])
    monkeypatch.setattr("translate_any_book.providers.subprocess.run",
                        lambda argv, **kw: subprocess.CompletedProcess(argv, 1, events, ""))
    with pytest.raises(ProviderError) as error:
        CliProvider("p", {"kind": "opencode"}).run("provider/model", "synthetic input", 5)
    assert error.value.kind == "content_filter"
    assert "partial output" not in str(error.value)


# ----------------------------------------------------------------------------------------- 4 (high)
class NoCoverageReviewer(FakeProvider):
    def run(self, model, prompt, timeout, images=None):
        if "<task>review</task>" in prompt:
            return Result(json.dumps({"issues": []}), {})
        return super().run(model, prompt, timeout, images)


class PartialCoverageReviewer(FakeProvider):
    def run(self, model, prompt, timeout, images=None):
        if "<task>review</task>" in prompt:
            items = payload(prompt)
            return Result(json.dumps({"reviewed_ids": [items[0]["id"]], "issues": []}), {})
        return super().run(model, prompt, timeout, images)


@pytest.mark.parametrize("provider_cls", [NoCoverageReviewer, PartialCoverageReviewer])
def test_finding_4_review_must_cover_every_selected_id(tmp_path, db, provider_cls):
    settings = engine_settings(tmp_path)
    job_id, _ = make_job(db, settings, [Block("b1", 1, "paragraph", "First sentence.", None),
                                        Block("b2", 1, "paragraph", "Second sentence.", None)])

    Engine(settings, db, {"fake": provider_cls("fake", {})}).run(job_id)

    assert db.chunks(job_id)[0]["state"] != "passed"
    assert db.job(job_id)["state"] != "translated"
    assert db.q("SELECT COUNT(*) n FROM review_cache")[0]["n"] == 0


class CoverageAfterRetry(FakeProvider):
    def __init__(self, pid, cfg):
        super().__init__(pid, cfg)
        self.reviews = 0

    def run(self, model, prompt, timeout, images=None):
        if "<task>review</task>" in prompt:
            self.reviews += 1
            items = payload(prompt)
            if self.reviews == 1:
                return Result(json.dumps({"issues": []}), {})
            return Result(json.dumps({"reviewed_ids": [it["id"] for it in items], "issues": []}), {})
        return super().run(model, prompt, timeout, images)


def test_finding_4_incomplete_review_is_retried_inside_the_call(tmp_path, db):
    settings = engine_settings(tmp_path, retry_limit=1)
    job_id, _ = make_job(db, settings, [Block("b1", 1, "paragraph", "A simple source sentence.", None)])

    Engine(settings, db, {"fake": CoverageAfterRetry("fake", {})}).run(job_id)

    assert db.chunks(job_id)[0]["state"] == "passed"
    reviews = [t for t in db.tasks(job_id) if t["role"] == "reviewer_1"]
    assert len(reviews) == 2
    assert any("bad_output" in (t["error"] or "") for t in reviews)


def test_finding_4_an_incomplete_cached_review_is_not_trusted(tmp_path, db, monkeypatch):
    settings = engine_settings(tmp_path)
    job_id, _ = make_job(db, settings, [Block("b1", 1, "paragraph", "A simple source sentence.", None)])
    monkeypatch.setattr(db, "get_review_cache", lambda key: {"issues": []})

    Engine(settings, db, {"fake": FakeProvider("fake", {})}).run(job_id)

    assert db.chunks(job_id)[0]["state"] == "passed"
    assert [t for t in db.tasks(job_id) if t["role"] == "reviewer_1"]   # the reviewer was really asked


# ---------------------------------------------------------------------------------------- 5 (medium)
class NullTranslations(FakeProvider):
    def __init__(self, pid, cfg, null_calls=1):
        super().__init__(pid, cfg)
        self.null_calls, self.translate_calls = null_calls, 0

    def run(self, model, prompt, timeout, images=None):
        if "<task>translate</task>" in prompt:
            self.translate_calls += 1
            if self.translate_calls <= self.null_calls:
                return Result('{"translations": null}', {})
        return super().run(model, prompt, timeout, images)


def test_finding_5_null_translations_are_retried_as_bad_output(tmp_path, db):
    settings = engine_settings(tmp_path, retry_limit=1)
    job_id, _ = make_job(db, settings, [Block("b1", 1, "paragraph", "A simple source sentence.", None)])

    Engine(settings, db, {"fake": NullTranslations("fake", {})}).run(job_id)

    assert db.job(job_id)["state"] == "translated"
    tasks = [t for t in db.tasks(job_id) if t["role"] == "translator"]
    assert len(tasks) == 2
    assert any("bad_output" in (t["error"] or "") for t in tasks)


def test_finding_5_null_translations_never_crash_the_scheduler(tmp_path, db):
    settings = engine_settings(tmp_path, retry_limit=0)
    job_id, _ = make_job(db, settings, [Block("b1", 1, "paragraph", "A simple source sentence.", None)])

    Engine(settings, db, {"fake": NullTranslations("fake", {}, null_calls=99)}).run(job_id)

    assert db.chunks(job_id)[0]["state"] == "pending"
    assert db.job(job_id)["state"] == "partial"
    assert all(t["state"] != "completed" for t in db.tasks(job_id) if t["role"] == "translator")


# ---------------------------------------------------------------------------------------- 6 (medium)
def test_finding_6_concurrent_first_start_creates_one_job(tmp_path, monkeypatch):
    path = tmp_path / "tab.sqlite3"
    doc = Document("Book", "book.txt", "sha-race", "txt",
                   [Block("b1", 1, "paragraph", "Same source text.", None)], [], ["One"])
    chunks = plan_chunks(doc, 10_000)
    barrier = threading.Barrier(2)
    real_tx = Ledger.tx

    @contextmanager
    def gated_tx(self):
        barrier.wait(timeout=30)          # both processes finished their lookup before either inserts
        with real_tx(self) as conn:
            yield conn

    monkeypatch.setattr(Ledger, "tx", gated_tx)
    created, errors = [], []

    def work(ledger):
        try:
            created.append(ledger.create_job(doc, chunks, "id", {}))
        except BaseException as e:  # noqa: BLE001 - reported by the assertion below
            errors.append(e)

    ledgers = [Ledger(path), Ledger(path)]
    threads = [threading.Thread(target=work, args=(led,)) for led in ledgers]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    try:
        assert not errors
        assert len(created) == 2 and created[0] == created[1]
        assert len(ledgers[0].jobs()) == 1
        assert len(ledgers[0].chunks(created[0])) == 1
    finally:
        for led in ledgers:
            led.close()


# ---------------------------------------------------------------------------------------- 7 (medium)
OCR_SETTINGS = """schema_version: 1
workspace: ./ws
translation: {target_language: id, mode: natural, profile: potato}
providers:
  fake: {kind: fake, enabled: true}
roles:
  translator: {route: "fake:echo"}
  reviewer_1: {route: "fake:echo"}
  reviewer_2: {route: null}
  judge: {route: null}
quality: {reviewers: 1, review_mode: all}
extraction:
  strip_watermarks: false
  repair_text: false
  repair_pdf_reading_order: false
  ocr: {enabled: true, engine: ollama, endpoint: "http://127.0.0.1:11434", model: "vision", dpi: 72}
"""


@pytest.fixture
def fake_ocr(monkeypatch):
    calls = []

    def fake_ocr_pages(path, pages, **kw):
        calls.append(list(pages))
        return {p: {"text": f"Read text of page {p}.", "confidence": None, "junk": False, "error": None}
                for p in pages}

    monkeypatch.setattr("translate_any_book.ocr.ocr_pages", fake_ocr_pages)
    return calls


def _ocr_book(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "s.yaml").write_text(OCR_SETTINGS, encoding="utf-8")
    book = tmp_path / "scan.pdf"
    book.write_bytes(b"%PDF-1.4 placeholder")
    return book


def test_finding_7_plan_never_ocrs_and_start_asks_before_ocr(tmp_path, monkeypatch, capsys, fake_ocr):
    book = _ocr_book(tmp_path, monkeypatch)

    def fake_extract(path):
        return Document("Scanned Book", str(path), "sha-ocr", "pdf",
                        [Block("c001-b0001", 1, "paragraph", "First page text.", 1),
                         Block("c001-b0002", 1, "paragraph", "Page three text.", 3),
                         Block("c002-b0001", 2, "paragraph", "Page four text.", 4),
                         Block("c002-b0002", 2, "paragraph", "Page six text.", 6)],
                        ["page 2: no text layer (OCR needed)", "page 5: no text layer (OCR needed)"],
                        ["One", "Two"])
    monkeypatch.setattr("translate_any_book.prepare.extract", fake_extract)

    assert run_tab(tmp_path, "plan", str(book)) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert fake_ocr == []                                    # planning promised no AI calls
    assert "need OCR" in out

    assert run_tab(tmp_path, "start", str(book)) == cli.EXIT_PAUSED
    assert fake_ocr == []                                    # no OCR before the user confirms

    assert run_tab(tmp_path, "start", str(book), "--chapters", "1", "--yes") == cli.EXIT_OK
    assert fake_ocr == [[2]]                                 # only the scanned page of chapter 1
    ledger = Ledger(tmp_path / "ws" / "state" / "tab.sqlite3")
    try:
        jid = ledger.jobs()[0]["id"]
        blocks = [b for c in ledger.chunks(jid) for b in c["blocks"]]
        assert "Read text of page 2." in [b["text"] for b in blocks]
        assert all(b.get("page") != 5 for b in blocks)
    finally:
        ledger.close()

    # starting the same book again reuses the scanned pages already read (never hours of OCR twice)
    assert run_tab(tmp_path, "start", str(book), "--chapters", "1", "--yes") == cli.EXIT_OK
    assert fake_ocr == [[2]]


def test_finding_7_a_fully_scanned_book_is_read_once_after_confirmation(tmp_path, monkeypatch, capsys, fake_ocr):
    book = _ocr_book(tmp_path, monkeypatch)

    def fake_extract(path):
        return Document("Scanned Book", str(path), "sha-scan", "pdf", [],
                        ["page 2: no text layer (OCR needed)"], [])
    monkeypatch.setattr("translate_any_book.prepare.extract", fake_extract)

    assert run_tab(tmp_path, "plan", str(book)) == cli.EXIT_OK
    assert fake_ocr == []
    assert "scanned" in capsys.readouterr().out.lower()

    assert run_tab(tmp_path, "start", str(book)) == cli.EXIT_PAUSED
    assert fake_ocr == []

    assert run_tab(tmp_path, "start", str(book), "--yes") == cli.EXIT_OK
    assert fake_ocr == [[2]]


# ---------------------------------------------------------------------------------------- 8 (medium)
@pytest.mark.parametrize("mixed", [False, True])
@pytest.mark.parametrize("ready", [False, True])
def test_auto_requires_complete_ocr_before_creating_a_job(tmp_path, monkeypatch, capsys, mixed, ready):
    import pymupdf

    monkeypatch.chdir(tmp_path)
    write_cli_settings(tmp_path)
    settings_path = tmp_path / "s.yaml"
    settings = yaml.safe_load(settings_path.read_text(encoding="utf-8"))
    settings["extraction"] = {"ocr": {"enabled": True, "engine": "rapidocr"}}
    settings_path.write_text(yaml.safe_dump(settings), encoding="utf-8")
    book = tmp_path / "sample.pdf"
    with pymupdf.open() as pdf, pymupdf.open() as source:
        source_page = source.new_page()
        source_page.insert_text((72, 100), "This sentence is visible only in the scanned image.")
        scan = source_page.get_pixmap()
        pdf.new_page().insert_image(source_page.rect, pixmap=scan)
        if mixed:
            pdf.new_page().insert_text((72, 100), "This sentence comes from the searchable text layer.")
            pdf.new_page().insert_image(source_page.rect, pixmap=scan)
        pdf.save(book)

    calls = []

    def read_pages(_path, pages, cfg):
        calls.extend(pages)
        assert cfg["require_selected_engine"]
        results = {1: {"text": "This sentence is visible only in the scanned image."}} if ready else {}
        warnings = [] if ready else ["RapidOCR needs its local models, dictionary and ONNX Runtime"]
        return results, {"engine": "rapidocr", "warnings": warnings}

    monkeypatch.setattr("translate_any_book.ocr_engines.run_ocr", read_pages)
    assert run_tab(tmp_path, "auto", str(book), "--yes") == (
        cli.EXIT_CONFIG if mixed or not ready else cli.EXIT_OK
    )
    assert calls == ([1, 3] if mixed else [1])
    errors = capsys.readouterr().err
    ledger = Ledger(tmp_path / "ws" / "state" / "tab.sqlite3")
    try:
        jobs = ledger.jobs()
        if mixed or not ready:
            assert jobs == [] and "No job was started" in errors
        else:
            assert len(jobs) == 1
    finally:
        ledger.close()


def test_finding_8_failed_final_rename_restores_the_previous_export(tmp_path, db, monkeypatch):
    settings = engine_settings(tmp_path)
    job_id, _ = make_job(db, settings, [Block("b1", 1, "paragraph", "A simple source sentence.", None)])
    Engine(settings, db).run(job_id)
    first = export_job(db, job_id, tmp_path / "out", layout_fix=False, highlight=False)
    final = Path(first["path"])
    before = (final / "manifest.json").read_text(encoding="utf-8")

    real_replace = pipeline.os.replace

    def failing(src, dst, *a, **k):
        if Path(dst) == final and Path(src).name.startswith(".staging-"):
            raise OSError("the folder is locked by another program")
        return real_replace(src, dst, *a, **k)

    monkeypatch.setattr(pipeline.os, "replace", failing)
    with pytest.raises(OSError):
        export_job(db, job_id, tmp_path / "out", layout_fix=False, highlight=False)

    assert final.is_dir()                                    # the visible export never disappears
    assert (final / "manifest.json").read_text(encoding="utf-8") == before
    assert not [p for p in final.parent.iterdir() if p.name.startswith(".previous-")]


def test_finding_8_failed_backup_rename_leaves_the_export_in_place(tmp_path, db, monkeypatch):
    settings = engine_settings(tmp_path)
    job_id, _ = make_job(db, settings, [Block("b1", 1, "paragraph", "A simple source sentence.", None)])
    Engine(settings, db).run(job_id)
    first = export_job(db, job_id, tmp_path / "out", layout_fix=False, highlight=False)
    final = Path(first["path"])

    real_replace = pipeline.os.replace

    def failing(src, dst, *a, **k):
        if Path(dst).name.startswith(".previous-"):
            raise OSError("cannot move the old export aside")
        return real_replace(src, dst, *a, **k)

    monkeypatch.setattr(pipeline.os, "replace", failing)
    with pytest.raises(OSError):
        export_job(db, job_id, tmp_path / "out", layout_fix=False, highlight=False)
    assert (final / "manifest.json").is_file()


# ----------------------------------------------------------------------------------------- 41 (high)
@pytest.fixture
def fake_assets(monkeypatch):
    """Place a given asset list instead of reading figures out of a real PDF."""
    import translate_any_book.assets as assets_mod
    import translate_any_book.crop_team as crop_mod
    import translate_any_book.figure_repair as fig_mod
    state: dict = {"assets": []}
    monkeypatch.setattr(assets_mod, "extract_assets", lambda src, doc, dest: list(state["assets"]))
    monkeypatch.setattr(fig_mod, "repair_assets", lambda src, doc, assets, dest: (assets, {}))
    monkeypatch.setattr(crop_mod, "run_crop_team",
                        lambda src, assets, dest, ai=None: {"checked": len(assets), "counts": {},
                                                            "applied": {}, "ai_error": None})
    return state


CAPTION_ASSET = {"id": "fig1", "file": "fig1.png", "anchor_block_id": "b1",
                 "caption_block_id": "b2", "chapter": 1, "page": 1}


def test_finding_41_caption_survives_when_the_caption_is_in_another_chunk(tmp_path, db, fake_assets):
    jid, chunks = job_with(db, tmp_path, [Block("b1", 1, "paragraph", "See the figure.", None, 1),
                                          Block("b2", 1, "caption", "Fig. 1 Original caption.", None, 1)],
                           {"b1": "ID See the figure.", "b2": "ID Fig. 1 Original caption."},
                           name="book.pdf", fmt="pdf", max_chars=5)
    assert len(chunks) == 2                                  # anchor and caption are in different chunks
    fake_assets["assets"] = [dict(CAPTION_ASSET)]
    written = export_job(db, jid, tmp_path / "out", formats=["markdown"], document=object(),
                         layout_fix=False, highlight=False)
    out = Path(written["path"])
    obsidian = (out / "001.md").read_text(encoding="utf-8")
    assert "ID Fig. 1 Original caption." in obsidian
    markdown = next(p for p in (out / "formats").rglob("*.md") if "ID Fig." in p.read_text(encoding="utf-8"))
    assert "ID Fig. 1 Original caption." in markdown.read_text(encoding="utf-8")


def test_finding_41_untranslated_caption_falls_back_to_the_original(tmp_path, db, fake_assets):
    jid, _ = job_with(db, tmp_path, [Block("b1", 1, "paragraph", "See the figure.", None, 1),
                                     Block("b2", 1, "caption", "Fig. 1 Original caption.", None, 1)],
                      {"b1": "ID See the figure."}, name="book.pdf", fmt="pdf", max_chars=5,
                      states={1: "translated"})
    fake_assets["assets"] = [dict(CAPTION_ASSET)]
    written = export_job(db, jid, tmp_path / "out", allow_unverified=True, formats=["markdown"],
                         document=object(), layout_fix=False, highlight=False)
    text = (Path(written["path"]) / "001.md").read_text(encoding="utf-8")
    assert "[UNTRANSLATED] Fig. 1 Original caption." in text


def test_finding_41_replacement_caption_keeps_its_source_for_bilingual(tmp_path, db, fake_assets):
    jid, _ = job_with(db, tmp_path, [Block("b1", 1, "paragraph", "See the figure.", None, 1),
                                     Block("b2", 1, "caption", "Fig. 1 Original caption.", None, 1)],
                      {"b1": "ID See the figure.", "b2": "ID Fig. 1 Original caption."},
                      name="book.pdf", fmt="pdf")
    fake_assets["assets"] = [dict(CAPTION_ASSET)]
    written = export_job(db, jid, tmp_path / "out", formats=["markdown"], bilingual=True,
                         document=object(), layout_fix=False, highlight=False)
    out = Path(written["path"])
    markdown = next(p for p in (out / "formats").rglob("*.md") if "ID Fig." in p.read_text(encoding="utf-8"))
    text = markdown.read_text(encoding="utf-8")
    assert "ID Fig. 1 Original caption." in text
    assert "Fig. 1 Original caption." in text.split("ID Fig. 1 Original caption.")[1]  # original kept


# ---------------------------------------------------------------------------------------- 42 (medium)
def test_finding_42_obsidian_export_keeps_the_original_when_bilingual(tmp_path, db, fake_assets):
    jid, _ = job_with(db, tmp_path, [Block("b1", 1, "paragraph", "ORIGINAL-ENGLISH.", None, 1),
                                     Block("b2", 1, "caption", "ORIGINAL-CAPTION.", None, 1)],
                      {"b1": "TERJEMAHAN-1.", "b2": "TERJEMAHAN-CAPTION."},
                      name="book.pdf", fmt="pdf")
    fake_assets["assets"] = [{"id": "fig1", "file": "fig1.png", "anchor_block_id": "b1",
                              "caption_block_id": "b2", "chapter": 1, "page": 1}]
    written = export_job(db, jid, tmp_path / "out", bilingual=True, document=object(),
                         layout_fix=False, highlight=False)
    note = (Path(written["path"]) / "001.md").read_text(encoding="utf-8")
    assert "TERJEMAHAN-1." in note and "ORIGINAL-ENGLISH." in note
    assert "TERJEMAHAN-CAPTION." in note and "ORIGINAL-CAPTION." in note

    plain = export_job(db, jid, tmp_path / "plain", bilingual=False, document=object(),
                       layout_fix=False, highlight=False)
    plain_note = (Path(plain["path"]) / "001.md").read_text(encoding="utf-8")
    assert "TERJEMAHAN-1." in plain_note and "ORIGINAL-ENGLISH." not in plain_note


# ---------------------------------------------------------------------------------------- 43 (medium)
def test_obsidian_keeps_a_figure_anchored_to_another_figures_caption(tmp_path, db, fake_assets):
    blocks = [Block("b1", 1, "paragraph", "See both diagrams.", None, 1),
              Block("b2", 1, "caption", "Figure 1. First diagram.", None, 1),
              Block("b3", 1, "caption", "Figure 2. Second diagram.", None, 1)]
    jid, _ = job_with(db, tmp_path, blocks, {b.id: b.text for b in blocks}, name="book.pdf", fmt="pdf")
    fake_assets["assets"] = [
        {"id": "fig1", "file": "fig1.png", "anchor_block_id": "b1", "caption_block_id": "b2",
         "chapter": 1, "page": 1},
        {"id": "fig2", "file": "fig2.png", "anchor_block_id": "b2", "caption_block_id": "b3",
         "chapter": 1, "page": 1},
    ]
    written = export_job(db, jid, tmp_path / "out", document=object(), layout_fix=False, highlight=False)
    note = (Path(written["path"]) / "001.md").read_text(encoding="utf-8")
    assert note.index("![[assets/fig1.png]]") < note.index("![[assets/fig2.png]]")
    assert note.count("Figure 2. Second diagram.") == 1


def test_finding_43_obsidian_code_block_uses_the_translation(tmp_path, db):
    jid, _ = job_with(db, tmp_path, [Block("b1", 1, "code", "ORIGINAL-CODE", None, 1)],
                      {"b1": "KODE-TERJEMAHAN"})
    written = export_job(db, jid, tmp_path / "out", layout_fix=False, highlight=False)
    note = (Path(written["path"]) / "001.md").read_text(encoding="utf-8")
    assert "```\nKODE-TERJEMAHAN\n```" in note
    assert "ORIGINAL-CODE" not in note

    both = export_job(db, jid, tmp_path / "both", bilingual=True, layout_fix=False, highlight=False)
    both_note = (Path(both["path"]) / "001.md").read_text(encoding="utf-8")
    assert "KODE-TERJEMAHAN" in both_note and "ORIGINAL-CODE" in both_note


# ---------------------------------------------------------------------------------------- export text guard
def _guard_job(tmp_path, db):
    settings = engine_settings(tmp_path)
    job_id, _ = make_job(db, settings, [Block("b1", 1, "paragraph", "Abses otak akibat infeksi berat.", None)])
    Engine(settings, db).run(job_id)
    return job_id


def test_text_guard_restores_a_note_that_a_polishing_step_shortened(tmp_path, db, monkeypatch):
    job_id = _guard_job(tmp_path, db)

    def bad_layout(vault, ai=None):            # a buggy (or future) layout step that deletes words
        for note in Path(vault).glob("[0-9][0-9][0-9]*.md"):
            note.write_text(note.read_text(encoding="utf-8").replace("infeksi", ""), encoding="utf-8")
        return {"totals": {}}
    monkeypatch.setattr("translate_any_book.layout_team.run_layout_team", bad_layout)
    res = export_job(db, job_id, tmp_path / "out", layout_fix=True, highlight=False)
    notes = list(Path(res["path"]).glob("[0-9][0-9][0-9]*.md"))
    assert notes and all("infeksi" in n.read_text(encoding="utf-8") for n in notes)
    assert res["manifest"]["text_guard"]["restored_notes"]
    assert res["manifest"]["text_guard"]["missing_words"] == 0


def test_text_guard_counts_translated_words_missing_from_the_notes(tmp_path, db, monkeypatch):
    job_id = _guard_job(tmp_path, db)
    real = pipeline.atomic_write_text

    def lossy_write(path, text):               # the note writer itself drops a word
        if re.match(r"\d{3}", Path(path).name):
            text = text.replace("berat", "")
        return real(path, text)
    monkeypatch.setattr(pipeline, "atomic_write_text", lossy_write)
    res = export_job(db, job_id, tmp_path / "out", layout_fix=False, highlight=False)
    guard = res["manifest"]["text_guard"]
    assert guard["missing_words"] >= 1 and "berat" in guard["missing_examples"]


# ---------------------------------------------------------------------------------------- omissions reach the reviewer
def test_possible_omission_is_reviewed_even_in_economy_modes():
    src = "Boil the water. Let it cool. Store it covered."
    assert pipeline._fewer_sentences(src, "Rebus airnya. Simpan tertutup.")          # one sentence missing
    assert not pipeline._fewer_sentences(src, "Rebus airnya. Dinginkan. Simpan tertutup.")
    assert not pipeline._fewer_sentences(src, None)


def test_reviewer_prompt_checks_every_sentence():
    from translate_any_book import prompts
    text = prompts.review([{"id": "b1", "source": "A. B.", "draft": "A."}], "id", False)
    assert "sentence by sentence" in text and "omission" in text
