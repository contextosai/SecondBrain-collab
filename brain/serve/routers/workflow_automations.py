"""Workflow-native automation routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from brain.projects.store import ProjectStore
from brain.workflows.automations import WorkflowAutomationStore

from ..auth import require_auth, require_auth_or_automation_invoke
from ..models import WorkflowAutomationCreateRequest, WorkflowAutomationRunRequest
from ..services import ServeServices


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter()

    def _store() -> WorkflowAutomationStore:
        return WorkflowAutomationStore(services.settings.paths.state_dir)

    def _project_store() -> ProjectStore:
        return ProjectStore(services.settings.paths.db_path)

    @router.get("/workflow-automations")
    def list_workflow_automations(
        request: Request,
        status: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        rows = _store().list(status=status, limit=max(1, min(500, int(limit))))
        return {"count": len(rows), "automations": [row.to_dict() for row in rows]}

    @router.post("/workflow-automations")
    def create_workflow_automation(
        request: Request,
        body: WorkflowAutomationCreateRequest,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        data = body.model_dump()
        gen = bool(data.pop("generate_invoke_token", False))
        try:
            row, plain = _store().create(**data, generate_invoke_token=gen)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        out: dict[str, Any] = row.to_dict()
        if plain:
            out["invoke_token"] = plain
        return out

    @router.post("/workflow-automations/run-due")
    def run_due_workflow_automations(
        request: Request,
        body: WorkflowAutomationRunRequest,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        runtime = getattr(request.app.state, "workflow_automation_runtime", None)
        as_of = body.as_of.isoformat() if body.as_of else None
        if runtime is not None:
            try:
                return runtime.run_due_once(
                    trigger="manual",
                    as_of=as_of,
                    limit=body.limit,
                    dry_run=body.dry_run,
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        store = _store()
        try:
            if body.dry_run:
                runs = [
                    store.preview_run(row.automation_id, as_of=as_of)
                    for row in store.due(as_of=as_of, limit=body.limit)
                ]
                return {"count": len(runs), "due_only": True, "runs": runs}
            return store.run_due(
                project_store=_project_store(),
                as_of=as_of,
                limit=body.limit,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/workflow-automations/{automation_id}")
    def get_workflow_automation(request: Request, automation_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        row = _store().get(automation_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Workflow automation not found.")
        return row.to_dict()

    @router.post("/workflow-automations/{automation_id}/run")
    def run_workflow_automation(
        request: Request,
        automation_id: str,
        body: WorkflowAutomationRunRequest,
    ) -> dict[str, Any]:
        store = _store()
        as_of = body.as_of.isoformat() if body.as_of else None
        msg = body.message
        try:
            if body.due_only:
                require_auth(request, auth_token)
                if body.dry_run:
                    runs = [
                        store.preview_run(row.automation_id, as_of=as_of)
                        for row in store.due(as_of=as_of, limit=body.limit)
                    ]
                    return {"count": len(runs), "due_only": True, "runs": runs}
                return store.run_due(
                    project_store=_project_store(),
                    as_of=as_of,
                    limit=body.limit,
                )
            record = store.get(automation_id)
            if record is None:
                raise HTTPException(status_code=404, detail="Workflow automation not found.")
            require_auth_or_automation_invoke(request, auth_token, record.invoke_token_sha256)
            if body.dry_run:
                return store.preview_run(automation_id, as_of=as_of, message=msg)
            return store.run(
                automation_id,
                project_store=_project_store(),
                as_of=as_of,
                message=msg,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/workflow-automations/{automation_id}/pause")
    def pause_workflow_automation(request: Request, automation_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        try:
            return _store().set_status(automation_id, "paused").to_dict()
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/workflow-automations/{automation_id}/resume")
    def resume_workflow_automation(request: Request, automation_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        try:
            return _store().set_status(automation_id, "active").to_dict()
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.delete("/workflow-automations/{automation_id}")
    def delete_workflow_automation(request: Request, automation_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        try:
            return _store().delete(automation_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/workflow-automations/{automation_id}/rotate-invoke-token")
    def rotate_workflow_invoke_token(request: Request, automation_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        try:
            row, plain = _store().rotate_invoke_token(automation_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {**row.to_dict(), "invoke_token": plain}

    @router.delete("/workflow-automations/{automation_id}/invoke-token")
    def clear_workflow_invoke_token(request: Request, automation_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        try:
            return _store().clear_invoke_token(automation_id).to_dict()
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    return router
