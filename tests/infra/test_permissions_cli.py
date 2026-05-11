"""CLI tests for permission mode inspection and policy checks."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _load_json(stdout: str) -> dict:
    return json.loads(stdout.strip())


def test_permissions_summary_json(test_env):
    _ = test_env
    result = runner.invoke(app, ["permissions", "--json"])
    assert result.exit_code == 0
    payload = _load_json(result.stdout)
    assert payload["permission_mode"] == "ask"
    assert "ingest" in payload["allowed_capabilities"]


def test_permissions_check_requires_confirmation_for_write_in_ask_mode(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        ["permissions", "--check", "ingest", "--args-json", '{"path":"vault"}', "--json"],
    )
    assert result.exit_code == 0
    payload = _load_json(result.stdout)
    check = payload["check"]
    assert check["allowed"] is False
    assert check["require_confirmation"] is True


def test_permissions_check_allows_confirmed_write(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        [
            "permissions",
            "--check",
            "ingest",
            "--args-json",
            '{"path":"vault"}',
            "--confirm-write",
            "--json",
        ],
    )
    assert result.exit_code == 0
    payload = _load_json(result.stdout)
    check = payload["check"]
    assert check["allowed"] is True
    assert check["require_confirmation"] is False


def test_permissions_check_plan_mode_blocks_write(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        [
            "permissions",
            "--permission-mode",
            "plan",
            "--check",
            "ingest",
            "--args-json",
            '{"path":"vault"}',
            "--confirm-write",
            "--json",
        ],
    )
    assert result.exit_code == 0
    payload = _load_json(result.stdout)
    check = payload["check"]
    assert check["allowed"] is False
    assert check["require_confirmation"] is False
    assert "plan mode" in check["reason"].lower()


def test_permissions_check_read_only_approval_mode_blocks_write(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        [
            "permissions",
            "--approval-mode",
            "read_only",
            "--check",
            "ingest",
            "--args-json",
            '{"path":"vault"}',
            "--json",
        ],
    )
    assert result.exit_code == 0
    payload = _load_json(result.stdout)
    assert payload["approval_mode"] == "read_only"
    check = payload["check"]
    assert check["allowed"] is False
    assert "plan mode" in check["reason"].lower()


def test_permissions_check_full_approval_mode_allows_write_without_confirmation(test_env):
    _ = test_env
    result = runner.invoke(
        app,
        [
            "permissions",
            "--approval-mode",
            "full",
            "--check",
            "ingest",
            "--args-json",
            '{"path":"vault"}',
            "--json",
        ],
    )
    assert result.exit_code == 0
    payload = _load_json(result.stdout)
    assert payload["approval_mode"] == "full"
    check = payload["check"]
    assert check["allowed"] is True
    assert check["require_confirmation"] is False


def test_permissions_check_rejects_invalid_args_json(test_env):
    _ = test_env
    result = runner.invoke(app, ["permissions", "--check", "ingest", "--args-json", "{bad"])
    assert result.exit_code == 1
    assert "Invalid --args-json" in result.stdout
