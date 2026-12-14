"""Job identity = book + target language + chunk plan (regression 2026-12-14)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from translate_any_book.extraction import Block, Document  # noqa: E402
from translate_any_book.ledger import Ledger  # noqa: E402
from translate_any_book.pipeline import plan_chunks  # noqa: E402


def _doc():
    blocks = [Block(f"c{c:03d}-b0001", c, "paragraph", f"Chapter {c} text.", None) for c in (1, 2, 3)]
    return Document("Book", "/x/book.txt", "abc", "txt", blocks, [], ["One", "Two", "Three"])


def test_same_plan_resumes_other_chapters_make_a_new_job_redo_forces_new(tmp_path):
    db = Ledger(tmp_path / "t.sqlite3")
    doc = _doc()
    all_chunks = plan_chunks(doc, 4000)
    ch1 = [c for c in all_chunks if c["chapter"] == 1]
    ch2 = [c for c in all_chunks if c["chapter"] == 2]
    j1 = db.create_job(doc, ch1, "id", {})
    assert db.create_job(doc, ch1, "id", {}) == j1                 # resume, never duplicate
    j2 = db.create_job(doc, ch2, "id", {})
    assert j2 != j1                                                 # --chapters 2 after --chapters 1
    assert [c["chapter"] for c in db.chunks(j2)] == [2]
    j3 = db.create_job(doc, ch1, "id", {}, force_new=True)          # --redo
    assert j3 not in (j1, j2)
    assert db.create_job(doc, ch1, "en", {}) not in (j1, j2, j3)    # other target language
