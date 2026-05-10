"""FastAPI middleware that scopes a request to a workspace.

When ``SB_MULTI_TENANT=1`` and this middleware is mounted, every incoming
request must carry an ``Authorization: Bearer ws_*`` token bound to a
workspace in the registry. The middleware:

1. Extracts and validates the bearer token.
2. Looks up the workspace_id via the registry.
3. Enforces ``x-sb-actor-id`` against ``allowed_actor_ids`` if non-empty.
4. Sets ``workspace_ctx`` (a ``ContextVar``) for the lifetime of the request.
5. Resets the ContextVar on response — guaranteed via try/finally so a request
   can never leak its workspace into a subsequent one.

The ContextVar lives at module scope so resolvers in :mod:`brain.config` can
consult it without a circular import.
"""

from __future__ import annotations

import contextvars
from typing import Awaitable, Callable, Optional

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp


# ── ContextVar (module scope so config.py can read it) ──────────────────────


workspace_ctx: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "sb_workspace_ctx",
    default=None,
)


def current_workspace_id() -> Optional[str]:
    """Return the active workspace_id, or None if unset.

    Read by the config resolvers when ``SB_MULTI_TENANT=1`` to compute
    per-workspace state/vault directories.
    """
    return workspace_ctx.get()


def set_workspace_ctx(workspace_id: Optional[str]) -> contextvars.Token[Optional[str]]:
    """Set the workspace ContextVar and return a reset token.

    Use ``workspace_ctx.reset(token)`` (or wrap in try/finally) to restore the
    previous value. Mostly used by CLI code that needs to set the workspace
    explicitly outside the HTTP middleware.
    """
    return workspace_ctx.set(workspace_id)


# ── middleware ──────────────────────────────────────────────────────────────


_BEARER_PREFIX = "bearer "
_DEFAULT_OPEN_PATHS = frozenset(
    {
        "/healthz",
        "/health",
        "/inbound/health",
        "/openapi.json",
        "/docs",
        "/redoc",
    }
)


class WorkspaceMiddleware(BaseHTTPMiddleware):
    """Validate the workspace bearer token and scope the request.

    Parameters
    ----------
    app:
        The downstream ASGI app.
    registry:
        A :class:`WorkspaceRegistry` instance. The middleware does not own its
        lifetime — the caller (``create_serve_app``) is responsible for
        cleanup.
    open_paths:
        Iterable of URL paths that bypass auth (health probes, OpenAPI). Empty
        prefixes are matched as full paths; entries ending in ``*`` match by
        prefix.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        registry,  # type: ignore[no-untyped-def]
        open_paths: Optional[list[str]] = None,
    ) -> None:
        super().__init__(app)
        self._registry = registry
        paths = list(open_paths) if open_paths is not None else list(_DEFAULT_OPEN_PATHS)
        self._open_exact: set[str] = {p for p in paths if not p.endswith("*")}
        self._open_prefix: list[str] = [p[:-1] for p in paths if p.endswith("*")]

    async def dispatch(  # type: ignore[override]
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        path = request.url.path
        if self._is_open(path):
            return await call_next(request)

        token = _extract_bearer(request)
        if not token:
            return _json_error(401, "missing workspace token")
        record = self._registry.lookup_token(token)
        if record is None:
            return _json_error(401, "invalid or revoked workspace token")

        actor = (request.headers.get("x-sb-actor-id") or "").strip() or None
        if record.allowed_actor_ids:
            if actor is None:
                return _json_error(
                    403,
                    "x-sb-actor-id header required for this token",
                )
            if actor not in record.allowed_actor_ids:
                return _json_error(403, "actor not allowed for this token")

        # Best-effort touch — never blocks the request.
        try:
            self._registry.touch_token(record.token_hash)
        except Exception:  # noqa: BLE001
            pass

        # Stash on request.state for downstream handlers that want to read it
        # without going through the ContextVar.
        request.state.workspace_id = record.workspace_id
        request.state.workspace_actor_id = actor

        ctx_token = workspace_ctx.set(record.workspace_id)
        try:
            return await call_next(request)
        finally:
            workspace_ctx.reset(ctx_token)

    def _is_open(self, path: str) -> bool:
        if path in self._open_exact:
            return True
        for prefix in self._open_prefix:
            if path.startswith(prefix):
                return True
        return False


# ── helpers ─────────────────────────────────────────────────────────────────


def _extract_bearer(request: Request) -> Optional[str]:
    raw = request.headers.get("authorization") or request.headers.get("Authorization")
    if not raw:
        return None
    raw = raw.strip()
    if raw.lower().startswith(_BEARER_PREFIX):
        token = raw[len(_BEARER_PREFIX) :].strip()
        return token or None
    # Bare token in Authorization header (no "Bearer " prefix). Permissive.
    return raw or None


def _json_error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


__all__ = [
    "WorkspaceMiddleware",
    "current_workspace_id",
    "set_workspace_ctx",
    "workspace_ctx",
]
