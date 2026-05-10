"""Tests for Microsoft Teams Graph connector helpers."""

from __future__ import annotations

import os
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from brain.connectors.teams import (
    TeamsAuthError,
    TeamsConnector,
    fetch_azure_cli_graph_token,
    resolve_teams_token,
    teams_auth_diagnostics,
    teams_status_snapshot,
)

pytestmark = [pytest.mark.integration]


def test_teams_status_reports_missing_token(monkeypatch) -> None:
    monkeypatch.delenv("TEAMS_GRAPH_TOKEN", raising=False)

    with (
        patch("brain.secrets.get_secret", return_value=None),
        patch("brain.connectors.teams_tokens.shutil.which", return_value=None),
    ):
        snapshot = teams_status_snapshot()

    assert snapshot["ok"] is False
    assert snapshot["auth_configured"] is False
    assert snapshot["token_env"] == "TEAMS_GRAPH_TOKEN"
    assert snapshot["token_source"] == "missing"


def test_teams_connector_sends_chat_message_body(monkeypatch) -> None:
    monkeypatch.setenv("TEAMS_GRAPH_TOKEN", "token")
    calls: list[dict[str, Any]] = []

    def fake_request(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return {"status_code": 201, "json": {"id": "msg1"}}

    connector = TeamsConnector(request_fn=fake_request)
    result = connector.send_chat_message("chat:1", "hello")

    assert result["status_code"] == 201
    assert calls[0]["method"] == "POST"
    assert calls[0]["path_or_url"] == "/chats/chat%3A1/messages"
    assert calls[0]["json_body"] == {"body": {"contentType": "text", "content": "hello"}}


def test_teams_connector_sends_rich_message_body(monkeypatch) -> None:
    monkeypatch.setenv("TEAMS_GRAPH_TOKEN", "token")
    calls: list[dict[str, Any]] = []

    def fake_request(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return {"status_code": 201, "json": {"id": "msg1"}}

    connector = TeamsConnector(request_fn=fake_request)
    connector.send_chat_message(
        "chat1",
        "<b>hello</b>",
        content_type="html",
        mentions=[{"user_id": "user1", "display_name": "Ada"}],
        attachments=[{"id": "att1", "contentType": "reference"}],
    )

    body = calls[0]["json_body"]
    assert body["body"]["contentType"] == "html"
    assert '<at id="0">Ada</at>' in body["body"]["content"]
    assert body["mentions"][0]["mentioned"]["user"]["id"] == "user1"
    assert body["attachments"][0]["id"] == "att1"


def test_teams_connector_lists_joined_teams_and_channels(monkeypatch) -> None:
    monkeypatch.setenv("TEAMS_GRAPH_TOKEN", "token")
    calls: list[dict[str, Any]] = []

    def fake_request(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return {"status_code": 200, "json": {"value": []}}

    connector = TeamsConnector(request_fn=fake_request)
    teams = connector.list_joined_teams(limit=3)
    channels = connector.list_channels("team:1", limit=4)

    assert teams["status_code"] == 200
    assert channels["status_code"] == 200
    assert calls[0]["path_or_url"] == "/me/joinedTeams"
    assert calls[0]["query"] == {"$top": 3}
    assert calls[1]["path_or_url"] == "/teams/team%3A1/channels"
    assert calls[1]["query"] == {"$top": 4}


def test_teams_connector_lists_channel_messages(monkeypatch) -> None:
    monkeypatch.setenv("TEAMS_GRAPH_TOKEN", "token")
    calls: list[dict[str, Any]] = []

    def fake_request(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return {"status_code": 200, "json": {"value": []}}

    connector = TeamsConnector(request_fn=fake_request)
    result = connector.list_channel_messages("team:1", "channel:1", limit=5)

    assert result["status_code"] == 200
    assert calls[0]["path_or_url"] == "/teams/team%3A1/channels/channel%3A1/messages"
    assert calls[0]["query"] == {"$top": 5}


def test_teams_connector_fetches_single_messages(monkeypatch) -> None:
    monkeypatch.setenv("TEAMS_GRAPH_TOKEN", "token")
    calls: list[dict[str, Any]] = []

    def fake_request(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return {"status_code": 200, "json": {"id": "message1"}}

    connector = TeamsConnector(request_fn=fake_request)
    connector.get_chat_message("chat:1", "message:1")
    connector.get_channel_message("team:1", "channel:1", "message:2")

    assert calls[0]["path_or_url"] == "/chats/chat%3A1/messages/message%3A1"
    assert calls[1]["path_or_url"] == "/teams/team%3A1/channels/channel%3A1/messages/message%3A2"


def test_teams_connector_lists_channel_message_replies(monkeypatch) -> None:
    monkeypatch.setenv("TEAMS_GRAPH_TOKEN", "token")
    calls: list[dict[str, Any]] = []

    def fake_request(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return {"status_code": 200, "json": {"value": []}}

    connector = TeamsConnector(request_fn=fake_request)
    result = connector.list_channel_message_replies(
        "team:1",
        "channel:1",
        "message:1",
        limit=60,
    )

    assert result["status_code"] == 200
    assert (
        calls[0]["path_or_url"]
        == "/teams/team%3A1/channels/channel%3A1/messages/message%3A1/replies"
    )
    assert calls[0]["query"] == {"$top": 50}


def test_teams_connector_collects_nextlink_pages(monkeypatch) -> None:
    monkeypatch.setenv("TEAMS_GRAPH_TOKEN", "token")
    calls: list[dict[str, Any]] = []

    def fake_request(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        if len(calls) == 1:
            return {
                "status_code": 200,
                "json": {
                    "value": [{"id": "chat1"}],
                    "@odata.nextLink": "https://graph.microsoft.com/v1.0/me/chats?$skip=1",
                },
            }
        return {"status_code": 200, "json": {"value": [{"id": "chat2"}]}}

    connector = TeamsConnector(request_fn=fake_request)
    result = connector.list_chats(all_pages=True, max_pages=2)

    assert [row["id"] for row in result["json"]["value"]] == ["chat1", "chat2"]
    assert result["json"]["page_count"] == 2
    assert calls[1]["path_or_url"].startswith("https://graph.microsoft.com")


def test_teams_connector_sends_channel_message_body(monkeypatch) -> None:
    monkeypatch.setenv("TEAMS_GRAPH_TOKEN", "token")
    calls: list[dict[str, Any]] = []

    def fake_request(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return {"status_code": 201, "json": {"id": "msg1"}}

    connector = TeamsConnector(request_fn=fake_request)
    result = connector.send_channel_message("team:1", "channel:1", "hello")

    assert result["status_code"] == 201
    assert calls[0]["method"] == "POST"
    assert calls[0]["path_or_url"] == "/teams/team%3A1/channels/channel%3A1/messages"
    assert calls[0]["json_body"] == {"body": {"contentType": "text", "content": "hello"}}


def test_teams_connector_sends_channel_message_reply_body(monkeypatch) -> None:
    monkeypatch.setenv("TEAMS_GRAPH_TOKEN", "token")
    calls: list[dict[str, Any]] = []

    def fake_request(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return {"status_code": 201, "json": {"id": "reply1"}}

    connector = TeamsConnector(request_fn=fake_request)
    result = connector.reply_to_channel_message("team:1", "channel:1", "message:1", "hello")

    assert result["status_code"] == 201
    assert calls[0]["method"] == "POST"
    assert (
        calls[0]["path_or_url"]
        == "/teams/team%3A1/channels/channel%3A1/messages/message%3A1/replies"
    )
    assert calls[0]["json_body"] == {"body": {"contentType": "text", "content": "hello"}}


def test_teams_connector_lists_planner_objects(monkeypatch) -> None:
    monkeypatch.setenv("TEAMS_GRAPH_TOKEN", "token")
    calls: list[dict[str, Any]] = []

    def fake_request(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return {"status_code": 200, "json": {"value": []}}

    connector = TeamsConnector(request_fn=fake_request)
    plans = connector.list_planner_plans("group:1")
    buckets = connector.list_planner_buckets("plan'1")
    tasks = connector.list_planner_tasks("plan:1")

    assert plans["status_code"] == 200
    assert buckets["status_code"] == 200
    assert tasks["status_code"] == 200
    assert calls[0]["path_or_url"] == "/groups/group%3A1/planner/plans"
    assert calls[1]["path_or_url"] == "/planner/buckets"
    assert calls[1]["query"] == {"$filter": "planId eq 'plan''1'"}
    assert calls[2]["path_or_url"] == "/planner/plans/plan%3A1/tasks"


def test_teams_connector_creates_planner_task_body(monkeypatch) -> None:
    monkeypatch.setenv("TEAMS_GRAPH_TOKEN", "token")
    calls: list[dict[str, Any]] = []

    def fake_request(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return {"status_code": 201, "json": {"id": "task1"}}

    connector = TeamsConnector(request_fn=fake_request)
    result = connector.create_planner_task(
        "plan1",
        "bucket1",
        "Follow up",
        due_date_time="2026-05-05T10:00:00Z",
        start_date_time="2026-05-04T10:00:00Z",
        assignee_user_ids=["user1", ""],
    )

    assert result["status_code"] == 201
    assert calls[0]["method"] == "POST"
    assert calls[0]["path_or_url"] == "/planner/tasks"
    assert calls[0]["json_body"] == {
        "planId": "plan1",
        "bucketId": "bucket1",
        "title": "Follow up",
        "dueDateTime": "2026-05-05T10:00:00Z",
        "startDateTime": "2026-05-04T10:00:00Z",
        "assignments": {
            "user1": {
                "@odata.type": "#microsoft.graph.plannerAssignment",
                "orderHint": " !",
            }
        },
    }


def test_teams_connector_gets_updates_and_deletes_planner_task_with_etag(monkeypatch) -> None:
    monkeypatch.setenv("TEAMS_GRAPH_TOKEN", "token")
    calls: list[dict[str, Any]] = []

    def fake_request(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        if kwargs["method"] == "GET":
            return {"status_code": 200, "json": {"id": "task1", "@odata.etag": 'W/"etag1"'}}
        if kwargs["method"] == "PATCH":
            return {"status_code": 200, "json": {"id": "task1", "title": "Renamed"}}
        return {"status_code": 204, "json": None}

    connector = TeamsConnector(request_fn=fake_request)
    fetched = connector.get_planner_task("task:1")
    updated = connector.update_planner_task(
        "task:1",
        title="Renamed",
        percent_complete=120,
        assignee_user_ids=["user1"],
    )
    deleted = connector.delete_planner_task("task:1", etag='W/"etag2"')

    assert fetched["json"]["id"] == "task1"
    assert updated["json"]["title"] == "Renamed"
    assert deleted["status_code"] == 204
    assert calls[0]["path_or_url"] == "/planner/tasks/task%3A1"
    assert calls[1]["path_or_url"] == "/planner/tasks/task%3A1"
    assert calls[2]["method"] == "PATCH"
    assert calls[2]["headers"]["If-Match"] == 'W/"etag1"'
    assert calls[2]["headers"]["Prefer"] == "return=representation"
    assert calls[2]["json_body"]["title"] == "Renamed"
    assert calls[2]["json_body"]["percentComplete"] == 100
    assert "user1" in calls[2]["json_body"]["assignments"]
    assert calls[3]["method"] == "DELETE"
    assert calls[3]["headers"]["If-Match"] == 'W/"etag2"'


def test_teams_connector_gets_and_updates_planner_task_details(monkeypatch) -> None:
    monkeypatch.setenv("TEAMS_GRAPH_TOKEN", "token")
    calls: list[dict[str, Any]] = []

    def fake_request(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        if kwargs["method"] == "GET":
            return {
                "status_code": 200,
                "json": {"id": "task1", "description": "old", "@odata.etag": 'W/"details"'},
            }
        return {"status_code": 200, "json": {"id": "task1", "description": "new"}}

    connector = TeamsConnector(request_fn=fake_request)
    fetched = connector.get_planner_task_details("task:1")
    updated = connector.update_planner_task_details(
        "task:1",
        description="new",
        checklist_items=["Call Ada"],
    )

    assert fetched["json"]["description"] == "old"
    assert updated["json"]["description"] == "new"
    assert calls[0]["path_or_url"] == "/planner/tasks/task%3A1/details"
    assert calls[2]["method"] == "PATCH"
    assert calls[2]["headers"]["If-Match"] == 'W/"details"'
    assert calls[2]["json_body"]["description"] == "new"
    checklist = calls[2]["json_body"]["checklist"]
    assert next(iter(checklist.values()))["title"] == "Call Ada"


def test_teams_connector_resolves_users_and_entities(monkeypatch) -> None:
    monkeypatch.setenv("TEAMS_GRAPH_TOKEN", "token")
    calls: list[dict[str, Any]] = []

    def fake_request(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        path = kwargs["path_or_url"]
        if path == "/me/joinedTeams":
            return {
                "status_code": 200,
                "json": {"value": [{"id": "team1", "displayName": "Launch Team"}]},
            }
        if path.endswith("/channels"):
            return {
                "status_code": 200,
                "json": {"value": [{"id": "channel1", "displayName": "Launches"}]},
            }
        if path == "/me/chats":
            return {
                "status_code": 200,
                "json": {"value": [{"id": "chat1", "topic": "Launch planning"}]},
            }
        return {"status_code": 200, "json": {"value": [{"id": "user1"}]}}

    connector = TeamsConnector(request_fn=fake_request)
    users = connector.resolve_users("Ada", limit=2)
    teams = connector.resolve_joined_teams("launch")
    channels = connector.resolve_channels("team1", "launch")
    chats = connector.resolve_chats("planning")

    assert users["json"]["value"] == [{"id": "user1"}]
    assert calls[0]["path_or_url"] == "/users"
    assert calls[0]["query"]["$top"] == 2
    assert "startswith(displayName,'Ada')" in calls[0]["query"]["$filter"]
    assert teams["json"]["resolved_count"] == 1
    assert channels["json"]["resolved_count"] == 1
    assert chats["json"]["resolved_count"] == 1


def test_teams_auth_diagnostics_reports_actions(monkeypatch) -> None:
    monkeypatch.delenv("TEAMS_GRAPH_TOKEN", raising=False)

    with (
        patch("brain.secrets.get_secret", return_value=None),
        patch("brain.connectors.teams_tokens.shutil.which", return_value=None),
    ):
        payload = teams_auth_diagnostics()

    assert payload["configured"] is False
    assert payload["token_source"] == "missing"
    assert "Install Azure CLI." in payload["suggested_actions"]


def test_teams_resolves_cached_device_code_refresh_token(monkeypatch) -> None:
    monkeypatch.delenv("TEAMS_GRAPH_TOKEN", raising=False)
    monkeypatch.setenv("TEAMS_GRAPH_CLIENT_ID", "client1")

    with (
        patch("brain.secrets.get_secret", return_value="refresh1"),
        patch(
            "brain.connectors.teams_tokens.refresh_access_token",
            return_value={"access_token": "access1", "refresh_token": "refresh2"},
        ),
        patch("brain.secrets.set_secret") as set_secret,
    ):
        resolved = resolve_teams_token(auth_provider="device_code")

    assert resolved.token == "access1"
    assert resolved.source == "device_code"
    set_secret.assert_any_call("TEAMS_GRAPH_TOKEN", "access1")
    set_secret.assert_any_call("TEAMS_GRAPH_TOKEN_REFRESH_TOKEN", "refresh2")


def test_teams_connector_requires_token(monkeypatch) -> None:
    monkeypatch.delenv("TEAMS_GRAPH_TOKEN", raising=False)
    connector = TeamsConnector(auth_provider="keychain")

    with patch("brain.secrets.get_secret", return_value=None), pytest.raises(TeamsAuthError):
        connector.list_chats()


def test_teams_connector_uses_keychain_token_when_env_missing(monkeypatch) -> None:
    monkeypatch.delenv("TEAMS_GRAPH_TOKEN", raising=False)
    calls: list[dict[str, Any]] = []

    def fake_request(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return {"status_code": 200, "json": {"value": []}}

    with patch("brain.secrets.get_secret", return_value="keychain-token"):
        connector = TeamsConnector(auth_provider="keychain", request_fn=fake_request)
        assert connector.is_configured() is True
        result = connector.list_chats()

    assert result["status_code"] == 200
    assert calls[0]["profile"].token_env == "TEAMS_GRAPH_TOKEN"
    assert calls[0]["headers"]["Authorization"] == "Bearer keychain-token"
    assert "TEAMS_GRAPH_TOKEN" not in os.environ


def test_teams_connector_uses_azure_cli_when_no_saved_token(monkeypatch) -> None:
    monkeypatch.delenv("TEAMS_GRAPH_TOKEN", raising=False)
    calls: list[dict[str, Any]] = []

    def fake_request(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return {"status_code": 200, "json": {"value": []}}

    completed = SimpleNamespace(
        returncode=0,
        stdout='{"accessToken": "azure-cli-token"}',
        stderr="",
    )
    with (
        patch("brain.secrets.get_secret", return_value=None),
        patch("brain.connectors.teams_tokens.shutil.which", return_value="/usr/bin/az"),
        patch("brain.connectors.teams_tokens.subprocess.run", return_value=completed) as run,
    ):
        connector = TeamsConnector(request_fn=fake_request)
        result = connector.list_chats()

    assert result["status_code"] == 200
    assert calls[0]["headers"]["Authorization"] == "Bearer azure-cli-token"
    args = run.call_args.args[0]
    assert "--resource" in args
    assert "https://graph.microsoft.com/" in args
    assert "TEAMS_GRAPH_TOKEN" not in os.environ


def test_fetch_azure_cli_graph_token_uses_ms_graph_resource() -> None:
    completed = SimpleNamespace(returncode=0, stdout='{"accessToken": "token"}', stderr="")

    with (
        patch("brain.connectors.teams_tokens.shutil.which", return_value="/usr/bin/az"),
        patch("brain.connectors.teams_tokens.subprocess.run", return_value=completed) as run,
    ):
        resolved = fetch_azure_cli_graph_token(timeout_s=3)

    args = run.call_args.args[0]
    assert resolved.token == "token"
    assert resolved.source == "azure_cli"
    assert "--resource" in args
    assert "https://graph.microsoft.com/" in args


def test_fetch_azure_cli_graph_token_reports_missing_cli() -> None:
    with patch("brain.connectors.teams_tokens.shutil.which", return_value=None):
        resolved = fetch_azure_cli_graph_token()

    assert resolved.token == ""
    assert resolved.source == "missing"
    assert "az CLI not found" in resolved.detail
