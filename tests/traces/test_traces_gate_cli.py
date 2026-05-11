"""CLI tests for trace-based release gating."""

from __future__ import annotations

import pytest
from typer.testing import CliRunner

from brain.cli import app
from brain.config import get_settings
from brain.obs import DecisionTraceStore
from brain.state import run_migrations

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_traces_gate_reports_hitl_when_empty(test_env) -> None:
    _ = test_env
    result = runner.invoke(app, ["traces", "gate", "--json"])
    assert result.exit_code == 0
    assert '"gate": "HITL"' in result.stdout


def test_traces_gate_reports_block_for_high_failure_rate(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    store = DecisionTraceStore(settings.paths.db_path)

    for idx in range(6):
        status = "failed" if idx < 3 else "completed"
        store.record(
            request_id=f"req_{idx}",
            task_graph_id=f"tg_{idx}",
            goal="Gate test",
            status=status,
            started_at=f"2026-02-09T10:00:0{idx}+00:00",
            ended_at=f"2026-02-09T10:00:1{idx}+00:00",
            latency_ms=100 + idx,
        )

    result = runner.invoke(app, ["traces", "gate", "--json", "--limit", "20"])
    assert result.exit_code == 0
    assert '"gate": "BLOCK"' in result.stdout


def test_traces_gate_reports_recursive_budget_block_metrics(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    store = DecisionTraceStore(settings.paths.db_path)

    for idx in range(5):
        metadata = {}
        status = "completed"
        if idx == 0:
            status = "blocked"
            metadata = {
                "institutional": {
                    "policy_decisions": [
                        {
                            "status": "deny",
                            "constraints": ["tool:spawn_subagent", "budget_guard:delegation"],
                        }
                    ]
                }
            }
        store.record(
            request_id=f"req_recursive_{idx}",
            task_graph_id=f"tg_recursive_{idx}",
            goal="Gate recursive budget test",
            status=status,
            started_at=f"2026-02-10T10:00:0{idx}+00:00",
            ended_at=f"2026-02-10T10:00:1{idx}+00:00",
            latency_ms=100 + idx,
            metadata=metadata,
        )

    result = runner.invoke(app, ["traces", "gate", "--json", "--limit", "20"])
    assert result.exit_code == 0
    assert '"recursive_budget_block_count": 1' in result.stdout
    assert '"recursive_budget_block_rate": 0.2' in result.stdout
