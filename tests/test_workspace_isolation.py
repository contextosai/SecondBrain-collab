"""Workspace isolation tests.

When ``SB_MULTI_TENANT=1`` and the workspace ContextVar is set, the resolvers
in :mod:`brain.config` must yield per-workspace paths so that data written in
one workspace cannot be read from another.

These tests use the ``test_env`` fixture pattern from ``tests/conftest.py`` so
the global SB_STATE_DIR / SB_VAULT_DIR are pointed at a hermetic tmp dir.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from brain.config import get_state_dir, get_vault_dir
from brain.workspaces.middleware import set_workspace_ctx, workspace_ctx
from brain.workspaces.registry import WorkspaceRegistry


@pytest.fixture
def multi_tenant_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SB_MULTI_TENANT", "1")
    yield
    # context-managed by monkeypatch; nothing to do


def test_resolvers_default_to_base_when_ctx_unset(test_env, multi_tenant_flag) -> None:
    """With the flag on but no ContextVar set, paths fall back to the base."""
    assert workspace_ctx.get() is None
    assert get_state_dir() == Path(os.environ["SB_STATE_DIR"])
    assert get_vault_dir() == Path(os.environ["SB_VAULT_DIR"])


def test_resolvers_scope_state_dir_when_ctx_set(test_env, multi_tenant_flag) -> None:
    base_state = Path(os.environ["SB_STATE_DIR"])
    base_vault = Path(os.environ["SB_VAULT_DIR"])
    token = set_workspace_ctx("alpha")
    try:
        assert get_state_dir() == base_state / "alpha"
        assert get_vault_dir() == base_vault / "alpha"
    finally:
        workspace_ctx.reset(token)


def test_resolvers_isolate_state_per_workspace(test_env, multi_tenant_flag) -> None:
    base_state = Path(os.environ["SB_STATE_DIR"])
    token_a = set_workspace_ctx("alpha")
    try:
        a_state = get_state_dir()
    finally:
        workspace_ctx.reset(token_a)
    token_b = set_workspace_ctx("beta")
    try:
        b_state = get_state_dir()
    finally:
        workspace_ctx.reset(token_b)
    assert a_state != b_state
    assert a_state == base_state / "alpha"
    assert b_state == base_state / "beta"


def test_resolvers_legacy_when_flag_off(test_env, monkeypatch: pytest.MonkeyPatch) -> None:
    """With the flag OFF, the ContextVar is ignored — legacy single-tenant paths."""
    monkeypatch.delenv("SB_MULTI_TENANT", raising=False)
    base_state = Path(os.environ["SB_STATE_DIR"])
    base_vault = Path(os.environ["SB_VAULT_DIR"])
    token = set_workspace_ctx("would-be-scoped")
    try:
        # Legacy behavior: ContextVar ignored.
        assert get_state_dir() == base_state
        assert get_vault_dir() == base_vault
    finally:
        workspace_ctx.reset(token)


def test_two_workspaces_have_isolated_vault_files(
    test_env, multi_tenant_flag, tmp_path: Path
) -> None:
    """Files written under workspace A's vault are not visible from workspace B."""
    base_vault = Path(os.environ["SB_VAULT_DIR"])
    base_state = Path(os.environ["SB_STATE_DIR"])

    # Register two workspaces in a registry under the base state dir.
    reg = WorkspaceRegistry(base_state / "_registry.db")
    reg.register_workspace("alpha", state_root=base_state, vault_root=base_vault)
    reg.register_workspace("beta", state_root=base_state, vault_root=base_vault)

    # Write a doc in alpha's scope.
    token_a = set_workspace_ctx("alpha")
    try:
        a_vault = get_vault_dir()
        a_vault.mkdir(parents=True, exist_ok=True)
        (a_vault / "alpha-only.md").write_text("alpha secret data")
    finally:
        workspace_ctx.reset(token_a)

    # In beta's scope, alpha's file is invisible (different directory).
    token_b = set_workspace_ctx("beta")
    try:
        b_vault = get_vault_dir()
        b_vault.mkdir(parents=True, exist_ok=True)
        assert not (b_vault / "alpha-only.md").exists()
        # And listing beta's vault yields no alpha files.
        beta_listing = list(b_vault.iterdir())
        assert all("alpha" not in p.name for p in beta_listing)
    finally:
        workspace_ctx.reset(token_b)


def test_recall_query_in_workspace_a_does_not_see_workspace_b_chunks(
    test_env,
    multi_tenant_flag,
) -> None:
    """Smoke test of the isolation contract: a recall-style scan over the
    workspace-scoped vault dir only sees that workspace's content.

    We don't spin up the full vector store here — that would be slow and is
    covered elsewhere — instead we exercise the same resolver path that recall
    relies on: write text files into per-workspace vaults, then verify that a
    cross-workspace listing comes back empty.
    """
    base_vault = Path(os.environ["SB_VAULT_DIR"])
    base_state = Path(os.environ["SB_STATE_DIR"])

    reg = WorkspaceRegistry(base_state / "_registry.db")
    reg.register_workspace("a", state_root=base_state, vault_root=base_vault)
    reg.register_workspace("b", state_root=base_state, vault_root=base_vault)

    # Seed alpha with a unique chunk.
    token_a = set_workspace_ctx("a")
    try:
        v = get_vault_dir()
        v.mkdir(parents=True, exist_ok=True)
        (v / "alpha-secret.md").write_text("ALPHA-CONFIDENTIAL-PHRASE-12345")
    finally:
        workspace_ctx.reset(token_a)

    # Search beta's vault for the alpha phrase.
    token_b = set_workspace_ctx("b")
    try:
        v = get_vault_dir()
        v.mkdir(parents=True, exist_ok=True)
        # No file in b should contain the alpha phrase.
        for path in v.rglob("*.md"):
            assert "ALPHA-CONFIDENTIAL-PHRASE-12345" not in path.read_text()
    finally:
        workspace_ctx.reset(token_b)
