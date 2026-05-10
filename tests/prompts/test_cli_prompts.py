from __future__ import annotations
import pytest

from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]

runner = CliRunner()


def test_prompts_list_command(test_env) -> None:
    result = runner.invoke(app, ["prompts", "list"])
    assert result.exit_code == 0
    assert "agent.profile.default" in result.stdout


def test_prompts_render_command(test_env) -> None:
    result = runner.invoke(
        app,
        [
            "prompts",
            "render",
            "planner.llm.user",
            "--vars",
            '{"goal":"Ship tests","available_tool_ids_json":"[]"}',
        ],
    )
    assert result.exit_code == 0
    assert "Ship tests" in result.stdout


def test_prompts_validate_command(test_env) -> None:
    result = runner.invoke(app, ["prompts", "validate"])
    assert result.exit_code == 0
    assert "validation passed" in result.stdout.lower()


def test_prompts_grep_command(test_env) -> None:
    result = runner.invoke(app, ["prompts", "grep", "task decomposition"])
    assert result.exit_code == 0
    assert "planner.llm.system" in result.stdout
