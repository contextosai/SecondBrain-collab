"""Model-developer diagnostics routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from brain.context_budget_hints import (
    apply_context_budget_rank_hint_cleanup,
    build_context_budget_rank_hints,
    plan_context_budget_rank_hint_cleanup,
    save_context_budget_rank_hints,
)
from brain.runtime.model_diagnostics import (
    approval_ledger_payload,
    context_doctor_report,
    local_agent_stack_payload,
    memory_review_summary_payload,
    provider_matrix_payload,
    provider_routes_payload,
    simulate_policy,
)

from ..auth import require_auth
from ..models import ContextRankHintCleanupRequest, PolicySimulationRequest
from ..services import ServeServices, vector_store


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter()

    def _context_doctor_payload() -> dict[str, Any]:
        payload = context_doctor_report(
            services.settings,
            vector_store_factory=lambda: vector_store(services.settings),
        )
        rank_hints = build_context_budget_rank_hints(payload)
        payload["rank_hints"] = rank_hints
        payload["rank_hints_written"] = False
        return payload

    @router.get("/diagnostics/model-developer")
    def model_developer_diagnostics(
        request: Request,
        limit: int = 50,
        since_hours: int = 24,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        safe_limit = max(1, min(500, int(limit)))
        safe_since = max(0, min(24 * 30, int(since_hours)))
        return {
            "context_doctor": _context_doctor_payload(),
            "providers": {
                "matrix": provider_matrix_payload()["providers"],
                "routes": provider_routes_payload(
                    services.observation_store,
                    since_hours=safe_since,
                    limit=safe_limit,
                )["routes"],
                "since_hours": safe_since,
            },
            "approvals_ledger": approval_ledger_payload(
                services.approval_policy,
                status=None,
                limit=safe_limit,
            ),
            "memory_review_summary": memory_review_summary_payload(
                services.settings.paths.db_path,
                event_log=services.event_log,
                status=None,
                limit=safe_limit,
            ),
        }

    @router.get("/diagnostics/context/doctor")
    def diagnostics_context_doctor(request: Request) -> dict[str, Any]:
        require_auth(request, auth_token)
        return _context_doctor_payload()

    @router.post("/diagnostics/context/rank-hints/write")
    def diagnostics_context_rank_hints_write(request: Request) -> dict[str, Any]:
        require_auth(request, auth_token)
        context_doctor = _context_doctor_payload()
        rank_hints = (
            context_doctor.get("rank_hints")
            if isinstance(context_doctor.get("rank_hints"), dict)
            else build_context_budget_rank_hints(context_doctor)
        )
        path = save_context_budget_rank_hints(
            rank_hints,
            state_dir=services.settings.paths.state_dir,
        )
        context_doctor["rank_hints_written"] = True
        context_doctor["rank_hints_path"] = str(path)
        return {
            "context_doctor": context_doctor,
            "rank_hints": rank_hints,
            "rank_hints_written": True,
            "rank_hints_path": str(path),
        }

    @router.post("/diagnostics/context/rank-hints/cleanup")
    def diagnostics_context_rank_hints_cleanup(
        request: Request,
        body: ContextRankHintCleanupRequest,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        context_doctor = _context_doctor_payload()
        rank_hints = (
            context_doctor.get("rank_hints")
            if isinstance(context_doctor.get("rank_hints"), dict)
            else build_context_budget_rank_hints(context_doctor)
        )
        if body.apply:
            cleanup = apply_context_budget_rank_hint_cleanup(
                rank_hints,
                state_dir=services.settings.paths.state_dir,
            )
        else:
            cleanup = plan_context_budget_rank_hint_cleanup(
                rank_hints,
                state_dir=services.settings.paths.state_dir,
            )
        context_doctor["rank_hints_cleanup"] = cleanup
        return {
            "context_doctor": context_doctor,
            "rank_hints": rank_hints,
            "rank_hints_cleanup": cleanup,
        }

    @router.get("/diagnostics/providers/matrix")
    def diagnostics_provider_matrix(request: Request) -> dict[str, Any]:
        require_auth(request, auth_token)
        return provider_matrix_payload()

    @router.get("/diagnostics/providers/routes")
    def diagnostics_provider_routes(
        request: Request,
        since_hours: int = 24,
        limit: int = 50,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        return provider_routes_payload(
            services.observation_store,
            since_hours=max(0, min(24 * 30, int(since_hours))),
            limit=max(1, min(500, int(limit))),
        )

    @router.get("/diagnostics/local-agent-stack")
    def diagnostics_local_agent_stack(
        request: Request,
        context: int = 0,
        requires_tools: bool = False,
        allow_cpu: bool = True,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        return local_agent_stack_payload(
            services.settings,
            min_context_tokens=max(0, min(1_000_000, int(context))),
            requires_tools=bool(requires_tools),
            allow_cpu=bool(allow_cpu),
        )

    @router.get("/diagnostics/approvals/ledger")
    def diagnostics_approvals_ledger(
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

    @router.get("/diagnostics/memory/review-summary")
    def diagnostics_memory_review_summary(
        request: Request,
        status: str = "",
        limit: int = 100,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        return memory_review_summary_payload(
            services.settings.paths.db_path,
            event_log=services.event_log,
            status=status or None,
            limit=max(1, min(1000, int(limit))),
        )

    @router.post("/diagnostics/policy/simulate")
    def diagnostics_policy_simulate(
        request: Request,
        body: PolicySimulationRequest,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        try:
            return simulate_policy(
                services.settings.paths.db_path,
                command=body.command,
                tool=body.tool,
                tool_args=body.tool_args,
                action_class=body.action_class,
                approval_mode=body.approval_mode,
                persist=body.persist,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return router
