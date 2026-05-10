"""Tests for developer review workflow."""

from __future__ import annotations
import pytest

import json
import subprocess
from pathlib import Path

from typer.testing import CliRunner

from brain.cli import app
from brain.dev.review import (
    ReviewFinding,
    ReviewReport,
    ReviewStepResult,
    _failure_detail,
    run_review,
)

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_run_review_generates_prioritized_findings(monkeypatch, tmp_path):
    def fake_module_available(module_name: str) -> bool:
        return module_name in {"pytest", "ruff"}

    def fake_run(cmd, cwd, capture_output, text, timeout, env):  # noqa: ANN001
        _ = (cwd, capture_output, text, timeout, env)
        if cmd[1:4] == ["-m", "ruff", "check"]:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="lint error: F401")
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    monkeypatch.setattr("brain.dev.review._module_available", fake_module_available)
    monkeypatch.setattr("brain.dev.review.subprocess.run", fake_run)

    report = run_review(cwd=tmp_path)
    assert report.ok is False
    assert report.findings
    assert report.findings[0].step_id == "lint"
    assert report.findings[0].priority == 2
    assert "lint error" in report.findings[0].detail


def test_failure_detail_skips_pytest_xdist_progress_noise():
    result = ReviewStepResult(
        step_id="tests",
        title="Tests",
        status="failed",
        command=("python", "-m", "pytest", "-q"),
        exit_code=1,
        duration_ms=10,
        stdout="bringing up nodes...\nbringing up nodes...\nFAILED tests/foo.py::test_bar",
        stderr="",
    )

    assert _failure_detail(result) == "FAILED tests/foo.py::test_bar"


def test_dev_review_cli_json_exits_nonzero_when_report_fails(monkeypatch, test_env):
    _ = test_env
    failing_report = ReviewReport(
        project_root=Path("/tmp/repo"),
        steps=(
            ReviewStepResult(
                step_id="tests",
                title="Tests",
                status="failed",
                command=("pytest", "-q"),
                exit_code=1,
                duration_ms=123,
                stdout="",
                stderr="1 failed",
            ),
        ),
        findings=(
            ReviewFinding(
                priority=1, step_id="tests", title="[P1] Tests failed", detail="1 failed"
            ),
        ),
    )
    monkeypatch.setattr("brain.cli.dev.run_review", lambda cwd, timeout_s: failing_report)

    result = runner.invoke(app, ["dev", "review", "--json"])
    assert result.exit_code == 1
    payload = json.loads(result.stdout.strip())
    assert payload["ok"] is False
    assert payload["findings"][0]["step_id"] == "tests"
