"""CLI tests for plugin manifest commands."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from brain.cli import app

pytestmark = [pytest.mark.integration]

runner = CliRunner()


def test_plugins_list_json_includes_teams(test_env) -> None:
    result = runner.invoke(app, ["plugins", "list", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    plugin_ids = {item["plugin_id"] for item in payload["plugins"]}
    assert "teams" in plugin_ids


def test_plugins_show_teams_reports_external_write(test_env) -> None:
    result = runner.invoke(app, ["plugins", "show", "teams", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    sends = {
        item["tool_id"]: item
        for item in payload["capabilities"]
        if item["side_effect"] == "external_write"
    }
    assert sends["teams.chat.message.send"]["approval_required"] is True
    assert sends["teams.channel.message.send"]["approval_required"] is True
    assert sends["teams.channel.message.reply.send"]["approval_required"] is True
    assert sends["teams.planner.task.create"]["approval_required"] is True
    assert sends["teams.planner.task.update"]["approval_required"] is True
    assert sends["teams.planner.task.delete"]["approval_required"] is True
    assert sends["teams.planner.task.details.update"]["approval_required"] is True


def test_plugins_validate_reports_ok(test_env) -> None:
    result = runner.invoke(app, ["plugins", "validate", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["plugin_count"] >= 1
    assert payload["errors"] == []


def test_plugins_enable_disable_updates_local_state(test_env) -> None:
    disabled = runner.invoke(app, ["plugins", "disable", "teams", "--json"])
    status = runner.invoke(app, ["plugins", "status", "teams", "--json"])
    enabled = runner.invoke(app, ["plugins", "enable", "teams", "--json"])

    assert disabled.exit_code == 0
    assert json.loads(disabled.stdout)["enabled"] is False
    assert status.exit_code == 0
    assert json.loads(status.stdout)["plugins"][0]["enabled"] is False
    assert enabled.exit_code == 0
    assert json.loads(enabled.stdout)["enabled"] is True
