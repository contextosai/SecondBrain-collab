"""Tests for brain.connectors.notion.sync — NotionSyncEngine."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from brain.connectors.notion.auth import NotionAuth
from brain.connectors.notion.models import IngestItem
from brain.connectors.notion.policy import NotionSyncPolicy
from brain.connectors.notion.store import NotionSyncStore
from brain.connectors.notion.sync import NotionSyncEngine
from brain.connectors.state import ConnectorStateStore


def _make_page(
    page_id: str = "page-1", title: str = "My Page", last_edited: str = "2026-03-01T10:00:00Z"
) -> dict:
    return {
        "object": "page",
        "id": page_id,
        "url": f"https://notion.so/{page_id}",
        "last_edited_time": last_edited,
        "created_time": "2026-01-01T00:00:00Z",
        "properties": {"Name": {"type": "title", "title": [{"plain_text": title}]}},
    }


def _make_mock_rest(
    search_pages: list[dict] | None = None,
    has_more: bool = False,
    blocks: list[dict] | None = None,
    page_result: dict | None = None,
):
    """Build a MagicMock NotionRESTClient."""
    rest = MagicMock()
    pages = search_pages or []
    rest.search_all_pages.return_value = {
        "results": pages,
        "has_more": has_more,
        "next_cursor": None,
    }
    rest.get_block_children.return_value = blocks or []
    if page_result:
        rest.get_page.return_value = page_result
    return rest


def _make_engine(
    rest: MagicMock,
    state_store: ConnectorStateStore | None = None,
    sync_store: NotionSyncStore | None = None,
    policy: NotionSyncPolicy | None = None,
) -> NotionSyncEngine:
    engine = NotionSyncEngine(
        NotionAuth(token="tok"),
        state_store=state_store,
        sync_store=sync_store,
        policy=policy,
    )
    engine._rest = rest
    return engine


class TestPullIndex:
    def test_returns_ingest_items(self):
        rest = _make_mock_rest(search_pages=[_make_page()])
        engine = _make_engine(rest)
        items = engine.pull_index()
        assert len(items) == 1
        assert items[0].title == "My Page"

    def test_empty_search_returns_empty(self):
        rest = _make_mock_rest()
        items = _make_engine(rest).pull_index()
        assert items == []

    def test_cursor_stops_at_already_seen(self, tmp_path):
        state_db = tmp_path / "state.db"
        state = ConnectorStateStore(state_db)
        state.set_cursor("notion", "last_edited_time", "2026-03-10T00:00:00Z")

        # Page was edited before the cursor — should be skipped
        old_page = _make_page(last_edited="2026-03-01T00:00:00Z")
        rest = _make_mock_rest(search_pages=[old_page])
        engine = _make_engine(rest, state_store=state)
        items = engine.pull_index()
        assert items == []

    def test_cursor_updated_after_sync(self, tmp_path):
        state_db = tmp_path / "state.db"
        state = ConnectorStateStore(state_db)

        page = _make_page(last_edited="2026-03-15T00:00:00Z")
        rest = _make_mock_rest(search_pages=[page])
        engine = _make_engine(rest, state_store=state)
        engine.pull_index()

        new_cursor = state.get_cursor("notion", "last_edited_time")
        assert new_cursor == "2026-03-15T00:00:00Z"

    def test_block_fetch_failure_continues(self):
        rest = _make_mock_rest(search_pages=[_make_page()])
        rest.get_block_children.side_effect = RuntimeError("network error")
        engine = _make_engine(rest)
        items = engine.pull_index()
        assert len(items) == 1
        assert "(empty page)" in items[0].content

    def test_search_failure_returns_empty(self):
        rest = _make_mock_rest()
        rest.search_all_pages.side_effect = RuntimeError("API error")
        items = _make_engine(rest).pull_index()
        assert items == []

    def test_policy_blocks_page(self):
        policy = NotionSyncPolicy(block_page_ids=["page-1"])
        rest = _make_mock_rest(search_pages=[_make_page("page-1")])
        engine = _make_engine(rest, policy=policy)
        items = engine.pull_index()
        assert items == []

    def test_policy_allows_only_listed_pages(self):
        policy = NotionSyncPolicy(allow_page_ids=["page-2"])
        rest = _make_mock_rest(search_pages=[_make_page("page-1"), _make_page("page-2")])
        engine = _make_engine(rest, policy=policy)
        items = engine.pull_index()
        assert len(items) == 1
        assert items[0].source_id == "notion:page-2"

    def test_sync_store_updated(self, tmp_path):
        sync_store = NotionSyncStore(tmp_path / "sync.db")
        page = _make_page("page-1", last_edited="2026-03-01T00:00:00Z")
        rest = _make_mock_rest(search_pages=[page])
        engine = _make_engine(rest, sync_store=sync_store)
        engine.pull_index()
        rec = sync_store.get_record("page-1")
        assert rec is not None
        assert rec["sync_mode"] == "pull"

    def test_max_pages_policy(self):
        policy = NotionSyncPolicy(max_pages_per_sync=2)
        pages = [_make_page(f"p{i}", last_edited=f"2026-03-{i:02d}T00:00:00Z") for i in range(1, 6)]
        rest = _make_mock_rest(search_pages=pages)
        engine = _make_engine(rest, policy=policy)
        items = engine.pull_index()
        assert len(items) == 2


class TestSelectiveRoundTrip:
    def test_fetches_specific_pages(self):
        page = _make_page("page-1")
        rest = _make_mock_rest(page_result=page)
        engine = _make_engine(rest)
        items = engine.selective_round_trip(["page-1"])
        assert len(items) == 1

    def test_skips_unchanged_pages(self, tmp_path):
        sync_store = NotionSyncStore(tmp_path / "sync.db")
        page = _make_page("page-1", last_edited="2026-03-01T00:00:00Z")
        rest = _make_mock_rest(page_result=page, blocks=[])

        # Pre-populate store with same state
        content_hash = NotionSyncStore.hash_content("")  # empty blocks → empty md
        sync_store.upsert_record("page-1", "2026-03-01T00:00:00Z", content_hash)

        engine = _make_engine(rest, sync_store=sync_store)
        items = engine.selective_round_trip(["page-1"])
        assert items == []

    def test_fetches_changed_pages(self, tmp_path):
        sync_store = NotionSyncStore(tmp_path / "sync.db")
        page = _make_page("page-1", last_edited="2026-03-15T00:00:00Z")
        rest = _make_mock_rest(page_result=page, blocks=[])

        # Old state with different timestamp
        sync_store.upsert_record("page-1", "2026-03-01T00:00:00Z", "old-hash")

        engine = _make_engine(rest, sync_store=sync_store)
        items = engine.selective_round_trip(["page-1"])
        assert len(items) == 1

    def test_selective_round_trip_skips_page_after_pull_index(self, tmp_path):
        sync_store = NotionSyncStore(tmp_path / "sync.db")
        page = _make_page("page-1", last_edited="2026-03-01T00:00:00Z")
        blocks = [
            {
                "type": "paragraph",
                "paragraph": {"rich_text": [{"plain_text": "Current body"}]},
            }
        ]
        rest = _make_mock_rest(search_pages=[page], blocks=blocks, page_result=page)
        engine = _make_engine(rest, sync_store=sync_store)

        assert len(engine.pull_index()) == 1
        assert engine.selective_round_trip(["page-1"]) == []


class TestProjectWriteback:
    def test_requires_write_enabled(self):
        rest = _make_mock_rest()
        engine = _make_engine(rest, policy=NotionSyncPolicy(write_enabled=False))
        with pytest.raises(PermissionError):
            engine.project_writeback("page-1", "# Content")

    def test_appends_blocks(self):
        policy = NotionSyncPolicy(write_enabled=True)
        rest = _make_mock_rest()
        engine = _make_engine(rest, policy=policy)
        engine.project_writeback("page-1", "# Heading\n\nBody text")
        rest.append_block_children.assert_called_once()
        args = rest.append_block_children.call_args[0]
        assert args[0] == "page-1"
        assert len(args[1]) > 0

    def test_empty_content_noop(self):
        policy = NotionSyncPolicy(write_enabled=True)
        rest = _make_mock_rest()
        engine = _make_engine(rest, policy=policy)
        engine.project_writeback("page-1", "")
        rest.append_block_children.assert_not_called()


class TestAppendEvidence:
    def test_requires_write_enabled(self):
        rest = _make_mock_rest()
        engine = _make_engine(rest)
        with pytest.raises(PermissionError):
            engine.append_evidence("page-1", "Evidence text")

    def test_appends_blocks(self):
        policy = NotionSyncPolicy(write_enabled=True)
        rest = _make_mock_rest()
        engine = _make_engine(rest, policy=policy)
        engine.append_evidence("page-1", "- Key finding")
        rest.append_block_children.assert_called_once()


class TestWriteItemsToVault:
    def test_creates_files(self, tmp_path):
        engine = NotionSyncEngine(NotionAuth(token=""))
        items = [
            IngestItem(
                title="Test Page",
                content="# Test\n\nContent.",
                source_id="notion:abc",
                source_url="https://notion.so/abc",
            )
        ]
        paths = engine.write_items_to_vault(items, tmp_path)
        assert len(paths) == 1
        assert paths[0].exists()
        text = paths[0].read_text()
        assert "Test Page" in text
        assert "connector: notion" in text

    def test_creates_inbox_dir(self, tmp_path):
        engine = NotionSyncEngine(NotionAuth(token=""))
        engine.write_items_to_vault([], tmp_path)
        assert (tmp_path / "00_inbox" / "notion").is_dir()

    def test_unique_filenames(self, tmp_path):
        engine = NotionSyncEngine(NotionAuth(token=""))
        items = [
            IngestItem("Same Title", "c", "notion:a", "u"),
            IngestItem("Same Title", "c", "notion:b", "u"),
        ]
        paths = engine.write_items_to_vault(items, tmp_path)
        assert paths[0] != paths[1]
