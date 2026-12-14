import http.client
import json
import re
import threading
import time
from types import SimpleNamespace

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from translate_any_book import dashboard
from translate_any_book.ledger import Ledger


@pytest.fixture
def ledger(tmp_path):
    value = Ledger(tmp_path / "ledger.sqlite3")
    yield value
    value.close()


def make_job(ledger):
    doc = SimpleNamespace(
        title="A Small Test Book",
        source_path="book.txt",
        source_sha256="abc123",
        format="txt",
        warnings=[],
    )
    chunks = [
        {"id": "chunk-1", "chapter": 1, "blocks": ["one"]},
        {"id": "chunk-2", "chapter": 1, "blocks": ["two"]},
    ]
    return ledger.create_job(doc, chunks, "Spanish", {})


def make_args(**changes):
    values = {"web": False, "port": 0, "once": True, "json": False}
    values.update(changes)
    return SimpleNamespace(**values)


def request(port, method, path, headers=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request(method, path, headers=headers or {})
        response = connection.getresponse()
        return response.status, response.read(), response.headers
    finally:
        connection.close()


def test_once_terminal_render_has_job_counts_and_no_ansi(
    ledger, tmp_path, monkeypatch, capsys
):
    job_id = make_job(ledger)
    monkeypatch.setenv("NO_COLOR", "1")
    settings = SimpleNamespace(workspace=tmp_path / "workspace")

    result = dashboard.run_dashboard(
        make_args(once=True), settings, lambda _settings: ledger
    )

    output = capsys.readouterr().out
    assert result == 0
    assert "A Small Test Book" in output
    assert job_id in output
    assert "planned" in output
    assert "0/2" in output
    assert "ETA: unknown" in output
    assert "\033[" not in output


def test_web_state_token_controls_404_and_loopback(
    ledger, tmp_path, monkeypatch
):
    job_id = make_job(ledger)
    settings = SimpleNamespace(workspace=tmp_path / "workspace")
    servers = []
    results = []
    errors = []
    real_server = dashboard.ThreadingHTTPServer

    def capture_server(address, handler):
        server = real_server(address, handler)
        servers.append(server)
        return server

    monkeypatch.setattr(dashboard, "ThreadingHTTPServer", capture_server)

    def run():
        try:
            results.append(
                dashboard.run_dashboard(
                    make_args(web=True, once=False),
                    settings,
                    lambda _settings: ledger,
                )
            )
        except BaseException as error:  # surface background failures in the test
            errors.append(error)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while not servers and not errors and time.monotonic() < deadline:
        time.sleep(0.01)

    try:
        assert not errors
        assert servers, "web server did not start"
        server = servers[0]
        assert server.server_address[0] == "127.0.0.1"
        port = server.server_address[1]

        status, body, _ = request(port, "GET", "/api/state")
        assert status == 200
        payload = json.loads(body)
        assert set(payload) == {"jobs"}
        assert len(payload["jobs"]) == 1
        state = payload["jobs"][0]
        assert {
            "job",
            "counts",
            "usage",
            "tasks",
            "events",
            "findings_open",
        } <= set(state)
        assert state["job"]["id"] == job_id
        assert state["counts"] == {"pending": 2}
        assert state["usage"]["calls"] == 0
        assert state["findings_open"] == 0

        status, body, headers = request(port, "GET", "/")
        assert status == 200
        assert headers.get_content_type() == "text/html"
        html = body.decode("utf-8")
        assert "Translate Any Book" in html
        match = re.search(r'const TOKEN = "([^"]+)";', html)
        assert match
        token = match.group(1)

        status, _, _ = request(port, "POST", f"/api/job/{job_id}/pause")
        assert status == 403
        status, body, _ = request(
            port,
            "POST",
            f"/api/job/{job_id}/pause",
            {"X-TAB-Token": token},
        )
        assert status == 200
        assert json.loads(body)["state"] == "pause_requested"
        assert ledger.job(job_id)["state"] == "pause_requested"

        status, _, _ = request(port, "GET", "/not-a-route")
        assert status == 404
    finally:
        if servers:
            servers[0].shutdown()
        thread.join(timeout=5)

    assert not thread.is_alive()
    assert not errors
    assert results == [0]


def test_eta_is_unknown_with_fewer_than_three_finished_chunks(ledger):
    job_id = make_job(ledger)
    for chunk_id in ("chunk-1", "chunk-2"):
        task_id = ledger.start_task(
            job_id,
            chunk_id,
            "translate",
            "test-provider",
            "test-model",
            1,
            0,
            "prompt-hash",
        )
        ledger.finish_task(job_id, task_id, "done", usage={"cost_usd": 0.0})

    counts = ledger.counts(job_id)
    tasks = ledger.tasks(job_id, 8)
    assert dashboard._eta_seconds(counts, tasks) is None
    assert dashboard._eta_label(counts, tasks) == "unknown"
