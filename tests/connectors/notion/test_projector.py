"""Tests for brain.connectors.notion.projector — NotionProjector."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from brain.connectors.notion.policy import NotionSyncPolicy
from brain.connectors.notion.projector import NotionProjector


def _make_client(page_id: str = "new-page-id") -> MagicMock:
    client = MagicMock()
    client.create_page.return_value = {"id": page_id}
    client.update_page_properties.return_value = {}
    client.append_block_children.return_value = {}
    return client


class TestNotionProjectorCreate:
    def test_create_returns_page_id(self):
        client = _make_client("created-page")
        policy = NotionSyncPolicy(write_enabled=True)
        proj = NotionProjector(client, policy)
        pid = proj.create("parent-id", "My Doc", "# Title\n\nBody")
        assert pid == "created-page"

    def test_create_calls_create_page(self):
        client = _make_client()
        policy = NotionSyncPolicy(write_enabled=True)
        proj = NotionProjector(client, policy)
        proj.create("parent-id", "Test Title", "# Content")
        client.create_page.assert_called_once()
        call_kwargs = client.create_page.call_args
        assert call_kwargs[1]["parent"] == {"page_id": "parent-id"}

    def test_create_with_database_parent(self):
        client = _make_client()
        policy = NotionSyncPolicy(write_enabled=True)
        proj = NotionProjector(client, policy)
        proj.create("db-id", "Row Title", "content", parent_type="database_id")
        call_kwargs = client.create_page.call_args
        assert call_kwargs[1]["parent"] == {"database_id": "db-id"}

    def test_create_requires_write_enabled(self):
        client = _make_client()
        policy = NotionSyncPolicy(write_enabled=False)
        proj = NotionProjector(client, policy)
        with pytest.raises(PermissionError):
            proj.create("parent-id", "Title", "content")

    def test_create_with_empty_content(self):
        client = _make_client()
        policy = NotionSyncPolicy(write_enabled=True)
        proj = NotionProjector(client, policy)
        proj.create("parent-id", "Empty", "")
        # Should still create the page, just with no children blocks
        client.create_page.assert_called_once()

    def test_create_with_extra_properties(self):
        client = _make_client()
        policy = NotionSyncPolicy(write_enabled=True)
        proj = NotionProjector(client, policy)
        extra = {"Status": {"select": {"name": "Done"}}}
        proj.create("parent-id", "Title", "content", extra_properties=extra)
        call_kwargs = client.create_page.call_args
        props = call_kwargs[1]["properties"]
        assert "Status" in props


class TestNotionProjectorUpdate:
    def test_update_appends_blocks(self):
        client = _make_client()
        policy = NotionSyncPolicy(write_enabled=True)
        proj = NotionProjector(client, policy)
        proj.update("page-id", "# New Content\n\nBody text")
        client.append_block_children.assert_called_once()
        args = client.append_block_children.call_args[0]
        assert args[0] == "page-id"

    def test_update_requires_write_enabled(self):
        client = _make_client()
        policy = NotionSyncPolicy(write_enabled=False)
        proj = NotionProjector(client, policy)
        with pytest.raises(PermissionError):
            proj.update("page-id", "content")

    def test_update_empty_content_noop(self):
        client = _make_client()
        policy = NotionSyncPolicy(write_enabled=True)
        proj = NotionProjector(client, policy)
        proj.update("page-id", "")
        client.append_block_children.assert_not_called()


class TestNotionProjectorUpdateProperties:
    def test_update_properties(self):
        client = _make_client()
        policy = NotionSyncPolicy(write_enabled=True)
        proj = NotionProjector(client, policy)
        props = {"Status": {"select": {"name": "Done"}}}
        proj.update_properties("page-id", props)
        client.update_page_properties.assert_called_once_with("page-id", props)

    def test_update_properties_requires_write_enabled(self):
        client = _make_client()
        policy = NotionSyncPolicy(write_enabled=False)
        proj = NotionProjector(client, policy)
        with pytest.raises(PermissionError):
            proj.update_properties("page-id", {})
