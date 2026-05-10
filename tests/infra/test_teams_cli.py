"""CLI tests for Microsoft Teams setup commands."""

from __future__ import annotations
import pytest

from unittest.mock import MagicMock, patch

import typer
from typer.testing import CliRunner

from brain.cli.teams_cmd import register
from brain.connectors.teams import TeamsTokenResolution

pytestmark = [pytest.mark.integration]


class _FakeTeamsConnector:
    def list_chats(self, *, limit: int = 20, **kwargs) -> dict:
        return {"status_code": 200, "json": {"value": [{"id": "chat1"}], "limit": limit}}

    def get_chat_message(self, chat_id: str, message_id: str) -> dict:
        return {"status_code": 200, "json": {"chatId": chat_id, "id": message_id}}

    def list_joined_teams(self, *, limit: int = 20, **kwargs) -> dict:
        return {"status_code": 200, "json": {"value": [{"id": "team1"}], "limit": limit}}

    def list_channels(self, team_id: str, *, limit: int = 50, **kwargs) -> dict:
        return {"status_code": 200, "json": {"value": [{"teamId": team_id}], "limit": limit}}

    def list_channel_messages(
        self, team_id: str, channel_id: str, *, limit: int = 20, **kwargs
    ) -> dict:
        return {
            "status_code": 200,
            "json": {"value": [{"teamId": team_id, "channelId": channel_id}], "limit": limit},
        }

    def get_channel_message(self, team_id: str, channel_id: str, message_id: str) -> dict:
        return {
            "status_code": 200,
            "json": {"teamId": team_id, "channelId": channel_id, "id": message_id},
        }

    def list_channel_message_replies(
        self,
        team_id: str,
        channel_id: str,
        message_id: str,
        *,
        limit: int = 20,
        **kwargs,
    ) -> dict:
        return {
            "status_code": 200,
            "json": {
                "value": [{"teamId": team_id, "channelId": channel_id, "messageId": message_id}],
                "limit": limit,
            },
        }

    def send_channel_message(
        self,
        team_id: str,
        channel_id: str,
        message: str,
        **kwargs,
    ) -> dict:
        return {
            "status_code": 201,
            "json": {"teamId": team_id, "channelId": channel_id, "message": message, **kwargs},
        }

    def reply_to_channel_message(
        self,
        team_id: str,
        channel_id: str,
        message_id: str,
        message: str,
        **kwargs,
    ) -> dict:
        return {
            "status_code": 201,
            "json": {
                "teamId": team_id,
                "channelId": channel_id,
                "messageId": message_id,
                "message": message,
                **kwargs,
            },
        }

    def list_planner_plans(self, group_id: str) -> dict:
        return {"status_code": 200, "json": {"value": [{"owner": group_id, "id": "plan1"}]}}

    def list_planner_buckets(self, plan_id: str) -> dict:
        return {"status_code": 200, "json": {"value": [{"planId": plan_id, "id": "bucket1"}]}}

    def list_planner_tasks(self, plan_id: str, **kwargs) -> dict:
        return {"status_code": 200, "json": {"value": [{"planId": plan_id, "id": "task1"}]}}

    def get_planner_task(self, task_id: str) -> dict:
        return {"status_code": 200, "json": {"id": task_id, "@odata.etag": 'W/"etag1"'}}

    def get_planner_task_details(self, task_id: str) -> dict:
        return {
            "status_code": 200,
            "json": {"id": task_id, "description": "Details", "@odata.etag": 'W/"details"'},
        }

    def create_planner_task(
        self,
        plan_id: str,
        bucket_id: str,
        title: str,
        *,
        due_date_time: str = "",
        start_date_time: str = "",
        assignee_user_ids: list[str] | None = None,
    ) -> dict:
        return {
            "status_code": 201,
            "json": {
                "planId": plan_id,
                "bucketId": bucket_id,
                "title": title,
                "dueDateTime": due_date_time,
                "startDateTime": start_date_time,
                "assigneeUserIds": assignee_user_ids or [],
            },
        }

    def update_planner_task(
        self,
        task_id: str,
        *,
        etag: str = "",
        title: str | None = None,
        bucket_id: str | None = None,
        due_date_time: str | None = None,
        start_date_time: str | None = None,
        percent_complete: int | None = None,
        priority: int | None = None,
        assignee_user_ids: list[str] | None = None,
    ) -> dict:
        return {
            "status_code": 200,
            "json": {
                "id": task_id,
                "etag": etag,
                "title": title,
                "bucketId": bucket_id,
                "dueDateTime": due_date_time,
                "startDateTime": start_date_time,
                "percentComplete": percent_complete,
                "priority": priority,
                "assigneeUserIds": assignee_user_ids or [],
            },
        }

    def delete_planner_task(self, task_id: str, *, etag: str = "") -> dict:
        return {"status_code": 204, "json": {"id": task_id, "etag": etag}}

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

    def resolve_users(self, query: str, *, limit: int = 10) -> dict:
        return {"status_code": 200, "json": {"value": [{"query": query}], "limit": limit}}

    def resolve_joined_teams(self, query: str, *, limit: int = 100) -> dict:
        return {"status_code": 200, "json": {"value": [{"query": query}], "limit": limit}}

    def resolve_channels(self, team_id: str, query: str, *, limit: int = 100) -> dict:
        return {
            "status_code": 200,
            "json": {"value": [{"teamId": team_id, "query": query}], "limit": limit},
        }

    def resolve_chats(self, query: str, *, limit: int = 100) -> dict:
        return {"status_code": 200, "json": {"value": [{"query": query}], "limit": limit}}


def test_teams_auth_stores_token_in_keychain() -> None:
    app = typer.Typer()
    register(app)
    runner = CliRunner()
    store = MagicMock()

    with patch("brain.secrets.KeyringSecretStore", return_value=store):
        result = runner.invoke(app, ["teams", "auth", "token-value", "--json"])

    assert result.exit_code == 0
    store.set.assert_called_once_with("TEAMS_GRAPH_TOKEN", "token-value")
    assert '"stored": true' in result.stdout


def test_teams_auth_supports_custom_token_env() -> None:
    app = typer.Typer()
    register(app)
    runner = CliRunner()
    store = MagicMock()

    with patch("brain.secrets.KeyringSecretStore", return_value=store):
        result = runner.invoke(
            app,
            ["teams", "auth", "--token-env", "M365_TEAMS_TOKEN", "token-value"],
        )

    assert result.exit_code == 0
    store.set.assert_called_once_with("M365_TEAMS_TOKEN", "token-value")


def test_teams_login_reports_azure_cli_provider() -> None:
    app = typer.Typer()
    register(app)
    runner = CliRunner()

    with patch(
        "brain.connectors.teams.fetch_azure_cli_graph_token",
        return_value=TeamsTokenResolution(token="token", source="azure_cli"),
    ):
        result = runner.invoke(app, ["teams", "login", "--json"])

    assert result.exit_code == 0
    assert '"configured": true' in result.stdout
    assert '"provider": "azure_cli"' in result.stdout
    assert '"token_source": "azure_cli"' in result.stdout


def test_teams_login_fails_when_azure_cli_token_missing() -> None:
    app = typer.Typer()
    register(app)
    runner = CliRunner()

    with patch(
        "brain.connectors.teams.fetch_azure_cli_graph_token",
        return_value=TeamsTokenResolution(
            token="",
            source="missing",
            detail="az CLI not found",
        ),
    ):
        result = runner.invoke(app, ["teams", "login", "--json"])

    assert result.exit_code == 1
    assert '"configured": false' in result.stdout
    assert "az CLI not found" in result.stdout


def test_teams_auth_doctor_reports_diagnostics() -> None:
    app = typer.Typer()
    register(app)
    runner = CliRunner()

    with patch(
        "brain.connectors.teams.teams_auth_diagnostics",
        return_value={
            "configured": True,
            "auth_provider": "auto",
            "token_env": "TEAMS_GRAPH_TOKEN",
            "token_source": "azure_cli",
            "azure_cli_found": True,
            "azure_cli_path": "/usr/bin/az",
            "detail": "",
            "suggested_actions": [],
        },
    ):
        result = runner.invoke(app, ["teams", "auth-doctor", "--json"])

    assert result.exit_code == 0
    assert '"configured": true' in result.stdout
    assert '"token_source": "azure_cli"' in result.stdout


def test_teams_joined_teams_command_lists_teams() -> None:
    app = typer.Typer()
    register(app)
    runner = CliRunner()

    with patch("brain.cli.teams_cmd._connector", return_value=_FakeTeamsConnector()):
        result = runner.invoke(app, ["teams", "joined-teams", "--limit", "3", "--json"])

    assert result.exit_code == 0
    assert '"id": "team1"' in result.stdout
    assert '"limit": 3' in result.stdout


def test_teams_chats_command_explains_graph_403() -> None:
    app = typer.Typer()
    register(app)
    runner = CliRunner()

    class ForbiddenConnector(_FakeTeamsConnector):
        def list_chats(self, *, limit: int = 20, **kwargs) -> dict:
            return {
                "status_code": 403,
                "error": "HTTP Error 403: Forbidden",
                "body": '{"error":{"code":"Forbidden","message":"Missing role permissions."}}',
            }

    with patch("brain.cli.teams_cmd._connector", return_value=ForbiddenConnector()):
        result = runner.invoke(app, ["teams", "chats", "--json"])

    assert result.exit_code == 1
    normalized = " ".join(result.stdout.split())
    assert "Microsoft Graph returned 403 Forbidden" in normalized
    assert "Changing Azure subscriptions will not add Microsoft Graph Teams scopes" in normalized
    assert "sb teams device-login" in normalized
    assert "TEAMS_GRAPH_CLIENT_ID" in normalized


def test_teams_channels_command_lists_channels() -> None:
    app = typer.Typer()
    register(app)
    runner = CliRunner()

    with patch("brain.cli.teams_cmd._connector", return_value=_FakeTeamsConnector()):
        result = runner.invoke(app, ["teams", "channels", "team1", "--limit", "4", "--json"])

    assert result.exit_code == 0
    assert '"teamId": "team1"' in result.stdout
    assert '"limit": 4' in result.stdout


def test_teams_channel_messages_command_lists_messages() -> None:
    app = typer.Typer()
    register(app)
    runner = CliRunner()

    with patch("brain.cli.teams_cmd._connector", return_value=_FakeTeamsConnector()):
        result = runner.invoke(
            app,
            ["teams", "channel-messages", "team1", "channel1", "--limit", "5", "--json"],
        )

    assert result.exit_code == 0
    assert '"teamId": "team1"' in result.stdout
    assert '"channelId": "channel1"' in result.stdout
    assert '"limit": 5' in result.stdout


def test_teams_channel_replies_command_lists_replies() -> None:
    app = typer.Typer()
    register(app)
    runner = CliRunner()

    with patch("brain.cli.teams_cmd._connector", return_value=_FakeTeamsConnector()):
        result = runner.invoke(
            app,
            ["teams", "channel-replies", "team1", "channel1", "message1", "--json"],
        )

    assert result.exit_code == 0
    assert '"teamId": "team1"' in result.stdout
    assert '"channelId": "channel1"' in result.stdout
    assert '"messageId": "message1"' in result.stdout


def test_teams_fetch_message_commands() -> None:
    app = typer.Typer()
    register(app)
    runner = CliRunner()

    with patch("brain.cli.teams_cmd._connector", return_value=_FakeTeamsConnector()):
        chat = runner.invoke(app, ["teams", "chat-message", "chat1", "message1", "--json"])
        channel = runner.invoke(
            app,
            ["teams", "channel-message", "team1", "channel1", "message2", "--json"],
        )

    assert chat.exit_code == 0
    assert '"chatId": "chat1"' in chat.stdout
    assert '"id": "message1"' in chat.stdout
    assert channel.exit_code == 0
    assert '"channelId": "channel1"' in channel.stdout
    assert '"id": "message2"' in channel.stdout


def test_teams_resolve_commands() -> None:
    app = typer.Typer()
    register(app)
    runner = CliRunner()

    with patch("brain.cli.teams_cmd._connector", return_value=_FakeTeamsConnector()):
        users = runner.invoke(app, ["teams", "resolve-users", "ada", "--limit", "2", "--json"])
        teams = runner.invoke(app, ["teams", "resolve-team", "launch", "--json"])
        channels = runner.invoke(
            app,
            ["teams", "resolve-channel", "team1", "launch", "--json"],
        )
        chats = runner.invoke(app, ["teams", "resolve-chat", "planning", "--json"])

    assert users.exit_code == 0
    assert '"query": "ada"' in users.stdout
    assert '"limit": 2' in users.stdout
    assert teams.exit_code == 0
    assert channels.exit_code == 0
    assert '"teamId": "team1"' in channels.stdout
    assert chats.exit_code == 0


def test_teams_send_channel_reply_command_requires_force_and_sends() -> None:
    app = typer.Typer()
    register(app)
    runner = CliRunner()

    with patch("brain.cli.teams_cmd._connector", return_value=_FakeTeamsConnector()):
        blocked = runner.invoke(
            app,
            ["teams", "send-channel-reply", "team1", "channel1", "message1", "hello"],
        )
        sent = runner.invoke(
            app,
            [
                "teams",
                "send-channel-reply",
                "team1",
                "channel1",
                "message1",
                "hello",
                "--force",
                "--json",
            ],
        )

    assert blocked.exit_code == 1
    assert sent.exit_code == 0
    assert '"messageId": "message1"' in sent.stdout
    assert '"message": "hello"' in sent.stdout


def test_teams_write_commands_support_dry_run_without_force() -> None:
    app = typer.Typer()
    register(app)
    runner = CliRunner()

    chat = runner.invoke(app, ["teams", "send-chat", "chat1", "hello", "--dry-run", "--json"])
    channel = runner.invoke(
        app,
        ["teams", "send-channel", "team1", "channel1", "hello", "--dry-run", "--json"],
    )

    assert chat.exit_code == 0
    assert '"dry_run": true' in chat.stdout
    assert '"action": "send_chat"' in chat.stdout
    assert channel.exit_code == 0
    assert '"action": "send_channel"' in channel.stdout


def test_teams_planner_read_commands() -> None:
    app = typer.Typer()
    register(app)
    runner = CliRunner()

    with patch("brain.cli.teams_cmd._connector", return_value=_FakeTeamsConnector()):
        plans = runner.invoke(app, ["teams", "planner-plans", "group1", "--json"])
        buckets = runner.invoke(app, ["teams", "planner-buckets", "plan1", "--json"])
        tasks = runner.invoke(app, ["teams", "planner-tasks", "plan1", "--json"])

    assert plans.exit_code == 0
    assert '"owner": "group1"' in plans.stdout
    assert buckets.exit_code == 0
    assert '"id": "bucket1"' in buckets.stdout
    assert tasks.exit_code == 0
    assert '"id": "task1"' in tasks.stdout


def test_teams_planner_task_get_update_delete_commands() -> None:
    app = typer.Typer()
    register(app)
    runner = CliRunner()

    with patch("brain.cli.teams_cmd._connector", return_value=_FakeTeamsConnector()):
        fetched = runner.invoke(app, ["teams", "planner-task", "task1", "--json"])
        updated = runner.invoke(
            app,
            [
                "teams",
                "update-planner-task",
                "task1",
                "--title",
                "Renamed",
                "--percent-complete",
                "50",
                "--etag",
                'W/"etag1"',
                "--force",
                "--json",
            ],
        )
        deleted = runner.invoke(
            app,
            ["teams", "delete-planner-task", "task1", "--etag", 'W/"etag1"', "--force", "--json"],
        )

    assert fetched.exit_code == 0
    assert '"@odata.etag"' in fetched.stdout
    assert "etag1" in fetched.stdout
    assert updated.exit_code == 0
    assert '"title": "Renamed"' in updated.stdout
    assert '"percentComplete": 50' in updated.stdout
    assert deleted.exit_code == 0
    assert '"id": "task1"' in deleted.stdout


def test_teams_create_planner_task_requires_force_and_sends() -> None:
    app = typer.Typer()
    register(app)
    runner = CliRunner()

    with patch("brain.cli.teams_cmd._connector", return_value=_FakeTeamsConnector()):
        blocked = runner.invoke(
            app,
            ["teams", "create-planner-task", "plan1", "bucket1", "Follow up"],
        )
        sent = runner.invoke(
            app,
            [
                "teams",
                "create-planner-task",
                "plan1",
                "bucket1",
                "Follow up",
                "--due-date-time",
                "2026-05-05T10:00:00Z",
                "--assign",
                "user1",
                "--force",
                "--json",
            ],
        )

    assert blocked.exit_code == 1
    assert sent.exit_code == 0
    assert '"title": "Follow up"' in sent.stdout
    assert '"dueDateTime": "2026-05-05T10:00:00Z"' in sent.stdout
    assert '"user1"' in sent.stdout


def test_teams_planner_write_commands_support_dry_run_without_force() -> None:
    app = typer.Typer()
    register(app)
    runner = CliRunner()

    create = runner.invoke(
        app,
        [
            "teams",
            "create-planner-task",
            "plan1",
            "bucket1",
            "Follow up",
            "--assign",
            "user1",
            "--dry-run",
            "--json",
        ],
    )
    update = runner.invoke(
        app,
        [
            "teams",
            "update-planner-task",
            "task1",
            "--title",
            "Renamed",
            "--dry-run",
            "--json",
        ],
    )
    delete = runner.invoke(
        app,
        ["teams", "delete-planner-task", "task1", "--dry-run", "--json"],
    )

    assert create.exit_code == 0
    assert '"action": "create_planner_task"' in create.stdout
    assert '"user1"' in create.stdout
    assert update.exit_code == 0
    assert '"action": "update_planner_task"' in update.stdout
    assert '"title": "Renamed"' in update.stdout
    assert delete.exit_code == 0
    assert '"action": "delete_planner_task"' in delete.stdout
