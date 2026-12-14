"""`tab config` subcommands end to end (settings_tools wired into the CLI)."""
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from translate_any_book import cli  # noqa: E402

BASE = {"schema_version": 1, "workspace": "./ws", "providers": {"fake": {"kind": "fake", "enabled": True}},
        "roles": {"translator": {"route": "fake:default"}, "reviewer_1": {"route": "fake:default"}}}


def _run(tmp_path, capsys, *argv):
    code = cli.main(["--settings", str(tmp_path / "settings.yaml"), *argv])
    o = capsys.readouterr()
    return code, o.out, o.err


def test_set_get_undo_history(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("TAB_NO_BANNER", "1")
    (tmp_path / "settings.yaml").write_text(yaml.safe_dump(BASE), encoding="utf-8")
    assert _run(tmp_path, capsys, "config", "set", "export.split", "chapter")[0] == 0
    code, out, _ = _run(tmp_path, capsys, "config", "get", "export.split")
    assert code == 0 and out.strip() == "chapter"
    assert _run(tmp_path, capsys, "config", "history")[1].count("settings-") == 1
    assert _run(tmp_path, capsys, "config", "undo")[0] == 0
    assert _run(tmp_path, capsys, "config", "get", "export.split")[1].strip() == "book"


def test_invalid_value_is_rejected_and_file_unchanged(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("TAB_NO_BANNER", "1")
    (tmp_path / "settings.yaml").write_text(yaml.safe_dump(BASE), encoding="utf-8")
    before = (tmp_path / "settings.yaml").read_text(encoding="utf-8")
    code, _, err = _run(tmp_path, capsys, "config", "set", "export.formats", "[obsidian, nonsense]")
    assert code == 2 and "nonsense" in err
    assert (tmp_path / "settings.yaml").read_text(encoding="utf-8") == before


def test_explain_in_indonesian(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("TAB_NO_BANNER", "1")
    (tmp_path / "settings.yaml").write_text(yaml.safe_dump(BASE), encoding="utf-8")
    code, out, _ = _run(tmp_path, capsys, "config", "explain", "export.split", "--language", "id")
    assert code == 0 and "Contoh:" in out and "bab" in out


def test_show_changed_lists_only_differences(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("TAB_NO_BANNER", "1")
    (tmp_path / "settings.yaml").write_text(yaml.safe_dump(BASE), encoding="utf-8")
    code, out, _ = _run(tmp_path, capsys, "config", "show", "--changed")
    assert code == 0 and "workspace" in out and "max_workers" not in out
