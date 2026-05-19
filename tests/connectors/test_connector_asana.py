"""Tests for brain.connectors.asana.AsanaConnector (all mocked)."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

pytestmark = [pytest.mark.slow]


def test_missing_pat_raises_auth_error():
    from brain.connectors.asana import AsanaAuthError, AsanaConnector

    connector = AsanaConnector(pat="")
    with pytest.raises(AsanaAuthError, match="personal access token missing"):
        connector._headers()


def test_me_mocked():
    from brain.connectors import asana as asana_mod

    mock_response = MagicMock()
    mock_response.json.return_value = {
        "data": {"gid": "123", "name": "Alice", "email": "alice@example.com"}
    }
    mock_response.raise_for_status = MagicMock()

    with (
        patch.object(asana_mod, "_HTTPX_AVAILABLE", True),
        patch.object(asana_mod, "_httpx") as mock_httpx,
    ):
        mock_httpx.get.return_value = mock_response
        connector = asana_mod.AsanaConnector(pat="test_pat")
        me = connector.me()

    assert me["name"] == "Alice"
    assert me["email"] == "alice@example.com"


def test_list_workspaces_mocked():
    from brain.connectors import asana as asana_mod

    mock_response = MagicMock()
    mock_response.json.return_value = {"data": [{"gid": "ws1", "name": "My Workspace"}]}
    mock_response.raise_for_status = MagicMock()

    with (
        patch.object(asana_mod, "_HTTPX_AVAILABLE", True),
        patch.object(asana_mod, "_httpx") as mock_httpx,
    ):
        mock_httpx.get.return_value = mock_response
        connector = asana_mod.AsanaConnector(pat="test_pat")
        wss = connector.list_workspaces()

    assert len(wss) == 1
    assert wss[0]["name"] == "My Workspace"


def test_list_tasks_mocked():
    from brain.connectors import asana as asana_mod

    task_data = {
        "gid": "task1",
        "name": "Fix the thing",
        "notes": "Details here",
        "completed": False,
        "due_on": "2026-04-10",
        "assignee": {"name": "Alice"},
        "memberships": [{"project": {"name": "Project X"}}],
        "permalink_url": "https://app.asana.com/task1",
        "tags": [{"name": "urgent"}],
    }
    me_data = {"gid": "user1", "name": "Alice", "email": "a@b.com"}
    ws_data = [{"gid": "ws1", "name": "Workspace"}]

    call_count = [0]

    def fake_get(url, **kwargs):
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        call_count[0] += 1
        if "/users/me" in url:
            resp.json.return_value = {"data": me_data}
        elif "/workspaces" in url:
            resp.json.return_value = {"data": ws_data}
        else:
            resp.json.return_value = {"data": [task_data]}
        return resp

    with (
        patch.object(asana_mod, "_HTTPX_AVAILABLE", True),
        patch.object(asana_mod, "_httpx") as mock_httpx,
    ):
        mock_httpx.get.side_effect = fake_get
        connector = asana_mod.AsanaConnector(pat="test_pat")
        tasks = connector.list_my_tasks(workspace_gid="ws1")

    assert len(tasks) == 1
    assert tasks[0].name == "Fix the thing"
    assert tasks[0].project_names == ["Project X"]
    assert tasks[0].tags == ["urgent"]


def test_to_markdown():
    from brain.connectors.asana import AsanaConnector, AsanaTask

    tasks = [
        AsanaTask(
            gid="t1",
            name="Write tests",
            notes="Cover edge cases",
            completed=False,
            due_on="2026-05-01",
            assignee="Bob",
            project_names=["SecondBrain"],
            permalink_url="https://app.asana.com/t1",
        )
    ]
    md = AsanaConnector(pat="k").to_markdown(tasks)
    assert "Write tests" in md
    assert "SecondBrain" in md
    assert "Cover edge cases" in md


def test_import_error_without_httpx():
    from brain.connectors import asana as asana_mod

    with patch.object(asana_mod, "_HTTPX_AVAILABLE", False):
        connector = asana_mod.AsanaConnector(pat="test")
        with pytest.raises(ImportError):
            connector._get("/users/me")
