from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_decisions_extract_directory_batch_json(test_env, tmp_path):
    _ = test_env
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "a.md").write_text("DECISION: Use local tools\nRationale: safer\n", encoding="utf-8")
    (notes / "b.md").write_text("No decisions here\n", encoding="utf-8")

    result = runner.invoke(
        app,
        ["decisions", "extract", str(notes), "--json"],
    )
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["total"] == 1
    assert len(payload["files"]) == 2
