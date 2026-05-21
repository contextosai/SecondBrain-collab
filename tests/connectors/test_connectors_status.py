"""Tests for `sb connectors status` command."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from typer.testing import CliRunner

pytestmark = [pytest.mark.integration]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_settings(tmp_path: Path, monkeypatch=None):
    """Build a minimal mock settings object for connectors status."""
    settings = MagicMock()

    # Gmail
    settings.connectors.gmail.credentials_path = str(tmp_path / "gmail_creds.json")
    settings.connectors.gmail.token_path = str(tmp_path / "gmail_token.json")

    # GCal
    settings.connectors.gcal.credentials_path = str(tmp_path / "gmail_creds.json")
    settings.connectors.gcal.token_path = str(tmp_path / "gcal_token.json")

    # Slack
    settings.connectors.slack.bot_token_env = "SLACK_BOT_TOKEN"

    # Teams
    settings.connectors.teams.auth_provider = "keychain"
    settings.connectors.teams.token_env = "TEAMS_GRAPH_TOKEN"
    settings.connectors.teams.base_url = "https://graph.microsoft.com/v1.0"
    settings.connectors.teams.azure_cli_timeout_s = 15
    settings.connectors.teams.enabled = False

    # Microsoft 365
    settings.connectors.microsoft365.auth_provider = "keychain"
    settings.connectors.microsoft365.token_env = "M365_GRAPH_TOKEN"
    settings.connectors.microsoft365.fallback_token_envs = []
    settings.connectors.microsoft365.base_url = "https://graph.microsoft.com/v1.0"
    settings.connectors.microsoft365.azure_cli_timeout_s = 15
    settings.connectors.microsoft365.oauth_client_id = ""
    settings.connectors.microsoft365.oauth_client_id_env = "M365_GRAPH_CLIENT_ID"
    settings.connectors.microsoft365.oauth_tenant = "organizations"
    settings.connectors.microsoft365.oauth_scopes = ["User.Read", "Mail.Read"]
    settings.connectors.microsoft365.enabled = False

    # Discord
    settings.connectors.discord.webhook_env = "DISCORD_WEBHOOK_URL"
    settings.connectors.discord.bot_token_env = "DISCORD_BOT_TOKEN"

    # Linear
    settings.connectors.linear.api_key_env = "LINEAR_API_KEY"

    # Asana
    settings.connectors.asana.pat_env = "ASANA_PAT"

    # Obsidian
    settings.connectors.obsidian.vault_path = str(tmp_path / "vault")

    # GitHub
    settings.connectors.github.token_env = "GITHUB_TOKEN"
    settings.connectors.github.repos = ["org/repo"]

    # Notion
    settings.connectors.notion.token_env = "NOTION_TOKEN"

    return settings


# ---------------------------------------------------------------------------
# Unit-style tests for individual checker lambdas via CLI JSON output
# ---------------------------------------------------------------------------


def test_status_gmail_not_configured(tmp_path):
    """Gmail: credentials.json missing → not configured."""
    import typer

    from brain.cli.connectors import register

    app = typer.Typer()
    register(app)
    runner = CliRunner()

    settings = _make_settings(tmp_path)

    with (
        patch("brain.cli.connectors._ensure_initialized", return_value=settings),
        patch.dict(os.environ, {}, clear=False),
    ):
        result = runner.invoke(app, ["status", "--json"])

    assert result.exit_code == 0
    data = json.loads(result.output)
    gmail = next(c for c in data["connectors"] if c["name"] == "gmail")
    assert gmail["ok"] is False
    assert "credentials" in gmail["detail"]


def test_status_gmail_configured(tmp_path):
    """Gmail: credentials + token both exist → ok."""
    import typer

    from brain.cli.connectors import register

    app = typer.Typer()
    register(app)
    runner = CliRunner()

    settings = _make_settings(tmp_path)
    # Create both files
    Path(settings.connectors.gmail.credentials_path).write_text("{}")
    Path(settings.connectors.gmail.token_path).write_text("{}")

    with (
        patch("brain.cli.connectors._ensure_initialized", return_value=settings),
        patch.dict(os.environ, {}, clear=False),
    ):
        result = runner.invoke(app, ["status", "--json"])

    assert result.exit_code == 0
    data = json.loads(result.output)
    gmail = next(c for c in data["connectors"] if c["name"] == "gmail")
    assert gmail["ok"] is True


def test_status_slack_token_missing(tmp_path):
    import typer

    from brain.cli.connectors import register

    app = typer.Typer()
    register(app)
    runner = CliRunner()

    settings = _make_settings(tmp_path)

    with (
        patch("brain.cli.connectors._ensure_initialized", return_value=settings),
        patch.dict(os.environ, {}, clear=True),
    ):
        result = runner.invoke(app, ["status", "--json"])

    assert result.exit_code == 0
    data = json.loads(result.output)
    slack = next(c for c in data["connectors"] if c["name"] == "slack")
    assert slack["ok"] is False


def test_status_slack_token_present(tmp_path, monkeypatch):
    import typer

    from brain.cli.connectors import register

    app = typer.Typer()
    register(app)
    runner = CliRunner()

    settings = _make_settings(tmp_path)
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test")

    with patch("brain.cli.connectors._ensure_initialized", return_value=settings):
        result = runner.invoke(app, ["status", "--json"])

    assert result.exit_code == 0
    data = json.loads(result.output)
    slack = next(c for c in data["connectors"] if c["name"] == "slack")
    assert slack["ok"] is True


def test_status_discord_no_creds(tmp_path):
    import typer

    from brain.cli.connectors import register

    app = typer.Typer()
    register(app)
    runner = CliRunner()

    settings = _make_settings(tmp_path)

    with (
        patch("brain.cli.connectors._ensure_initialized", return_value=settings),
        patch.dict(os.environ, {}, clear=True),
    ):
        result = runner.invoke(app, ["status", "--json"])

    assert result.exit_code == 0
    data = json.loads(result.output)
    discord = next(c for c in data["connectors"] if c["name"] == "discord")
    assert discord["ok"] is False


def test_status_obsidian_vault_missing(tmp_path):
    import typer

    from brain.cli.connectors import register

    app = typer.Typer()
    register(app)
    runner = CliRunner()

    settings = _make_settings(tmp_path)
    # vault dir does NOT exist

    with (
        patch("brain.cli.connectors._ensure_initialized", return_value=settings),
        patch.dict(os.environ, {}, clear=True),
    ):
        result = runner.invoke(app, ["status", "--json"])

    assert result.exit_code == 0
    data = json.loads(result.output)
    obsidian = next(c for c in data["connectors"] if c["name"] == "obsidian")
    assert obsidian["ok"] is False


def test_status_obsidian_vault_found(tmp_path):
    import typer

    from brain.cli.connectors import register

    app = typer.Typer()
    register(app)
    runner = CliRunner()

    settings = _make_settings(tmp_path)
    vault = tmp_path / "vault"
    vault.mkdir()

    with (
        patch("brain.cli.connectors._ensure_initialized", return_value=settings),
        patch.dict(os.environ, {}, clear=True),
    ):
        result = runner.invoke(app, ["status", "--json"])

    assert result.exit_code == 0
    data = json.loads(result.output)
    obsidian = next(c for c in data["connectors"] if c["name"] == "obsidian")
    assert obsidian["ok"] is True


def test_status_linear_no_key(tmp_path):
    import typer

    from brain.cli.connectors import register

    app = typer.Typer()
    register(app)
    runner = CliRunner()

    settings = _make_settings(tmp_path)

    with (
        patch("brain.cli.connectors._ensure_initialized", return_value=settings),
        patch.dict(os.environ, {}, clear=True),
    ):
        result = runner.invoke(app, ["status", "--json"])

    assert result.exit_code == 0
    data = json.loads(result.output)
    linear = next(c for c in data["connectors"] if c["name"] == "linear")
    assert linear["ok"] is False


def test_status_teams_token_present(tmp_path, monkeypatch):
    import typer

    from brain.cli.connectors import register

    app = typer.Typer()
    register(app)
    runner = CliRunner()

    settings = _make_settings(tmp_path)
    monkeypatch.setenv("TEAMS_GRAPH_TOKEN", "token")

    with patch("brain.cli.connectors._ensure_initialized", return_value=settings):
        result = runner.invoke(app, ["status", "--json"])

    assert result.exit_code == 0
    data = json.loads(result.output)
    teams = next(c for c in data["connectors"] if c["name"] == "teams")
    assert teams["ok"] is True


def test_status_returns_all_connectors(tmp_path):
    """Output should include all expected connectors."""
    import typer

    from brain.cli.connectors import register

    app = typer.Typer()
    register(app)
    runner = CliRunner()

    settings = _make_settings(tmp_path)

    with (
        patch("brain.cli.connectors._ensure_initialized", return_value=settings),
        patch.dict(os.environ, {}, clear=True),
    ):
        result = runner.invoke(app, ["status", "--json"])

    assert result.exit_code == 0
    data = json.loads(result.output)
    names = {c["name"] for c in data["connectors"]}
    assert {
        "gmail",
        "gcal",
        "slack",
        "teams",
        "microsoft365",
        "discord",
        "linear",
        "asana",
        "obsidian",
        "github",
        "notion",
    } == names


def test_status_human_output(tmp_path):
    """Non-JSON output should have ✓/✗ markers."""
    import typer

    from brain.cli.connectors import register

    app = typer.Typer()
    register(app)
    runner = CliRunner()

    settings = _make_settings(tmp_path)

    with (
        patch("brain.cli.connectors._ensure_initialized", return_value=settings),
        patch.dict(os.environ, {}, clear=True),
    ):
        result = runner.invoke(app, ["status"])

    assert result.exit_code == 0
    # At least some connector names must appear
    assert "gmail" in result.output or "slack" in result.output
