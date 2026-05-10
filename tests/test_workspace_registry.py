"""Unit tests for :mod:`brain.workspaces.registry`.

Covers: workspace CRUD, token issue + lookup, hash-based storage (raw token
never stored), revocation, and allowed_actor_ids round-trip.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from brain.workspaces.registry import (
    DEFAULT_WORKSPACE_ID,
    TOKEN_PREFIX,
    Workspace,
    WorkspaceRegistry,
    generate_token,
    hash_token,
)


# ── helpers ────────────────────────────────────────────────────────────────


def _registry(tmp_path: Path) -> WorkspaceRegistry:
    return WorkspaceRegistry(tmp_path / "_registry.db")


# ── workspace CRUD ─────────────────────────────────────────────────────────


def test_register_workspace_basic(tmp_path: Path) -> None:
    reg = _registry(tmp_path)
    ws = reg.register_workspace(
        "team-platform",
        display_name="Platform Team",
        state_root=tmp_path / "state",
        vault_root=tmp_path / "vault",
    )
    assert isinstance(ws, Workspace)
    assert ws.workspace_id == "team-platform"
    assert ws.display_name == "Platform Team"
    assert ws.state_dir == tmp_path / "state" / "team-platform"
    assert ws.vault_dir == tmp_path / "vault" / "team-platform"
    assert ws.metadata == {}


def test_register_workspace_normalises_slug(tmp_path: Path) -> None:
    reg = _registry(tmp_path)
    ws = reg.register_workspace(
        "Team-Alpha",
        state_root=tmp_path / "state",
        vault_root=tmp_path / "vault",
    )
    # Lowercased, stored under that.
    assert ws.workspace_id == "team-alpha"
    assert reg.get_workspace("team-alpha") is not None
    assert reg.get_workspace("Team-Alpha") is None  # exact match required


def test_register_workspace_rejects_invalid_slugs(tmp_path: Path) -> None:
    reg = _registry(tmp_path)
    for bad in ["", " ", "has spaces", "with/slash", "-leading-dash", "_underscore-start"]:
        with pytest.raises(ValueError):
            reg.register_workspace(
                bad,
                state_root=tmp_path / "state",
                vault_root=tmp_path / "vault",
            )


def test_register_workspace_duplicate_rejected(tmp_path: Path) -> None:
    reg = _registry(tmp_path)
    reg.register_workspace("ws-a", state_root=tmp_path / "s", vault_root=tmp_path / "v")
    with pytest.raises(ValueError):
        reg.register_workspace("ws-a", state_root=tmp_path / "s", vault_root=tmp_path / "v")


def test_list_workspaces_returns_sorted(tmp_path: Path) -> None:
    reg = _registry(tmp_path)
    reg.register_workspace("zeta", state_root=tmp_path / "s", vault_root=tmp_path / "v")
    reg.register_workspace("alpha", state_root=tmp_path / "s", vault_root=tmp_path / "v")
    reg.register_workspace("mid", state_root=tmp_path / "s", vault_root=tmp_path / "v")
    ids = [ws.workspace_id for ws in reg.list_workspaces()]
    assert ids == ["alpha", "mid", "zeta"]


def test_get_workspace_missing(tmp_path: Path) -> None:
    reg = _registry(tmp_path)
    assert reg.get_workspace("nope") is None


def test_register_with_explicit_dirs(tmp_path: Path) -> None:
    reg = _registry(tmp_path)
    ws = reg.register_workspace(
        "explicit",
        state_dir=tmp_path / "custom-state-explicit",
        vault_dir=tmp_path / "custom-vault-explicit",
    )
    assert ws.state_dir == tmp_path / "custom-state-explicit"
    assert ws.vault_dir == tmp_path / "custom-vault-explicit"


def test_register_workspace_with_metadata(tmp_path: Path) -> None:
    reg = _registry(tmp_path)
    meta = {"owner": "p@example.com", "tags": ["alpha", "beta"]}
    ws = reg.register_workspace(
        "meta",
        state_root=tmp_path / "s",
        vault_root=tmp_path / "v",
        metadata=meta,
    )
    assert ws.metadata == meta
    fetched = reg.get_workspace("meta")
    assert fetched is not None
    assert fetched.metadata == meta


def test_delete_workspace_cascades_tokens(tmp_path: Path) -> None:
    reg = _registry(tmp_path)
    reg.register_workspace("kill-me", state_root=tmp_path / "s", vault_root=tmp_path / "v")
    reg.issue_token("kill-me")
    assert len(reg.list_tokens("kill-me")) == 1
    assert reg.delete_workspace("kill-me") is True
    assert reg.get_workspace("kill-me") is None
    assert reg.list_tokens("kill-me") == []


# ── tokens ─────────────────────────────────────────────────────────────────


def test_generate_token_format() -> None:
    raw = generate_token()
    assert raw.startswith(TOKEN_PREFIX)
    assert len(raw) > len(TOKEN_PREFIX) + 20


def test_hash_token_is_deterministic_and_collision_free() -> None:
    a = hash_token("ws_one")
    b = hash_token("ws_one")
    c = hash_token("ws_two")
    assert a == b
    assert a != c
    assert len(a) == 64  # SHA-256 hex


def test_issue_and_lookup_token(tmp_path: Path) -> None:
    reg = _registry(tmp_path)
    reg.register_workspace("ws", state_root=tmp_path / "s", vault_root=tmp_path / "v")
    raw, record = reg.issue_token("ws", allowed_actor_ids=["alice"], scopes=["read"])
    assert raw.startswith(TOKEN_PREFIX)
    assert record.workspace_id == "ws"
    assert record.allowed_actor_ids == ["alice"]
    assert record.scopes == ["read"]
    looked_up = reg.lookup_token(raw)
    assert looked_up is not None
    assert looked_up.token_id == record.token_id
    assert looked_up.workspace_id == "ws"


def test_raw_token_never_stored(tmp_path: Path) -> None:
    """Critical: only the SHA-256 hash should appear in the DB, never the raw token."""
    reg = _registry(tmp_path)
    reg.register_workspace("ws", state_root=tmp_path / "s", vault_root=tmp_path / "v")
    raw, _ = reg.issue_token("ws")
    db_bytes = (tmp_path / "_registry.db").read_bytes()
    assert raw.encode("utf-8") not in db_bytes
    # But the hash should be there.
    assert hash_token(raw).encode("utf-8") in db_bytes


def test_lookup_unknown_token_returns_none(tmp_path: Path) -> None:
    reg = _registry(tmp_path)
    reg.register_workspace("ws", state_root=tmp_path / "s", vault_root=tmp_path / "v")
    assert reg.lookup_token("ws_nonexistent") is None


def test_revoke_token_blocks_lookup(tmp_path: Path) -> None:
    reg = _registry(tmp_path)
    reg.register_workspace("ws", state_root=tmp_path / "s", vault_root=tmp_path / "v")
    raw, record = reg.issue_token("ws")
    assert reg.lookup_token(raw) is not None
    assert reg.revoke_token(record.token_id) is True
    assert reg.lookup_token(raw) is None


def test_revoke_token_idempotent(tmp_path: Path) -> None:
    reg = _registry(tmp_path)
    reg.register_workspace("ws", state_root=tmp_path / "s", vault_root=tmp_path / "v")
    _, record = reg.issue_token("ws")
    assert reg.revoke_token(record.token_id) is True
    # Second revoke is a no-op (already revoked).
    assert reg.revoke_token(record.token_id) is False


def test_revoke_unknown_token_returns_false(tmp_path: Path) -> None:
    reg = _registry(tmp_path)
    assert reg.revoke_token(99999) is False


def test_issue_token_unknown_workspace(tmp_path: Path) -> None:
    reg = _registry(tmp_path)
    with pytest.raises(ValueError):
        reg.issue_token("missing")


def test_token_with_no_actor_restrictions(tmp_path: Path) -> None:
    """allowed_actor_ids empty == any actor (or no actor) is accepted at the registry level."""
    reg = _registry(tmp_path)
    reg.register_workspace("open", state_root=tmp_path / "s", vault_root=tmp_path / "v")
    raw, record = reg.issue_token("open")
    assert record.allowed_actor_ids == []
    assert reg.lookup_token(raw) is not None


def test_token_with_multiple_actors(tmp_path: Path) -> None:
    reg = _registry(tmp_path)
    reg.register_workspace("ws", state_root=tmp_path / "s", vault_root=tmp_path / "v")
    _, record = reg.issue_token("ws", allowed_actor_ids=["alice", "bob", "carol"])
    assert record.allowed_actor_ids == ["alice", "bob", "carol"]


def test_touch_token_updates_last_used(tmp_path: Path) -> None:
    reg = _registry(tmp_path)
    reg.register_workspace("ws", state_root=tmp_path / "s", vault_root=tmp_path / "v")
    raw, record = reg.issue_token("ws")
    assert record.last_used_at is None
    reg.touch_token(record.token_hash)
    refreshed = reg.lookup_token(raw)
    assert refreshed is not None
    assert refreshed.last_used_at is not None


def test_list_tokens_filters_by_workspace(tmp_path: Path) -> None:
    reg = _registry(tmp_path)
    reg.register_workspace("a", state_root=tmp_path / "s", vault_root=tmp_path / "v")
    reg.register_workspace("b", state_root=tmp_path / "s", vault_root=tmp_path / "v")
    reg.issue_token("a")
    reg.issue_token("a")
    reg.issue_token("b")
    assert len(reg.list_tokens("a")) == 2
    assert len(reg.list_tokens("b")) == 1
    assert len(reg.list_tokens()) == 3


def test_persistence_across_reopen(tmp_path: Path) -> None:
    """A second WorkspaceRegistry on the same file sees prior data."""
    reg = _registry(tmp_path)
    reg.register_workspace("persist", state_root=tmp_path / "s", vault_root=tmp_path / "v")
    raw, record = reg.issue_token("persist", allowed_actor_ids=["x"])
    reg.close()

    reg2 = WorkspaceRegistry(tmp_path / "_registry.db")
    ws = reg2.get_workspace("persist")
    assert ws is not None
    assert ws.display_name == "persist"
    looked = reg2.lookup_token(raw)
    assert looked is not None
    assert looked.token_id == record.token_id
    assert looked.allowed_actor_ids == ["x"]


def test_default_workspace_id_constant() -> None:
    assert DEFAULT_WORKSPACE_ID == "default"
