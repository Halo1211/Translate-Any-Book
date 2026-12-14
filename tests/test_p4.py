import sys
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "src"))

from dataclasses import dataclass
from pathlib import Path

from translate_any_book import config
from translate_any_book.extraction import Document
from translate_any_book.ledger import Ledger
from translate_any_book.pipeline import Engine
from translate_any_book.providers import FakeProvider


@dataclass
class B:
    id: str
    chapter: int
    kind: str
    text: str


def setup(tmp_path, mode="all", profile="potato", blocks=None):
    data = config.load(overrides={"workspace": str(tmp_path), "translation": {"target_language": "id", "profile": profile},
        "quality": {"reviewers": 1, "review_mode": mode},
        "providers": {"fake": {"kind": "fake", "enabled": True}},
        "roles": {"translator": {"route": "fake:echo"}, "reviewer_1": {"route": "fake:echo"}}})
    db = Ledger(tmp_path / "db.sqlite")
    blocks = blocks or [B("p1", 1, "paragraph", "A plain sentence without any risks.")]
    doc = Document("Book", "book.txt", "sha", "txt", blocks, [], ["Chapter"])
    chunks = [{"id": "k1", "chapter": 1, "blocks": [vars(b) for b in blocks]}]
    jid = db.create_job(doc, chunks, "id", data.data)
    fake = FakeProvider("fake", {})
    return data, db, jid, fake, Engine(data, db, {"fake": fake})


def test_risk_mode_skips_safe_and_medical_forces_all(tmp_path):
    _, db, jid, fake, eng = setup(tmp_path, "risk")
    eng.run(jid)
    assert len([e for e in db.events(jid) if e["type"] == "review_skipped"]) == 1
    assert fake.calls == 1  # translator only
    _, db2, jid2, fake2, eng2 = setup(tmp_path / "medical", "risk", "medical")
    eng2.run(jid2)
    assert fake2.calls == 2


def test_review_cache_avoids_repeat_call(tmp_path):
    _, db, jid, fake, eng = setup(tmp_path)
    chunk = db.chunks(jid)[0]
    eng.process_chunk(jid, chunk)
    second = "job-second"
    # second job with same source and draft exercises cross-job cache reuse
    doc = Document("Book2", "book.txt", "sha2", "txt", [B("p1", 1, "paragraph", "A plain sentence without any risks.")], [], ["Chapter"])
    jid2 = db.create_job(doc, [{"id": "k1", "chapter": 1, "blocks": chunk["blocks"]}], "id", eng.cfg)
    # Force the review call path while preserving the exact source and draft.
    db.update_chunk(jid2, "k1", state="pending", translation=None)
    c2 = db.chunks(jid2)[0]
    c2["translation"] = {"p1": "[id] A plain sentence without any risks."}
    db.update_chunk(jid2, "k1", translation=c2["translation"], state="translated")
    eng.process_chunk(jid2, db.chunks(jid2)[0])
    assert fake.calls == 2
    assert db.usage_totals(jid2)["review_calls_avoided"] == 1


def test_translation_memory_reuses_exact_chunk(tmp_path):
    _, db, jid, fake, eng = setup(tmp_path)
    eng.run(jid)
    doc = Document("Book2", "book.txt", "sha2", "txt", [B("p1", 1, "paragraph", "A plain sentence without any risks.")], [], ["Chapter"])
    jid2 = db.create_job(doc, db.chunks(jid) and [{"id": "k1", "chapter": 1, "blocks": db.chunks(jid)[0]["blocks"]}], "id", eng.cfg)
    assert db.chunks(jid2)[0]["translation"]
    assert db.chunks(jid2)[0]["state"] == "translated"


def test_audit_is_deterministic_and_does_not_change_text(tmp_path):
    blocks = [B(f"p{i}", 1, "paragraph", f"Text paragraph {i}.") for i in range(8)]
    _, db, jid, _, eng = setup(tmp_path, blocks=blocks)
    eng.run(jid)
    original = db.chunks(jid)[0]["translation"]
    a = eng.audit(jid, 3)
    b = eng.audit(jid, 3)
    assert [x["id"] for x in a["blocks"]] == [x["id"] for x in b["blocks"]]
    assert db.chunks(jid)[0]["translation"] == original

