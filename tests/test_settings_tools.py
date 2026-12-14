import sys
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "src"))

from pathlib import Path
import yaml

from translate_any_book import config, settings_tools as st


def test_get_set_yaml_types(tmp_path):
    p = tmp_path / "settings.yaml"
    assert st.set_value(p, "banner.enabled", "false") == []
    assert st.get(yaml.safe_load(p.read_text()), "banner.enabled") is False
    assert st.set_value(p, "extraction.watermark_min_pages", "3") == []
    assert st.get(yaml.safe_load(p.read_text()), "extraction.watermark_min_pages") == 3
    assert st.set_value(p, "extraction.watermark_patterns", "[a, b]") == []
    assert st.get(yaml.safe_load(p.read_text()), "extraction.watermark_patterns") == ["a", "b"]
    assert st.set_value(p, "translation.glossary", "null") == []


def test_unknown_secret_invalid_do_not_save(tmp_path):
    p = tmp_path / "settings.yaml"
    st.set_value(p, "banner.enabled", "true")
    before = p.read_text()
    problem = st.set_value(p, "roles.reviewer1.route", "codex:default")
    assert "Did you mean roles.reviewer_1" in problem[0]
    assert st.set_value(p, "providers.codex.api_key", "secret")
    assert st.set_value(p, "translation.profile", "impossible")
    assert p.read_text() == before


def test_backup_undo_history(tmp_path):
    p = tmp_path / "settings.yaml"
    p.write_text(yaml.safe_dump(config.DEFAULTS))
    assert st.set_value(p, "banner.enabled", "false") == []
    assert len(st.history(p)) == 1
    assert st.undo(p) == []
    assert st.get(yaml.safe_load(p.read_text()), "banner.enabled") is True


def test_presets_validate(tmp_path, capsys):
    cases = {
        "free": {"opencode"}, "cheap": {"codex", "opencode"},
        "quality": {"claude_code", "codex", "opencode"}, "local": {"ollama"}, "medical": set(),
    }
    for name, tools in cases.items():
        p = tmp_path / f"{name}.yaml"
        detected = [{"kind": t, "installed": True} for t in tools]
        assert st.apply_preset(p, name, detected) == []
        settings = config.Settings(yaml.safe_load(p.read_text()), p)
        # Cloud preset routes need explicit privacy consent to pass the for-run check.
        if name in {"free", "cheap", "quality"}:
            settings.data["privacy"]["cloud_document_transfer"] = True
        assert config.validate(settings) == []
    assert "cloud_document_transfer to true" in capsys.readouterr().out


def test_explain_covers_defaults():
    def leaves(value, prefix=""):
        out = []
        for key, child in value.items():
            full = f"{prefix}.{key}" if prefix else key
            out.extend(leaves(child, full) if isinstance(child, dict) else [full])
        return out
    for key in leaves(config.DEFAULTS):
        assert st.explain(key, "en")["text"]
        assert st.explain(key, "id")["text"]


def test_book_overrides_and_effective(tmp_path):
    book = tmp_path / "novel.epub"
    override = book.with_name(book.name + ".tab.yaml")
    override.write_text("translation:\n  target_language: ja\nquality:\n  reviewers: 1\nexport:\n  summary: true\n")
    values = st.book_overrides(book)
    assert values["translation"]["target_language"] == "ja"
    assert values["export"]["summary"] is True
    merged = st.effective(config.Settings(config.deep_merge(config.DEFAULTS, {}), None), book)
    assert merged.data["translation"]["target_language"] == "ja"
    assert merged.data["export"]["summary"] is True
    override.write_text("privacy:\n  cloud_document_transfer: true\n")
    try:
        st.book_overrides(book)
        raise AssertionError("forbidden key accepted")
    except ValueError as exc:
        assert "privacy" in str(exc)


def test_migrate_v0():
    data, notes = st.migrate({"target": "ja", "model": "qwen3:8b"})
    assert data["schema_version"] == 1
    assert data["translation"]["target_language"] == "ja"
    assert data["roles"]["translator"]["route"] == "ollama:qwen3:8b"
    assert len(notes) == 2


def test_diff_redacted_changed_only(tmp_path):
    p = tmp_path / "settings.yaml"
    data = config.deep_merge(config.DEFAULTS, {"banner": {"enabled": False}, "providers": {"x": {"kind": "codex", "enabled": True, "api_key_env": "TOKEN_NAME"}}})
    p.write_text(yaml.safe_dump(data))
    actual = st.diff(p)
    assert actual == {"banner": {"enabled": False}, "providers": {"x": {"kind": "codex", "enabled": True, "api_key_env": "TOKEN_NAME (NOT set)"}}}


def test_help_texts_are_real_not_templates():
    """Regression: worker S-1 generated 40 filler texts ('Choose X for how TAB works')."""
    import yaml
    p = Path(__file__).resolve().parents[1] / "src" / "translate_any_book" / "settings_help.yaml"
    entries = yaml.safe_load(p.read_text(encoding="utf-8"))
    for key, e in entries.items():
        for lang in ("en", "id"):
            assert "how TAB works" not in e[lang] and "cara TAB bekerja" not in e[lang], key
            assert len(e[lang]) >= 25, key
