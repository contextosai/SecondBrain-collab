from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from brain.cli import app
from brain.config import get_settings
from brain.eval import EvalStore
from brain.obs import DecisionTraceStore
from brain.state import run_migrations

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_quality_cli_summary_and_runs_json(test_env) -> None:
    _ = test_env
    settings = get_settings()
    store = EvalStore(settings.paths.db_path)
    eval_run_id = store.start_run(suite="artifact")
    store.record_case(
        eval_run_id=eval_run_id,
        case_id="artifact_case",
        status="passed",
        expected={"ok": True},
        actual={"ok": True},
        metrics={"rowset_ok": True},
        reason="ok",
    )
    store.finish_run(
        eval_run_id=eval_run_id, status="passed", summary={"total": 1, "passed": 1, "failed": 0}
    )

    summary = runner.invoke(app, ["quality", "summary", "--json"])
    assert summary.exit_code == 0
    summary_payload = json.loads(summary.stdout)
    assert "latest_gate" in summary_payload
    assert "recent_runs" in summary_payload

    runs = runner.invoke(app, ["quality", "runs", "--json"])
    assert runs.exit_code == 0
    runs_payload = json.loads(runs.stdout)
    assert any(row["ref"]["source_kind"] == "suite_artifact" for row in runs_payload["runs"])


def test_quality_cli_lists_and_promotes_replay_cases(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    trace_store = DecisionTraceStore(settings.paths.db_path)
    trace_store.record(
        request_id="req_quality_cli_replay",
        task_graph_id="task_quality_cli_replay",
        goal="CLI replay promotion",
        status="failed",
        started_at="2026-04-09T00:00:00+00:00",
        ended_at="2026-04-09T00:00:01+00:00",
        latency_ms=100,
        session_id="quality-cli-replay-session",
        metadata={"route": "repl_prompt"},
    )

    listed = runner.invoke(app, ["quality", "replay-cases", "--json"])
    assert listed.exit_code == 0
    listed_payload = json.loads(listed.stdout)
    case_id = listed_payload["replay_cases"][0]["case_id"]

    promoted = runner.invoke(app, ["quality", "promote-replay", case_id, "--json"])
    assert promoted.exit_code == 0
    promoted_payload = json.loads(promoted.stdout)
    assert promoted_payload["status"] == "promoted"
    assert promoted_payload["target_suite"] == "internal_replay:repl_prompt"

    replayed = runner.invoke(app, ["quality", "run-replay", case_id, "--json"])
    assert replayed.exit_code == 0
    replayed_payload = json.loads(replayed.stdout)
    assert replayed_payload["status"] == "failed"
    assert replayed_payload["result"]["adapter"] == "decision_trace"
    assert replayed_payload["result"]["runnable"] is True


def test_quality_harness_cli_json_surfaces(test_env, monkeypatch) -> None:
    temp_dir = test_env["temp_dir"]
    monkeypatch.chdir(temp_dir)
    target = temp_dir / "brain" / "runtime" / "danger.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        """
import subprocess

subprocess.run(["echo", "unsafe"])
""".strip(),
        encoding="utf-8",
    )

    audit = runner.invoke(app, ["quality", "harness", "audit", "--changed-only", "--json"])
    assert audit.exit_code == 0
    audit_payload = json.loads(audit.stdout)
    assert "findings" in audit_payload
    assert "summary" in audit_payload
    assert "docs_hygiene" in audit_payload
    assert "docs_hygiene_count" in audit_payload["summary"]

    review = runner.invoke(
        app,
        [
            "quality",
            "harness",
            "review",
            "--role",
            "reliability",
            "--changed-only",
            "--json",
        ],
    )
    assert review.exit_code == 0
    review_payload = json.loads(review.stdout)
    assert review_payload["role"] == "reliability"
    assert "changed_files" in review_payload

    gc = runner.invoke(app, ["quality", "harness", "gc", "--last", "7d", "--json"])
    assert gc.exit_code == 0
    gc_payload = json.loads(gc.stdout)
    assert gc_payload["lookback"] == "7d"
    assert "proposals" in gc_payload

    scan = runner.invoke(
        app,
        ["quality", "harness", "scan", "--filter", "brain/runtime", "--json"],
    )
    assert scan.exit_code == 0
    scan_payload = json.loads(scan.stdout)
    assert scan_payload["stats"]["candidates_found"] >= 1

    process = runner.invoke(app, ["quality", "harness", "process", "--json"])
    assert process.exit_code == 0
    process_payload = json.loads(process.stdout)
    assert process_payload["stats"]["findings"] >= 1

    revalidate = runner.invoke(app, ["quality", "harness", "revalidate", "--json"])
    assert revalidate.exit_code == 0
    assert "verdict_counts" in json.loads(revalidate.stdout)["stats"]

    enrich = runner.invoke(app, ["quality", "harness", "enrich", "--json"])
    assert enrich.exit_code == 0
    assert json.loads(enrich.stdout)["stats"]["records_enriched"] >= 1

    status = runner.invoke(app, ["quality", "harness", "status", "--json"])
    assert status.exit_code == 0
    status_payload = json.loads(status.stdout)
    assert status_payload["findings"]["total"] >= 1

    export = runner.invoke(app, ["quality", "harness", "export", "--format", "json"])
    assert export.exit_code == 0
    export_payload = json.loads(export.stdout)
    assert export_payload["status"]["findings"]["total"] >= 1
