"""AI workforce platform routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from brain.workforce import WorkforceAuthoringService, WorkforceRegistry, WorkforceRunner

from ..auth import require_auth
from ..models import WorkforceAuthoringRequestModel, WorkforceRunRequestModel
from ..services import ServeServices


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter()

    def _registry() -> WorkforceRegistry:
        return WorkforceRegistry(settings=services.settings)

    def _runner() -> WorkforceRunner:
        return WorkforceRunner(services=services)

    def _authoring(registry: WorkforceRegistry | None = None) -> WorkforceAuthoringService:
        return WorkforceAuthoringService(settings=services.settings, registry=registry)

    def _summary_for(
        row: Any, registry: WorkforceRegistry, authoring: WorkforceAuthoringService
    ) -> dict[str, Any]:
        dashboard = _runner().dashboard(workforce_id=row.spec.id)
        return {
            "id": row.spec.id,
            "version": row.spec.version,
            "title": row.spec.title,
            "description": row.spec.description,
            "tags": row.spec.tags,
            "schedule": row.spec.schedule,
            "roles": [role.id for role in row.spec.roles],
            "role_count": len(row.spec.roles),
            "source_path": row.source_path,
            "source_type": authoring.source_type(row.source_path),
            "enabled": registry.is_enabled(row.spec.id),
            "dashboard_summary": dashboard.get("summary") or {},
        }

    @router.get("/workforces")
    def list_workforces(request: Request, include_disabled: bool = False) -> dict[str, Any]:
        require_auth(request, auth_token)
        registry = _registry()
        authoring = _authoring(registry)
        rows = registry.list_workforces(include_disabled=include_disabled)
        return {
            "count": len(rows),
            "errors": registry.errors,
            "workforces": [_summary_for(row, registry, authoring) for row in rows],
        }

    @router.get("/workforces/capabilities")
    def workforce_capabilities(request: Request) -> dict[str, Any]:
        require_auth(request, auth_token)
        return _authoring().capabilities()

    @router.get("/workforces/templates")
    def workforce_templates(request: Request) -> dict[str, Any]:
        require_auth(request, auth_token)
        templates = _authoring().templates()
        return {"count": len(templates), "templates": templates}

    @router.post("/workforces/validate")
    def validate_workforce(
        request: Request,
        body: WorkforceAuthoringRequestModel,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        return _authoring().validate_payload(body.spec)

    @router.post("/workforces")
    def create_workforce(
        request: Request,
        body: WorkforceAuthoringRequestModel,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        result = _authoring().create(body.spec, overwrite=False)
        if not result.get("valid") or not result.get("created"):
            raise HTTPException(status_code=400, detail=result)
        return result

    @router.get("/workforces/dashboard")
    def workforce_dashboard(request: Request, workforce_id: str | None = None) -> dict[str, Any]:
        require_auth(request, auth_token)
        return _runner().dashboard(workforce_id=workforce_id)

    @router.get("/workforces/lessons")
    def workforce_lessons(
        request: Request,
        workforce_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        store = _runner().store
        lessons = store.list_lessons(
            workforce_id=workforce_id,
            status=status,
            limit=max(1, min(500, int(limit))),
        )
        return {"count": len(lessons), "lessons": lessons}

    @router.get("/workforces/proposals")
    def workforce_proposals(
        request: Request,
        workforce_id: str | None = None,
        status: str | None = None,
        kind: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        store = _runner().store
        proposals = store.list_proposals(
            workforce_id=workforce_id,
            status=status,
            kind=kind,
            limit=max(1, min(500, int(limit))),
        )
        return {"count": len(proposals), "proposals": proposals}

    @router.post("/workforces/lessons/{lesson_id}/promote")
    def promote_workforce_lesson(request: Request, lesson_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        try:
            return {"lesson": _runner().promote_lesson(lesson_id)}
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/workforces/proposals/{proposal_id}/review")
    def review_workforce_proposal(request: Request, proposal_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        try:
            return {"proposal": _runner().review_proposal(proposal_id)}
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/workforces/proposals/{proposal_id}/reject")
    def reject_workforce_proposal(request: Request, proposal_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        try:
            return {"proposal": _runner().reject_proposal(proposal_id)}
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.put("/workforces/{workforce_id}")
    def update_workforce(
        request: Request,
        workforce_id: str,
        body: WorkforceAuthoringRequestModel,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        result = _authoring().update(workforce_id, body.spec)
        if not result.get("valid") or not result.get("updated"):
            raise HTTPException(status_code=400, detail=result)
        return result

    @router.post("/workforces/{workforce_id}/enable")
    def enable_workforce(request: Request, workforce_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        registry = _registry()
        row = registry.get_workforce(workforce_id, include_disabled=True)
        if row is None:
            raise HTTPException(status_code=404, detail="Workforce not found.")
        registry.set_enabled(workforce_id, True)
        registry.refresh_cache()
        return {"workforce_id": workforce_id, "enabled": True}

    @router.post("/workforces/{workforce_id}/disable")
    def disable_workforce(request: Request, workforce_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        registry = _registry()
        row = registry.get_workforce(workforce_id, include_disabled=True)
        if row is None:
            raise HTTPException(status_code=404, detail="Workforce not found.")
        registry.set_enabled(workforce_id, False)
        registry.refresh_cache()
        return {"workforce_id": workforce_id, "enabled": False}

    @router.get("/workforces/{workforce_id}")
    def get_workforce(request: Request, workforce_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        registry = _registry()
        authoring = _authoring(registry)
        row = registry.get_workforce(workforce_id, include_disabled=True)
        if row is None:
            raise HTTPException(status_code=404, detail="Workforce not found.")
        payload = row.spec.model_dump(mode="json")
        payload["source_path"] = row.source_path
        payload["source_type"] = authoring.source_type(row.source_path)
        payload["enabled"] = registry.is_enabled(row.spec.id)
        return {"workforce": payload}

    @router.post("/workforces/{workforce_id}/run")
    def run_workforce(
        request: Request,
        workforce_id: str,
        body: WorkforceRunRequestModel,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        row = _registry().get_workforce(workforce_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Workforce not found.")
        result = _runner().run(
            spec=row.spec,
            project_ids=body.project_ids,
            dry_run=body.dry_run,
            detach=body.detach,
        )
        return {"run": result}

    @router.post("/workforces/runs/{run_id}/continue")
    def continue_workforce_run(
        request: Request,
        run_id: str,
        detach: bool = True,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        try:
            return {"run": _runner().continue_run(run_id=run_id, detach=detach)}
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/workforces/{workforce_id}/deploy")
    def deploy_workforce(request: Request, workforce_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        row = _registry().get_workforce(workforce_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Workforce not found.")
        try:
            return _runner().deploy(spec=row.spec)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return router
