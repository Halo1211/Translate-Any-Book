from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from translate_any_book import cli, config, enrich, prepare  # noqa: E402


def test_tab_coverage_reports_missing_box_and_fails_gate(tmp_path, monkeypatch, capsys):
    settings = config.Settings(
        config.deep_merge(config.DEFAULTS, {"workspace": str(tmp_path)}),
        None,
    )
    ledger = object()
    report = {
        "source_problem": None,
        "source_has_text": True,
        "source_sentences": 4,
        "extraction_coverage_percent": 100.0,
        "missing_from_extraction": 0,
        "blocks_total": 5,
        "translation_coverage_percent": 100.0,
        "untranslated_count": 0,
        "number_mismatch_count": 0,
        "box_counts": {
            "source": 2, "notes": 1, "missing": 1, "extra": 0, "problem": None,
        },
    }
    monkeypatch.setattr(cli, "_settings", lambda _args: settings)
    monkeypatch.setattr(cli, "_ledger", lambda _settings: ledger)
    monkeypatch.setattr(cli, "_resolve_job", lambda _ledger, _job: "job-box")
    monkeypatch.setattr(prepare, "load_document", lambda _path: SimpleNamespace(blocks=[]))
    monkeypatch.setattr(enrich, "coverage_report", lambda *_args, **_kwargs: dict(report))
    args = SimpleNamespace(settings=None, job="job-box", json=False)

    result = cli.cmd_coverage(args)

    assert result == cli.EXIT_GATE
    assert "Boxes: 2 in source, 1 in notes (1 missing)." in capsys.readouterr().out
