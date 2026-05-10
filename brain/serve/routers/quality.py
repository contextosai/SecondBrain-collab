"""Quality control plane routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from brain.quality import QualityService

from ..auth import require_auth
from ..models import QualityReplayCreateRequest
from ..services import ServeServices


def _service(services: ServeServices) -> QualityService:
    return QualityService.from_settings(
        settings=services.settings,
        event_log=services.event_log,
        trace_store=services.trace_store,
    )


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter()

    @router.get("/quality/summary")
    def quality_summary(request: Request, limit: int = 50) -> dict[str, Any]:
        require_auth(request, auth_token)
        return _service(services).summary(run_limit=max(1, min(500, int(limit))))

    @router.get("/quality/runs")
    def quality_runs(request: Request, limit: int = 50) -> dict[str, Any]:
        require_auth(request, auth_token)
        return {"runs": _service(services).list_runs(limit=max(1, min(500, int(limit))))}

    @router.get("/quality/runs/{quality_run_id}")
    def quality_run(request: Request, quality_run_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        payload = _service(services).get_run(quality_run_id)
        if payload is None:
            raise HTTPException(status_code=404, detail="Quality run not found.")
        return payload

    @router.get("/quality/suites")
    def quality_suites(request: Request) -> dict[str, Any]:
        require_auth(request, auth_token)
        return {"suites": _service(services).list_suites()}

    @router.get("/quality/replay-cases")
    def quality_replay_cases(
        request: Request,
        status: str = "",
        limit: int = 50,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        return {
            "replay_cases": _service(services).list_replay_cases(
                status=status or None,
                limit=max(1, min(500, int(limit))),
            )
        }

    @router.post("/quality/replay-create")
    def quality_replay_create(
        request: Request,
        body: QualityReplayCreateRequest,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        selected = sum(
            1
            for value in (body.quality_run_id, body.trace_id, body.session_id)
            if str(value or "").strip()
        )
        if selected != 1:
            raise HTTPException(
                status_code=400,
                detail="Provide exactly one of quality_run_id, trace_id, or session_id.",
            )
        payload = _service(services).create_replay_case(
            quality_run_id=body.quality_run_id,
            trace_id=body.trace_id,
            session_id=body.session_id,
            notes=body.notes,
        )
        if payload is None:
            raise HTTPException(status_code=404, detail="No matching quality run found.")
        return payload

    @router.get("/quality/replay-evidence-links")
    def quality_replay_evidence_links(request: Request, limit: int = 100) -> dict[str, Any]:
        require_auth(request, auth_token)
        return {
            "evidence_links": _service(services).list_replay_evidence_links(
                limit=max(1, min(1000, int(limit))),
            )
        }

    @router.post("/quality/replay-cases/{case_id}/promote")
    def quality_promote_replay_case(request: Request, case_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        payload = _service(services).promote_replay_case(case_id)
        if payload is None:
            raise HTTPException(status_code=404, detail="Replay case not found.")
        return payload

    @router.get("/quality/gates/latest")
    def quality_gate(request: Request, surface: str = "all") -> dict[str, Any]:
        require_auth(request, auth_token)
        return _service(services).latest_gate(relevant_surface=surface)

    return router
