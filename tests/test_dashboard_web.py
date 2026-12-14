"""Web dashboard: loopback names only (DNS-rebinding guard) and token-protected state changes."""
import http.client
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from translate_any_book import dashboard  # noqa: E402
from translate_any_book.extraction import Block, Document  # noqa: E402
from translate_any_book.ledger import Ledger  # noqa: E402


@pytest.fixture()
def server(tmp_path):
    db = Ledger(tmp_path / "l.sqlite3")
    doc = Document("B", str(tmp_path / "b.txt"), "sha", "txt", [Block("b1", 1, "paragraph", "Hi.", None)], [], ["C"])
    jid = db.create_job(doc, [{"id": "k1", "chapter": 1, "blocks": [{"id": "b1", "text": "Hi."}]}], "id", {})
    handler = dashboard._handler_class(db, SimpleNamespace(workspace=tmp_path / "ws"), "TOKEN123",
                                       dashboard._EventTail())
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1], jid, db
    srv.shutdown()


def call(port, method, path, host=None, token=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    headers = {"Host": host or f"127.0.0.1:{port}"}
    if token:
        headers["X-TAB-Token"] = token
    c.request(method, path, headers=headers)
    r = c.getresponse()
    return r.status, r.read()


def test_state_is_served_to_loopback(server):
    port, _, _ = server
    assert call(port, "GET", "/api/state")[0] == 200
    assert call(port, "GET", "/", host=f"localhost:{port}")[0] == 200


@pytest.mark.parametrize("host", ["evil.example:80", "attacker.test", "127.0.0.1.evil.test"])
def test_foreign_host_is_refused(server, host):
    port, jid, _ = server
    assert call(port, "GET", "/api/state", host=host)[0] == 403
    assert call(port, "GET", "/", host=host)[0] == 403        # the page carries the token
    assert call(port, "POST", f"/api/job/{jid}/pause", host=host, token="TOKEN123")[0] == 403


def test_pause_needs_the_token(server):
    port, jid, db = server
    assert call(port, "POST", f"/api/job/{jid}/pause")[0] == 403
    assert call(port, "POST", f"/api/job/{jid}/pause", token="wrong")[0] == 403
    assert call(port, "POST", f"/api/job/{jid}/pause", token="TOKEN123")[0] == 200
    assert db.job(jid)["state"] == "pause_requested"
