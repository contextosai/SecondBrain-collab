"""Approval inbox routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from brain.runtime.model_diagnostics import approval_ledger_payload

from ..auth import require_auth
from ..models import ApprovalDecisionRequest
from ..payloads import serialize_approval_request
from ..services import ServeServices


def _emit_approval_ws(
    event_type: str, request_id: str, *, extra: dict[str, Any] | None = None
) -> None:
    """Best-effort broadcast of approval events. Must not raise."""
    try:
        from brain.serve.ws_hub import emit as hub_emit

        payload: dict[str, Any] = {"request_id": request_id}
        if extra:
            payload.update(extra)
        hub_emit(event_type, payload)
    except Exception:
        pass


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter()

    @router.get("/approvals")
    def list_approvals(
        request: Request,
        status: str = "pending",
        limit: int = 100,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        rows = services.approval_policy.list_requests(
            status=status,
            limit=max(1, min(500, int(limit))),
        )
        return {"approvals": [serialize_approval_request(row) for row in rows]}

    @router.get("/approvals/ledger")
    def approvals_ledger(
        request: Request,
        status: str = "",
        limit: int = 100,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        return approval_ledger_payload(
            services.approval_policy,
            status=status or None,
            limit=max(1, min(1000, int(limit))),
        )

    @router.get("/approvals/{request_id}")
    def get_approval(
        request: Request,
        request_id: str,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        row = services.approval_policy.get_request(request_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Approval request not found.")
        return {"approval": serialize_approval_request(row)}

    @router.post("/approvals/{request_id}/approve")
    def approve_request(
        request: Request,
        request_id: str,
        body: ApprovalDecisionRequest,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        ok, message = services.approval_policy.resolve_approval(
            request_id,
            approve=True,
            scope=body.scope,
            persist_rule=body.persist_rule,
        )
        if not ok:
            raise HTTPException(status_code=409, detail=message)
        _emit_approval_ws(
            "approval.resolved",
            request_id,
            extra={"decision": "approved"},
        )
        return {"ok": True, "message": message, "request_id": request_id}

    @router.post("/approvals/{request_id}/deny")
    def deny_request(
        request: Request,
        request_id: str,
        body: ApprovalDecisionRequest,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        ok, message = services.approval_policy.resolve_approval(
            request_id,
            approve=False,
            scope=body.scope,
            persist_rule=body.persist_rule,
        )
        if not ok:
            raise HTTPException(status_code=409, detail=message)
        _emit_approval_ws(
            "approval.resolved",
            request_id,
            extra={"decision": "denied"},
        )
        return {"ok": True, "message": message, "request_id": request_id}

    return router
