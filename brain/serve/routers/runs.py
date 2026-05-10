"""Run and trace inspection routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from ..auth import require_auth
from ..services import ServeServices


def _summarize_run(
    run: dict[str, Any], *, tool_calls: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    tool_calls = tool_calls or []
    tool_names = sorted(
        {
            str(row.get("tool_name") or row.get("name") or "")
            for row in tool_calls
            if str(row.get("tool_name") or row.get("name") or "")
        }
    )
    metadata = dict(run.get("metadata") or {})
    return {
        **run,
        "run_purpose": str(
            run.get("goal") or metadata.get("intent") or metadata.get("purpose") or ""
        ),
        "user_visible_status": str(run.get("status") or "unknown"),
        "decision_summary": (
            str(metadata.get("decision_summary") or "")
            or f"{len(tool_names)} tool(s) used across the run."
            if tool_names
            else ""
        ),
        "tools_used": tool_names,
        "memory_written": metadata.get("memory_written") or [],
        "approvals_encountered": metadata.get("approvals_encountered") or [],
        "result_artifacts": metadata.get("result_artifacts") or [],
    }


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter()

    @router.get("/runs")
    def list_runs(
        request: Request,
        limit: int = 100,
        status: str | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        rows = services.trace_store.list(
            limit=max(1, min(500, int(limit))),
            status=status,
            session_id=session_id,
        )
        return {"runs": [_summarize_run(row) for row in rows]}

    @router.get("/runs/{run_id}")
    def get_run(request: Request, run_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        run = services.trace_store.get(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found.")
        tool_calls = services.observation_store.list_tool_calls(limit=200, trace_id=run_id)
        return _summarize_run(run, tool_calls=tool_calls)

    @router.get("/traces/{trace_id}")
    def get_trace(request: Request, trace_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        trace = services.trace_store.get(trace_id)
        if trace is None:
            raise HTTPException(status_code=404, detail="Trace not found.")
        tool_calls = services.observation_store.list_tool_calls(limit=500, trace_id=trace_id)
        return {"trace": _summarize_run(trace, tool_calls=tool_calls), "tool_calls": tool_calls}

    return router
