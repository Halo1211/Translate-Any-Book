"""Task GK regressions through preparation and the real export pipeline."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pymupdf
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from translate_any_book import config
from translate_any_book.extraction import Block, Document
from translate_any_book.ledger import Ledger
from translate_any_book.pipeline import Engine, plan_chunks, export_job
from translate_any_book.prepare import repair_continuations
from translate_any_book.providers import FakeProvider, Result


class IdentityProvider(FakeProvider):
    def run(self, model, prompt, timeout):
        result = super().run(model, prompt, timeout)
        try:
            data = json.loads(result.text)
        except (TypeError, ValueError):
            return result
        for item in data.get("translations", []):
            item["text"] = re.sub(r"^\[[^\]]+\]\s*", "", item.get("text", ""))
        return Result(json.dumps(data, ensure_ascii=False), result.usage)


def _settings(tmp_path):
    settings_path = tmp_path / "settings.yaml"
    settings_path.write_text(yaml.safe_dump({
        "workspace": "workspace",
        "translation": {"target_language": "id", "profile": "potato"},
        "providers": {"fake": {"kind": "fake", "enabled": True}},
        "roles": {
            "translator": {"route": "fake:echo", "fallbacks": []},
            "reviewer_1": {"route": "fake:echo", "fallbacks": []},
            "reviewer_2": {"route": None, "fallbacks": []},
            "judge": {"route": None, "fallbacks": []},
        },
        "quality": {"reviewers": 1},
        "orchestration": {"max_workers": 1, "timeout_seconds": 10, "retry_limit": 0,
                          "max_repair_iterations": 1, "lease_seconds": 60},
    }), encoding="utf-8")
    return config.load(settings_path)


def _diagram_pdf(path):
    pdf = pymupdf.open()
    page = pdf.new_page(width=595, height=842)
    boxes = [(90, 120, 210, 190), (350, 120, 470, 190)]
    for rect in boxes:
        page.draw_rect(pymupdf.Rect(rect), color=(0, 0, 0), width=1.5)
    page.draw_line((210, 155), (350, 155), color=(0, 0, 0), width=2)
    page.draw_line((340, 148), (350, 155), color=(0, 0, 0), width=2)
    page.draw_line((340, 162), (350, 155), color=(0, 0, 0), width=2)
    page.insert_text((125, 160), "Input", fontsize=11)
    page.insert_text((380, 160), "Output", fontsize=11)
    page.insert_text((90, 270), "Figure 1.1 Flow Diagram", fontsize=11)
    pdf.save(str(path))
    pdf.close()


def _export_fixture(tmp_path):
    source = tmp_path / "diagram.pdf"
    _diagram_pdf(source)
    blocks = [
        Block("b1", 1, "heading", "Chapter One", 1, 1),
        Block("b2", 1, "paragraph", "Input", 1),
        Block("b3", 1, "paragraph", "Output", 1),
        Block("b4", 1, "caption", "Figure 1.1 Flow Diagram", 1),
        Block("b5", 1, "table", "| Dose | Value |\n| --- | --- |\n| Initial | 10 mg |", 1),
        Block("b6", 1, "paragraph", "Clinical Note: Give 5 mL setiap 2 jam.", 1),
        Block("b7", 1, "paragraph", "See Fig. 9.9 for an absent figure.", 1),
        Block("b8", 1, "paragraph", "1. Prepare the equipment. 2. Verify the dose.", 1),
    ]
    doc = Document("Synthetic GK", str(source), "a" * 64, "pdf", blocks, [], ["Chapter One"])
    settings = _settings(tmp_path)
    db = Ledger(tmp_path / "tab.sqlite3")
    chunks = plan_chunks(doc, 10000)
    job_id = db.create_job(doc, chunks, "id", settings.data)
    Engine(settings, db, providers={"fake": IdentityProvider("fake", settings.data["providers"]["fake"])}
           ).run(job_id)
    return source, doc, db, job_id


def test_export_pipeline_extracts_vector_figure_and_audits_figure_references(tmp_path):
    _source, doc, db, job_id = _export_fixture(tmp_path)
    result = export_job(
        db, job_id, tmp_path / "out", document=doc,
        layout_fix=False, highlight=False, audit_emphasis=False, typography=False,
    )
    root = Path(result["path"])
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["figure_audit"]["vector_figure_entries"]
    assert any(labels for labels in manifest["figure_audit"]["vector_figure_labels"].values())
    assert manifest["figure_audit"]["source_label_blocks_retained"] == [
        "b1", "b2", "b3", "b4", "b5", "b6", "b7", "b8"
    ]
    assert manifest["figure_audit"]["missing_caption_assets"] == []
    assert manifest["figure_audit"]["assets_not_embedded_in_notes"] == []
    note = (root / "001.md").read_text(encoding="utf-8")
    assert "Input" in note and "Output" in note
    assert "Fig. 9.9" in note
    assert manifest["figure_audit"]["references_without_source_caption"]


def test_export_pipeline_emphasizes_table_cells_and_callouts_and_adds_navigation(tmp_path):
    _source, doc, db, job_id = _export_fixture(tmp_path)
    result = export_job(db, job_id, tmp_path / "out", document=doc, layout_fix=False)
    root = Path(result["path"])
    note = (root / "001.md").read_text(encoding="utf-8")
    assert "==10 mg==" in note
    assert "> [!note] Clinical Note" in note
    assert "==5 mL==" in note
    assert "==2 jam==" in note
    assert "\n1. Prepare the equipment.\n2. Verify the dose." in note
    assert 'title: "Chapter One"' in note
    assert "## Contents" in note
    assert "[[00 - Index]]" in note
    report = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    assert report["typography"]["chapters"] == 1
    assert report["figure_audit"]["source_captions"] == 1
    assert any(change["rule"] == "outline_sequence" for change in report["typography"]["changes"])


def test_prepare_entrypoint_keeps_every_fragment_in_continuation_chain(tmp_path):
    parts = [
        "The first fragment starts a longer sentence with a reference to the",
        "middle fragment that describes the next part and points to the",
        "last fragment.",
    ]
    doc = Document("Synthetic", "synthetic.pdf", "b" * 64, "pdf", [
        Block(str(index), 1, "paragraph", text, 1) for index, text in enumerate(parts)
    ], [], ["Chapter"])

    def reviewer(prompt):
        items = json.loads(prompt.split("\n", 1)[1])
        next_id = {"0": "1", "1": "2"}
        return {"joins": {item["key"]: next_id.get(item["cut_id"]) for item in items}}

    report = repair_continuations(doc, [reviewer, reviewer], tmp_path / "continuations.json")

    assert [block.text for block in doc.blocks] == [" ".join(parts)]
    assert len(report["applied"]) == 2
    assert report["pending"] == []


def test_prepare_entrypoint_reports_malformed_continuation_response(tmp_path):
    parts = [
        "The first fragment starts a longer sentence with a reference to the",
        "last fragment.",
    ]
    doc = Document("Synthetic", "synthetic.pdf", "b" * 64, "pdf", [
        Block(str(index), 1, "paragraph", text, 1) for index, text in enumerate(parts)
    ], [], ["Chapter"])

    report = repair_continuations(
        doc, [lambda _: {"joins": [1]}, lambda _: {"joins": "invalid"}],
        tmp_path / "continuations.json",
    )

    assert [block.text for block in doc.blocks] == parts
    assert report["pending"] == ["0"]
    assert report["applied"] == []


def test_prepare_entrypoint_reviews_identical_cuts_independently(tmp_path):
    cut = "Both paragraphs end with exactly the same unfinished reference to the"
    doc = Document("Synthetic", "synthetic.pdf", "b" * 64, "pdf", [
        Block("first", 1, "paragraph", cut, 1),
        Block("second", 1, "paragraph", cut, 1),
        Block("tail", 1, "paragraph", "remaining fragment.", 1),
    ], [], ["Chapter"])
    reviewed = []

    def reviewer(prompt):
        items = json.loads(prompt.split("\n", 1)[1])
        reviewed.append([item["cut_id"] for item in items])
        return {"joins": {}}

    repair_continuations(doc, [reviewer, reviewer], tmp_path / "continuations.json")

    assert reviewed == [["first", "second"], ["first", "second"]]


def test_prepare_entrypoint_applies_only_unanimous_cached_continuations(tmp_path):
    doc = Document("Synthetic", "synthetic.pdf", "b" * 64, "pdf", [
        Block("cut", 1, "paragraph",
              "The treatment should be selected after careful consideration of the clinical findings", 1),
        Block("next", 1, "paragraph", "according to the patient's response.", 2),
    ], [], ["Chapter"])
    calls = []

    def reviewer(prompt):
        calls.append(prompt)
        payload = json.loads(prompt.split("\n", 1)[1])
        return {"joins": {item["key"]: "next" for item in payload}}

    cache = tmp_path / "continuations.json"
    report = repair_continuations(doc, [reviewer, reviewer], cache)
    assert len(report["applied"]) == 1
    assert "according to the patient's response." in doc.blocks[0].text
    assert len(doc.blocks) == 1
    assert len(calls) == 2
    assert any("source text retained" in warning for warning in doc.warnings)

    untouched = Document("Synthetic", "synthetic.pdf", "b" * 64, "pdf", [
        Block("cut", 1, "paragraph",
              "The treatment should be selected after careful consideration of the clinical findings", 1),
        Block("next", 1, "paragraph", "according to the patient's response.", 2),
    ], [], ["Chapter"])
    calls.clear()
    second = repair_continuations(untouched, [reviewer, reviewer], cache)
    assert len(second["applied"]) == 1
    assert not calls  # the content-hash keyed decision is reused


def test_emphasis_keeps_markdown_delimiters_and_links_untouched():
    from translate_any_book.enrich import emphasize
    text = "| Dose | Value |\n| --- | --- |\n| **Initial** | 10 mg |\n> [!note] Give 5 mL via [this link](https://example.test/10-mg)."
    out = emphasize(text, {"warning_words": ["note"], "measure_units": []})
    assert "| ==10 mg== |" in out
    assert "> [!note] Give ==5 mL== via [this link](https://example.test/10-mg)." in out
    assert "**Initial**" in out
