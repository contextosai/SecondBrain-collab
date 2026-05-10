from __future__ import annotations
import pytest

import json
from unittest.mock import MagicMock

from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_autotune_list_and_validate_json(test_env) -> None:
    _ = test_env
    result = runner.invoke(app, ["autotune", "list", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert any(item["name"] == "vault_retrieval" for item in payload)

    validate = runner.invoke(app, ["autotune", "validate", "vault_retrieval", "--json"])
    assert validate.exit_code == 0
    validate_payload = json.loads(validate.stdout)
    assert validate_payload["ok"] is True


def test_autotune_run_dry_run_and_report_json(test_env) -> None:
    _ = test_env
    result = runner.invoke(
        app,
        ["autotune", "run", "vault_retrieval", "--dry-run", "--attempts", "1", "--json"],
    )
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["lane"] == "vault_retrieval"
    assert payload["attempts_completed"] == 1
    run_id = payload["runs"][0]["run_id"]

    report = runner.invoke(app, ["autotune", "report", "vault_retrieval", "--json"])
    assert report.exit_code == 0
    report_payload = json.loads(report.stdout)
    assert report_payload["lane"] == "vault_retrieval"

    experience = runner.invoke(
        app,
        ["autotune", "experience", "show", "vault_retrieval", run_id, "--json"],
    )
    assert experience.exit_code == 0
    experience_payload = json.loads(experience.stdout)
    assert experience_payload["run_id"] == run_id
    assert experience_payload["score_file"]


def test_autotune_run_ignore_pause_flag_passed(monkeypatch) -> None:
    captured: dict[str, object] = {}

    fake_result = MagicMock()
    fake_result.model_dump.return_value = {"lane": "vault_retrieval", "attempts_completed": 1}
    fake_runner = MagicMock()
    fake_runner.run.side_effect = lambda **kwargs: captured.update(kwargs) or fake_result

    monkeypatch.setattr("brain.autotune.cli._runner", lambda: fake_runner)
    result = runner.invoke(
        app,
        ["autotune", "run", "vault_retrieval", "--dry-run", "--ignore-pause", "--json"],
    )

    assert result.exit_code == 0
    assert captured["ignore_pause"] is True


def test_autotune_improve_ignore_pause_flag_passed(monkeypatch) -> None:
    captured: dict[str, object] = {}

    fake_cycle_result = MagicMock()
    fake_cycle_result.to_dict.return_value = {"cycle_id": "x", "runs_executed": []}
    fake_orchestrator = MagicMock()
    fake_orchestrator.cycle.side_effect = lambda **kwargs: (
        captured.update(kwargs) or fake_cycle_result
    )

    monkeypatch.setattr("brain.autotune.cli._runner", lambda: MagicMock(store=MagicMock()))
    monkeypatch.setattr(
        "brain.autotune.cli.SelfImprovementOrchestrator",
        lambda **kwargs: fake_orchestrator,
    )

    result = runner.invoke(app, ["autotune", "improve", "--ignore-pause", "--json"])

    assert result.exit_code == 0
    assert captured["ignore_pause"] is True
