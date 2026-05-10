"""Tests for brain.connectors.notion.policy — NotionSyncPolicy."""

from __future__ import annotations

import pytest

from brain.connectors.notion.policy import ConflictResolution, NotionSyncPolicy


class TestConflictResolutionEnum:
    def test_values(self):
        assert ConflictResolution.LOCAL_WINS == "local-wins"
        assert ConflictResolution.NOTION_WINS == "notion-wins"
        assert ConflictResolution.MERGE == "merge"
        assert ConflictResolution.MANUAL == "manual"


class TestNotionSyncPolicyDefaults:
    def test_default_conflict_resolution(self):
        p = NotionSyncPolicy()
        assert p.conflict_resolution == ConflictResolution.NOTION_WINS

    def test_write_disabled_by_default(self):
        p = NotionSyncPolicy()
        assert p.write_enabled is False

    def test_no_filtering_by_default(self):
        p = NotionSyncPolicy()
        assert p.allow_page_ids == []
        assert p.block_page_ids == []


class TestIsPageAllowed:
    def test_all_allowed_when_no_lists(self):
        p = NotionSyncPolicy()
        assert p.is_page_allowed("any-page-id")

    def test_blocked_page_excluded(self):
        p = NotionSyncPolicy(block_page_ids=["bad-page"])
        assert not p.is_page_allowed("bad-page")

    def test_allowed_list_restricts(self):
        p = NotionSyncPolicy(allow_page_ids=["p1", "p2"])
        assert p.is_page_allowed("p1")
        assert p.is_page_allowed("p2")
        assert not p.is_page_allowed("p3")

    def test_block_overrides_allow(self):
        p = NotionSyncPolicy(allow_page_ids=["p1"], block_page_ids=["p1"])
        assert not p.is_page_allowed("p1")


class TestAssertWriteEnabled:
    def test_raises_when_disabled(self):
        p = NotionSyncPolicy(write_enabled=False)
        with pytest.raises(PermissionError, match="write_enabled"):
            p.assert_write_enabled()

    def test_passes_when_enabled(self):
        p = NotionSyncPolicy(write_enabled=True)
        p.assert_write_enabled()  # should not raise


class TestResolveConflict:
    LOCAL = {"version": "local"}
    REMOTE = {"version": "remote"}

    def test_local_wins(self):
        p = NotionSyncPolicy(conflict_resolution=ConflictResolution.LOCAL_WINS)
        result = p.resolve_conflict(local=self.LOCAL, remote=self.REMOTE)
        assert result == self.LOCAL

    def test_notion_wins(self):
        p = NotionSyncPolicy(conflict_resolution=ConflictResolution.NOTION_WINS)
        result = p.resolve_conflict(local=self.LOCAL, remote=self.REMOTE)
        assert result == self.REMOTE

    def test_merge_raises_not_implemented(self):
        p = NotionSyncPolicy(conflict_resolution=ConflictResolution.MERGE)
        with pytest.raises(NotImplementedError):
            p.resolve_conflict(local=self.LOCAL, remote=self.REMOTE)

    def test_manual_raises_value_error(self):
        p = NotionSyncPolicy(conflict_resolution=ConflictResolution.MANUAL)
        with pytest.raises(ValueError, match="MANUAL"):
            p.resolve_conflict(local=self.LOCAL, remote=self.REMOTE)
