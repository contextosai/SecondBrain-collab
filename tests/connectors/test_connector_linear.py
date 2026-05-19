"""Tests for brain.connectors.linear.LinearConnector (all mocked)."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

pytestmark = [pytest.mark.slow]


def _make_connector(api_key: str = "lin_api_test") -> "object":
    from brain.connectors.linear import LinearConnector

    return LinearConnector(api_key=api_key)


def test_missing_key_raises_auth_error():
    from brain.connectors.linear import LinearAuthError, LinearConnector

    connector = LinearConnector(api_key="")
    with pytest.raises(LinearAuthError, match="API key missing"):
        connector._headers()


def test_query_mocked():
    from brain.connectors import linear as lin_mod

    mock_response = MagicMock()
    mock_response.json.return_value = {
        "data": {"teams": {"nodes": [{"id": "t1", "name": "Eng", "key": "ENG"}]}}
    }
    mock_response.raise_for_status = MagicMock()

    with (
        patch.object(lin_mod, "_HTTPX_AVAILABLE", True),
        patch.object(lin_mod, "_httpx") as mock_httpx,
    ):
        mock_httpx.post.return_value = mock_response
        connector = lin_mod.LinearConnector(api_key="lin_api_key")
        data = connector._query("query { teams { nodes { id name key } } }")
        assert "teams" in data
        assert data["teams"]["nodes"][0]["key"] == "ENG"


def test_list_issues_mocked():
    from brain.connectors import linear as lin_mod

    nodes = [
        {
            "id": "i1",
            "identifier": "ENG-42",
            "title": "Fix bug",
            "description": "A nasty bug",
            "dueDate": "2026-04-10",
            "createdAt": "2026-04-01",
            "updatedAt": "2026-04-02",
            "priority": 2,
            "url": "https://linear.app/issue/ENG-42",
            "state": {"name": "In Progress"},
            "assignee": {"name": "Alice"},
            "team": {"name": "Engineering"},
            "labels": {"nodes": [{"name": "backend"}]},
        }
    ]
    mock_response = MagicMock()
    mock_response.json.return_value = {"data": {"issues": {"nodes": nodes}}}
    mock_response.raise_for_status = MagicMock()

    with (
        patch.object(lin_mod, "_HTTPX_AVAILABLE", True),
        patch.object(lin_mod, "_httpx") as mock_httpx,
    ):
        mock_httpx.post.return_value = mock_response
        connector = lin_mod.LinearConnector(api_key="lin_api_key")
        issues = connector.list_issues()

    assert len(issues) == 1
    assert issues[0].identifier == "ENG-42"
    assert issues[0].state == "In Progress"
    assert issues[0].assignee == "Alice"
    assert issues[0].labels == ["backend"]


def test_list_teams_mocked():
    from brain.connectors import linear as lin_mod

    mock_response = MagicMock()
    mock_response.json.return_value = {
        "data": {"teams": {"nodes": [{"id": "t1", "name": "Eng", "key": "ENG"}]}}
    }
    mock_response.raise_for_status = MagicMock()

    with (
        patch.object(lin_mod, "_HTTPX_AVAILABLE", True),
        patch.object(lin_mod, "_httpx") as mock_httpx,
    ):
        mock_httpx.post.return_value = mock_response
        connector = lin_mod.LinearConnector(api_key="key")
        teams = connector.list_teams()

    assert len(teams) == 1
    assert teams[0]["key"] == "ENG"


def test_to_markdown():
    from brain.connectors.linear import LinearConnector, LinearIssue

    issues = [
        LinearIssue(
            id="i1",
            identifier="ENG-1",
            title="Test Issue",
            state="Todo",
            priority=3,
            assignee="Bob",
            team="Eng",
            url="https://linear.app/ENG-1",
            description="Some description",
            due_date="2026-05-01",
            labels=["feature"],
        )
    ]
    md = LinearConnector(api_key="k").to_markdown(issues)
    assert "ENG-1" in md
    assert "Test Issue" in md
    assert "Some description" in md


def test_import_error_without_httpx():
    from brain.connectors import linear as lin_mod

    with patch.object(lin_mod, "_HTTPX_AVAILABLE", False):
        connector = lin_mod.LinearConnector(api_key="key")
        with pytest.raises(ImportError):
            connector._query("query { viewer { id } }")
