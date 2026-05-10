from __future__ import annotations
import pytest

import json

from typer.testing import CliRunner

from brain.autotune.schemas import BenchmarkCandidate, PromotionBundle
from brain.autotune.store import AutotuneStore
from brain.cli import app
from brain.config import get_settings
from brain.state import run_migrations

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _payload(stdout: str) -> dict[str, object] | list[object]:
    return json.loads(stdout.strip())


def _store() -> AutotuneStore:
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    return AutotuneStore(
        db_path=settings.paths.db_path,
        artifacts_root=settings.paths.state_dir / "artifacts" / "autotune",
    )


def test_review_build_and_promotion_decision_cli(test_env) -> None:
    store = _store()
    store.save_promotion_bundle(
        PromotionBundle(
            promotion_id="promo-cli-1",
            lane="repl_prompt",
            run_id="run-cli-1",
            best_commit="def",
            parent_commit="abc",
            metrics_before={"prompt_task_success_rate": 0.7},
            metrics_after={"prompt_task_success_rate": 0.9},
            review_priority=8.0,
            confirmation_status="passed",
        )
    )

    built = runner.invoke(app, ["autotune", "review", "build", "--json"])
    assert built.exit_code == 0
    paths = _payload(built.stdout)
    assert isinstance(paths, dict)
    assert "page:index" in paths

    approved = runner.invoke(
        app,
        ["autotune", "promotion", "approve", "promo-cli-1", "--notes", "ship for review", "--json"],
    )
    assert approved.exit_code == 0
    payload = _payload(approved.stdout)
    assert isinstance(payload, dict)
    assert payload["review_state"] == "approved"


def test_benchmark_enrich_duplicate_and_report_cli(test_env) -> None:
    store = _store()
    store.save_benchmark_candidate(
        BenchmarkCandidate(
            candidate_id="bc-cli-1",
            lane="repl_prompt",
            source="repl",
            source_type="repl_transcript",
            query="Need JSON output",
            user_input="Need JSON output",
            normalized_input="need json output",
            origin="real_failure",
            failure_type="schema_violation",
            severity=4,
            status="pending_triage",
        )
    )
    store.save_benchmark_candidate(
        BenchmarkCandidate(
            candidate_id="bc-cli-2",
            lane="repl_prompt",
            source="repl",
            query="Need JSON output duplicate",
            origin="real_failure",
            failure_type="schema_violation",
            severity=3,
            status="pending_triage",
        )
    )

    enriched = runner.invoke(
        app,
        [
            "autotune",
            "benchmark",
            "enrich",
            "bc-cli-1",
            "--expected-property",
            "complete_answer",
            "--output-schema",
            "json_object",
            "--pack-suggestion",
            "hard",
            "--json",
        ],
    )
    assert enriched.exit_code == 0
    enriched_payload = _payload(enriched.stdout)
    assert isinstance(enriched_payload, dict)
    assert enriched_payload["status"] == "triaged"

    duplicate = runner.invoke(
        app,
        ["autotune", "benchmark", "duplicate", "bc-cli-2", "--of", "bc-cli-1", "--json"],
    )
    assert duplicate.exit_code == 0
    duplicate_payload = _payload(duplicate.stdout)
    assert isinstance(duplicate_payload, dict)
    assert duplicate_payload["status"] == "duplicate"

    report = runner.invoke(app, ["autotune", "benchmark", "report", "repl_prompt", "--json"])
    assert report.exit_code == 0
    report_payload = _payload(report.stdout)
    assert isinstance(report_payload, dict)
    assert "origin_counts" in report_payload
    assert "triage_priority" in report_payload
