"""CLI tests for the doctor command namespace."""

from __future__ import annotations

import pytest
from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def test_doctor_root_command_still_runs(test_env):
    _ = test_env
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code in {0, 1}
    assert "SecondBrain Doctor" in result.stdout


def test_doctor_split_state_subcommand_is_registered(test_env):
    _ = test_env
    result = runner.invoke(app, ["doctor", "split-state", "--check"])
    assert result.exit_code == 0
    assert "State Split (check)" in result.stdout
