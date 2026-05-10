"""Extended CLI tests for Microsoft Teams rich writes and device auth."""

from __future__ import annotations
import pytest

from types import SimpleNamespace
from unittest.mock import patch

import typer
from typer.testing import CliRunner

from brain.cli.teams_cmd import register

pytestmark = [pytest.mark.integration]


class _FakeTeamsConnector:
    def get_planner_task_details(self, task_id: str) -> dict:
        return {
            "status_code": 200,
            "json": {"id": task_id, "description": "Details", "@odata.etag": 'W/"details"'},
        }

    def update_planner_task_details(
        self,
        task_id: str,
        *,
        etag: str = "",
        description: str | None = None,
        preview_type: str | None = None,
        checklist_items: list[str] | None = None,
        checklist: dict | None = None,
        references: dict | None = None,
    ) -> dict:
        return {
            "status_code": 200,
            "json": {
                "id": task_id,
                "etag": etag,
                "description": description,
                "previewType": preview_type,
                "checklistItems": checklist_items or [],
                "checklist": checklist or {},
                "references": references or {},
            },
        }


def test_teams_device_login_stores_tokens(monkeypatch) -> None:
    app = typer.Typer()
    register(app)
    runner = CliRunner()

    monkeypatch.setenv("TEAMS_GRAPH_CLIENT_ID", "client1")
    with (
        patch(
            "brain.connectors.teams_auth.request_device_code",
            return_value={
                "status_code": 200,
                "json": {
                    "device_code": "device1",
                    "user_code": "ABCD",
                    "verification_uri": "https://microsoft.com/devicelogin",
                    "message": "Use code ABCD",
                    "expires_in": 900,
                    "interval": 1,
                },
            },
        ),
        patch(
            "brain.connectors.teams_auth.poll_device_code_token",
            return_value={
                "access_token": "access1",
                "refresh_token": "refresh1",
                "expires_in": 3600,
                "scope": "User.Read",
            },
        ),
        patch(
            "brain.connectors.teams_auth.store_token_response",
            return_value={
                "stored": True,
                "token_env": "TEAMS_GRAPH_TOKEN",
                "refresh_token_env": "TEAMS_GRAPH_TOKEN_REFRESH_TOKEN",
                "scope": "User.Read",
                "expires_in": 3600,
            },
        ),
    ):
        result = runner.invoke(app, ["teams", "device-login", "--json"])

    assert result.exit_code == 0
    assert '"provider": "device_code"' in result.stdout
    assert '"token_env": "TEAMS_GRAPH_TOKEN"' in result.stdout


def test_teams_rich_message_dry_run_supports_mentions_and_attachments() -> None:
    app = typer.Typer()
    register(app)
    runner = CliRunner()

    result = runner.invoke(
        app,
        [
            "teams",
            "send-chat",
            "chat1",
            "<b>hello</b>",
            "--html",
            "--mention",
            "user1=Ada",
            "--attachment-json",
            '{"id":"att1","contentType":"reference"}',
            "--dry-run",
            "--json",
        ],
    )

    assert result.exit_code == 0
    assert '"contentType": "html"' in result.stdout
    assert '"mentionText": "Ada"' in result.stdout
    assert '"id": "att1"' in result.stdout


def test_teams_planner_details_commands() -> None:
    app = typer.Typer()
    register(app)
    runner = CliRunner()

    with patch("brain.cli.teams_cmd._connector", return_value=_FakeTeamsConnector()):
        fetched = runner.invoke(app, ["teams", "planner-task-details", "task1", "--json"])
        updated = runner.invoke(
            app,
            [
                "teams",
                "update-planner-task-details",
                "task1",
                "--description",
                "New details",
                "--checklist-item",
                "Call Ada",
                "--etag",
                'W/"details"',
                "--force",
                "--json",
            ],
        )

    assert fetched.exit_code == 0
    assert '"description": "Details"' in fetched.stdout
    assert updated.exit_code == 0
    assert '"description": "New details"' in updated.stdout
    assert '"Call Ada"' in updated.stdout


def test_teams_bot_status_reports_gateway_channel(monkeypatch) -> None:
    app = typer.Typer()
    register(app)
    runner = CliRunner()
    monkeypatch.setenv("TEAMS_BOT_APP_ID", "app1")
    monkeypatch.setenv("TEAMS_BOT_APP_PASSWORD", "password1")
    gateway_config = SimpleNamespace(
        channels=SimpleNamespace(
            teams=SimpleNamespace(
                enabled=True,
                host="127.0.0.1",
                port=3978,
                path="/api/messages",
                auth_mode="token",
                auth_token="secret",
                rate_limit_per_minute=30,
                allowed_tenant_ids=["tenant1"],
                trusted_proxies=[],
            )
        )
    )

    with patch("brain.gateway.config.load_gateway_config", return_value=gateway_config):
        result = runner.invoke(app, ["teams", "bot-status", "--json"])

    assert result.exit_code == 0
    assert '"enabled": true' in result.stdout
    assert '"path": "/api/messages"' in result.stdout
    assert '"ready": true' in result.stdout
    assert '"proactive_ready": true' in result.stdout


def test_teams_bot_manifest_prints_manifest() -> None:
    app = typer.Typer()
    register(app)
    runner = CliRunner()

    result = runner.invoke(
        app,
        [
            "teams",
            "bot-manifest",
            "--app-id",
            "00000000-0000-0000-0000-000000000000",
            "--name",
            "SecondBrain",
            "--json",
        ],
    )

    assert result.exit_code == 0
    assert '"manifestVersion": "1.17"' in result.stdout
    assert '"botId": "00000000-0000-0000-0000-000000000000"' in result.stdout
