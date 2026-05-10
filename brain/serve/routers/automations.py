"""Automation routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from brain.kernel import RunContext

from ..auth import require_auth
from ..models import AutomationDeleteRequest, IntegrationActionRequest
from ..payloads import automation_payload
from ..services import ServeServices, integration_service, integration_store


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter()

    @router.get("/automations")
    def list_automations(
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
            "automations": [automation_payload(store, row) for row in rows],
        }

    @router.get("/automations/{automation_id}")
    def get_automation(request: Request, automation_id: str, limit: int = 20) -> dict[str, Any]:
        require_auth(request, auth_token)
        store = integration_store(services.settings)
        row = store.get(automation_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Automation not found.")
        return automation_payload(
            store,
            row,
            include_runs=True,
            run_limit=max(1, min(200, int(limit))),
        )

    @router.post("/automations/{automation_id}/run")
    def run_automation(
        request: Request,
        automation_id: str,
        body: IntegrationActionRequest,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        service = integration_service(
            services.settings,
            event_log=services.event_log,
            dry_run=body.dry_run,
        )
        result = service.sync_with_context(
            identifier=automation_id,
            run_context=RunContext(
                session_id=f"automations:{automation_id}",
                actor="system",
                permission_mode="plan" if body.dry_run else "auto_edit",
                trace_id=f"automations:run:{automation_id}",
                metadata={"source": "serve:automations.run"},
            ),
            dry_run=body.dry_run,
            force=body.force,
            trigger="automations.run",
        )
        if result.error:
            raise HTTPException(status_code=400, detail=result.error)
        return result.output

    @router.post("/automations/{automation_id}/pause")
    def pause_automation(request: Request, automation_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        store = integration_store(services.settings)
        try:
            updated = store.set_status(automation_id, "paused")
        except ValueError as exc:
            raise HTTPException(status_code=404, detail="Automation not found") from exc
        return automation_payload(store, updated)

    @router.post("/automations/{automation_id}/resume")
    def resume_automation(request: Request, automation_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        store = integration_store(services.settings)
        try:
            updated = store.set_status(automation_id, "active")
        except ValueError as exc:
            raise HTTPException(status_code=404, detail="Automation not found") from exc
        return automation_payload(store, updated)

    @router.delete("/automations/{automation_id}")
    def delete_automation(
        request: Request,
        automation_id: str,
        body: AutomationDeleteRequest,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        store = integration_store(services.settings)
        try:
            return store.delete(automation_id, delete_runs=body.delete_runs)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid request") from exc

    return router
