"""Regressions from the comprehensive bug pass of 2026-12-14 (input x output matrix with the fake provider)."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from translate_any_book import cli  # noqa: E402

SETTINGS = """schema_version: 1
workspace: ./ws
translation: {target_language: id, mode: natural, profile: economy}
providers:
  fake: {kind: fake, enabled: true}
roles:
  translator: {route: "fake:default"}
  reviewer_1: {route: "fake:default"}
  reviewer_2: {route: null}
  judge: {route: null}
export: {formats: [obsidian, docx, html, txt], split: book}
"""
TEXT = "Chapter 1. Water\n\nBoil the water for one minute before you drink it.\n"


@pytest.fixture()
def tab(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TAB_NO_BANNER", "1")
    (tmp_path / "s.yaml").write_text(SETTINGS, encoding="utf-8")

    def run(*argv):
        return cli.main(["--settings", str(tmp_path / "s.yaml"), "--no-banner", *argv])
    return run


def _docx(path: Path, paragraphs):
    import zipfile
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/'
                   'package/2006/content-types"><Default Extension="xml" ContentType="application/xml"/></Types>')
        z.writestr("word/document.xml", '<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/'
                   f'wordprocessingml/2006/main"><w:body>{body}</w:body></w:document>')


@pytest.mark.parametrize("name,content", [
    ("b.txt", TEXT),
    ("b.md", "# Chapter 1. Water\n\nBoil the **water** for [one](x) minute before you drink it.\n"),
    ("b.html", "<html><body><h1>Chapter 1. Water</h1><p>Boil the water for one minute before you drink it.</p>"
               "</body></html>"),
    ("b.docx", None),
])
def test_coverage_reads_every_input_format(tab, tmp_path, name, content, capsys):
    """coverage crashed (BadZipFile) for txt/md/html and reported a fake '0.0% of 0' for docx."""
    book = tmp_path / name
    if content is None:
        _docx(book, ["Chapter 1. Water", "Boil the water for one minute before you drink it."])
    else:
        book.write_text(content, encoding="utf-8")
    assert tab("start", str(book), "--yes") in (0, 3)
    capsys.readouterr()
    tab("coverage")
    outp = capsys.readouterr().out
    assert "Extraction: 100.0%" in outp, outp


def test_coverage_when_original_was_moved(tab, tmp_path, capsys):
    book = tmp_path / "b.txt"
    book.write_text(TEXT, encoding="utf-8")
    tab("start", str(book), "--yes")
    book.unlink()
    capsys.readouterr()
    tab("coverage")
    assert "NOT CHECKED" in capsys.readouterr().out


@pytest.mark.parametrize("name,data,msg", [
    ("broken.pdf", b"%PDF-1.4 garbage", "looks damaged"),
    ("empty.txt", b"", "No text found"),
])
def test_unreadable_books_give_a_clear_message(tab, tmp_path, name, data, msg):
    (tmp_path / name).write_bytes(data)
    with pytest.raises(SystemExit) as e:
        tab("plan", str(tmp_path / name))
    assert msg in str(e.value)


def test_missing_book_file(tab, tmp_path):
    with pytest.raises(SystemExit) as e:
        tab("plan", str(tmp_path / "nope.pdf"))
    assert "not found" in str(e.value)


def test_two_books_with_the_same_title_do_not_overwrite_each_other(tab, tmp_path):
    for i, folder in enumerate(("a", "b")):
        (tmp_path / folder).mkdir()
        book = tmp_path / folder / "guide.txt"
        book.write_text(TEXT + f"\nNote number {i}.\n", encoding="utf-8")
        tab("start", str(book), "--yes")
        tab("export", "--allow-unverified")
    outs = sorted(p for p in (tmp_path / "ws" / "output").iterdir() if not p.name.startswith("."))
    assert len(outs) == 2
    jobs = {json.loads((p / "manifest.json").read_text(encoding="utf-8"))["job"] for p in outs}
    assert len(jobs) == 2


def test_reexport_keeps_one_previous_version(tab, tmp_path):
    book = tmp_path / "g.txt"
    book.write_text(TEXT, encoding="utf-8")
    tab("start", str(book), "--yes")
    for _ in range(3):
        tab("export", "--allow-unverified")
    names = [p.name for p in (tmp_path / "ws" / "output").iterdir()]
    assert sum(not n.startswith(".") for n in names) == 1
    assert sum(n.startswith(".previous-") for n in names) <= 1
    assert not any(n.startswith(".staging-") for n in names)


def test_unexpected_error_is_a_short_message(tab, monkeypatch, capsys):
    monkeypatch.delenv("TAB_DEBUG", raising=False)
    monkeypatch.setattr(cli, "cmd_status", lambda args: 1 / 0)
    parser = cli.build_parser
    def patched():
        p = parser()
        for a in p._subparsers._group_actions[0].choices.values():
            if a.prog.endswith(" status"):
                a.set_defaults(fn=lambda args: 1 / 0)
        return p
    monkeypatch.setattr(cli, "build_parser", patched)
    assert tab("status") == cli.EXIT_ERR
    err = capsys.readouterr().err
    assert "Unexpected error" in err and "Traceback" not in err


def test_plain_text_chapters_are_detected(tmp_path):
    from translate_any_book.extraction import extract
    p = tmp_path / "b.txt"
    p.write_text("Chapter 1. Water\n\nBoil water.\nSee chapter 2 for food.\n\nCHAPTER 2\n\nStore food.\n\n"
                 "Bab 3 Catatan\n\nIni catatan.\n", encoding="utf-8")
    doc = extract(p)
    assert len(doc.chapters) == 3
    assert any("See chapter 2 for food." in b.text for b in doc.blocks)   # a sentence is not a heading


def test_book_text_is_never_an_argument_to_a_cmd_script(monkeypatch, tmp_path):
    """Windows cmd.exe re-parses .cmd/.bat arguments: '&' in book text would run a command."""
    import os
    from translate_any_book import providers
    if os.name != "nt":
        pytest.skip("Windows only")
    shim = tmp_path / "hermes.cmd"
    shim.write_text("@echo off\r\necho should-not-run\r\n")
    monkeypatch.setattr(providers, "resolve_exe", lambda name, override=None: [str(shim)])
    prov = providers.make("hermes", {"kind": "hermes", "enabled": True})
    with pytest.raises(providers.ProviderError) as e:
        prov.run("default", "translate this: a & calc.exe", timeout=5)
    assert ".cmd" in str(e.value)


def test_book_text_cannot_inject_html_into_exports(tmp_path):
    import zipfile
    from translate_any_book import exporters
    evil = '<script>alert(1)</script><img src=x onerror=alert(2)> & "q"'
    book = {"title": evil, "target_language": "id", "status": "reviewed",
            "chapters": [{"number": 1, "title": evil,
                          "blocks": [{"id": "b1", "kind": "paragraph", "text": evil, "source": evil}]}]}
    paths = exporters.export(book, tmp_path, ["html", "epub"], split="book", bilingual=True)
    for p in paths:
        texts = [p.read_text(encoding="utf-8")] if p.suffix == ".html" else \
            [zipfile.ZipFile(p).read(n).decode("utf-8") for n in zipfile.ZipFile(p).namelist() if n.endswith("html")]
        for t in texts:
            assert "<script>alert" not in t and "<img src=x" not in t, p.name


def test_dead_process_lock_is_taken_over(tmp_path):
    """Regression: after a crash/forced close, `tab resume` was refused for 15 minutes ('already running')."""
    import os
    import socket
    import subprocess
    from translate_any_book.ledger import Ledger, owner_is_gone, pid_alive
    assert pid_alive(os.getpid())
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    assert not pid_alive(dead.pid)
    host = socket.gethostname()
    assert owner_is_gone(f"tab-{host}-{dead.pid}-abc123")
    assert not owner_is_gone(f"tab-{host}-{os.getpid()}-abc123")       # alive: keep the lock
    assert not owner_is_gone(f"tab-other-computer-{dead.pid}-abc123")   # cannot see other computers' processes
    db = Ledger(tmp_path / "l.sqlite3")
    from translate_any_book.extraction import Block, Document
    doc = Document("B", "b.txt", "s", "txt", [Block("b1", 1, "paragraph", "Hi.", None)], [], ["C"])
    jid = db.create_job(doc, [{"id": "k1", "chapter": 1, "blocks": [{"id": "b1", "text": "Hi."}]}], "id", {})
    assert db.acquire_lease(jid, f"tab-{host}-{dead.pid}-abc123", 900)
    assert db.acquire_lease(jid, f"tab-{host}-{os.getpid()}-def456", 900)     # crashed owner: take over
    assert not db.acquire_lease(jid, f"tab-{host}-{os.getpid()}-zzz999", 900)  # live owner: refused


@pytest.mark.parametrize("key,value", [
    ("privacy.cloud_document_transfer", "maybe"),     # a string would have counted as YES
    ("privacy.telemetry", "yes please"),
    ("budget.max_ai_calls_per_book", "-5"),
    ("budget.max_ai_calls_per_book", "banyak"),
    ("orchestration.timeout_seconds", "0"),
    ("export.bilingual", "kadang"),
])
def test_wrong_setting_values_are_refused(tab, key, value, tmp_path):
    before = (tmp_path / "s.yaml").read_text(encoding="utf-8")
    assert tab("config", "set", key, value) == cli.EXIT_CONFIG
    assert (tmp_path / "s.yaml").read_text(encoding="utf-8") == before


def test_setting_values_people_type_naturally(tab, tmp_path):
    import yaml
    assert tab("config", "set", "export.formats", "obsidian") == 0
    assert tab("config", "set", "translation.target_language", "Indonesian") == 0
    d = yaml.safe_load((tmp_path / "s.yaml").read_text(encoding="utf-8"))
    assert d["export"]["formats"] == ["obsidian"]
    assert d["translation"]["target_language"] == "id"
    assert tab("config", "set", "export.formats", "docx, pdf") == 0
    assert yaml.safe_load((tmp_path / "s.yaml").read_text(encoding="utf-8"))["export"]["formats"] == ["docx", "pdf"]


def test_online_vision_and_layout_roles_need_cloud_permission(tmp_path):
    from translate_any_book import config
    data = config.deep_merge(config.DEFAULTS, {
        "translation": {"target_language": "id", "profile": "economy"},
        "providers": {"fake": {"kind": "fake", "enabled": True}, "codex": {"kind": "codex", "enabled": True}},
        "roles": {"translator": {"route": "fake:default"}, "reviewer_1": {"route": "fake:default"},
                  "vision": {"route": "codex:default"}, "layout": {"route": "codex:default"}}})
    errs = config.validate(config.Settings(data, None), for_run=True)
    assert any("'vision'" in e for e in errs) and any("'layout'" in e for e in errs)
    s = config.Settings(data, None)
    assert cli._role_ai(s, "vision") is None            # export skips it instead of sending pictures online
    data["privacy"]["cloud_document_transfer"] = True
    assert cli._role_ai(config.Settings(data, None), "vision") is not None


@pytest.mark.parametrize("spec", ["3-1", "abc", "0", "2-x", ","])
def test_wrong_chapter_selection_never_means_whole_book(tab, tmp_path, spec):
    book = tmp_path / "b.txt"
    book.write_text(TEXT, encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        tab("plan", str(book), "--chapters", spec)
    assert e.value.code not in (0, None)


@pytest.mark.parametrize("limit", ["0", "-2", "x"])
def test_limit_must_be_positive(tab, tmp_path, limit):
    book = tmp_path / "b.txt"
    book.write_text(TEXT, encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        tab("start", str(book), "--limit", limit, "--yes")
    assert e.value.code == 2
    assert not (tmp_path / "ws" / "state").exists()       # nothing was started


def test_missing_settings_file_is_an_error(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["--settings", str(tmp_path / "typo.yaml"), "--no-banner", "status"]) == cli.EXIT_CONFIG
    assert "does not exist" in capsys.readouterr().err


def test_global_options_work_after_the_command(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "s.yaml").write_text(SETTINGS, encoding="utf-8")
    assert cli.main(["status", "--settings", str(tmp_path / "s.yaml"), "--no-banner", "--json"]) == 0
    json.loads(capsys.readouterr().out)
    assert cli._hoist_global_options(["config", "set", "a.b", "--", "--json"]) == ["config", "set", "a.b", "--", "--json"]


def test_book_by_name_from_the_books_folder(tab, tmp_path, capsys):
    """Non-technical users put the book in TAB's 'books' folder and type only its name."""
    (tmp_path / "books").mkdir()
    (tmp_path / "books" / "My Book.txt").write_text(TEXT, encoding="utf-8")
    assert tab("plan", "My Book.txt") == 0
    assert tab("start", "My Book.txt", "--yes") in (0, 3)
    capsys.readouterr()
    with pytest.raises(SystemExit) as e:
        tab("start", "Missing.pdf", "--yes")
    assert "books" in str(e.value)                    # tells where to put it


def test_tab_open_shows_the_result_folder(tab, tmp_path, capsys):
    book = tmp_path / "g.txt"
    book.write_text(TEXT, encoding="utf-8")
    assert tab("open", "--print-only") == cli.EXIT_ERR              # nothing exported yet: clear message
    tab("start", str(book), "--yes")
    tab("export", "--allow-unverified")
    capsys.readouterr()
    assert tab("open", "--print-only") == 0
    opened = capsys.readouterr().out.split("Opening ", 1)[1].strip()
    assert Path(opened).is_dir() and (Path(opened) / "manifest.json").is_file()
    assert tab("open", "books", "--print-only") == 0
    assert (tmp_path / "books").is_dir()
