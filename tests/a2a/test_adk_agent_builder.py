"""Tests for ADK multi-agent builder blueprint/scaffold generation."""

from __future__ import annotations
import pytest

import json
from pathlib import Path

from typer.testing import CliRunner

from brain.agent.adk_builder import ADKAgentBuilder, adk_builder_runtime_available
from brain.cli import app

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_adk_builder_design_has_expected_stage_topology() -> None:
    builder = ADKAgentBuilder()
    blueprint = builder.design("Design an autonomous customer support agent builder.")

    assert blueprint.stages[0].roles == ("intake_architect",)
    assert blueprint.stages[1].mode == "parallel"
    assert set(blueprint.stages[1].roles) == {
        "role_designer",
        "workflow_architect",
        "toolsmith",
    }
    assert blueprint.roles[-1].role_id == "release_orchestrator"


def test_adk_builder_scaffold_writes_bundle(tmp_path) -> None:
    builder = ADKAgentBuilder()
    blueprint = builder.design(
        "Create a planning and execution agent builder.", name="agent-factory"
    )
    result = builder.scaffold(blueprint, output_dir=tmp_path)

    bundle = Path(result.bundle_dir)
    assert (bundle / "blueprint.json").exists()
    assert (bundle / "blueprint.md").exists()
    assert (bundle / "adk_team.py").exists()
    assert (bundle / "test_adk_team.py").exists()
    assert (bundle / "prompts" / "intake_architect.prompt.yaml").exists()
    assert len(result.written_files) >= 5

    payload = json.loads((bundle / "blueprint.json").read_text(encoding="utf-8"))
    assert payload["slug"] == "agent-factory"
    assert payload["roles"][0]["role_id"] == "intake_architect"


def test_adk_builder_scaffold_skips_existing_without_force(tmp_path) -> None:
    builder = ADKAgentBuilder()
    blueprint = builder.design("Build a reusable ADK team builder.", name="reusable-builder")
    first = builder.scaffold(blueprint, output_dir=tmp_path)
    second = builder.scaffold(blueprint, output_dir=tmp_path, force=False)

    assert first.written_files
    assert not second.written_files
    assert second.skipped_files


def test_adk_runtime_check_requires_google_api_key_when_requested(monkeypatch) -> None:
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    ok, reason = adk_builder_runtime_available(require_api_key=True)
    assert ok is False
    assert reason is not None
    assert "GOOGLE_API_KEY" in reason
    assert "scripts/sb-secrets set GOOGLE_API_KEY ..." in reason


def test_adk_runtime_check_accepts_legacy_gemini_api_key(monkeypatch) -> None:
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "legacy-key")
    ok, reason = adk_builder_runtime_available(require_api_key=True)
    assert ok is True or (reason is not None and "ADK runtime unavailable" in reason)


def test_agents_build_adk_cli_creates_bundle(test_env, tmp_path) -> None:
    _ = test_env
    result = runner.invoke(
        app,
        [
            "agents",
            "build-adk",
            "Design the best multi-agentic AI agent builder for SecondBrain using ADK.",
            "--name",
            "best-builder",
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 0
    bundle = tmp_path / "best-builder"
    assert (bundle / "blueprint.json").exists()
    assert (bundle / "adk_team.py").exists()


def test_agents_build_adk_cli_dry_run_json(test_env, tmp_path) -> None:
    _ = test_env
    result = runner.invoke(
        app,
        [
            "agents",
            "build-adk",
            "Plan a secure ADK builder for release workflows.",
            "--output-dir",
            str(tmp_path),
            "--dry-run",
            "--json",
        ],
    )
    assert result.exit_code == 0
    assert '"planned_files"' in result.stdout
    assert '"dry_run": true' in result.stdout
