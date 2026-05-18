"""HTTP /bridge router — external channels submit/query/complete tasks.

Endpoints (all auth-gated via the shared ``SB_CHANNEL_TOKEN`` env var,
matching the ``/inbound`` convention):

  GET  /bridge/health                 — gated open-or-closed status (no auth)
  GET  /bridge/handlers               — list registered handler names
  POST /bridge/submit                 — drop a new task envelope
  GET  /bridge/tasks                  — list pending envelopes
  GET  /bridge/tasks/{task_id}        — fetch one envelope + result (if any)
  POST /bridge/tasks/{task_id}/complete — file a result for ``task_id``

Why a shared ``SB_CHANNEL_TOKEN``?  Bridges (Discord, Telegram, custom
webhooks) already use it for ``/inbound``; reusing the same secret
means operators only manage one token. If an explicit ``SB_BRIDGE_TOKEN``
is set, it overrides the channel token.
"""

from __future__ import annotations

import os
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from brain.bridge import (
    ResultEnvelope,
    TaskBridge,
    TaskEnvelope,
    parse_result_markers,
)

_CHANNEL_TOKEN_ENV = "SB_CHANNEL_TOKEN"
_BRIDGE_TOKEN_ENV = "SB_BRIDGE_TOKEN"


def _bridge() -> TaskBridge:
    from brain.config import get_state_dir

    return TaskBridge(get_state_dir())


def _expected_token() -> str:
    token = os.environ.get(_BRIDGE_TOKEN_ENV, "").strip()
    if token:
        return token
    return os.environ.get(_CHANNEL_TOKEN_ENV, "").strip()


def _check_token(request: Request) -> None:
    expected = _expected_token()
    if not expected:
        raise HTTPException(
            status_code=503,
            detail=(
                "Bridge endpoints are disabled. "
                f"Set {_CHANNEL_TOKEN_ENV} or {_BRIDGE_TOKEN_ENV} to enable them."
            ),
        )
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing Bearer token")
    if auth_header[7:] != expected:
        raise HTTPException(status_code=403, detail="Invalid token")


# ── pydantic payloads ────────────────────────────────────────────────


class SubmitRequest(BaseModel):
    task: str = Field(..., description="Task description / body.")
    source: str = Field("http", description="Channel label that submitted this task.")
    priority: Optional[str] = Field(
        None, description="urgent | normal | low (defaults to per-source)."
    )
    channel_id: str = Field("", description="Originating channel identifier.")
    user_id: str = Field("", description="Originating user identifier.")
    access_tier: str = Field("owner", description="owner | team | other.")
    metadata: dict[str, Any] = Field(default_factory=dict)


class CompleteRequest(BaseModel):
    body: str = Field("", description="Result body (may carry leading markers).")
    status: str = Field("completed", description="completed | failed | deduped | skipped.")
    error: str = Field("", description="Error message when status=failed.")
    metadata: dict[str, Any] = Field(default_factory=dict)


class BridgeResponse(BaseModel):
    ok: bool
    data: dict[str, Any] = Field(default_factory=dict)


# ── helpers ──────────────────────────────────────────────────────────


def _envelope_summary(env: TaskEnvelope) -> dict[str, Any]:
    return env.to_dict()


def _result_summary(result: ResultEnvelope | None) -> Optional[dict[str, Any]]:
    if result is None:
        return None
    parsed = parse_result_markers(result.body)
    data = result.to_dict()
    data["markers"] = {
        "deduped_with": parsed.deduped_with,
        "no_send": parsed.no_send,
        "already_replied": parsed.already_replied,
        "attachments": list(parsed.attachments),
        "should_deliver": parsed.should_deliver,
    }
    return data


# ── router ───────────────────────────────────────────────────────────


def build_router() -> APIRouter:
    router = APIRouter(prefix="/bridge", tags=["bridge"])

    @router.get("/health")
    def bridge_health() -> dict[str, Any]:
        """Report whether bridge endpoints are enabled (no auth required)."""
        return {
            "enabled": bool(_expected_token()),
            "endpoints": [
                "/handlers",
                "/submit",
                "/tasks",
                "/tasks/{task_id}",
                "/tasks/{task_id}/complete",
            ],
        }

    @router.get("/handlers")
    def list_handlers(request: Request) -> dict[str, Any]:
        """List the handler names currently registered with the worker."""
        _check_token(request)
        from brain.bridge import get_default_registry

        # If the FastAPI app has a live worker, prefer its registry;
        # otherwise fall back to the default registry so the listing
        # is still useful in dev contexts.
        app = request.app
        worker = getattr(app.state, "bridge_worker", None)
        registry = worker.registry if worker is not None else get_default_registry()
        return {
            "handlers": registry.names(),
            "source_aliases": registry.source_aliases(),
        }

    @router.post("/submit", response_model=BridgeResponse)
    def submit(request: Request, body: SubmitRequest) -> BridgeResponse:
        """Submit a new task envelope into the file-based bridge queue."""
        _check_token(request)
        envelope = TaskEnvelope.new(
            body.task,
            source=body.source,
            priority=body.priority,
            channel_id=body.channel_id,
            user_id=body.user_id,
            access_tier=body.access_tier,
            metadata=body.metadata,
        )
        _bridge().submit(envelope)
        return BridgeResponse(ok=True, data={"task": _envelope_summary(envelope)})

    @router.get("/tasks", response_model=BridgeResponse)
    def list_tasks(request: Request) -> BridgeResponse:
        """List pending task envelopes."""
        _check_token(request)
        envelopes = _bridge().list_pending()
        return BridgeResponse(
            ok=True,
            data={
                "pending": [_envelope_summary(e) for e in envelopes],
                "count": len(envelopes),
            },
        )

    @router.get("/tasks/{task_id}", response_model=BridgeResponse)
    def get_task(request: Request, task_id: str) -> BridgeResponse:
        """Fetch one envelope along with its result (if available)."""
        _check_token(request)
        b = _bridge()
        env = b.find(task_id)
        result = b.read_result(task_id)
        if env is None and result is None:
            raise HTTPException(status_code=404, detail=f"unknown task: {task_id}")
        return BridgeResponse(
            ok=True,
            data={
                "task": _envelope_summary(env) if env else None,
                "result": _result_summary(result),
            },
        )

    @router.post("/tasks/{task_id}/complete", response_model=BridgeResponse)
    def complete_task(request: Request, task_id: str, body: CompleteRequest) -> BridgeResponse:
        """File a result for ``task_id`` and archive the source envelope."""
        _check_token(request)
        result = ResultEnvelope(
            task_id=task_id,
            body=body.body,
            status=body.status,
            error=body.error,
            metadata=dict(body.metadata or {}),
        )
        path = _bridge().complete(task_id, result)
        return BridgeResponse(
            ok=True,
            data={
                "task_id": task_id,
                "result_path": str(path),
                "result": _result_summary(result),
            },
        )

    return router
