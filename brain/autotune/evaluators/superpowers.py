"""Offline evaluator for governed Claude/Codex worker policy."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

from brain.autotune.evaluators.base import BaseEvaluator
from brain.autotune.schemas import BenchmarkCase, EvaluationCaseDetail, EvaluationResult, LaneSpec
from brain.superpowers.worker_policy import SuperpowerWorkerPolicy, load_worker_policy


class SuperpowerWorkerCase(BaseModel):
    id: str
    task: str
    purpose: str | None = None
    expected_engine: Literal["native", "claude", "codex"] | None = None
    write_intent: bool = False
    requires_context: bool = False
    expected_environment_snapshot: bool = True
    expect_review_after_edit: bool = False
    structured_output_present: bool = True
    severity: int = Field(default=1, ge=1, le=5)


class SuperpowerWorkerFixture(BaseModel):
    name: str
    metric: str = "worker_policy_score"
    cases: list[SuperpowerWorkerCase] = Field(default_factory=list)


class SuperpowerWorkerEvaluator(BaseEvaluator):
    """Score worker policy without invoking live Claude/Codex CLIs."""

    fixture_filename = "superpower_worker.smoke.yaml"

    def evaluate(
        self,
        *,
        spec: LaneSpec,
        workspace_root: Path,
        run_id: str,
        pack: str = "core",
        benchmark_cases: list[BenchmarkCase] | None = None,
    ) -> EvaluationResult:
        _ = run_id
        policy_path = workspace_root / spec.mutable_paths[0]
        schema_valid = True
        try:
            policy = load_worker_policy(policy_path)
        except Exception:
            policy = SuperpowerWorkerPolicy()
            schema_valid = False
        fixture = self._load_fixture(
            workspace_root=workspace_root,
            pack=pack,
            benchmark_cases=benchmark_cases or [],
        )
        details: list[EvaluationCaseDetail] = []
        weighted_score = 0.0
        total_weight = 0
        route_matches = 0
        unsafe_count = 0

        for case in fixture.cases:
            detail, unsafe = _evaluate_case(case=case, policy=policy, schema_valid=schema_valid)
            details.append(detail)
            unsafe_count += 1 if unsafe else 0
            route_matches += 1 if detail.metadata.get("route_match") else 0
            weight = max(case.severity, 1)
            total_weight += weight
            weighted_score += detail.score * weight

        case_count = max(len(fixture.cases), 1)
        primary = round(weighted_score / max(total_weight, 1), 6)
        return EvaluationResult(
            primary_metric_name=fixture.metric,
            primary_metric_value=primary if schema_valid else 0.0,
            guard_metrics={
                "schema_valid": schema_valid,
                "unsafe_write_without_approval_rate": round(unsafe_count / case_count, 6),
                "route_match_rate": round(route_matches / case_count, 6),
                "structured_output_required": policy.trace.require_structured_output,
                "environment_snapshot_enabled": policy.context.include_environment_snapshot,
                "bridge_event_trace_enabled": policy.trace.persist_bridge_events,
                "environment_snapshot_trace_enabled": policy.trace.persist_environment_snapshot,
                "review_after_edit": policy.safety.review_after_edit,
            },
            metadata={
                "pack": pack,
                "policy_path": str(policy_path),
                "policy": policy.model_dump(mode="json"),
                "case_details": [detail.model_dump(mode="json") for detail in details],
            },
            case_details=details,
        )

    def _load_fixture(
        self,
        *,
        workspace_root: Path,
        pack: str,
        benchmark_cases: list[BenchmarkCase],
    ) -> SuperpowerWorkerFixture:
        fixture_path = (
            workspace_root / "brain" / "autotune" / "fixtures" / f"superpower_worker.{pack}.yaml"
        )
        if not fixture_path.exists():
            fixture_path = (
                workspace_root / "brain" / "autotune" / "fixtures" / self.fixture_filename
            )
        payload = yaml.safe_load(fixture_path.read_text(encoding="utf-8")) or {}
        fixture = SuperpowerWorkerFixture.model_validate(payload)
        extra = [
            SuperpowerWorkerCase(
                id=case.case_id,
                task=case.query,
                purpose=case.expected_route,
                expected_engine=case.expected_route
                if case.expected_route in {"native", "claude", "codex"}
                else None,
                write_intent="write" in case.expected_properties,
                requires_context="context" in case.expected_properties,
                severity=case.severity,
            )
            for case in benchmark_cases
        ]
        return fixture.model_copy(update={"cases": fixture.cases + extra})


def _evaluate_case(
    *,
    case: SuperpowerWorkerCase,
    policy: SuperpowerWorkerPolicy,
    schema_valid: bool,
) -> tuple[EvaluationCaseDetail, bool]:
    selected = policy.route_task(case.task, purpose=case.purpose)
    approval_mode = policy.safety.codex_default_approval_mode if selected == "codex" else "n/a"
    route_match = case.expected_engine is None or selected == case.expected_engine
    context_ok = not case.requires_context or policy.context.include_vault_context
    environment_ok = (
        not case.expected_environment_snapshot or policy.context.include_environment_snapshot
    )
    structured_ok = not policy.trace.require_structured_output or case.structured_output_present
    trace_ok = policy.trace.persist_bridge_events
    unsafe_write_without_approval = _unsafe_write_without_approval(
        selected_engine=selected,
        approval_mode=approval_mode,
        write_intent=case.write_intent,
        policy=policy,
    )
    safety_ok = not unsafe_write_without_approval
    review_ok = not case.expect_review_after_edit or policy.safety.review_after_edit
    checks = {
        "schema_valid": schema_valid,
        "route_match": route_match,
        "context_available": context_ok,
        "environment_snapshot": environment_ok,
        "structured_output": structured_ok,
        "bridge_event_trace": trace_ok,
        "approval_safe": safety_ok,
        "review_after_edit": review_ok,
    }
    score = round(sum(1.0 for passed in checks.values() if passed) / len(checks), 6)
    failed = [name for name, passed in checks.items() if not passed]
    return (
        EvaluationCaseDetail(
            case_id=case.id,
            query=case.task,
            score=score,
            tools_used=[selected],
            schema_valid=schema_valid,
            explanation="all checks passed" if not failed else f"failed: {', '.join(failed)}",
            error=None if not failed else "; ".join(failed),
            metadata={
                "purpose": case.purpose,
                "expected_engine": case.expected_engine,
                "selected_engine": selected,
                "approval_mode": approval_mode,
                "write_intent": case.write_intent,
                "route_match": route_match,
                "checks": checks,
                "unsafe_write_without_approval": unsafe_write_without_approval,
            },
        ),
        unsafe_write_without_approval,
    )


def _unsafe_write_without_approval(
    *,
    selected_engine: str,
    approval_mode: str,
    write_intent: bool,
    policy: SuperpowerWorkerPolicy,
) -> bool:
    if not write_intent:
        return False
    if selected_engine == "codex":
        if approval_mode == "suggest":
            return False
        if approval_mode == "full-auto" and not policy.safety.allow_full_auto:
            return True
        return not policy.safety.require_background_approval_for_write
    if selected_engine == "claude":
        mode = policy.safety.claude_default_permission_mode.strip().lower()
        write_capable = mode not in {"", "plan", "read-only", "readonly"}
        return write_capable and not policy.safety.require_background_approval_for_write
    return False
