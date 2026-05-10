"""Integration routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from brain.kernel import RunContext

from ..auth import require_auth
from ..models import IntegrationActionRequest
from ..payloads import integration_payload
from ..services import ServeServices, integration_service, integration_store


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter()

    @router.get("/integrations")
    def list_integrations(
        request: Request,
        integration_type: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        store = integration_store(services.settings)
        rows = store.list(
            integration_type=integration_type,
            status=status,
            limit=max(1, min(500, int(limit))),
        )
        return {
            "count": len(rows),
            "integrations": [integration_payload(store, row) for row in rows],
        }

    @router.get("/integrations/{integration_id}")
    def get_integration(
        request: Request,
        integration_id: str,
        limit: int = 20,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        store = integration_store(services.settings)
        row = store.get(integration_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Integration not found.")
        return integration_payload(
            store,
            row,
            include_runs=True,
            run_limit=max(1, min(200, int(limit))),
        )

    @router.post("/integrations/{integration_id}/sync")
    def sync_integration(
        request: Request,
        integration_id: str,
        body: IntegrationActionRequest,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        service = integration_service(
            services.settings,
            event_log=services.event_log,
            dry_run=body.dry_run,
        )
        result = service.sync_with_context(
            identifier=integration_id,
            run_context=RunContext(
                session_id=f"integrations:{integration_id}",
                actor="user",
                permission_mode="plan" if body.dry_run else "ask",
                trace_id=f"integrations:sync:{integration_id}",
                metadata={"source": "serve:integrations.sync"},
            ),
            dry_run=body.dry_run,
            force=body.force,
            trigger="integrations.sync",
        )
        if result.error:
            raise HTTPException(status_code=400, detail=result.error)
        return result.output

    @router.post("/integrations/{integration_id}/test")
    def test_integration(
        request: Request,
        integration_id: str,
        body: IntegrationActionRequest,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        service = integration_service(
            services.settings,
            event_log=services.event_log,
            dry_run=True,
        )
        result = service.test_with_context(
            identifier=integration_id,
            run_context=RunContext(
                session_id=f"integrations:{integration_id}",
                actor="user",
                permission_mode="plan",
                trace_id=f"integrations:test:{integration_id}",
                metadata={"source": "serve:integrations.test"},
            ),
            force=body.force,
            skip_sync=body.skip_sync,
        )
        if result.error:
            raise HTTPException(status_code=400, detail=result.error)
        return result.output

    return router
