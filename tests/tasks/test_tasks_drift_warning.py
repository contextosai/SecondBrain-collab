"""Tests for codified-context drift preflight behavior in tasks commands."""

from __future__ import annotations
import pytest

from typer.testing import CliRunner

from brain.cli import app
from brain.context.models import DriftReport, DriftSubsystem

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _warning_report(strict: bool) -> DriftReport:
    return DriftReport(
        status="warning",
        base_ref="HEAD~1",
        changed_files=["brain/orchestrator/runtime.py"],
        stale_subsystems=[
            DriftSubsystem(
                subsystem_id="orchestrator",
                changed_source_files=["brain/orchestrator/runtime.py"],
                spec_docs=["docs/contextos_to_secondbrain_mapping.md"],
                changed_spec_docs=[],
            )
        ],
        strict_blocked=strict,
    )


def test_tasks_plan_warns_but_allows_without_strict(monkeypatch, test_env) -> None:
    _ = test_env

    def _fake_detect(self, base_ref: str, strict: bool = False):
        _ = (self, base_ref)
        return _warning_report(strict=strict)

    monkeypatch.setattr("brain.cli.tasks.ContextDriftDetector.detect", _fake_detect)

    result = runner.invoke(app, ["tasks", "plan", "Prepare sprint plan", "--json"])
    assert result.exit_code == 0
    assert "drift warning" in result.stdout.lower()


def test_tasks_plan_blocks_with_strict(monkeypatch, test_env) -> None:
    _ = test_env

    def _fake_detect(self, base_ref: str, strict: bool = False):
        _ = (self, base_ref)
        return _warning_report(strict=strict)

    monkeypatch.setattr("brain.cli.tasks.ContextDriftDetector.detect", _fake_detect)

    result = runner.invoke(app, ["tasks", "plan", "Prepare sprint plan", "--strict", "--json"])
    assert result.exit_code == 1
    assert "strict mode enabled" in result.stdout.lower()
