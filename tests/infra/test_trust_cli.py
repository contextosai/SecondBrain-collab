"""CLI tests for privacy and permission trust surfaces."""

from __future__ import annotations
import pytest

import json
import re

from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _strip_ansi(text: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


def _load_json(stdout: str) -> dict:
    return json.loads(_strip_ansi(stdout).strip())


def test_privacy_audit_json_reports_trust_surfaces(test_env) -> None:
    _ = test_env
    result = runner.invoke(app, ["privacy", "audit", "--json"])
    assert result.exit_code == 0

    payload = _load_json(result.stdout)
    assert payload["version"] == 1
    assert payload["summary"]["permission_mode"] == "ask"
    assert payload["permissions"]["approval_mode"] == "safe"
    assert "paths" in payload
    assert "network" in payload
    assert "approvals" in payload
    assert "tool_surface" in payload
    assert "default" in payload["tool_surface"]["profiles"]

    provider_keys = payload["secrets"]["known_provider_keys"]
    assert provider_keys
    assert all("preview" not in row for row in provider_keys)
    assert {"name", "source", "configured"} <= set(provider_keys[0])


def test_privacy_audit_json_honors_approval_mode_override(test_env) -> None:
    _ = test_env
    result = runner.invoke(app, ["privacy", "audit", "--approval-mode", "read_only", "--json"])
    assert result.exit_code == 0

    payload = _load_json(result.stdout)
    assert payload["summary"]["permission_mode"] == "plan"
    assert payload["summary"]["approval_mode"] == "read_only"
    assert payload["permissions"]["mode_source"] == "approval_mode"


def test_privacy_audit_warns_for_full_approval_override(test_env) -> None:
    _ = test_env
    result = runner.invoke(app, ["privacy", "audit", "--approval-mode", "full", "--json"])
    assert result.exit_code == 0

    payload = _load_json(result.stdout)
    assert payload["summary"]["permission_mode"] == "auto_edit"
    codes = {finding["code"] for finding in payload["findings"]}
    assert "full_approval_mode" in codes


def test_privacy_audit_human_output(test_env) -> None:
    _ = test_env
    result = runner.invoke(app, ["privacy", "audit"])
    assert result.exit_code == 0
    output = _strip_ansi(result.stdout)
    assert "Privacy Audit" in output
    assert "Local Data Roots" in output
    assert "Recommendations" in output


def test_explain_permissions_json_contract(test_env) -> None:
    _ = test_env
    result = runner.invoke(app, ["explain-permissions", "--json"])
    assert result.exit_code == 0

    payload = _load_json(result.stdout)
    assert payload["version"] == 1
    assert payload["effective"]["permission_mode"] == "ask"
    assert payload["effective"]["approval_mode"] == "safe"
    aliases = {row["approval_mode"]: row["permission_mode"] for row in payload["mode_aliases"]}
    assert aliases == {
        "read_only": "plan",
        "safe": "ask",
        "full": "auto_edit",
    }
    classes = {row["class"]: row["effective_default"] for row in payload["action_classes"]}
    assert classes["local_write"] == "requires confirmation"
    assert "privacy_audit" in payload["inspection_commands"]


def test_explain_permissions_human_output(test_env) -> None:
    _ = test_env
    result = runner.invoke(app, ["explain-permissions", "--approval-mode", "full"])
    assert result.exit_code == 0
    output = _strip_ansi(result.stdout)
    assert "Permission Explanation" in output
    assert "Action Classes" in output
    assert "permission=auto_edit approval=full" in output
