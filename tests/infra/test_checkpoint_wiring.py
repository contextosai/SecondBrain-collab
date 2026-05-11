"""Tests for CheckpointStore wiring into the agent harness."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from brain.agent.tools import AgentToolRegistry
from brain.chat.checkpoints import CheckpointStore


class TestCheckpointStore:
    """Unit tests for CheckpointStore snapshot/undo logic."""

    def test_snapshot_existing_file(self, tmp_path: Path) -> None:
        f = tmp_path / "hello.txt"
        f.write_text("original")
        store = CheckpointStore()
        store.snapshot([f], description="write_file")
        assert store.depth == 1

    def test_snapshot_nonexistent_file(self, tmp_path: Path) -> None:
        f = tmp_path / "new.txt"
        store = CheckpointStore()
        store.snapshot([f], description="write_file")
        assert store.depth == 1

    def test_undo_restores_content(self, tmp_path: Path) -> None:
        f = tmp_path / "hello.txt"
        f.write_text("original")
        store = CheckpointStore()
        store.snapshot([f], description="write_file")
        f.write_text("modified")
        batch = store.undo()
        assert batch is not None
        assert f.read_text() == "original"
        assert store.depth == 0

    def test_undo_removes_new_file(self, tmp_path: Path) -> None:
        f = tmp_path / "new.txt"
        store = CheckpointStore()
        store.snapshot([f], description="write_file")
        f.write_text("created")
        batch = store.undo()
        assert batch is not None
        assert not f.exists()

    def test_undo_empty_returns_none(self) -> None:
        store = CheckpointStore()
        assert store.undo() is None

    def test_max_batches_respected(self, tmp_path: Path) -> None:
        f = tmp_path / "file.txt"
        f.write_text("data")
        store = CheckpointStore(max_batches=3)
        for i in range(5):
            store.snapshot([f], description=f"op_{i}")
        assert store.depth == 3

    def test_clear(self, tmp_path: Path) -> None:
        f = tmp_path / "file.txt"
        f.write_text("data")
        store = CheckpointStore()
        store.snapshot([f], description="test")
        store.clear()
        assert store.depth == 0

    def test_empty_paths_no_batch(self) -> None:
        store = CheckpointStore()
        store.snapshot([], description="noop")
        assert store.depth == 0


class TestExtractWritePaths:
    """Tests for AgentToolRegistry.extract_write_paths."""

    def _make_registry(self) -> AgentToolRegistry:
        mock = MagicMock(spec=AgentToolRegistry)
        mock.extract_write_paths = AgentToolRegistry.extract_write_paths.__get__(mock)
        return mock

    def test_path_key(self) -> None:
        reg = self._make_registry()
        paths = reg.extract_write_paths("write_file", {"path": "/tmp/test.py"})
        assert len(paths) == 1
        assert paths[0] == Path("/tmp/test.py")

    def test_file_path_key(self) -> None:
        reg = self._make_registry()
        paths = reg.extract_write_paths("some_tool", {"file_path": "/tmp/x.py"})
        assert len(paths) == 1

    def test_no_path_returns_empty(self) -> None:
        reg = self._make_registry()
        paths = reg.extract_write_paths("web_search", {"query": "test"})
        assert paths == []

    def test_empty_string_ignored(self) -> None:
        reg = self._make_registry()
        paths = reg.extract_write_paths("write_file", {"path": "  "})
        assert paths == []
