"""Guardrails that keep UI CLI schema synchronized with Typer help output."""

from __future__ import annotations
import pytest

import hashlib
import json
from copy import deepcopy

from typer.testing import CliRunner

from brain.cli import app
from brain.cli import ui_schema as cli_ui_schema
from brain.ui_schema import CLI_SCHEMA_PATH, generate_cli_schema, load_cli_schema

pytestmark = [pytest.mark.integration]


def _digest(payload: dict) -> str:
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def test_cli_schema_file_exists() -> None:
    assert CLI_SCHEMA_PATH.exists(), f"missing CLI schema file: {CLI_SCHEMA_PATH}"


def test_cli_schema_matches_generated_snapshot() -> None:
    committed = load_cli_schema(CLI_SCHEMA_PATH)
    generated = generate_cli_schema()
    assert committed == generated, (
        "CLI schema drift detected. "
        "Regenerate with `sb ui-schema --write-default`. "
        f"committed={_digest(committed)} generated={_digest(generated)}"
    )


def test_ui_schema_check_command_passes_for_committed_schema() -> None:
    result = CliRunner().invoke(app, ["ui-schema", "--check"])

    assert result.exit_code == 0, result.output


def test_ui_schema_check_command_reports_drift(monkeypatch) -> None:
    drifted = deepcopy(load_cli_schema(CLI_SCHEMA_PATH))
    drifted["stats"] = {**drifted["stats"], "total": drifted["stats"]["total"] + 1}
    monkeypatch.setattr(cli_ui_schema, "generate_cli_schema", lambda: drifted)

    result = CliRunner().invoke(app, ["ui-schema", "--check"])

    assert result.exit_code == 1
    assert "CLI schema drift detected" in result.output
    assert "sb ui-schema --write-default" in result.output
