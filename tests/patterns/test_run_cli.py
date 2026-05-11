"""Tests for brain.cli.run_pattern — sb run CLI command."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]

runner = CliRunner()


def invoke(*args: str):
    return runner.invoke(app, ["run"] + list(args))


# ---------------------------------------------------------------------------
# Pattern dispatch
# ---------------------------------------------------------------------------


class TestRunCLIDispatch:
    def test_react_pattern_runs(self):
        result = invoke("react", "What is 2+2?")
        assert result.exit_code == 0

    def test_plan_pattern_runs(self):
        result = invoke("plan", "Plan a trip")
        assert result.exit_code == 0

    def test_reflexion_pattern_runs(self):
        result = invoke("reflexion", "Explain gravity")
        assert result.exit_code == 0

    def test_rag_pattern_runs(self):
        result = invoke("rag", "What is SecondBrain?")
        assert result.exit_code == 0

    def test_stream_pattern_runs(self):
        result = invoke("stream", "Hello")
        assert result.exit_code == 0

    def test_hitl_pattern_runs(self):
        result = invoke("hitl", "Do something")
        assert result.exit_code == 0

    def test_alias_re_works(self):
        result = invoke("re", "What is Python?")
        assert result.exit_code == 0

    def test_alias_ref_works(self):
        result = invoke("ref", "Explain RAG")
        assert result.exit_code == 0

    def test_unknown_pattern_exits_nonzero(self):
        result = invoke("nonexistent_pattern_xyz", "task")
        assert result.exit_code != 0

    def test_chain_without_flag_exits_nonzero(self):
        result = invoke("chain", "task")
        assert result.exit_code != 0

    def test_chain_with_flag_runs(self):
        result = invoke("chain", "task", "--chain", "rag,reflexion")
        assert result.exit_code == 0


# ---------------------------------------------------------------------------
# Output formats
# ---------------------------------------------------------------------------


class TestRunCLIOutput:
    def test_default_output_is_plaintext(self):
        result = invoke("react", "What is 2+2?")
        # Should NOT start with '{' (not JSON)
        assert result.exit_code == 0
        assert not result.output.strip().startswith("{")

    def test_json_flag_produces_json(self):
        result = invoke("react", "What is 2+2?", "--json")
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert "answer" in data
        assert "ok" in data
        assert "iterations" in data
        assert "elapsed_ms" in data

    def test_json_ok_field(self):
        result = invoke("rag", "What is SecondBrain?", "--json")
        data = json.loads(result.output)
        assert data["ok"] is True

    def test_json_verbose_includes_steps(self):
        result = invoke("react", "test", "--json", "--verbose")
        data = json.loads(result.output)
        assert "steps" in data
        assert isinstance(data["steps"], list)

    def test_verbose_without_json_exits_ok(self):
        result = invoke("react", "test", "--verbose")
        assert result.exit_code == 0


# ---------------------------------------------------------------------------
# Options
# ---------------------------------------------------------------------------


class TestRunCLIOptions:
    def test_max_steps_option(self):
        result = invoke("react", "test", "--max-steps", "3", "--json")
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["iterations"] <= 3

    def test_provider_local_explicit(self):
        result = invoke("react", "test", "--provider", "local", "--json")
        assert result.exit_code == 0

    def test_invalid_provider_falls_back(self):
        # Invalid provider → falls back to LocalEchoProvider, still runs
        result = invoke("react", "test", "--provider", "definitely_not_a_provider", "--json")
        assert result.exit_code == 0

    def test_trace_flag_runs(self):
        result = invoke("react", "test", "--trace", "--json")
        assert result.exit_code == 0
        data = json.loads(result.output)
        assert data["ok"] is True

    def test_help_shows_examples(self):
        result = runner.invoke(app, ["run", "--help"])
        assert "react" in result.output
        assert "provider" in result.output
