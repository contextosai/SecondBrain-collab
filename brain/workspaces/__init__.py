"""Multi-tenant workspace package for SecondBrain (Phase 3).

This package is gated behind ``SB_MULTI_TENANT=1``. With the flag off, none of
this code runs in the request path — see ``brain.serve.app`` (middleware only
mounted when the flag is set) and ``brain.config`` (resolvers only consult the
ContextVar when the flag is set).

Public surface:

* :class:`WorkspaceRegistry` — SQLite-backed catalog of workspaces and tokens.
* :class:`Workspace` — frozen dataclass describing a workspace.
* :class:`WorkspaceMiddleware` — FastAPI middleware that validates bearer tokens
  and sets the workspace ContextVar.
* :func:`current_workspace_id` — read the active workspace_id from the
  ContextVar (returns ``None`` when unset).
* :func:`migrate_to_default` — idempotent migration from legacy single-tenant
  layout to ``state/default/`` + ``vault/default/``.
* :func:`is_multi_tenant_enabled` — flag check used by config resolvers.
"""

from __future__ import annotations

import os

from .middleware import (
    WorkspaceMiddleware,
    current_workspace_id,
    set_workspace_ctx,
    workspace_ctx,
)
from .migration import migrate_to_default
from .registry import (
    DEFAULT_WORKSPACE_ID,
    Workspace,
    WorkspaceRegistry,
    WorkspaceToken,
    hash_token,
)


def is_multi_tenant_enabled() -> bool:
    """Return True iff ``SB_MULTI_TENANT=1`` (or any truthy value)."""
    raw = os.environ.get("SB_MULTI_TENANT", "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


__all__ = [
    "DEFAULT_WORKSPACE_ID",
    "Workspace",
    "WorkspaceMiddleware",
    "WorkspaceRegistry",
    "WorkspaceToken",
    "current_workspace_id",
    "hash_token",
    "is_multi_tenant_enabled",
    "migrate_to_default",
    "set_workspace_ctx",
    "workspace_ctx",
]
