from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from translate_any_book import book_profile as bp  # noqa: E402
from translate_any_book import cli, providers  # noqa: E402
from translate_any_book.extraction import Block, Document  # noqa: E402
from translate_any_book.tables import join_page_break_tables  # noqa: E402


def test_gc1_different_table_header_is_retained():
    first = Block("a", 1, "table", "Name | Value\nA | 1", 3)
    second = Block("b", 1, "table", "Value | Name\n2 | B", 4)
    doc = Document("T", "t.pdf", "sha", "pdf", [first, second], [], [])

    join_page_break_tables(doc)

    assert len(doc.blocks) == 1
    assert "Name | Value" in doc.blocks[0].text
    assert "Value | Name" in doc.blocks[0].text
    assert "A | 1" in doc.blocks[0].text and "2 | B" in doc.blocks[0].text


def test_gc2_profile_and_lessons_do_not_cross_target_languages(tmp_path):
    source_sha = "a" * 64
    bp.save_profile(tmp_path, source_sha, {
        "status": "approved",
        "target_language": "fr",
        "glossary": {"water": "eau"},
        "style": ["French style"],
        "keep_terms": ["French name"],
    })
    bp.record_lesson(tmp_path, source_sha, "book", "livre", target_language="fr")

    guide = bp.guidance(tmp_path, source_sha, "ja", {}, [])

    assert "water" not in guide["enforced"] and "water" not in guide["prompt"]
    assert "book" not in guide["prompt"]
    assert guide["notes"] == [] and guide["keep_terms"] == []


def test_gc3_all_approved_terms_survive_approval_and_reach_the_prompt(tmp_path):
    source_sha = "b" * 64
    terms = [{"source": f"term{i}", "target": f"translation{i}"} for i in range(81)]
    profile = bp.profile_from_answer(
        {"glossary": terms}, title="Book", target="ja", route="fake:default"
    )
    bp.save_profile(tmp_path, source_sha, profile)
    approved = bp.approve_profile(tmp_path, source_sha)
    guide = bp.guidance(tmp_path, source_sha, "ja", {}, [])

    assert len(approved["glossary"]) == 81
    assert guide["enforced"]["term80"] == "translation80"
    assert guide["prompt"]["term80"] == "translation80"
    assert len(guide["prompt"]) == 81


def test_gc4_changing_a_confirmed_lesson_removes_its_superseded_global_rule(tmp_path):
    source_sha = "c" * 64
    bp.record_lesson(tmp_path, source_sha, "bank", "tepi", target_language="id")
    assert bp.confirm_lesson(tmp_path, source_sha, "id", "bank") == "tepi"

    assert bp.record_lesson(tmp_path, source_sha, "bank", "institusi", target_language="id")

    assert bp.load_global(tmp_path, "id") == {}
    assert bp.load_lessons(tmp_path, source_sha)["bank"]["target"] == "institusi"
    assert not bp.load_lessons(tmp_path, source_sha)["bank"]["confirmed"]


def test_gc5_limited_fully_scanned_trial_reads_only_pages_needed_for_its_chunks(tmp_path, monkeypatch):
    doc = Document(
        "Scanned", "book.pdf", "sha", "pdf", [],
        [f"page {page}: no text layer (OCR needed)" for page in range(1, 1001)], [],
    )
    seen: list[int] = []

    class Settings:
        data = {"extraction": {"ocr": {"enabled": True, "model": "local"}}}
        workspace = tmp_path

        @staticmethod
        def profile():
            return {"chunk_chars": 100}

    def fake_read(document, _path, _extraction, pages):
        seen.extend(pages)
        for page in pages:
            document.warnings.remove(f"page {page}: no text layer (OCR needed)")
            document.blocks.append(
                Block(f"c001-o{page:04d}-01", 1, "paragraph", f"page {page} " + "x" * 100, page)
            )
        return document

    monkeypatch.setattr(cli, "_reuse_cached_ocr", lambda *_args: None)
    monkeypatch.setattr("translate_any_book.prepare.read_scanned_pages", fake_read)
    args = SimpleNamespace(book="book.pdf", chapters=None, limit=3)

    _result_doc, chunks = cli._apply_selected_ocr(args, Settings(), doc)

    assert seen == [1, 2, 3]
    assert len(chunks) == 3


def test_gc6_malformed_analysis_is_reported_without_a_traceback(tmp_path, monkeypatch, capsys):
    settings = SimpleNamespace(
        path=None,
        data={
            "workspace": str(tmp_path / "ws"),
            "roles": {"judge": {"route": None}, "translator": {"route": "fake:default"}},
            "providers": {"fake": {"kind": "fake"}},
            "privacy": {"cloud_document_transfer": True},
            "translation": {"target_language": "ja", "source_language": "en"},
            "orchestration": {"timeout_seconds": 10},
        },
    )
    doc = SimpleNamespace(title="Book", source_sha256="d" * 64)
    monkeypatch.setattr(cli, "_settings", lambda _args: settings)
    monkeypatch.setattr(cli, "_prepare", lambda *_args: (doc, [], {}))
    monkeypatch.setattr("translate_any_book.book_profile.sample_text", lambda _doc: "sample")
    monkeypatch.setattr(providers, "is_local_kind", lambda _cfg: True)
    monkeypatch.setattr(
        providers, "make",
        lambda *_args: SimpleNamespace(
            run=lambda *_call: SimpleNamespace(text='{"glossary":42}')
        ),
    )
    monkeypatch.setattr(providers, "parse_json", lambda _text: {"glossary": 42})

    source = tmp_path / "book.txt"
    source.write_text("Synthetic source for analysis.", encoding="utf-8")
    result = cli.cmd_analyze(SimpleNamespace(book=str(source), approve=False, again=False))

    assert result == cli.EXIT_ERR
    assert "invalid analysis" in capsys.readouterr().err
    for malformed in ({"style": 42}, {"keep_terms": "scalar"}):
        with pytest.raises(ValueError, match="invalid analysis"):
            bp.profile_from_answer(malformed, title="Book", target="ja", route="fake:default")
    malformed_profile = {
        "status": "proposed", "style": 42, "glossary": {}, "keep_terms": [],
    }
    bp.save_profile(tmp_path, "e" * 64, malformed_profile)
    with pytest.raises(ValueError, match="list"):
        bp.approve_profile(tmp_path, "e" * 64)
