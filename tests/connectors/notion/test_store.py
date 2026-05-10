"""Tests for brain.connectors.notion.store — NotionSyncStore."""

from __future__ import annotations

import pytest

from brain.connectors.notion.store import NotionSyncStore


@pytest.fixture
def store(tmp_path):
    return NotionSyncStore(tmp_path / "notion_sync.db")


class TestNotionSyncStoreSchema:
    def test_creates_db(self, tmp_path):
        db = tmp_path / "test.db"
        assert not db.exists()
        NotionSyncStore(db)
        assert db.exists()

    def test_creates_parent_dirs(self, tmp_path):
        db = tmp_path / "nested" / "dir" / "sync.db"
        NotionSyncStore(db)
        assert db.exists()


class TestNotionSyncStoreUpsert:
    def test_insert_and_get(self, store):
        store.upsert_record("page-1", "2026-03-01T00:00:00Z", "abc123")
        rec = store.get_record("page-1")
        assert rec is not None
        assert rec["page_id"] == "page-1"
        assert rec["last_edited_time"] == "2026-03-01T00:00:00Z"
        assert rec["content_hash"] == "abc123"
        assert rec["sync_mode"] == "pull"
        assert rec["projection_version"] == 0

    def test_update_existing(self, store):
        store.upsert_record("page-1", "2026-03-01T00:00:00Z", "hash1")
        store.upsert_record("page-1", "2026-03-15T00:00:00Z", "hash2")
        rec = store.get_record("page-1")
        assert rec["last_edited_time"] == "2026-03-15T00:00:00Z"
        assert rec["content_hash"] == "hash2"

    def test_sync_mode(self, store):
        store.upsert_record("page-2", "2026-03-01Z", "h", sync_mode="project")
        assert store.get_record("page-2")["sync_mode"] == "project"

    def test_projection_version(self, store):
        store.upsert_record("page-3", "2026-03-01Z", "h", projection_version=5)
        assert store.get_record("page-3")["projection_version"] == 5

    def test_get_missing_returns_none(self, store):
        assert store.get_record("nonexistent") is None


class TestNotionSyncStoreList:
    def test_list_empty(self, store):
        assert store.list_records() == []

    def test_list_all(self, store):
        store.upsert_record("p1", "2026-01-01Z", "h1", sync_mode="pull")
        store.upsert_record("p2", "2026-01-02Z", "h2", sync_mode="project")
        records = store.list_records()
        assert len(records) == 2

    def test_list_by_mode(self, store):
        store.upsert_record("p1", "2026-01-01Z", "h1", sync_mode="pull")
        store.upsert_record("p2", "2026-01-02Z", "h2", sync_mode="project")
        pull = store.list_records(sync_mode="pull")
        assert len(pull) == 1
        assert pull[0]["page_id"] == "p1"

    def test_list_by_mode_empty(self, store):
        store.upsert_record("p1", "2026-01-01Z", "h1", sync_mode="pull")
        assert store.list_records(sync_mode="round_trip") == []


class TestNotionSyncStoreDelete:
    def test_delete(self, store):
        store.upsert_record("p1", "2026-01-01Z", "h")
        store.delete_record("p1")
        assert store.get_record("p1") is None

    def test_delete_nonexistent_noop(self, store):
        store.delete_record("nonexistent")  # should not raise


class TestNotionSyncStoreIsChanged:
    def test_new_page_is_changed(self, store):
        assert store.is_changed("new-page", "2026-01-01Z", "hash") is True

    def test_same_state_not_changed(self, store):
        store.upsert_record("p1", "2026-01-01Z", "hash")
        assert store.is_changed("p1", "2026-01-01Z", "hash") is False

    def test_different_time_is_changed(self, store):
        store.upsert_record("p1", "2026-01-01Z", "hash")
        assert store.is_changed("p1", "2026-01-02Z", "hash") is True

    def test_different_hash_is_changed(self, store):
        store.upsert_record("p1", "2026-01-01Z", "hash1")
        assert store.is_changed("p1", "2026-01-01Z", "hash2") is True


class TestNotionSyncStoreHashContent:
    def test_deterministic(self):
        h1 = NotionSyncStore.hash_content("hello world")
        h2 = NotionSyncStore.hash_content("hello world")
        assert h1 == h2

    def test_different_content(self):
        h1 = NotionSyncStore.hash_content("content A")
        h2 = NotionSyncStore.hash_content("content B")
        assert h1 != h2

    def test_is_hex_string(self):
        h = NotionSyncStore.hash_content("test")
        assert len(h) == 64
        assert all(c in "0123456789abcdef" for c in h)
