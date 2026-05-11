from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_research_summarize_llm_mode_for_local_file(test_env, tmp_path):
    _ = test_env
    note = tmp_path / "note.md"
    note.write_text("# Title\n\nImportant finding.\nSecond point.\n", encoding="utf-8")

    fake_provider = SimpleNamespace(
        generate=lambda **kwargs: SimpleNamespace(text="LLM summary output")
    )
    with patch("brain.cli.research._get_provider", return_value=fake_provider):
        result = runner.invoke(
            app,
            ["research", "summarize", str(note), "--mode", "llm"],
        )
    assert result.exit_code == 0
    assert "LLM summary output" in result.stdout


def test_research_summarize_stats_fallback_json(test_env, tmp_path):
    _ = test_env
    note = tmp_path / "note.md"
    note.write_text("# Title\n\nLine one.\nLine two.\n", encoding="utf-8")

    result = runner.invoke(
        app,
        ["research", "summarize", str(note), "--mode", "stats", "--json"],
    )
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["mode"] == "stats"
    assert payload["summary"]
