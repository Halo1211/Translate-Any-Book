"""Regressions for the independent R1 bug review (OpenCode Savant, 2026-12-14): one test per confirmed finding."""
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from translate_any_book import config, providers  # noqa: E402
from translate_any_book.extraction import Document  # noqa: E402
from translate_any_book.ledger import Ledger  # noqa: E402
from translate_any_book.pipeline import Engine, Paused  # noqa: E402
from translate_any_book.providers import FakeProvider, ProviderError, Result  # noqa: E402


def _blocks(n):
    return [{"id": f"p{i}", "chapter": 1, "kind": "paragraph", "text": f"Plain sentence number {i}."}
            for i in range(n)]


def make(tmp_path, n_chunks=1, extra=None, providers_map=None, profile="potato"):
    over = {"workspace": str(tmp_path), "translation": {"target_language": "id", "profile": profile},
            "quality": {"reviewers": 1, "review_mode": "all"},
            "providers": {"fake": {"kind": "fake", "enabled": True}},
            "roles": {"translator": {"route": "fake:echo"}, "reviewer_1": {"route": "fake:echo"}}}
    for k, v in (extra or {}).items():
        over.setdefault(k, {}).update(v) if isinstance(v, dict) and isinstance(over.get(k), dict) else over.__setitem__(k, v)
    s = config.load(overrides=over)
    db = Ledger(tmp_path / "db.sqlite")
    blocks = _blocks(n_chunks)
    doc = Document("Book", "book.txt", "sha", "txt", [], [], ["Chapter"])
    chunks = [{"id": f"k{i}", "chapter": 1, "blocks": [b]} for i, b in enumerate(blocks)]
    jid = db.create_job(doc, chunks, "id", s.data)
    pmap = providers_map or {"fake": FakeProvider("fake", {})}
    return s, db, jid, Engine(s, db, pmap)


# 1 ------------------------------------------------------------------------------------------------------------
def test_engine_limit_zero_or_negative_does_nothing(tmp_path):
    for limit in (0, -2):
        _, db, jid, eng = make(tmp_path / str(limit), n_chunks=3)
        eng.run(jid, limit=limit)
        assert db.counts(jid).get("pending") == 3


# 2 ------------------------------------------------------------------------------------------------------------
class _Slow(FakeProvider):
    def run(self, model, prompt, timeout, images=None):
        time.sleep(0.3)
        return super().run(model, prompt, timeout, images)


def test_ctrl_c_stops_quickly_and_marks_the_job_paused(tmp_path, monkeypatch):
    import translate_any_book.pipeline as pl
    s, db, jid, eng = make(tmp_path, n_chunks=12, providers_map={"fake": _Slow("fake", {})})
    real = pl.as_completed

    def interrupted(futs):
        for i, f in enumerate(real(futs)):
            raise KeyboardInterrupt
            yield f
    monkeypatch.setattr(pl, "as_completed", interrupted)
    t0 = time.monotonic()
    with pytest.raises(KeyboardInterrupt):
        eng.run(jid)
    assert time.monotonic() - t0 < 3                      # not all 12 chunks x 2 calls x 0.3 s
    assert db.job(jid)["state"] == "paused"
    assert db.counts(jid).get("pending", 0) >= 6          # queued work was dropped, can be resumed


# 3 ------------------------------------------------------------------------------------------------------------
def test_expired_lease_of_a_live_process_is_not_taken(tmp_path):
    import os
    import socket
    _, db, jid, _ = make(tmp_path)
    me = f"tab-{socket.gethostname()}-{os.getpid()}-aaa111"
    assert db.acquire_lease(jid, me, -1)                  # already expired, but this process is alive
    assert not db.acquire_lease(jid, f"tab-{socket.gethostname()}-{os.getpid()}-bbb222", 900)


def test_lease_is_renewed_before_every_ai_call(tmp_path):
    _, db, jid, eng = make(tmp_path)
    renewed = []
    real = db.renew_lease
    db.renew_lease = lambda *a: (renewed.append(a), real(*a))[1]
    eng.run(jid)
    assert len(renewed) >= 2                              # translator + reviewer calls, not only per chunk


# 4 ------------------------------------------------------------------------------------------------------------
def test_review_cache_separates_medical_from_normal(tmp_path):
    fake = FakeProvider("fake", {})
    _, db, jid, eng = make(tmp_path / "a", providers_map={"fake": fake}, profile="potato")
    eng.run(jid)
    s2, _, jid2, _ = make(tmp_path / "b", profile="medical")
    db2 = Ledger(tmp_path / "a" / "db.sqlite")              # same ledger = same review cache
    doc = Document("Book", "book.txt", "sha", "txt", [], [], ["Chapter"])
    jid2 = db2.create_job(doc, [{"id": "k0", "chapter": 1, "blocks": _blocks(1)}], "id", s2.data, force_new=True)
    Engine(s2, db2, {"fake": fake}).run(jid2)
    assert not any(e["type"] == "review_cache_hit" for e in db2.events(jid2))


# 5 ------------------------------------------------------------------------------------------------------------
def test_budget_cap_holds_with_parallel_workers(tmp_path):
    _, db, jid, eng = make(tmp_path, n_chunks=6, providers_map={"fake": _Slow("fake", {})},
                           extra={"budget": {"max_ai_calls_per_book": 1}}, profile="balanced")
    eng.run(jid)
    assert db.ai_calls(jid) <= 1


# 8 ------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("cfg,local", [
    ({"kind": "openai_compatible", "preset": "lm_studio"}, True),
    ({"kind": "ollama", "endpoint": "http://[::1]:11434"}, True),
    ({"kind": "ollama", "endpoint": "http://LOCALHOST:11434"}, True),
    ({"kind": "ollama", "endpoint": "http://127.0.0.2:11434"}, True),
    ({"kind": "ollama", "endpoint": "http://localhost.evil.com:11434"}, False),
    ({"kind": "ollama", "endpoint": "http://" + "@".join(("localhost", "remote.example")) + "/"}, False),
    ({"kind": "openai_compatible", "endpoint": "https://api.openai.com/v1"}, False),
    ({"kind": "openai_compatible"}, False),
])
def test_local_provider_detection(cfg, local):
    assert providers.is_local_kind(cfg) is local


# 9 ------------------------------------------------------------------------------------------------------------
def test_garbage_http_answer_is_a_provider_error():
    import socket
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    def answer():
        c, _ = srv.accept()
        c.recv(65536)
        c.sendall(b"garbage not http\r\n\r\n")
        c.close()
    threading.Thread(target=answer, daemon=True).start()
    with pytest.raises(ProviderError):
        providers._http_json(f"http://127.0.0.1:{port}/x", {"a": 1}, {}, 5)
    srv.close()


def test_unexpected_provider_crash_does_not_leave_a_running_task(tmp_path):
    class Broken(FakeProvider):
        def run(self, *a, **k):
            raise RuntimeError("boom")
    _, db, jid, eng = make(tmp_path, providers_map={"fake": Broken("fake", {})})
    with pytest.raises(RuntimeError):
        eng.run(jid)                                   # a real bug surfaces (and is reported by the CLI)...
    assert db.job(jid)["state"] == "paused"            # ...but the job can be resumed
    assert not db.q("SELECT * FROM tasks WHERE job_id=? AND state='running'", (jid,))


# 10 -----------------------------------------------------------------------------------------------------------
def test_control_characters_do_not_break_docx_or_epub(tmp_path):
    from translate_any_book import exporters
    bad = "Form\x0cfeed, vertical\x0btab, null\x00 byte."
    book = {"title": "T", "target_language": "id", "status": "reviewed",
            "chapters": [{"number": 1, "title": "C\x0c1", "blocks": [{"id": "b", "kind": "paragraph", "text": bad}]}]}
    paths = exporters.export(book, tmp_path, ["docx", "epub", "html"], split="book")
    assert len(paths) == 3


# 11 -----------------------------------------------------------------------------------------------------------
def test_cloud_fallback_needs_cloud_permission(tmp_path):
    data = config.deep_merge(config.DEFAULTS, {
        "translation": {"target_language": "id", "profile": "potato"},
        "providers": {"local": {"kind": "ollama", "enabled": True},
                      "cloud": {"kind": "openai_compatible", "enabled": True, "endpoint": "https://api.openai.com/v1"}},
        "roles": {"translator": {"route": "local:qwen3", "fallbacks": ["cloud:gpt-5"]},
                  "reviewer_1": {"route": "local:qwen3"}}})
    errs = config.validate(config.Settings(data, None), for_run=True)
    assert any("fallback 'cloud'" in e for e in errs)


def test_engine_never_uses_an_online_fallback_without_permission(tmp_path):
    sent = []

    class Down(FakeProvider):
        def run(self, *a, **k):
            raise ProviderError("unavailable", "ollama is not running")

    class Cloud(FakeProvider):
        def run(self, model, prompt, timeout, images=None):
            sent.append(prompt)
            return super().run(model, prompt, timeout, images)
    s, db, jid, _ = make(tmp_path)
    s.data["providers"] = {"local": {"kind": "ollama", "enabled": True},
                           "cloud": {"kind": "openai_compatible", "enabled": True,
                                     "endpoint": "https://api.openai.com/v1"}}
    s.data["roles"]["translator"] = {"route": "local:q", "fallbacks": ["cloud:gpt"]}
    s.data["privacy"]["cloud_document_transfer"] = False
    eng = Engine(s, db, {"local": Down("local", {}), "cloud": Cloud("cloud", {})})
    eng.run(jid)
    assert sent == []
    assert any(e["type"] == "route_skipped_privacy" for e in db.events(jid))
