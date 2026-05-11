"""Institutional artifact persistence in decision traces."""

from __future__ import annotations

from brain.config import get_settings
from brain.institutional import (
    AgentRole,
    apply_protocol_controls,
    build_agentic_artifacts,
    build_task_graph_artifacts,
    merge_institutional_metadata,
)
from brain.kernel.run_context import RunContext
from brain.obs import DecisionTraceStore
from brain.state import run_migrations
from brain.tasks.model import (
    AgenticRunRecord,
    Critique,
    Plan,
    PlanStep,
    StepArtifact,
    TaskGraph,
    TaskStep,
)


def test_trace_store_roundtrip_includes_institutional_payload(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)

    graph = TaskGraph(
        task_graph_id="tg_inst_1",
        goal="Prepare institutional trace",
        steps=[
            TaskStep(step_id="s1", title="Collect evidence", tool_requirements=["vault_search"]),
            TaskStep(step_id="s2", title="Summarize answer"),
        ],
        status="completed",
    )
    artifacts = build_task_graph_artifacts(
        graph,
        decision_log=[{"decision_id": "s1.execute", "result": "allow", "tool_id": "vault_search"}],
        step_results=[
            {"step_id": "s1", "status": "completed"},
            {"step_id": "s2", "status": "completed"},
        ],
    )

    store = DecisionTraceStore(settings.paths.db_path)
    trace_id = store.record(
        request_id="req_inst_1",
        task_graph_id=graph.task_graph_id,
        goal=graph.goal,
        status="completed",
        started_at="2026-03-29T10:00:00+00:00",
        ended_at="2026-03-29T10:00:02+00:00",
        latency_ms=2000,
        metadata=merge_institutional_metadata({}, artifacts),
    )

    payload = store.get(trace_id)
    assert payload is not None
    assert payload["institutional"]["surface"] == "tasks_orchestrator"
    assert payload["institutional"]["run_graph"]["nodes"]
    assert payload["institutional"]["task_plan"]["mode"] == "deliberative"
    assert store.get_run_graph(trace_id) is not None
    assert store.get_challenge_report(trace_id) is not None
    assert store.get_policy_decisions(trace_id) is not None

    replay = store.replay(trace_id)
    assert replay is not None
    assert replay["institutional"]["run_graph"]["edges"]


def test_build_task_graph_artifacts_sanitizes_invalid_memory_write_candidates(test_env) -> None:
    _ = test_env
    graph = TaskGraph(
        task_graph_id="tg_inst_protocol_1",
        goal="Protocol-gated memory writes",
        steps=[TaskStep(step_id="s1", title="Summarize answer")],
        status="completed",
        metadata={
            "memory_write_candidates": [
                {
                    "statement": "Executor durable write candidate",
                    "memory_type": "institutional",
                    "owner": "executor",
                    "requires_user_approval": True,
                }
            ]
        },
    )

    artifacts = build_task_graph_artifacts(
        graph,
        step_results=[{"step_id": "s1", "status": "completed"}],
    )

    assert artifacts.memory_write_proposal.items == []
    assert artifacts.verification_result.status == "conditional_pass"
    assert any(
        check.name == "role_protocol_compliance" and check.status == "fail"
        for check in artifacts.verification_result.checks
    )
    assert any(
        "owner_role=executor" in issue.description for issue in artifacts.challenge_report.issues
    )


def test_build_task_graph_artifacts_fails_on_protocol_violations_when_enforced(test_env) -> None:
    _ = test_env
    settings = get_settings()
    previous = settings.control_plane.institutional_enforcement
    settings.control_plane.institutional_enforcement = True
    try:
        graph = TaskGraph(
            task_graph_id="tg_inst_protocol_2",
            goal="Strict protocol enforcement",
            steps=[TaskStep(step_id="s1", title="Summarize answer")],
            status="completed",
            metadata={
                "memory_write_candidates": [
                    {
                        "statement": "Executor durable write candidate",
                        "memory_type": "institutional",
                        "owner": "executor",
                        "requires_user_approval": True,
                    }
                ]
            },
        )

        artifacts = build_task_graph_artifacts(
            graph,
            step_results=[{"step_id": "s1", "status": "completed"}],
        )
    finally:
        settings.control_plane.institutional_enforcement = previous

    assert artifacts.memory_write_proposal.items == []
    assert artifacts.verification_result.status == "fail"
    assert artifacts.run_graph.reconciliation_status == "escalated"


def test_build_task_graph_artifacts_reviews_institutional_precedents(test_env) -> None:
    _ = test_env
    graph = TaskGraph(
        task_graph_id="tg_inst_precedent_1",
        goal="Review governed precedent history",
        steps=[
            TaskStep(step_id="s1", title="Review decisions", tool_requirements=["decision_lookup"])
        ],
        status="completed",
        metadata={
            "institutional_precedents": {
                "decision_lookup": {
                    "record_refs": ["inst_policy_a", "inst_tool_a"],
                    "policy_precedent_refs": ["inst_policy_a"],
                    "tool_reliability_refs": ["inst_tool_a"],
                    "notes": ["decision_lookup has prior governed history."],
                }
            }
        },
        verification_refs=["inst_policy_a", "inst_tool_a"],
    )

    artifacts = build_task_graph_artifacts(
        graph,
        step_results=[{"step_id": "s1", "status": "completed"}],
    )

    assert any(
        check.name == "institutional_precedent_review" and check.status == "fail"
        for check in artifacts.verification_result.checks
    )
    assert artifacts.verification_result.status == "fail"
    assert "inst_policy_a" in artifacts.run_graph.verification_refs
    assert "inst_tool_a" in artifacts.run_graph.verification_refs
    assert any(
        issue.affected_claims == ["decision_lookup"] for issue in artifacts.challenge_report.issues
    )
    assert any("governed history" in item for item in artifacts.task_plan.uncertainty)


def test_build_task_graph_artifacts_escalates_policy_gate_review(test_env) -> None:
    _ = test_env
    graph = TaskGraph(
        task_graph_id="tg_inst_policy_gate_1",
        goal="Require approval before write",
        steps=[TaskStep(step_id="s1", title="Guarded write", tool_requirements=["tool.guard"])],
        status="blocked",
    )

    artifacts = build_task_graph_artifacts(
        graph,
        decision_log=[
            {
                "decision_id": "s1.approval",
                "result": "escalate",
                "tool_id": "tool.guard",
                "approval_gate": "user_confirmation",
                "reason": "Approval required before external mutation",
            }
        ],
        step_results=[{"step_id": "s1", "status": "blocked"}],
    )

    assert any(
        check.name == "policy_gate_review" and check.status == "conditional"
        for check in artifacts.verification_result.checks
    )
    assert artifacts.verification_result.status == "conditional_pass"
    assert artifacts.run_graph.reconciliation_status == "pending"
    assert any(
        issue.affected_claims == ["s1.approval"] for issue in artifacts.challenge_report.issues
    )


def test_build_task_graph_artifacts_fails_denied_policy_gate_review(test_env) -> None:
    _ = test_env
    graph = TaskGraph(
        task_graph_id="tg_inst_policy_gate_2",
        goal="Deny guarded mutation",
        steps=[TaskStep(step_id="s1", title="Denied write", tool_requirements=["tool.guard"])],
        status="failed",
    )

    artifacts = build_task_graph_artifacts(
        graph,
        decision_log=[
            {
                "decision_id": "s1.execute",
                "result": "deny",
                "tool_id": "tool.guard",
                "reason": "Compiled tool manifest denied tool.guard",
            }
        ],
        step_results=[{"step_id": "s1", "status": "failed"}],
    )

    assert any(
        check.name == "policy_gate_review" and check.status == "fail"
        for check in artifacts.verification_result.checks
    )
    assert artifacts.verification_result.status == "fail"
    assert artifacts.run_graph.reconciliation_status == "escalated"
    assert any(
        issue.affected_claims == ["s1.execute"] for issue in artifacts.challenge_report.issues
    )


def test_apply_protocol_controls_flags_separation_of_powers_overlap(test_env) -> None:
    _ = test_env
    graph = TaskGraph(
        task_graph_id="tg_inst_protocol_3",
        goal="Separation of powers enforcement",
        steps=[TaskStep(step_id="s1", title="Summarize answer")],
        status="completed",
    )

    artifacts = build_task_graph_artifacts(
        graph,
        step_results=[{"step_id": "s1", "status": "completed"}],
    )
    artifacts.task_plan.owner_role = AgentRole.MEMORY_STEWARD

    controlled = apply_protocol_controls(artifacts)

    assert controlled.verification_result.status == "conditional_pass"
    assert any(
        check.name == "role_protocol_compliance" and check.status == "fail"
        for check in controlled.verification_result.checks
    )
    assert any(
        "separation_of_powers" in issue.description for issue in controlled.challenge_report.issues
    )
    assert controlled.run_graph.reconciliation_status == "escalated"


def test_build_agentic_artifacts_promotes_recursive_budget_denials_to_institutional_artifacts(
    test_env,
) -> None:
    _ = test_env
    record = AgenticRunRecord(
        goal="Delegate bounded recursive work",
        plan=Plan(
            plan_id="plan_recursive_budget_1",
            goal="Delegate bounded recursive work",
            steps=[
                PlanStep(
                    step_id="spawn_1",
                    description="Spawn recursive research helper",
                    tool_id="spawn_subagent",
                )
            ],
        ),
        artifacts=[
            StepArtifact(
                step_id="spawn_1",
                ok=False,
                error="Delegation budget exhausted for recursive child runs",
            )
        ],
        critique=Critique(plan_id="plan_recursive_budget_1", passed=True),
        final_answer="Partial result",
    )
    ctx = RunContext.create(
        agent_name="agentic",
        metadata={"institutional_reasoning_mode": "recursive"},
    )

    artifacts = build_agentic_artifacts(record, ctx)

    assert any(
        issue.type == "policy_risk" and "delegation budget exhausted" in issue.description.lower()
        for issue in artifacts.challenge_report.issues
    )
    assert any(
        decision.status == "deny" and "budget_guard:delegation" in decision.constraints
        for decision in artifacts.policy_decisions
    )
    assert any(
        check.name == "recursive_delegation_budget" and check.status == "fail"
        for check in artifacts.verification_result.checks
    )
    assert artifacts.verification_result.status == "fail"
    assert artifacts.run_graph.reconciliation_status == "escalated"
    assert any(
        node.node_id == "step:spawn_1" and node.status == "blocked"
        for node in artifacts.run_graph.nodes
    )


def test_build_agentic_artifacts_promotes_protocol_execution_denials_to_institutional_artifacts(
    test_env,
) -> None:
    _ = test_env
    record = AgenticRunRecord(
        goal="Deny invalid execution role",
        plan=Plan(
            plan_id="plan_protocol_denial_1",
            goal="Deny invalid execution role",
            steps=[
                PlanStep(
                    step_id="exec_1",
                    description="Execute a planner-owned tool step",
                    tool_id="tool.a",
                    owner_role=AgentRole.PLANNER,
                )
            ],
        ),
        artifacts=[
            StepArtifact(
                step_id="exec_1",
                ok=False,
                error="institutional protocol denied execution: role=planner lacks decision_right=execute",  # noqa: E501
                owner_role=AgentRole.PLANNER,
            )
        ],
        critique=Critique(plan_id="plan_protocol_denial_1", passed=True),
        final_answer="No result",
    )
    ctx = RunContext.create(
        agent_name="agentic",
        metadata={"institutional_reasoning_mode": "deliberative"},
    )

    artifacts = build_agentic_artifacts(record, ctx)

    assert any(
        issue.type == "policy_risk" and "protocol denied execution" in issue.description.lower()
        for issue in artifacts.challenge_report.issues
    )
    assert any(
        decision.status == "deny" and "protocol_guard:protocol_execution" in decision.constraints
        for decision in artifacts.policy_decisions
    )
    assert any(
        check.name == "governed_execution" and check.status == "fail"
        for check in artifacts.verification_result.checks
    )
    assert artifacts.verification_result.status == "fail"
    assert artifacts.run_graph.reconciliation_status == "escalated"
    assert any(
        node.node_id == "step:exec_1" and node.status == "blocked"
        for node in artifacts.run_graph.nodes
    )


def test_build_agentic_artifacts_reviews_institutional_precedents(test_env) -> None:
    _ = test_env
    record = AgenticRunRecord(
        goal="Verify agentic precedent review",
        plan=Plan(
            plan_id="plan_precedent_review_1",
            goal="Verify agentic precedent review",
            steps=[
                PlanStep(
                    step_id="s1",
                    description="Execute tool with prior history",
                    tool_id="tool.ok",
                )
            ],
            verification_refs=["inst_tool_b"],
        ),
        artifacts=[StepArtifact(step_id="s1", ok=True, tool_result={"ok": True})],
        critique=Critique(plan_id="plan_precedent_review_1", passed=True),
        final_answer="Done",
    )
    ctx = RunContext.create(
        agent_name="agentic",
        metadata={
            "institutional_reasoning_mode": "deliberative",
            "institutional_planning_precedents": {
                "tool.ok": {
                    "record_refs": ["inst_tool_b"],
                    "policy_precedent_refs": [],
                    "tool_reliability_refs": ["inst_tool_b"],
                    "notes": ["tool.ok has prior blocked institutional history."],
                }
            },
        },
    )

    artifacts = build_agentic_artifacts(record, ctx)

    assert any(
        check.name == "institutional_precedent_review" and check.status == "conditional"
        for check in artifacts.verification_result.checks
    )
    assert artifacts.verification_result.status == "conditional_pass"
    assert "inst_tool_b" in artifacts.run_graph.verification_refs
    assert any(issue.affected_claims == ["tool.ok"] for issue in artifacts.challenge_report.issues)
    assert any("blocked institutional history" in item for item in artifacts.task_plan.uncertainty)
