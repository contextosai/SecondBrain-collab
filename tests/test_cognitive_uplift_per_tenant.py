"""Per-tenant SQLite paths for the cognitive uplift store.

The earlier round added a ``workspace`` *column* so a single shared
SQLite file could attribute events to tenants. Per-tenant *paths* go
further: each workspace gets its own DB file, so the data is
physically separated. Adopters running a multi-tenant deploy can
back-up, snapshot, or migrate one tenant's cognitive history without
touching the others'.

These tests cover:
  1. Single-tenant (no ContextVar) keeps the legacy
     ``state/cognitive/events.db`` path — no migration required.
  2. Active workspace ContextVar resolves to a per-tenant path.
  3. Two workspaces get distinct DB files.
  4. Workspace-id sanitization: dangerous characters are stripped
     before they hit the filesystem.
  5. The store cache is per-workspace — a second ``get_uplift_store()``
     call from the same workspace returns the same instance.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from brain.serve import cognitive_uplift_store as mod
from brain.workspaces.middleware import set_workspace_ctx, workspace_ctx


@pytest.fixture(autouse=True)
def _clean_caches():
    """Wipe the module's per-tenant cache before each test so we
    deterministically observe the resolution path under test."""
    mod.reset_all_uplift_stores_for_tests()
    yield
    mod.reset_all_uplift_stores_for_tests()


def _temp_state_dir(monkeypatch, tmp_path):
    """Point ``brain.config.get_settings().paths.state_dir`` at a tmp
    location so the resolver lands inside the test's sandbox."""
    from brain import config as cfg_mod

    state = tmp_path / "state"
    state.mkdir()

    class _StubPaths:
        state_dir = state

    class _StubSettings:
        paths = _StubPaths()

    monkeypatch.setattr(cfg_mod, "get_settings", lambda: _StubSettings())
    return state


# ── path resolution ───────────────────────────────────────────────────────


def test_single_tenant_uses_legacy_path(monkeypatch, tmp_path):
    """No ContextVar set → ``state/cognitive/events.db``. Existing
    single-tenant deployments must keep their data without migration."""
    state = _temp_state_dir(monkeypatch, tmp_path)

    # Make sure no ContextVar is set.
    token = set_workspace_ctx(None)
    try:
        store = mod.get_uplift_store()
        assert store is not None
        store.record(layer="manas_preload", label="hit", count=1)
    finally:
        workspace_ctx.reset(token)

    expected = state / "cognitive" / "events.db"
    assert expected.is_file(), f"single-tenant path missing: {expected}"


def test_workspace_resolves_to_per_tenant_path(monkeypatch, tmp_path):
    """Active workspace ContextVar → ``state/cognitive/<workspace>/events.db``."""
    state = _temp_state_dir(monkeypatch, tmp_path)

    token = set_workspace_ctx("ws_alpha")
    try:
        store = mod.get_uplift_store()
        assert store is not None
        store.record(layer="chitta_synthesis", label="compound", count=2)
    finally:
        workspace_ctx.reset(token)

    expected = state / "cognitive" / "ws_alpha" / "events.db"
    assert expected.is_file(), f"per-tenant path missing: {expected}"
    # Legacy single-tenant path was NOT created.
    legacy = state / "cognitive" / "events.db"
    assert not legacy.exists()


def test_two_workspaces_get_distinct_files(monkeypatch, tmp_path):
    state = _temp_state_dir(monkeypatch, tmp_path)

    for ws in ("ws_one", "ws_two"):
        token = set_workspace_ctx(ws)
        try:
            store = mod.get_uplift_store()
            assert store is not None
            store.record(layer="viveka_block", label="overbroad")
        finally:
            workspace_ctx.reset(token)

    one = state / "cognitive" / "ws_one" / "events.db"
    two = state / "cognitive" / "ws_two" / "events.db"
    assert one.is_file() and two.is_file()
    # Different inodes — different files, not symlinks or hardlinks.
    assert one.stat().st_ino != two.stat().st_ino


# ── id sanitization ───────────────────────────────────────────────────────


def test_workspace_id_with_path_separators_is_sanitized(monkeypatch, tmp_path):
    """A malicious workspace_id like ``../../etc/passwd`` must not
    escape the ``state/cognitive/`` directory."""
    state = _temp_state_dir(monkeypatch, tmp_path)

    token = set_workspace_ctx("../../escape")
    try:
        store = mod.get_uplift_store()
        assert store is not None
        store.record(layer="karma_outcome", label="positive")
    finally:
        workspace_ctx.reset(token)

    # Walk every file under cognitive/ and verify they all live inside
    # the sandbox tmp_path.
    cognitive_root = state / "cognitive"
    for child in cognitive_root.rglob("events.db"):
        assert tmp_path in child.resolve().parents, f"{child} escaped the sandbox"


def test_workspace_id_with_dots_and_slashes_collapses_to_safe_segment():
    """``_safe_workspace_segment`` must accept normal workspace_ids and
    sanitize the dangerous ones to a single bounded segment."""
    safe = mod._safe_workspace_segment

    assert safe("ws_normal_id") == "ws_normal_id"
    assert safe("ws-123") == "ws-123"
    assert safe("ws.with.dots") == "ws.with.dots"
    # Slashes / spaces / null bytes get replaced with _
    assert "/" not in safe("ws/with/slashes")
    assert " " not in safe("ws with spaces")
    # Empty or all-unsafe collapses to _default
    assert safe("") == "_default"
    assert safe("///") == "_default" or safe("///") == "_"  # either acceptable


# ── per-tenant cache behavior ─────────────────────────────────────────────


def test_repeated_get_returns_same_instance_per_workspace(monkeypatch, tmp_path):
    _temp_state_dir(monkeypatch, tmp_path)

    token = set_workspace_ctx("ws_cache")
    try:
        a = mod.get_uplift_store()
        b = mod.get_uplift_store()
    finally:
        workspace_ctx.reset(token)

    assert a is b, "per-workspace cache should hand back the same instance"


def test_two_workspaces_get_different_instances(monkeypatch, tmp_path):
    _temp_state_dir(monkeypatch, tmp_path)

    token_one = set_workspace_ctx("ws_inst_one")
    try:
        one = mod.get_uplift_store()
    finally:
        workspace_ctx.reset(token_one)

    token_two = set_workspace_ctx("ws_inst_two")
    try:
        two = mod.get_uplift_store()
    finally:
        workspace_ctx.reset(token_two)

    assert one is not two, "different workspaces must get different store instances"


def test_explicit_workspace_kwarg_overrides_contextvar(monkeypatch, tmp_path):
    """Tooling that wants to read another tenant's history (CLI, reports)
    can pass ``workspace=`` explicitly — overrides whatever the
    ContextVar would resolve to."""
    state = _temp_state_dir(monkeypatch, tmp_path)

    token = set_workspace_ctx("ws_active")
    try:
        store = mod.get_uplift_store(workspace="ws_explicit")
    finally:
        workspace_ctx.reset(token)

    assert store is not None
    store.record(layer="autotune_mutation", label="landed")

    expected = state / "cognitive" / "ws_explicit" / "events.db"
    assert expected.is_file()
