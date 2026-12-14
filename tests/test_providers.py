import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from translate_any_book import providers  # noqa: E402


@pytest.mark.parametrize("kind", ["opencode", "hermes", "claude_code", "codex", "aider"])
def test_cli_never_inherits_open_stdin(monkeypatch, kind):
    """Regression: OpenCode hung forever when stdin was inherited (2026-12-14)."""
    seen = {}

    def fake_run(argv, **kw):
        seen.update(kw)
        return subprocess.CompletedProcess(argv, 0, '{"ok": true}', "")

    monkeypatch.setattr(providers, "resolve_exe", lambda name, override=None: ["fake-" + name])
    monkeypatch.setattr(providers.subprocess, "run", fake_run)
    providers.make("p", {"kind": kind}).run("default", "hello", 5)
    assert seen.get("input") is not None, "stdin must be supplied or closed, never inherited"
    assert "shell" not in seen or seen["shell"] is False
    assert seen["env"].get("TAB_WORKER") == "1"


def test_default_model_is_not_passed(monkeypatch):
    captured = {}
    monkeypatch.setattr(providers, "resolve_exe", lambda name, override=None: ["x"])
    monkeypatch.setattr(providers.subprocess, "run",
                        lambda argv, **kw: captured.setdefault("argv", argv) and
                        subprocess.CompletedProcess(argv, 0, "{}", ""))
    providers.make("p", {"kind": "opencode"}).run("default", "hi", 5)
    assert "-m" not in captured["argv"]


def test_loopback_detection():
    assert providers.is_local_kind({"kind": "ollama"})
    assert providers.is_local_kind({"kind": "openai_compatible", "endpoint": "http://127.0.0.1:1234/v1"})
    assert not providers.is_local_kind({"kind": "openai_compatible", "endpoint": "https://openrouter.ai/api/v1"})
    assert not providers.is_local_kind({"kind": "ollama", "endpoint": "http://192.168.1.5:11434"})
    assert not providers.is_local_kind({"kind": "opencode"})


def test_ollama_never_sends_a_prompt_to_a_cloud_model_behind_loopback(monkeypatch):
    calls = []

    def fake_http(url, payload, *args):
        calls.append((url, payload))
        return {"model_info": {}, "remote_model": "example:cloud"}

    monkeypatch.setattr(providers, "_http_json", fake_http)
    provider = providers.make("local", {"kind": "ollama"})
    with pytest.raises(providers.ProviderError, match="runs locally"):
        provider.run("custom-alias", "Synthetic document content", 5)
    with pytest.raises(providers.ProviderError, match="cloud"):
        provider.run("model:cloud", "Synthetic document content", 5)

    assert calls == [("http://127.0.0.1:11434/api/show", {"model": "custom-alias"})]


def test_ollama_can_return_structured_answers_without_using_the_budget_for_thinking(monkeypatch):
    def fake_http(url, payload, *args):
        if url.endswith("/api/show"):
            return {"model_info": {}}
        assert url.endswith("/api/chat")
        assert payload["think"] is False and payload["format"] == "json"
        return {"message": {"content": '{"answer": true}'}}

    monkeypatch.setattr(providers, "_http_json", fake_http)
    provider = providers.make("local", {"kind": "ollama", "think": False})
    assert provider.run("local-model", "Synthetic document", 5).text == '{"answer": true}'


def test_secret_keys_rejected_in_settings(tmp_path):
    from translate_any_book import config
    p = tmp_path / "settings.yaml"
    p.write_text("providers:\n  x: {kind: openai_compatible, enabled: true, api_key: sk-123}\n", encoding="utf-8")
    errs = config.validate(config.load(p))
    assert any("never store secrets" in e for e in errs)
