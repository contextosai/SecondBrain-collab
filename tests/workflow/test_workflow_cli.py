"""CLI tests for new workflow commands."""

from __future__ import annotations
import pytest

import json

from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]


runner = CliRunner()


class _FakeRunner:
    def run(self, *, workflow, inputs, session_id=None, trace_id=None):  # noqa: ANN001
        _ = (workflow, inputs, session_id, trace_id)
        return {
            "run_id": "wfr_test",
            "workflow_id": "weekly_report",
            "status": "completed",
            "assumptions": [],
            "context_sources": [],
            "tool_calls": [],
            "artifacts": ["/tmp/out/workflows/wfr_test/result.md"],
        }


def test_workflow_list_and_show_json(test_env) -> None:
    _ = test_env
    listed = runner.invoke(app, ["workflow", "list", "--json"])
    assert listed.exit_code == 0
    payload = json.loads(listed.stdout)
    assert any(item["id"] == "weekly_report" for item in payload)

    shown = runner.invoke(app, ["workflow", "show", "weekly_report", "--json"])
    assert shown.exit_code == 0
    show_payload = json.loads(shown.stdout)
    assert show_payload["id"] == "weekly_report"


def test_workflow_lint_and_run(monkeypatch, test_env) -> None:
    _ = test_env
    linted = runner.invoke(app, ["workflow", "lint"])
    assert linted.exit_code == 0

    monkeypatch.setattr("brain.cli.workflow._build_runner", lambda settings: _FakeRunner())
    ran = runner.invoke(
        app,
        ["workflow", "run", "weekly_report", "--input", "report_focus=integrations", "--json"],
    )
    assert ran.exit_code == 0
    payload = json.loads(ran.stdout)
    assert payload["status"] == "completed"


def test_workflow_enable_disable(test_env) -> None:
    _ = test_env
    disabled = runner.invoke(app, ["workflow", "disable", "weekly_report"])
    assert disabled.exit_code == 0
    enabled = runner.invoke(app, ["workflow", "enable", "weekly_report"])
    assert enabled.exit_code == 0
