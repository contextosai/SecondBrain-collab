"""Tests for virtual workspace backends."""

from __future__ import annotations

from pathlib import Path

import pytest

from brain.runtime import CompositeWorkspaceBackend, LocalSessionEnv
from brain.runtime.workspace_backend import (
    SessionWorkspaceBackend,
    WorkspaceOperationError,
    WorkspacePathError,
)


def test_session_workspace_backend_reads_writes_edits_and_searches(tmp_path: Path) -> None:
    backend = SessionWorkspaceBackend(LocalSessionEnv(tmp_path), virtual_root="/workspace")

    written = backend.write_text(
        "/workspace/docs/note.txt",
        "alpha\nbeta\nalpha\n",
        mode="create",
    )

    assert written.path == "/workspace/docs/note.txt"
    assert written.created is True
    assert backend.read_text("docs/note.txt") == "alpha\nbeta\nalpha\n"

    appended = backend.write_text("/workspace/docs/note.txt", "tail\n", mode="append")
    assert appended.bytes_written == 5
    assert backend.read_text("docs/note.txt") == "alpha\nbeta\nalpha\ntail\n"

    entries = backend.list("/workspace/docs")
    assert [entry.to_dict() for entry in entries] == [
        {
            "name": "note.txt",
            "path": "/workspace/docs/note.txt",
            "type": "file",
            "size": 22,
        }
    ]

    with pytest.raises(WorkspaceOperationError, match="matches 2 locations"):
        backend.edit_text(
            "/workspace/docs/note.txt",
            old_string="alpha",
            new_string="omega",
        )

    edited = backend.edit_text(
        "/workspace/docs/note.txt",
        old_string="alpha",
        new_string="omega",
        replace_all=True,
    )
    assert edited.replacements == 2
    assert backend.read_text("/workspace/docs/note.txt") == "omega\nbeta\nomega\ntail\n"

    search = backend.grep("omega", path="/workspace", context_lines=1)
    assert search.files_with_matches == 1
    assert [match.line for match in search.matches] == [1, 3]
    assert search.matches[0].path == "/workspace/docs/note.txt"

    globbed = backend.glob("**/*.txt", path="/workspace")
    assert [entry.path for entry in globbed] == ["/workspace/docs/note.txt"]


def test_session_workspace_backend_rejects_wrong_roots_and_escapes(tmp_path: Path) -> None:
    backend = SessionWorkspaceBackend(LocalSessionEnv(tmp_path), virtual_root="/workspace")

    with pytest.raises(WorkspacePathError, match="outside /workspace"):
        backend.read_text("/scratch/file.txt")

    with pytest.raises(WorkspacePathError, match="escapes workspace root"):
        backend.write_text("../escape.txt", "blocked")


def test_composite_workspace_backend_routes_virtual_roots(tmp_path: Path) -> None:
    workspace_root = tmp_path / "repo"
    scratch_root = tmp_path / "scratch"
    backend = CompositeWorkspaceBackend(
        {
            "workspace": SessionWorkspaceBackend(
                LocalSessionEnv(workspace_root),
                virtual_root="/workspace",
            ),
            "scratch": SessionWorkspaceBackend(
                LocalSessionEnv(scratch_root),
                virtual_root="/scratch",
            ),
        },
        default_route="workspace",
    )

    backend.write_text("README.md", "repo\n")
    backend.write_text("/scratch/notes/run.txt", "scratch\n")

    assert (workspace_root / "README.md").read_text(encoding="utf-8") == "repo\n"
    assert (scratch_root / "notes" / "run.txt").read_text(encoding="utf-8") == "scratch\n"
    assert backend.read_text("/workspace/README.md") == "repo\n"
    assert backend.read_text("/scratch/notes/run.txt") == "scratch\n"
    assert backend.resolve_local_path("/workspace/README.md") == workspace_root / "README.md"

    root_entries = backend.list("/")
    assert [entry.path for entry in root_entries] == ["/scratch", "/workspace"]

    with pytest.raises(WorkspacePathError, match="unknown workspace root"):
        backend.read_text("/unknown/file.txt")
