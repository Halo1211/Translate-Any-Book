"""Book analysis by the lead AI (approved before use) and learning from corrected terms."""
from __future__ import annotations

import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_fix_FA import db, engine_settings, make_job, run_tab, write_cli_settings  # noqa: E402,F401
from translate_any_book import book_profile as bp, prompts  # noqa: E402
from translate_any_book.extraction import Block  # noqa: E402
from translate_any_book.pipeline import Engine  # noqa: E402

SHA = "a" * 64


def test_only_an_approved_analysis_is_used(tmp_path):
    ws = tmp_path / "ws"
    bp.save_profile(ws, SHA, {"status": "proposed", "field": "Medicine", "style": ["Formal"],
                              "glossary": {"heart": "jantung"}, "keep_terms": ["ECG"]})
    g = bp.guidance(ws, SHA, "id", {}, [])
    assert g["enforced"] == {} and g["notes"] == [] and g["keep_terms"] == []
    bp.approve_profile(ws, SHA)
    g = bp.guidance(ws, SHA, "id", {"heart": "hati"}, ["BP"])
    assert g["enforced"]["heart"] == "hati"                 # the user's own glossary always wins
    assert g["keep_terms"] == ["BP", "ECG"] and "Formal" in g["notes"]


def test_unconfirmed_lessons_guide_but_are_not_enforced_until_confirmed(tmp_path):
    ws = tmp_path / "ws"
    assert bp.record_lesson(ws, SHA, "brain", "otak", chunk="k00001")
    g = bp.guidance(ws, SHA, "id", {}, [])
    assert g["prompt"] == {"brain": "otak"} and g["enforced"] == {}
    bp.confirm_lesson(ws, SHA, "id", "brain")
    other_book = bp.guidance(ws, "b" * 64, "id", {}, [])          # carried to the next book, same language
    assert other_book["enforced"] == {"brain": "otak"}
    assert bp.guidance(ws, "b" * 64, "ja", {}, [])["enforced"] == {}   # not to another language
    assert bp.forget_lesson(ws, SHA, "id", "brain")
    assert bp.guidance(ws, "b" * 64, "id", {}, [])["enforced"] == {}


def test_a_repaired_term_becomes_a_lesson_for_the_next_pieces(tmp_path, db):
    settings = engine_settings(tmp_path)
    settings.data["providers"]["fake"].update(
        {"fail_ids": ["b1"], "fail_once": True, "term_issue": {"source": "brain", "target": "otak"}})
    job_id, _ = make_job(db, settings, [Block("b1", 1, "paragraph", "Abses otak akibat infeksi.", None)])
    Engine(settings, db).run(job_id)
    assert db.chunks(job_id)[0]["state"] == "passed"
    lessons = bp.load_lessons(settings.workspace, SHA)
    assert lessons["brain"]["target"] == "otak" and not lessons["brain"]["confirmed"]
    # the next translation request of this book carries the lesson
    g = Engine(settings, db)._guide(job_id)
    text = prompts.translate([{"id": "x", "source": "brain"}], "id", "natural", g["keep_terms"], g["prompt"],
                             notes=g["notes"])
    assert "brain => otak" in text


def test_reviewer_is_asked_for_term_corrections():
    text = prompts.review([{"id": "b1", "source": "a", "draft": "b"}], "id", False)
    assert '"term":{"source"' in text


def test_analyze_command_proposes_then_approves(tmp_path, capsys):
    write_cli_settings(tmp_path)
    book = tmp_path / "book.txt"
    book.write_text("Chapter 1\n\nBoil the water before you drink it. The WHO advises this.\n", encoding="utf-8")
    assert run_tab(tmp_path, "plan", str(book)) == 0
    assert "tab analyze" in capsys.readouterr().out
    assert run_tab(tmp_path, "analyze", str(book)) == 0
    out = capsys.readouterr().out
    assert "water -> air" in out and "--approve" in out
    files = list((tmp_path / "ws" / "books").glob("*/profile.yaml"))
    assert len(files) == 1 and yaml.safe_load(files[0].read_text(encoding="utf-8"))["status"] == "proposed"
    assert run_tab(tmp_path, "analyze", str(book), "--approve") == 0
    assert yaml.safe_load(files[0].read_text(encoding="utf-8"))["status"] == "approved"
    assert run_tab(tmp_path, "plan", str(book)) == 0
    assert "approved" in capsys.readouterr().out


def test_analyze_uses_book_override_target_language(tmp_path):
    write_cli_settings(tmp_path)
    book = tmp_path / "book.txt"
    book.write_text("Read the complete instructions before starting.", encoding="utf-8")
    book.with_name("book.txt.tab.yaml").write_text(
        "translation:\n  target_language: ja\n", encoding="utf-8")

    assert run_tab(tmp_path, "analyze", str(book)) == 0
    profile_path, = (tmp_path / "ws" / "books").glob("*/profile.yaml")
    profile = yaml.safe_load(profile_path.read_text(encoding="utf-8"))
    assert profile["target_language"] == "ja"


def test_analyze_refuses_to_call_a_disabled_provider(tmp_path, capsys):
    (tmp_path / "s.yaml").write_text(
        "workspace: ./ws\nproviders: {fake: {kind: fake, enabled: false}}\n"
        "roles: {translator: {route: 'fake:echo'}}\n", encoding="utf-8")
    book = tmp_path / "book.txt"
    book.write_text("Read the complete instructions before starting.", encoding="utf-8")

    assert run_tab(tmp_path, "analyze", str(book)) == 2
    assert "disabled" in capsys.readouterr().err
    assert not (tmp_path / "ws" / "books").exists()


def test_analyze_refuses_to_send_a_sample_online_without_permission(tmp_path, capsys):
    (tmp_path / "s.yaml").write_text(
        "workspace: ./ws\nproviders: {codex: {kind: codex, enabled: true}}\n"
        "roles: {translator: {route: 'codex:gpt'}, reviewer_1: {route: 'codex:gpt'}}\n", encoding="utf-8")
    book = tmp_path / "book.txt"
    book.write_text("Some text of a private book.\n", encoding="utf-8")
    assert run_tab(tmp_path, "analyze", str(book)) == 2
    assert "not allowed" in capsys.readouterr().err
    assert not (tmp_path / "ws" / "books").exists()
