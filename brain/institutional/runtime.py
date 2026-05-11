"""Helpers that project existing runtime artifacts into institutional contracts."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from brain.config import get_settings

from .models import (
    AgentRole,
    ChallengeIssue,
    ChallengeReport,
    DecisionRight,
    DraftResult,
    EvidenceBundle,
    EvidenceContradiction,
    EvidenceSource,
    InstitutionalRunArtifacts,
    MemoryWriteItem,
    MemoryWriteProposal,
    PolicyDecision,
    PolicyDecisionStatus,
    ReasoningMode,
    ReconciliationStatus,
    RunBudgetScope,
    RunGraph,
    RunGraphEdge,
    RunGraphNode,
    RunGraphNodeKind,
    RunGraphNodeStatus,
    SupportingClaim,
    TaskPlan,
    TaskPlanSubtask,
    VerificationCheck,
    VerificationResult,
    VerificationStatus,
)
from .protocols import load_role_protocols


def _mode_from_value(value: Any, *, default: ReasoningMode) -> ReasoningMode:
    if isinstance(value, ReasoningMode):
        return value
    if isinstance(value, str):
        try:
            return ReasoningMode(value)
        except ValueError:
            return default
    return default


@lru_cache(maxsize=4)
def _protocol_registry_for_path(path: str):
    return load_role_protocols(Path(path))


def _budget_scope_from_ctx(ctx: Any) -> RunBudgetScope:
    budget = getattr(ctx, "budget", None)
    metadata = getattr(ctx, "metadata", {}) or {}
    return RunBudgetScope(
        max_depth=int(metadata.get("max_depth", 2) or 2),
        max_tokens=int(getattr(budget, "max_prompt_tokens", 12_000) or 12_000),
        max_tool_calls=int(getattr(budget, "max_tool_calls", 8) or 8),
        max_wall_time_sec=max(1, int((getattr(budget, "max_latency_ms", 20_000) or 20_000) / 1000)),
        memory_write_scope=str(metadata.get("memory_write_scope", "none") or "none"),
        allow_external_side_effects=bool(metadata.get("allow_external_side_effects", False)),
    )


def _institutional_precedent_context(payload: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(payload, dict):
        return {}
    normalized: dict[str, dict[str, Any]] = {}
    for tool_id, item in payload.items():
        if not isinstance(item, dict):
            continue
        key = str(tool_id or "").strip()
        if not key:
            continue
        normalized[key] = {
            "record_refs": [str(ref) for ref in item.get("record_refs", []) or [] if str(ref)],
            "policy_precedent_refs": [
                str(ref) for ref in item.get("policy_precedent_refs", []) or [] if str(ref)
            ],
            "tool_reliability_refs": [
                str(ref) for ref in item.get("tool_reliability_refs", []) or [] if str(ref)
            ],
            "notes": [str(note) for note in item.get("notes", []) or [] if str(note)],
        }
    return normalized


def _apply_institutional_precedent_verification(
    *,
    task_plan: TaskPlan,
    challenge_report: ChallengeReport,
    verification_result: VerificationResult,
    run_graph: RunGraph,
    precedent_context: dict[str, dict[str, Any]],
) -> None:
    if not precedent_context:
        return

    all_refs: list[str] = []
    issue_count = 0
    has_policy_precedent = False
    has_reliability_precedent = False
    notes: list[str] = []
    for tool_id, payload in precedent_context.items():
        policy_refs = [
            str(ref) for ref in payload.get("policy_precedent_refs", []) or [] if str(ref)
        ]
        reliability_refs = [
            str(ref) for ref in payload.get("tool_reliability_refs", []) or [] if str(ref)
        ]
        record_refs = [str(ref) for ref in payload.get("record_refs", []) or [] if str(ref)]
        tool_notes = [str(note) for note in payload.get("notes", []) or [] if str(note)]
        if not record_refs and not tool_notes:
            continue
        issue_count += 1
        has_policy_precedent = has_policy_precedent or bool(policy_refs)
        has_reliability_precedent = has_reliability_precedent or bool(reliability_refs)
        all_refs.extend(record_refs)
        notes.extend(tool_notes)
        challenge_report.issues.append(
            ChallengeIssue(
                severity="medium" if not policy_refs else "high",
                type="policy_risk" if policy_refs else "weak_assumption",
                description=(
                    f"{tool_id} carries institutional precedent history "
                    f"(policy={len(policy_refs)}, reliability={len(reliability_refs)})"
                ),
                affected_claims=[tool_id],
                recommended_fix="Review linked institutional precedents before finalizing.",
            )
        )

    if not issue_count:
        return

    run_graph.verification_refs = list(dict.fromkeys([*run_graph.verification_refs, *all_refs]))
    task_plan.uncertainty = list(dict.fromkeys([*task_plan.uncertainty, *notes]))
    run_graph.uncertainty = list(dict.fromkeys([*run_graph.uncertainty, *notes]))
    if "institutional_precedent" not in task_plan.risk_flags:
        task_plan.risk_flags.append("institutional_precedent")
    verification_status = "conditional"
    if has_policy_precedent and has_reliability_precedent:
        verification_status = "fail"
    verification_result.checks.append(
        VerificationCheck(
            name="institutional_precedent_review",
            status=verification_status,
            details=(
                f"tools={issue_count} policy_precedents={int(has_policy_precedent)} "
                f"reliability_precedents={int(has_reliability_precedent)}"
            ),
        )
    )
    if verification_status == "fail":
        verification_result.status = VerificationStatus.FAIL
        verification_result.final_confidence = min(verification_result.final_confidence, 0.45)
        if run_graph.reconciliation_status == ReconciliationStatus.NONE:
            run_graph.reconciliation_status = ReconciliationStatus.PENDING
        if task_plan.reconciliation_status == ReconciliationStatus.NONE:
            task_plan.reconciliation_status = ReconciliationStatus.PENDING
    elif verification_result.status == VerificationStatus.PASS:
        verification_result.status = VerificationStatus.CONDITIONAL_PASS
        verification_result.final_confidence = min(verification_result.final_confidence, 0.75)


def _task_plan_from_plan(plan: Any, *, mode: ReasoningMode, ctx: Any) -> TaskPlan:
    subtasks = [
        TaskPlanSubtask(
            id=str(step.step_id),
            description=str(step.description),
            owner_role=AgentRole.EXECUTOR
            if getattr(step, "tool_id", None)
            else AgentRole.SYNTHESIZER,
            dependencies=list(getattr(step, "depends_on", []) or []),
            success_criteria=[str(getattr(step, "success_criteria", "") or "").strip()]
            if str(getattr(step, "success_criteria", "") or "").strip()
            else [],
        )
        for step in getattr(plan, "steps", []) or []
    ]
    return TaskPlan(
        task_id=str(getattr(plan, "plan_id", getattr(ctx, "run_id", "task"))),
        goal=str(getattr(plan, "goal", "")),
        mode=mode,
        owner_role=AgentRole.PLANNER,
        decision_right=DecisionRight.PROPOSE,
        subtasks=subtasks,
        assumptions=[],
        unknowns=[],
        risk_flags=[],
        budget=_budget_scope_from_ctx(ctx),
        uncertainty=[str(item) for item in getattr(plan, "uncertainty", []) or [] if str(item)],
        contradictions=[
            str(item) for item in getattr(plan, "contradictions", []) or [] if str(item)
        ],
    )


def _task_plan_from_graph(graph: Any) -> TaskPlan:
    raw_mode = getattr(graph, "mode", None)
    if raw_mode is None and isinstance(getattr(graph, "metadata", None), dict):
        raw_mode = graph.metadata.get("mode")
    mode = _mode_from_value(raw_mode, default=ReasoningMode.DELIBERATIVE)
    subtasks = []
    for step in getattr(graph, "steps", []) or []:
        subtasks.append(
            TaskPlanSubtask(
                id=str(step.step_id),
                description=str(step.description or step.title),
                owner_role=AgentRole.EXECUTOR,
                dependencies=list(step.dependencies or []),
                success_criteria=[],
            )
        )
    risk_flags: list[str] = []
    if any(
        bool(getattr(step, "write_action", False)) for step in getattr(graph, "steps", []) or []
    ):
        risk_flags.append("side_effect")
    return TaskPlan(
        task_id=str(getattr(graph, "task_graph_id", "task")),
        goal=str(getattr(graph, "goal", "")),
        mode=mode,
        owner_role=AgentRole.PLANNER,
        decision_right=DecisionRight.PROPOSE,
        subtasks=subtasks,
        risk_flags=risk_flags,
        budget=RunBudgetScope(
            max_depth=2,
            max_tokens=12_000,
            max_tool_calls=max(1, len(getattr(graph, "steps", []) or [])),
            max_wall_time_sec=20,
            memory_write_scope="none",
            allow_external_side_effects=any(
                bool(getattr(step, "write_action", False))
                for step in getattr(graph, "steps", []) or []
            ),
        ),
        uncertainty=[str(item) for item in getattr(graph, "uncertainty", []) or [] if str(item)],
        contradictions=[
            str(item) for item in getattr(graph, "contradictions", []) or [] if str(item)
        ],
    )


def _evidence_bundle_from_manifest(
    task_id: str,
    evidence_manifest: list[dict[str, Any]] | None = None,
    *,
    fallback_gap: str,
) -> EvidenceBundle:
    sources: list[EvidenceSource] = []
    contradictions: list[EvidenceContradiction] = []
    for index, item in enumerate(evidence_manifest or []):
        payload = dict(item or {})
        citation = str(
            payload.get("citation")
            or payload.get("source")
            or payload.get("path")
            or payload.get("tool_id")
            or f"evidence:{index + 1}"
        )
        source_id = str(payload.get("source_id") or payload.get("id") or f"src_{index + 1}")
        kind = str(payload.get("kind") or payload.get("type") or "runtime")
        snippet = str(payload.get("snippet") or payload.get("summary") or "")
        sources.append(
            EvidenceSource(
                source_id=source_id,
                kind=kind,
                citation=citation,
                relevance=float(payload.get("relevance", payload.get("score", 0.5)) or 0.5),
                reliability=float(payload.get("reliability", 0.5) or 0.5),
                snippet=snippet,
            )
        )
        if isinstance(payload.get("contradiction_with"), str):
            contradictions.append(
                EvidenceContradiction(
                    claim=str(payload.get("claim") or snippet or citation),
                    source_a=source_id,
                    source_b=str(payload["contradiction_with"]),
                    notes=str(payload.get("notes") or ""),
                )
            )
    gaps: list[str] = []
    if not sources:
        gaps.append(fallback_gap)
    return EvidenceBundle(
        task_id=task_id,
        claims_needed=[],
        sources=sources,
        contradictions=contradictions,
        gaps=gaps,
    )


def _challenge_report_from_critique(plan_id: str, critique: Any) -> ChallengeReport:
    issues: list[ChallengeIssue] = []
    for failure in getattr(critique, "failures", []) or []:
        issues.append(
            ChallengeIssue(
                severity="medium",
                type="missing_evidence",
                description=str(failure),
                affected_claims=[str(failure)],
                recommended_fix="Address the failed criterion before finalizing.",
            )
        )
    for issue in getattr(critique, "constitutional_issues", []) or []:
        issues.append(
            ChallengeIssue(
                severity="high",
                type="policy_risk",
                description=str(issue),
                affected_claims=[],
                recommended_fix="Resolve the constitutional issue or escalate to the user.",
            )
        )
    return ChallengeReport(task_id=plan_id, issues=issues)


def _verification_result_from_critique(
    plan_id: str, critique: Any, artifacts: list[Any]
) -> VerificationResult:
    artifact_failures = [artifact for artifact in artifacts if not getattr(artifact, "ok", True)]
    checks = [
        VerificationCheck(
            name="artifact_execution",
            status="pass" if not artifact_failures else "fail",
            details=f"failed_artifacts={len(artifact_failures)}",
        ),
        VerificationCheck(
            name="challenge_resolution",
            status="pass" if not getattr(critique, "failures", []) else "fail",
            details=f"open_failures={len(getattr(critique, 'failures', []) or [])}",
        ),
        VerificationCheck(
            name="constitutional_review",
            status="pass" if not getattr(critique, "constitutional_issues", []) else "fail",
            details=f"issues={len(getattr(critique, 'constitutional_issues', []) or [])}",
        ),
    ]
    if getattr(critique, "passed", False):
        status = VerificationStatus.PASS
        confidence = 0.9
    elif getattr(critique, "failures", []) or getattr(critique, "constitutional_issues", []):
        status = VerificationStatus.FAIL
        confidence = 0.35
    else:
        status = VerificationStatus.CONDITIONAL_PASS
        confidence = 0.6
    return VerificationResult(
        task_id=plan_id,
        status=status,
        checks=checks,
        blocked_claims=[str(item) for item in getattr(critique, "failures", []) or []],
        final_confidence=confidence,
    )


def _draft_result(
    task_id: str, answer: str, supporting_claim_ids: list[str], uncertainties: list[str]
) -> DraftResult:
    supporting = [
        SupportingClaim(claim=f"Result fragment {index + 1}", backed_by=[claim_id])
        for index, claim_id in enumerate(supporting_claim_ids)
    ]
    return DraftResult(
        task_id=task_id,
        answer=answer,
        supporting_claims=supporting,
        uncertainties=uncertainties,
        followups=[],
    )


def _memory_write_proposal_from_candidates(task_id: str, candidates: Any) -> MemoryWriteProposal:
    items = []
    if isinstance(candidates, list):
        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            try:
                items.append(MemoryWriteItem.model_validate(candidate))
            except Exception:
                continue
    return MemoryWriteProposal(task_id=task_id, items=items)


def _policy_decisions_from_log(
    task_id: str,
    decision_log: list[dict[str, Any]] | None = None,
) -> list[PolicyDecision]:
    decisions: list[PolicyDecision] = []
    for item in decision_log or []:
        result = str(item.get("result", "allow"))
        if result == "deny":
            status = PolicyDecisionStatus.DENY
        elif result == "escalate":
            status = PolicyDecisionStatus.REQUIRE_APPROVAL
        else:
            status = PolicyDecisionStatus.ALLOW
        constraints = []
        gate = item.get("approval_gate")
        if gate:
            constraints.append(f"approval_gate:{gate}")
        tool_id = item.get("tool_id")
        if tool_id:
            constraints.append(f"tool:{tool_id}")
        decisions.append(
            PolicyDecision(
                task_id=task_id,
                action=str(item.get("decision_id") or tool_id or "policy_check"),
                status=status,
                reason=str(item.get("reason") or result),
                constraints=constraints,
                precedent_refs=[str(ref) for ref in item.get("precedent_refs", []) or []],
            )
        )
    return decisions


def _recursive_spawn_budget_failure_kind(error: str) -> str | None:
    normalized = error.strip().lower()
    if "delegation budget exhausted for recursive child runs" in normalized:
        return "delegation"
    if "wall-clock budget exhausted for recursive child runs" in normalized:
        return "wall_clock"
    if "recursive delegation depth exhausted for child runs" in normalized:
        return "depth"
    return None


def _governed_execution_denial_kind(error: str) -> str | None:
    normalized = error.strip().lower()
    if "institutional protocol denied execution:" in normalized:
        return "protocol_execution"
    return None


def _recursive_spawn_budget_failures(record: Any) -> list[dict[str, str]]:
    steps_by_id = {
        str(step.step_id): step
        for step in getattr(getattr(record, "plan", None), "steps", []) or []
    }
    failures: list[dict[str, str]] = []
    for artifact in getattr(record, "artifacts", []) or []:
        if getattr(artifact, "ok", True):
            continue
        step_id = str(getattr(artifact, "step_id", "") or "")
        step = steps_by_id.get(step_id)
        if step is None or str(getattr(step, "tool_id", "") or "") != "spawn_subagent":
            continue
        error = str(getattr(artifact, "error", "") or "")
        failure_kind = _recursive_spawn_budget_failure_kind(error)
        if failure_kind is None:
            continue
        failures.append(
            {
                "step_id": step_id,
                "tool_id": "spawn_subagent",
                "error": error,
                "kind": failure_kind,
            }
        )
    return failures


def _protocol_execution_denials(record: Any) -> list[dict[str, str]]:
    steps_by_id = {
        str(step.step_id): step
        for step in getattr(getattr(record, "plan", None), "steps", []) or []
    }
    failures: list[dict[str, str]] = []
    for artifact in getattr(record, "artifacts", []) or []:
        if getattr(artifact, "ok", True):
            continue
        step_id = str(getattr(artifact, "step_id", "") or "")
        step = steps_by_id.get(step_id)
        if step is None:
            continue
        error = str(getattr(artifact, "error", "") or "")
        failure_kind = _governed_execution_denial_kind(error)
        if failure_kind is None:
            continue
        failures.append(
            {
                "step_id": step_id,
                "tool_id": str(getattr(step, "tool_id", "") or ""),
                "error": error,
                "kind": failure_kind,
            }
        )
    return failures


def _run_graph_from_plan(
    task_id: str,
    plan: Any,
    *,
    mode: ReasoningMode,
    budget_scope: RunBudgetScope,
    artifacts: list[Any],
    critique: Any,
    verification_result: VerificationResult,
) -> RunGraph:
    artifacts_by_step = {
        str(getattr(artifact, "step_id", "") or ""): artifact for artifact in artifacts or []
    }
    nodes = [
        RunGraphNode(
            node_id="role:planner",
            label="Planner",
            kind=RunGraphNodeKind.ROLE,
            owner_role=AgentRole.PLANNER,
            status=RunGraphNodeStatus.COMPLETED,
        )
    ]
    edges: list[RunGraphEdge] = []
    previous = "role:planner"
    for step in getattr(plan, "steps", []) or []:
        node_id = f"step:{step.step_id}"
        artifact = artifacts_by_step.get(str(step.step_id))
        node_status = RunGraphNodeStatus.PENDING
        detail = {"tool_id": getattr(step, "tool_id", None)}
        if artifact is None:
            node_status = RunGraphNodeStatus.PENDING
        elif getattr(artifact, "ok", False):
            node_status = RunGraphNodeStatus.COMPLETED
        else:
            error = str(getattr(artifact, "error", "") or "")
            detail["error"] = error
            node_status = RunGraphNodeStatus.FAILED
            if (
                _recursive_spawn_budget_failure_kind(error) is not None
                or _governed_execution_denial_kind(error) is not None
            ):
                node_status = RunGraphNodeStatus.BLOCKED
        nodes.append(
            RunGraphNode(
                node_id=node_id,
                label=str(step.description),
                kind=RunGraphNodeKind.STEP,
                owner_role=AgentRole.EXECUTOR
                if getattr(step, "tool_id", None)
                else AgentRole.SYNTHESIZER,
                status=node_status,
                detail=detail,
            )
        )
        edges.append(RunGraphEdge(source=previous, target=node_id, relationship="handoff"))
        previous = node_id
    critic_node = "role:critic"
    verifier_node = "role:verifier"
    nodes.append(
        RunGraphNode(
            node_id=critic_node,
            label="Critic",
            kind=RunGraphNodeKind.ROLE,
            owner_role=AgentRole.CRITIC,
            status=RunGraphNodeStatus.COMPLETED
            if not getattr(critique, "failures", [])
            else RunGraphNodeStatus.BLOCKED,
        )
    )
    nodes.append(
        RunGraphNode(
            node_id=verifier_node,
            label="Verifier",
            kind=RunGraphNodeKind.ROLE,
            owner_role=AgentRole.VERIFIER,
            status=RunGraphNodeStatus.COMPLETED
            if verification_result.status == VerificationStatus.PASS
            else RunGraphNodeStatus.BLOCKED,
        )
    )
    edges.append(RunGraphEdge(source=previous, target=critic_node, relationship="challenge"))
    edges.append(RunGraphEdge(source=critic_node, target=verifier_node, relationship="verify"))
    return RunGraph(
        task_id=task_id,
        mode=mode,
        budget_scope=budget_scope,
        challenge_refs=[f"{task_id}:challenge"],
        verification_refs=[f"{task_id}:verification"],
        uncertainty=[str(item) for item in getattr(critique, "failures", []) or []],
        contradictions=[str(item) for item in getattr(critique, "constitutional_issues", []) or []],
        reconciliation_status=ReconciliationStatus.NONE
        if verification_result.status == VerificationStatus.PASS
        else ReconciliationStatus.PENDING,
        nodes=nodes,
        edges=edges,
    )


def _apply_recursive_spawn_budget_controls(
    *,
    task_plan: TaskPlan,
    draft_result: DraftResult,
    challenge_report: ChallengeReport,
    verification_result: VerificationResult,
    policy_decisions: list[PolicyDecision],
    run_graph: RunGraph,
    failures: list[dict[str, str]],
) -> None:
    if not failures:
        return

    blocked_steps: list[str] = []
    for failure in failures:
        step_id = failure["step_id"]
        blocked_steps.append(step_id)
        description = f"{step_id} blocked: {failure['error']}"
        challenge_report.issues.append(
            ChallengeIssue(
                severity="high",
                type="policy_risk",
                description=description,
                affected_claims=[step_id],
                recommended_fix=(
                    "Reduce recursive delegation depth, expand the delegated budget, "
                    "or escalate to the user before retrying."
                ),
            )
        )
        policy_decisions.append(
            PolicyDecision(
                task_id=task_plan.task_id,
                action=f"{step_id}:spawn_subagent",
                status=PolicyDecisionStatus.DENY,
                reason=failure["error"],
                constraints=[
                    "tool:spawn_subagent",
                    f"budget_guard:{failure['kind']}",
                ],
            )
        )
        task_plan.uncertainty.append(description)
        draft_result.uncertainties.append(description)
        run_graph.uncertainty.append(description)

    verification_result.checks.append(
        VerificationCheck(
            name="recursive_delegation_budget",
            status="fail",
            details=f"blocked_spawns={len(failures)}",
        )
    )
    verification_result.blocked_claims.extend(blocked_steps)
    verification_result.status = VerificationStatus.FAIL
    verification_result.final_confidence = min(verification_result.final_confidence, 0.25)
    run_graph.reconciliation_status = ReconciliationStatus.ESCALATED
    task_plan.reconciliation_status = ReconciliationStatus.ESCALATED


def _apply_protocol_execution_controls(
    *,
    task_plan: TaskPlan,
    draft_result: DraftResult,
    challenge_report: ChallengeReport,
    verification_result: VerificationResult,
    policy_decisions: list[PolicyDecision],
    run_graph: RunGraph,
    failures: list[dict[str, str]],
) -> None:
    if not failures:
        return

    blocked_steps: list[str] = []
    for failure in failures:
        step_id = failure["step_id"]
        blocked_steps.append(step_id)
        description = f"{step_id} blocked: {failure['error']}"
        challenge_report.issues.append(
            ChallengeIssue(
                severity="high",
                type="policy_risk",
                description=description,
                affected_claims=[step_id],
                recommended_fix=(
                    "Reassign the step to a role with execute rights or reduce the "
                    "required side effects before retrying."
                ),
            )
        )
        constraints = [f"protocol_guard:{failure['kind']}"]
        if failure["tool_id"]:
            constraints.insert(0, f"tool:{failure['tool_id']}")
        policy_decisions.append(
            PolicyDecision(
                task_id=task_plan.task_id,
                action=f"{step_id}:{failure['tool_id'] or 'execution'}",
                status=PolicyDecisionStatus.DENY,
                reason=failure["error"],
                constraints=constraints,
            )
        )
        task_plan.uncertainty.append(description)
        draft_result.uncertainties.append(description)
        run_graph.uncertainty.append(description)

    verification_result.checks.append(
        VerificationCheck(
            name="governed_execution",
            status="fail",
            details=f"denied_steps={len(failures)}",
        )
    )
    verification_result.blocked_claims.extend(blocked_steps)
    verification_result.status = VerificationStatus.FAIL
    verification_result.final_confidence = min(verification_result.final_confidence, 0.25)
    run_graph.reconciliation_status = ReconciliationStatus.ESCALATED
    task_plan.reconciliation_status = ReconciliationStatus.ESCALATED


def _apply_task_graph_policy_decision_controls(
    *,
    task_plan: TaskPlan,
    challenge_report: ChallengeReport,
    verification_result: VerificationResult,
    policy_decisions: list[PolicyDecision],
    run_graph: RunGraph,
) -> None:
    risky = [
        decision for decision in policy_decisions if decision.status != PolicyDecisionStatus.ALLOW
    ]
    if not risky:
        return

    deny_count = sum(1 for decision in risky if decision.status == PolicyDecisionStatus.DENY)
    approval_count = sum(
        1 for decision in risky if decision.status == PolicyDecisionStatus.REQUIRE_APPROVAL
    )
    for decision in risky:
        challenge_report.issues.append(
            ChallengeIssue(
                severity="high" if decision.status == PolicyDecisionStatus.DENY else "medium",
                type="policy_risk",
                description=f"{decision.action} requires governance attention: {decision.reason}",
                affected_claims=[decision.action],
                recommended_fix=(
                    "Resolve the denied action or obtain the required approval before finalizing."
                ),
            )
        )
        task_plan.uncertainty.append(str(decision.reason))
        run_graph.uncertainty.append(str(decision.reason))

    check_status = "fail" if deny_count else "conditional"
    verification_result.checks.append(
        VerificationCheck(
            name="policy_gate_review",
            status=check_status,
            details=f"denies={deny_count} approvals={approval_count}",
        )
    )
    if deny_count:
        verification_result.status = VerificationStatus.FAIL
        verification_result.final_confidence = min(verification_result.final_confidence, 0.35)
        run_graph.reconciliation_status = ReconciliationStatus.ESCALATED
        task_plan.reconciliation_status = ReconciliationStatus.ESCALATED
    else:
        if verification_result.status == VerificationStatus.PASS:
            verification_result.status = VerificationStatus.CONDITIONAL_PASS
            verification_result.final_confidence = min(verification_result.final_confidence, 0.65)
        if run_graph.reconciliation_status == ReconciliationStatus.NONE:
            run_graph.reconciliation_status = ReconciliationStatus.PENDING
        if task_plan.reconciliation_status == ReconciliationStatus.NONE:
            task_plan.reconciliation_status = ReconciliationStatus.PENDING


def _run_graph_from_task_graph(
    graph: Any,
    *,
    mode: ReasoningMode,
    budget_scope: RunBudgetScope,
    step_results: list[dict[str, Any]],
    decision_log: list[dict[str, Any]],
) -> RunGraph:
    nodes = [
        RunGraphNode(
            node_id="role:orchestrator",
            label="Orchestrator",
            kind=RunGraphNodeKind.ROLE,
            owner_role=AgentRole.ORCHESTRATOR,
            status=RunGraphNodeStatus.COMPLETED,
        ),
        RunGraphNode(
            node_id="role:planner",
            label="Planner",
            kind=RunGraphNodeKind.ROLE,
            owner_role=AgentRole.PLANNER,
            status=RunGraphNodeStatus.COMPLETED,
        ),
    ]
    edges = [
        RunGraphEdge(source="role:orchestrator", target="role:planner", relationship="handoff")
    ]
    previous = "role:planner"
    for step in getattr(graph, "steps", []) or []:
        result = next((item for item in step_results if item.get("step_id") == step.step_id), {})
        node_status = RunGraphNodeStatus.COMPLETED
        if result.get("status") == "failed":
            node_status = RunGraphNodeStatus.FAILED
        elif result.get("status") == "blocked":
            node_status = RunGraphNodeStatus.BLOCKED
        nodes.append(
            RunGraphNode(
                node_id=f"step:{step.step_id}",
                label=str(step.title or step.description),
                kind=RunGraphNodeKind.STEP,
                owner_role=AgentRole.EXECUTOR,
                status=node_status,
                detail={"tool_requirements": list(step.tool_requirements or [])},
            )
        )
        edges.append(
            RunGraphEdge(source=previous, target=f"step:{step.step_id}", relationship="depends_on")
        )
        previous = f"step:{step.step_id}"
    if any(item.get("approval_gate") for item in decision_log):
        nodes.append(
            RunGraphNode(
                node_id="role:policy_guard",
                label="Policy Guard",
                kind=RunGraphNodeKind.APPROVAL,
                owner_role=AgentRole.POLICY_GUARD,
                status=RunGraphNodeStatus.BLOCKED,
            )
        )
        edges.append(
            RunGraphEdge(source=previous, target="role:policy_guard", relationship="approval")
        )
    return RunGraph(
        task_id=str(getattr(graph, "task_graph_id", "task")),
        mode=mode,
        budget_scope=budget_scope,
        challenge_refs=[],
        verification_refs=[],
        uncertainty=[
            str(item.get("reason") or item.get("approval_gate"))
            for item in decision_log
            if item.get("result") == "escalate"
        ],
        contradictions=[],
        reconciliation_status=ReconciliationStatus.NONE,
        nodes=nodes,
        edges=edges,
    )


def _separation_of_powers_violations(artifacts: InstitutionalRunArtifacts) -> list[str]:
    rights_by_role: dict[AgentRole, set[DecisionRight]] = {}

    def add(role: AgentRole, right: DecisionRight) -> None:
        rights_by_role.setdefault(role, set()).add(right)

    add(artifacts.task_plan.owner_role, artifacts.task_plan.decision_right)
    add(artifacts.challenge_report.owner_role, artifacts.challenge_report.decision_right)
    add(artifacts.verification_result.owner_role, artifacts.verification_result.decision_right)
    add(artifacts.memory_write_proposal.owner_role, artifacts.memory_write_proposal.decision_right)
    add(artifacts.run_graph.owner_role, DecisionRight.PROPOSE)
    for subtask in artifacts.task_plan.subtasks:
        add(subtask.owner_role, DecisionRight.EXECUTE)
    for decision in artifacts.policy_decisions:
        add(decision.owner_role, decision.decision_right)

    forbidden_pairs = (
        (DecisionRight.PROPOSE, DecisionRight.APPROVE),
        (DecisionRight.PROPOSE, DecisionRight.EXECUTE),
        (DecisionRight.PROPOSE, DecisionRight.PERSIST),
        (DecisionRight.APPROVE, DecisionRight.EXECUTE),
        (DecisionRight.APPROVE, DecisionRight.PERSIST),
        (DecisionRight.EXECUTE, DecisionRight.PERSIST),
    )
    violations: list[str] = []
    for role, rights in rights_by_role.items():
        for left, right in forbidden_pairs:
            if left in rights and right in rights:
                violations.append(
                    f"role={role.value} violates separation_of_powers with rights={left.value}+{right.value}"  # noqa: E501
                )
    return violations


def apply_protocol_controls(artifacts: InstitutionalRunArtifacts) -> InstitutionalRunArtifacts:
    settings = get_settings()
    registry = _protocol_registry_for_path(str(settings.control_plane.role_protocol_registry_path))
    protocol_id = artifacts.protocol_id
    violations: list[str] = []

    if not registry.allows(
        artifacts.task_plan.owner_role,
        artifacts.task_plan.decision_right,
        protocol_id=protocol_id,
    ):
        violations.append(
            "task_plan owner_role="
            f"{artifacts.task_plan.owner_role.value} lacks decision_right={artifacts.task_plan.decision_right.value}"  # noqa: E501
        )
    if not registry.allows(
        artifacts.challenge_report.owner_role,
        artifacts.challenge_report.decision_right,
        protocol_id=protocol_id,
    ):
        violations.append(
            "challenge_report owner_role="
            f"{artifacts.challenge_report.owner_role.value} lacks decision_right="
            f"{artifacts.challenge_report.decision_right.value}"
        )
    if not registry.allows(
        artifacts.verification_result.owner_role,
        artifacts.verification_result.decision_right,
        protocol_id=protocol_id,
    ):
        violations.append(
            "verification_result owner_role="
            f"{artifacts.verification_result.owner_role.value} lacks decision_right="
            f"{artifacts.verification_result.decision_right.value}"
        )
    if not registry.allows(
        artifacts.run_graph.owner_role,
        DecisionRight.PROPOSE,
        protocol_id=protocol_id,
    ):
        violations.append(
            f"run_graph owner_role={artifacts.run_graph.owner_role.value} lacks decision_right=propose"  # noqa: E501
        )

    sanitized_memory_write, memory_violations = registry.sanitize_memory_write_proposal(
        artifacts.memory_write_proposal,
        protocol_id=protocol_id,
    )
    artifacts.memory_write_proposal = sanitized_memory_write
    violations.extend(memory_violations)
    violations.extend(_separation_of_powers_violations(artifacts))

    for decision in artifacts.policy_decisions:
        if not registry.allows(
            decision.owner_role,
            decision.decision_right,
            protocol_id=protocol_id,
        ):
            violations.append(
                "policy_decision action="
                f"{decision.action} owner_role={decision.owner_role.value} lacks decision_right="
                f"{decision.decision_right.value}"
            )

    compliance_check = VerificationCheck(
        name="role_protocol_compliance",
        status="pass" if not violations else "fail",
        details=f"violations={len(violations)}",
    )
    artifacts.verification_result.checks.append(compliance_check)

    if not violations:
        return artifacts

    artifacts.challenge_report.issues.extend(
        ChallengeIssue(
            severity="high",
            type="policy_risk",
            description=violation,
            affected_claims=[],
            recommended_fix=(
                "Align emitted institutional artifacts to the role protocol before "
                "persisting governed side effects."
            ),
        )
        for violation in violations
    )
    artifacts.run_graph.uncertainty.extend(violations)
    artifacts.task_plan.uncertainty.extend(violations)
    artifacts.draft_result.uncertainties.extend(violations)
    artifacts.run_graph.reconciliation_status = ReconciliationStatus.ESCALATED
    artifacts.task_plan.reconciliation_status = ReconciliationStatus.ESCALATED

    if settings.control_plane.institutional_enforcement:
        artifacts.verification_result.status = VerificationStatus.FAIL
        artifacts.verification_result.final_confidence = min(
            artifacts.verification_result.final_confidence,
            0.2,
        )
    elif artifacts.verification_result.status == VerificationStatus.PASS:
        artifacts.verification_result.status = VerificationStatus.CONDITIONAL_PASS
        artifacts.verification_result.final_confidence = min(
            artifacts.verification_result.final_confidence,
            0.6,
        )

    return artifacts


def build_agentic_artifacts(
    record: Any,
    ctx: Any,
    *,
    protocol_id: str = "constitutional_society_v1",
    surface: str = "agentic_runtime",
) -> InstitutionalRunArtifacts:
    mode = _mode_from_value(
        getattr(record, "mode", None)
        or getattr(ctx, "metadata", {}).get("institutional_reasoning_mode"),
        default=ReasoningMode.DELIBERATIVE,
    )
    task_plan = _task_plan_from_plan(record.plan, mode=mode, ctx=ctx)
    evidence_bundle = _evidence_bundle_from_manifest(
        task_plan.task_id,
        [],
        fallback_gap="No evidence bundle was emitted by this runtime path.",
    )
    challenge_report = _challenge_report_from_critique(task_plan.task_id, record.critique)
    verification_result = _verification_result_from_critique(
        task_plan.task_id,
        record.critique,
        list(getattr(record, "artifacts", []) or []),
    )
    draft_result = _draft_result(
        task_plan.task_id,
        str(getattr(record, "final_answer", "")),
        [
            str(artifact.step_id)
            for artifact in getattr(record, "artifacts", []) or []
            if getattr(artifact, "ok", False)
        ],
        [issue.description for issue in challenge_report.issues],
    )
    memory_write = _memory_write_proposal_from_candidates(
        task_plan.task_id,
        getattr(ctx, "metadata", {}).get("memory_write_candidates"),
    )
    run_graph = _run_graph_from_plan(
        task_plan.task_id,
        record.plan,
        mode=mode,
        budget_scope=_budget_scope_from_ctx(ctx),
        artifacts=list(getattr(record, "artifacts", []) or []),
        critique=record.critique,
        verification_result=verification_result,
    )
    run_graph.verification_refs = list(
        dict.fromkeys(
            [
                *run_graph.verification_refs,
                *[
                    str(ref)
                    for ref in getattr(record.plan, "verification_refs", []) or []
                    if str(ref)
                ],
            ]
        )
    )
    _apply_institutional_precedent_verification(
        task_plan=task_plan,
        challenge_report=challenge_report,
        verification_result=verification_result,
        run_graph=run_graph,
        precedent_context=_institutional_precedent_context(
            getattr(ctx, "metadata", {}).get("institutional_planning_precedents")
            if isinstance(getattr(ctx, "metadata", None), dict)
            else None
        ),
    )
    policy_decisions: list[PolicyDecision] = []
    _apply_recursive_spawn_budget_controls(
        task_plan=task_plan,
        draft_result=draft_result,
        challenge_report=challenge_report,
        verification_result=verification_result,
        policy_decisions=policy_decisions,
        run_graph=run_graph,
        failures=_recursive_spawn_budget_failures(record),
    )
    _apply_protocol_execution_controls(
        task_plan=task_plan,
        draft_result=draft_result,
        challenge_report=challenge_report,
        verification_result=verification_result,
        policy_decisions=policy_decisions,
        run_graph=run_graph,
        failures=_protocol_execution_denials(record),
    )
    return apply_protocol_controls(
        InstitutionalRunArtifacts(
            protocol_id=protocol_id,
            surface=surface,
            shadow_mode=True,
            mode=mode,
            task_plan=task_plan,
            evidence_bundle=evidence_bundle,
            draft_result=draft_result,
            challenge_report=challenge_report,
            verification_result=verification_result,
            memory_write_proposal=memory_write,
            policy_decisions=policy_decisions,
            run_graph=run_graph,
        )
    )


def build_task_graph_artifacts(
    graph: Any,
    *,
    policy_manifest: list[dict[str, Any]] | None = None,
    evidence_manifest: list[dict[str, Any]] | None = None,
    decision_log: list[dict[str, Any]] | None = None,
    step_results: list[dict[str, Any]] | None = None,
    protocol_id: str = "constitutional_society_v1",
    surface: str = "tasks_orchestrator",
) -> InstitutionalRunArtifacts:
    task_plan = _task_plan_from_graph(graph)
    evidence_bundle = _evidence_bundle_from_manifest(
        task_plan.task_id,
        evidence_manifest,
        fallback_gap="No evidence manifest was captured for this task run.",
    )
    challenge_report = ChallengeReport(task_id=task_plan.task_id, issues=[])
    status = getattr(graph, "status", "completed")
    verification_status = VerificationStatus.PASS
    if status == "blocked":
        verification_status = VerificationStatus.CONDITIONAL_PASS
    elif status == "failed":
        verification_status = VerificationStatus.FAIL
    verification = VerificationResult(
        task_id=task_plan.task_id,
        status=verification_status,
        checks=[
            VerificationCheck(
                name="task_graph_status",
                status="pass"
                if status == "completed"
                else ("fail" if status == "failed" else "conditional"),
                details=f"graph_status={status}",
            )
        ],
        blocked_claims=[
            str(item.get("step_id"))
            for item in step_results or []
            if item.get("status") in {"failed", "blocked"}
        ],
        final_confidence=0.9 if status == "completed" else (0.5 if status == "blocked" else 0.2),
    )
    policy_decisions = _policy_decisions_from_log(task_plan.task_id, decision_log)
    draft_result = _draft_result(
        task_plan.task_id,
        str(getattr(graph, "goal", "")),
        [
            str(item.get("step_id"))
            for item in step_results or []
            if item.get("status") == "completed"
        ],
        [
            decision.reason
            for decision in policy_decisions
            if decision.status != PolicyDecisionStatus.ALLOW
        ],
    )
    budget_scope = task_plan.budget
    if policy_manifest:
        budget_scope.allow_external_side_effects = budget_scope.allow_external_side_effects or any(
            "rule_ids" in dict(item) for item in policy_manifest
        )
    memory_write = _memory_write_proposal_from_candidates(
        task_plan.task_id,
        getattr(graph, "metadata", {}).get("memory_write_candidates")
        if isinstance(getattr(graph, "metadata", None), dict)
        else None,
    )
    run_graph = _run_graph_from_task_graph(
        graph,
        mode=task_plan.mode,
        budget_scope=budget_scope,
        step_results=step_results or [],
        decision_log=decision_log or [],
    )
    run_graph.verification_refs = list(
        dict.fromkeys(
            [
                *run_graph.verification_refs,
                *[str(ref) for ref in getattr(graph, "verification_refs", []) or [] if str(ref)],
            ]
        )
    )
    _apply_institutional_precedent_verification(
        task_plan=task_plan,
        challenge_report=challenge_report,
        verification_result=verification,
        run_graph=run_graph,
        precedent_context=_institutional_precedent_context(
            getattr(graph, "metadata", {}).get("institutional_precedents")
            if isinstance(getattr(graph, "metadata", None), dict)
            else None
        ),
    )
    _apply_task_graph_policy_decision_controls(
        task_plan=task_plan,
        challenge_report=challenge_report,
        verification_result=verification,
        policy_decisions=policy_decisions,
        run_graph=run_graph,
    )
    if any(
        decision.status == PolicyDecisionStatus.REQUIRE_APPROVAL for decision in policy_decisions
    ):
        run_graph.approval_gate = next(
            (
                constraint.split(":", 1)[1]
                for decision in policy_decisions
                for constraint in decision.constraints
                if constraint.startswith("approval_gate:")
            ),
            None,
        )
    return apply_protocol_controls(
        InstitutionalRunArtifacts(
            protocol_id=protocol_id,
            surface=surface,
            shadow_mode=True,
            mode=task_plan.mode,
            task_plan=task_plan,
            evidence_bundle=evidence_bundle,
            draft_result=draft_result,
            challenge_report=challenge_report,
            verification_result=verification,
            memory_write_proposal=memory_write,
            policy_decisions=policy_decisions,
            run_graph=run_graph,
        )
    )


def institutional_metadata_dict(artifacts: InstitutionalRunArtifacts | None) -> dict[str, Any]:
    if artifacts is None:
        return {}
    return {"institutional": artifacts.model_dump(mode="json")}


def merge_institutional_metadata(
    metadata: dict[str, Any] | None,
    artifacts: InstitutionalRunArtifacts | None,
) -> dict[str, Any]:
    merged = dict(metadata or {})
    if artifacts is None:
        return merged
    merged.update(institutional_metadata_dict(artifacts))
    return merged
