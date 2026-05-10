"""Trust, privacy, and permission inspection routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from brain.trust import build_permission_explanation, build_privacy_audit

from ..auth import require_auth
from ..services import ServeServices


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter()

    @router.get("/trust/audit")
    def trust_audit(
        request: Request,
        permission_mode: str | None = None,
        approval_mode: str | None = None,
        stale_approval_hours: float = Query(24.0, ge=0.0, le=720.0),
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        try:
            return build_privacy_audit(
                requested_permission_mode=permission_mode,
                requested_approval_mode=approval_mode,
                stale_approval_hours=stale_approval_hours,
                settings=services.settings,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/trust/permissions")
    def trust_permissions(
        request: Request,
        permission_mode: str | None = None,
        approval_mode: str | None = None,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        try:
            return build_permission_explanation(
                requested_permission_mode=permission_mode,
                requested_approval_mode=approval_mode,
                settings=services.settings,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return router
