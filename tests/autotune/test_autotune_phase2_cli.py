from __future__ import annotations
import pytest

import json

from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_autotune_phase2_status_and_idea_commands(test_env) -> None:
    _ = test_env
    status = runner.invoke(app, ["autotune", "status", "--json"])
    assert status.exit_code == 0
    payload = json.loads(status.stdout)
    assert "lanes" in payload

    add = runner.invoke(
        app,
        [
            "autotune",
            "idea",
            "add",
            "vault_retrieval",
            "Boost exact title match",
            "--hypothesis",
            "Atlas owner queries should favor exact title docs.",
            "--target-file",
            "brain/retrieve/profile.yaml",
            "--json",
        ],
    )
    assert add.exit_code == 0
    idea_payload = json.loads(add.stdout)
    assert idea_payload["lane"] == "vault_retrieval"

    listed = runner.invoke(app, ["autotune", "idea", "list", "--lane", "vault_retrieval", "--json"])
    assert listed.exit_code == 0
    ideas = json.loads(listed.stdout)
    assert ideas


def test_autotune_phase2_session_and_prompt_lane_smoke(test_env) -> None:
    _ = test_env
    created = runner.invoke(
        app,
        [
            "autotune",
            "session",
            "create",
            "Prompt research",
            "--lane",
            "repl_prompt",
            "--max-total-runs",
            "1",
            "--json",
        ],
    )
    assert created.exit_code == 0
    session_payload = json.loads(created.stdout)
    assert session_payload["lanes"] == ["repl_prompt"]

    prompt_run = runner.invoke(
        app,
        [
            "autotune",
            "run",
            "repl_prompt",
            "--dry-run",
            "--attempts",
            "1",
            "--pack",
            "smoke",
            "--json",
        ],
    )
    assert prompt_run.exit_code == 0
    run_payload = json.loads(prompt_run.stdout)
    assert run_payload["lane"] == "repl_prompt"
    assert run_payload["attempts_completed"] == 1

    benchmark_report = runner.invoke(
        app, ["autotune", "benchmark", "report", "vault_retrieval", "--json"]
    )
    assert benchmark_report.exit_code == 0
    benchmark_payload = json.loads(benchmark_report.stdout)
    assert benchmark_payload["lane"] == "vault_retrieval"
