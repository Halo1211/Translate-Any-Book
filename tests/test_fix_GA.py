import sys
import json
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from translate_any_book import checks
from translate_any_book.enrich import polish_sample
from translate_any_book import layout_team


def test_identical_multiple_doses_do_not_report_cross_unit_changes():
    text = "Give 5 mg of drug A and 5 g of drug B."

    findings = checks.check_block(
        {"id": "b1", "kind": "paragraph", "text": text},
        text,
        src_lang="en",
        tgt_lang="en",
    )

    assert not any("unit changed" in finding["problem"] for finding in findings)


def test_unmatched_confusable_unit_is_still_reported_after_exact_match():
    findings = checks.check_block(
        {"id": "b1", "kind": "paragraph", "text": "Give 5 mg."},
        "Give 5 mg and 5 g.",
        src_lang="en",
        tgt_lang="en",
    )

    assert any(finding["severity"] == "critical" and "unit changed" in finding["problem"]
               for finding in findings)


def test_threshold_operator_remains_bound_to_its_number():
    findings = checks.check_block(
        {"id": "b1", "kind": "paragraph", "text": "Values must be >=5 and <=10."},
        "Values must be >=10 and <=5.",
        src_lang="en",
        tgt_lang="en",
    )

    assert any("threshold" in finding["problem"] for finding in findings)


def test_negation_without_target_language_coverage_requires_semantic_review():
    source = "Do not administer this drug."
    for language, affirmative in (
        ("fr", "Administrez ce médicament."),
        ("es", "Administre este medicamento."),
        ("ja", "この薬を投与してください。"),
    ):
        findings = checks.check_block(
            {"id": "b1", "kind": "paragraph", "text": source},
            affirmative,
            src_lang="en",
            tgt_lang=language,
        )

        assert any(
            finding["severity"] == "critical"
            and "negation" in finding["problem"]
            and "review" in finding["problem"]
            for finding in findings
        ), language


def test_polishing_is_not_saved_without_semantic_equivalence_review():
    source = "This medicine is safe for adults when taken as directed. " * 4
    draft = source

    class Ledger:
        saved = None

        def chunks(self, job_id, states):
            return [{
                "id": "c1",
                "blocks": [{"id": "b1", "kind": "paragraph", "text": source}],
                "translation": {"b1": draft},
            }]

        def job(self, job_id):
            return {"settings_json": '{"translation":{"source_language":"en","target_language":"en"}}'}

        def update_chunk(self, job_id, chunk_id, **fields):
            self.saved = fields.get("translation")

    class Provider:
        calls = 0

        def run(self, model, prompt, timeout):
            self.calls += 1
            if self.calls == 1:
                return type("Result", (), {
                    "text": json.dumps({"translations": [{"id": "b1", "text": source.replace("safe", "dangerous", 1)}]})
                })()
            return type("Result", (), {
                "text": json.dumps({"reviews": [{"id": "b1", "equivalent": False}]})
            })()

    ledger = Ledger()
    provider = Provider()

    report = polish_sample(ledger, "job1", provider, n=1, src_lang="en", tgt_lang="en")

    assert provider.calls == 2
    assert ledger.saved is None
    assert report["rejected"][0]["id"] == "b1"
    assert "semantic review" in report["rejected"][0]["detail"]


def test_ai_layout_rejects_reordered_prose():
    source = "John killed Mary."

    class Provider:
        def run(self, model, prompt, timeout):
            return type("Result", (), {"text": json.dumps({"md": "Mary killed John."})})()

    assert not layout_team._word_guard(source, "Mary killed John.")
    assert layout_team.ai_fix(source, Provider(), "m", 5) == source


def test_changed_only_settings_diff_works_without_provider_changes(tmp_path):
    from translate_any_book import config, settings_tools
    import yaml

    path = tmp_path / "settings.yaml"
    data = config.deep_merge(config.DEFAULTS, {"banner": {"enabled": False}})
    path.write_text(yaml.safe_dump(data), encoding="utf-8")

    assert settings_tools.diff(path) == {"banner": {"enabled": False}}


def test_usage_totals_use_complete_aggregates_not_bounded_history_scans(tmp_path):
    from translate_any_book.ledger import Ledger

    ledger = Ledger(tmp_path / "ledger.sqlite3")
    try:
        task = ledger.start_task("job1", "c1", "translator", "openai", "model", 1, 0, "sha")
        ledger.finish_task(
            "job1", task, "done",
            usage={"input_tokens": 12, "output_tokens": 7, "cost_usd": 0.125},
        )
        unknown = ledger.start_task("job1", "c1", "reviewer_1", "codex", "model", 1, 0, "sha")
        ledger.finish_task("job1", unknown, "done", usage={})
        ledger.event("job1", "review_cache_hit")

        def unexpected_scan(*args, **kwargs):
            raise AssertionError("usage totals must come from maintained aggregates")

        ledger.tasks = unexpected_scan
        ledger.events = unexpected_scan
        assert ledger.usage_totals("job1") == {
            "calls": 2,
            "input_tokens": 12,
            "output_tokens": 7,
            "cost_usd": 0.125,
            "cost_unknown_calls": 1,
            "review_calls_avoided": 1,
        }
    finally:
        ledger.close()
