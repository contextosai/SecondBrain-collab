"""Tests for :class:`brain.workspaces.middleware.WorkspaceMiddleware`.

Covers: missing token → 401, invalid token → 401, valid token sets the
ContextVar, x-sb-actor-id mismatch → 403, ContextVar leakage between
requests.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from brain.workspaces.middleware import (
    WorkspaceMiddleware,
    current_workspace_id,
    workspace_ctx,
)
from brain.workspaces.registry import WorkspaceRegistry

pytestmark = [pytest.mark.integration]


@pytest.fixture
def registry(tmp_path: Path) -> WorkspaceRegistry:
    reg = WorkspaceRegistry(tmp_path / "_registry.db")
    reg.register_workspace("alpha", state_root=tmp_path / "s", vault_root=tmp_path / "v")
    reg.register_workspace("beta", state_root=tmp_path / "s", vault_root=tmp_path / "v")
    return reg


def _build_app(registry: WorkspaceRegistry) -> FastAPI:
    app = FastAPI()
    app.add_middleware(WorkspaceMiddleware, registry=registry)

    @app.get("/whoami")
    def whoami() -> dict:
        return {
            "workspace_id": current_workspace_id(),
        }

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True}

    return app


# ── auth scenarios ─────────────────────────────────────────────────────────


def test_missing_token_returns_401(registry: WorkspaceRegistry) -> None:
    client = TestClient(_build_app(registry))
    r = client.get("/whoami")
    assert r.status_code == 401
    assert "missing" in r.json()["error"].lower()


def test_invalid_token_returns_401(registry: WorkspaceRegistry) -> None:
    client = TestClient(_build_app(registry))
    r = client.get("/whoami", headers={"Authorization": "Bearer ws_doesnotexist"})
    assert r.status_code == 401
    assert "invalid" in r.json()["error"].lower()


def test_revoked_token_returns_401(registry: WorkspaceRegistry) -> None:
    raw, record = registry.issue_token("alpha")
    registry.revoke_token(record.token_id)
    client = TestClient(_build_app(registry))
    r = client.get("/whoami", headers={"Authorization": f"Bearer {raw}"})
    assert r.status_code == 401


def test_valid_token_sets_workspace_ctx(registry: WorkspaceRegistry) -> None:
    raw, _ = registry.issue_token("alpha")
    client = TestClient(_build_app(registry))
    r = client.get("/whoami", headers={"Authorization": f"Bearer {raw}"})
    assert r.status_code == 200
    assert r.json()["workspace_id"] == "alpha"


def test_valid_token_routes_to_correct_workspace(registry: WorkspaceRegistry) -> None:
    raw_a, _ = registry.issue_token("alpha")
    raw_b, _ = registry.issue_token("beta")
    client = TestClient(_build_app(registry))
    ra = client.get("/whoami", headers={"Authorization": f"Bearer {raw_a}"})
    rb = client.get("/whoami", headers={"Authorization": f"Bearer {raw_b}"})
    assert ra.json()["workspace_id"] == "alpha"
    assert rb.json()["workspace_id"] == "beta"


def test_actor_mismatch_returns_403(registry: WorkspaceRegistry) -> None:
    raw, _ = registry.issue_token("alpha", allowed_actor_ids=["alice"])
    client = TestClient(_build_app(registry))
    r = client.get(
        "/whoami",
        headers={"Authorization": f"Bearer {raw}", "x-sb-actor-id": "mallory"},
    )
    assert r.status_code == 403
    assert "actor" in r.json()["error"].lower()


def test_actor_required_when_allowed_actor_ids_set(registry: WorkspaceRegistry) -> None:
    raw, _ = registry.issue_token("alpha", allowed_actor_ids=["alice"])
    client = TestClient(_build_app(registry))
    # No x-sb-actor-id header provided.
    r = client.get("/whoami", headers={"Authorization": f"Bearer {raw}"})
    assert r.status_code == 403


def test_actor_match_passes(registry: WorkspaceRegistry) -> None:
    raw, _ = registry.issue_token("alpha", allowed_actor_ids=["alice", "bob"])
    client = TestClient(_build_app(registry))
    r = client.get(
        "/whoami",
        headers={"Authorization": f"Bearer {raw}", "x-sb-actor-id": "bob"},
    )
    assert r.status_code == 200
    assert r.json()["workspace_id"] == "alpha"


def test_no_actor_restriction_allows_any_actor(registry: WorkspaceRegistry) -> None:
    raw, _ = registry.issue_token("alpha")  # no allowed_actor_ids
    client = TestClient(_build_app(registry))
    r = client.get(
        "/whoami",
        headers={"Authorization": f"Bearer {raw}", "x-sb-actor-id": "anyone"},
    )
    assert r.status_code == 200


def test_open_path_bypasses_auth(registry: WorkspaceRegistry) -> None:
    """``/healthz`` is in the default open-paths list."""
    client = TestClient(_build_app(registry))
    r = client.get("/healthz")
    assert r.status_code == 200


def test_bare_token_without_bearer_prefix_accepted(registry: WorkspaceRegistry) -> None:
    """Permissive: an Authorization header without 'Bearer ' is also tried as a raw token."""
    raw, _ = registry.issue_token("alpha")
    client = TestClient(_build_app(registry))
    r = client.get("/whoami", headers={"Authorization": raw})
    assert r.status_code == 200


# ── ContextVar leakage ─────────────────────────────────────────────────────


def test_context_var_unset_outside_request(registry: WorkspaceRegistry) -> None:
    """Before any request, the ContextVar must be None."""
    assert current_workspace_id() is None


def test_context_var_unset_after_request(registry: WorkspaceRegistry) -> None:
    """After a request completes, the ContextVar must be reset."""
    raw, _ = registry.issue_token("alpha")
    client = TestClient(_build_app(registry))
    r = client.get("/whoami", headers={"Authorization": f"Bearer {raw}"})
    assert r.status_code == 200
    # In the test thread, the ContextVar must remain None — middleware uses
    # try/finally to reset it.
    assert current_workspace_id() is None


def test_context_var_does_not_leak_between_requests(registry: WorkspaceRegistry) -> None:
    """Two requests with different workspaces must not see each other's value."""
    raw_a, _ = registry.issue_token("alpha")
    raw_b, _ = registry.issue_token("beta")
    client = TestClient(_build_app(registry))
    # Issue request A then a request that has no token — second should 401, not
    # inherit A's workspace.
    ra = client.get("/whoami", headers={"Authorization": f"Bearer {raw_a}"})
    assert ra.json()["workspace_id"] == "alpha"
    r_no_auth = client.get("/whoami")
    assert r_no_auth.status_code == 401
    # And the ContextVar in the test thread is still None.
    assert current_workspace_id() is None
    # Now request B — must see beta, never alpha.
    rb = client.get("/whoami", headers={"Authorization": f"Bearer {raw_b}"})
    assert rb.json()["workspace_id"] == "beta"


def test_context_var_reset_even_when_handler_raises(registry: WorkspaceRegistry) -> None:
    """If the route handler raises, the ContextVar must still be reset."""
    raw, _ = registry.issue_token("alpha")
    app = FastAPI()
    app.add_middleware(WorkspaceMiddleware, registry=registry)

    @app.get("/boom")
    def boom() -> dict:
        raise RuntimeError("kaboom")

    client = TestClient(app, raise_server_exceptions=False)
    r = client.get("/boom", headers={"Authorization": f"Bearer {raw}"})
    assert r.status_code in (500, 503)
    # The ContextVar must still be None after.
    assert current_workspace_id() is None


def test_set_workspace_ctx_helper() -> None:
    """The ``set_workspace_ctx`` helper sets the ContextVar reversibly."""
    from brain.workspaces.middleware import set_workspace_ctx

    assert current_workspace_id() is None
    token = set_workspace_ctx("manual-test")
    try:
        assert current_workspace_id() == "manual-test"
    finally:
        workspace_ctx.reset(token)
    assert current_workspace_id() is None


def test_request_state_carries_workspace_and_actor(registry: WorkspaceRegistry) -> None:
    """``request.state.workspace_id`` and ``request.state.workspace_actor_id`` are set."""
    raw, _ = registry.issue_token("alpha", allowed_actor_ids=["alice"])
    app = FastAPI()
    app.add_middleware(WorkspaceMiddleware, registry=registry)

    @app.get("/state-probe")
    def probe(request: Request) -> dict:
        return {
            "ws": request.state.workspace_id,
            "actor": request.state.workspace_actor_id,
        }

    client = TestClient(app)
    r = client.get(
        "/state-probe",
        headers={"Authorization": f"Bearer {raw}", "x-sb-actor-id": "alice"},
    )
    assert r.status_code == 200, r.text
    assert r.json() == {"ws": "alpha", "actor": "alice"}
