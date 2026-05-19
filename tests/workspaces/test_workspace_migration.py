"""Tests for :func:`brain.workspaces.migration.migrate_to_default`.

Covers: legacy layout → migrated layout, registry seeding, idempotency on
second call, system directories left in place, conflict-safe behaviour.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from brain.workspaces.migration import migrate_to_default
from brain.workspaces.registry import DEFAULT_WORKSPACE_ID, WorkspaceRegistry

pytestmark = [pytest.mark.slow]


def _build_legacy_layout(tmp_path: Path) -> tuple[Path, Path]:
    """Set up a pre-multi-tenant layout under tmp_path/state and tmp_path/vault."""
    state = tmp_path / "state"
    vault = tmp_path / "vault"
    state.mkdir()
    vault.mkdir()
    # Legacy state files (the 6 SQLite DBs + a chroma dir)
    (state / "runtime.db").write_bytes(b"runtime-db-bytes")
    (state / "memory.db").write_bytes(b"memory-db-bytes")
    (state / "knowledge.db").write_bytes(b"knowledge-db-bytes")
    chroma = state / "chroma"
    chroma.mkdir()
    (chroma / "collections.bin").write_bytes(b"chroma-collections")
    # System file that must NOT move (prefix _)
    (state / "_registry.db").write_bytes(b"registry-db-bytes")
    # Legacy vault content
    (vault / "00_inbox").mkdir()
    (vault / "00_inbox" / "note.md").write_text("# inbox note")
    (vault / "01_projects").mkdir()
    (vault / "01_projects" / "alpha.md").write_text("# alpha project")
    (vault / "_prompts").mkdir()
    (vault / "_prompts" / "system.md").write_text("system prompt")
    return state, vault


def test_migrate_moves_legacy_state_into_default(tmp_path: Path) -> None:
    state, vault = _build_legacy_layout(tmp_path)
    migrate_to_default(state, vault)

    # Files are now under state/default/
    assert (state / "default" / "runtime.db").exists()
    assert (state / "default" / "memory.db").read_bytes() == b"memory-db-bytes"
    assert (state / "default" / "chroma" / "collections.bin").exists()
    # Originals are gone (we moved, not copied).
    assert not (state / "runtime.db").exists()
    assert not (state / "chroma").exists()


def test_migrate_moves_legacy_vault_into_default(tmp_path: Path) -> None:
    state, vault = _build_legacy_layout(tmp_path)
    migrate_to_default(state, vault)

    assert (vault / "default" / "00_inbox" / "note.md").read_text() == "# inbox note"
    assert (vault / "default" / "01_projects" / "alpha.md").exists()
    assert not (vault / "00_inbox").exists()
    assert not (vault / "01_projects").exists()


def test_migrate_leaves_system_dirs_in_place(tmp_path: Path) -> None:
    """Names starting with `_` are shared global state and stay at the root."""
    state, vault = _build_legacy_layout(tmp_path)
    migrate_to_default(state, vault)

    # _registry.db at state root stays.
    assert (state / "_registry.db").read_bytes() == b"registry-db-bytes"
    assert not (state / "default" / "_registry.db").exists()
    # _prompts at vault root stays.
    assert (vault / "_prompts" / "system.md").exists()
    assert not (vault / "default" / "_prompts").exists()


def test_migrate_seeds_registry(tmp_path: Path) -> None:
    state, vault = _build_legacy_layout(tmp_path)
    reg = WorkspaceRegistry(tmp_path / "_registry.db")
    result = migrate_to_default(state, vault, registry=reg)

    assert result.workspace_seeded is True
    ws = reg.get_workspace(DEFAULT_WORKSPACE_ID)
    assert ws is not None
    assert ws.workspace_id == DEFAULT_WORKSPACE_ID
    assert ws.state_dir == state / "default"
    assert ws.vault_dir == vault / "default"


def test_migrate_returns_moved_entry_names(tmp_path: Path) -> None:
    state, vault = _build_legacy_layout(tmp_path)
    result = migrate_to_default(state, vault)

    # We expect (at minimum) the legacy db files and chroma dir reported.
    assert "runtime.db" in result.moved_state_entries
    assert "memory.db" in result.moved_state_entries
    assert "chroma" in result.moved_state_entries
    assert "_registry.db" not in result.moved_state_entries
    assert "00_inbox" in result.moved_vault_entries
    assert "_prompts" not in result.moved_vault_entries


def test_migrate_idempotent_on_second_call(tmp_path: Path) -> None:
    """Running the migration twice must not re-move files or duplicate the
    workspace row."""
    state, vault = _build_legacy_layout(tmp_path)
    reg = WorkspaceRegistry(tmp_path / "_registry.db")
    first = migrate_to_default(state, vault, registry=reg)
    assert first.workspace_seeded is True
    assert first.moved_state_entries  # something was moved

    # Add a marker file inside the migrated location so we can detect any
    # accidental clobber.
    (state / "default" / "marker.txt").write_text("do-not-touch")

    second = migrate_to_default(state, vault, registry=reg)
    assert second.workspace_seeded is False  # already there
    assert second.already_migrated is True
    assert second.moved_state_entries == []
    assert second.moved_vault_entries == []

    assert (state / "default" / "marker.txt").read_text() == "do-not-touch"
    assert (state / "default" / "runtime.db").exists()
    # Workspace count is still 1.
    assert len(reg.list_workspaces()) == 1


def test_migrate_with_no_legacy_data_creates_empty_default(tmp_path: Path) -> None:
    """Calling migrate on an empty install just creates state/default/ + vault/default/."""
    state = tmp_path / "state"
    vault = tmp_path / "vault"
    reg = WorkspaceRegistry(tmp_path / "_registry.db")
    result = migrate_to_default(state, vault, registry=reg)

    assert (state / "default").is_dir()
    assert (vault / "default").is_dir()
    assert result.moved_state_entries == []
    assert result.moved_vault_entries == []
    # Workspace was still seeded.
    assert reg.get_workspace(DEFAULT_WORKSPACE_ID) is not None


def test_migrate_does_not_clobber_conflicts(tmp_path: Path) -> None:
    """If state/default/X already exists when we'd move state/X, we leave the
    original alone (no clobber)."""
    state = tmp_path / "state"
    vault = tmp_path / "vault"
    state.mkdir()
    vault.mkdir()
    (state / "default").mkdir()
    (state / "default" / "runtime.db").write_bytes(b"already-here")
    (state / "runtime.db").write_bytes(b"legacy-version")

    migrate_to_default(state, vault)

    # already-migrated case — we left both in place because target dir exists.
    assert (state / "default" / "runtime.db").read_bytes() == b"already-here"
    # And we did NOT move the original (it would have collided).
    assert (state / "runtime.db").exists()
    assert (state / "runtime.db").read_bytes() == b"legacy-version"


def test_migrate_into_custom_workspace_id(tmp_path: Path) -> None:
    state, vault = _build_legacy_layout(tmp_path)
    reg = WorkspaceRegistry(tmp_path / "_registry.db")
    migrate_to_default(state, vault, registry=reg, workspace_id="legacy", display_name="Legacy")

    assert (state / "legacy" / "runtime.db").exists()
    assert (vault / "legacy" / "00_inbox").exists()
    ws = reg.get_workspace("legacy")
    assert ws is not None
    assert ws.display_name == "Legacy"


def test_migrate_creates_target_dirs_when_root_missing(tmp_path: Path) -> None:
    """If state_dir / vault_dir don't exist yet, the migration creates them."""
    state = tmp_path / "fresh-state"
    vault = tmp_path / "fresh-vault"
    migrate_to_default(state, vault)
    assert state.exists()
    assert vault.exists()
    assert (state / "default").exists()
    assert (vault / "default").exists()
