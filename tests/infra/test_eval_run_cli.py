"""CLI tests for `sb eval run`."""

from __future__ import annotations
import pytest

import json

from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_eval_run_json(test_env) -> None:
    _ = test_env
    result = runner.invoke(app, ["eval", "run", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["suite"] == "goldens"
    assert payload["failed"] == 0
    assert payload["total"] >= 2
