"""Runtime institutional trace emission tests."""

from __future__ import annotations

from pathlib import Path

from brain.agent.agentic import AgenticRuntime
from brain.institutional import AgentRole, InstitutionalMemoryRecord, InstitutionalMemoryStore
from brain.kernel.run_context import RunContext
from brain.obs import DecisionTraceStore
from brain.orchestrator.runtime import OrchestratorRuntime
from brain.state import EventLog, run_migrations
from brain.tasks.model import (
    AgenticRunRecord,
    Critique,
    Plan,
    PlanStep,
    StepArtifact,
    TaskGraph,
    TaskStep,
)


def test_orchestrator_trace_persists_institutional_metadata(tmp_path: Path) -> None:
    db_path = tmp_path / "events.db"
    run_migrations(db_path)
    event_log = EventLog(db_path)
    trace_store = DecisionTraceStore(db_path)
    runtime = OrchestratorRuntime(
        planner=None,  # type: ignore[arg-type]
        gateway=None,  # type: ignore[arg-type]
        event_log=event_log,
        trace_store=trace_store,
    )
    graph = TaskGraph(
        task_graph_id="tg_runtime_inst_1",
        goal="Run governed trace",
        steps=[TaskStep(step_id="s1", title="Inspect")],
        status="completed",
    )

    runtime._record_trace(
        graph=graph,
        session_id="sess_runtime_inst",
        started_at="2026-03-29T10:00:00+00:00",
        run_start=0.0,
        status="completed",
        policy_manifest=[],
        tool_manifest=[],
        evidence_manifest=[],
        decision_log=[],
        tool_calls=[],
        step_results=[{"step_id": "s1", "status": "completed"}],
        error=None,
        yes=False,
        compiled_controls_used=False,
        resume_from_existing=False,
        resume_from_step=None,
        force_step=None,
    )

    rows = trace_store.list(limit=1, task_graph_id="tg_runtime_inst_1")
    assert rows
    payload = trace_store.get(rows[0]["trace_id"])
    assert payload is not None
    assert payload["institutional"]["task_plan"]["task_id"] == "tg_runtime_inst_1"
    assert payload["institutional"]["run_graph"]["nodes"][0]["owner_role"] == "orchestrator"


def test_orchestrator_trace_persists_institutional_precedents(tmp_path: Path) -> None:
    db_path = tmp_path / "events.db"
    run_migrations(db_path)
    event_log = EventLog(db_path)
    trace_store = DecisionTraceStore(db_path)
    institutional_store = InstitutionalMemoryStore(db_path)
    runtime = OrchestratorRuntime(
        planner=None,  # type: ignore[arg-type]
        gateway=None,  # type: ignore[arg-type]
        event_log=event_log,
        trace_store=trace_store,
    )
    graph = TaskGraph(
        task_graph_id="tg_runtime_inst_2",
        goal="Persist orchestrator precedents",
        steps=[TaskStep(step_id="s1", title="Guarded execution", tool_requirements=["tool.guard"])],
        status="blocked",
    )

    runtime._record_trace(
        graph=graph,
        session_id="sess_runtime_precedents",
        started_at="2026-03-29T10:05:00+00:00",
        run_start=0.0,
        status="blocked",
        policy_manifest=[],
        tool_manifest=[],
        evidence_manifest=[],
        decision_log=[
            {
                "decision_id": "s1.execute",
                "result": "escalate",
                "tool_id": "tool.guard",
                "approval_gate": "user_confirmation",
                "reason": "Approval required before external mutation",
            }
        ],
        tool_calls=[],
        step_results=[{"step_id": "s1", "status": "blocked"}],
        error={"code": "approval_required"},
        yes=False,
        compiled_controls_used=False,
        resume_from_existing=False,
        resume_from_step=None,
        force_step=None,
    )

    rows = trace_store.list(limit=1, task_graph_id="tg_runtime_inst_2")
    assert rows
    records = institutional_store.list(source_trace_id=rows[0]["trace_id"], limit=10)
    assert len(records) == 3
    assert {record.metadata["kind"] for record in records} == {
        "policy_precedent",
        "tool_reliability",
        "verification_outcome",
    }
    policy_record = next(
        record for record in records if record.metadata["kind"] == "policy_precedent"
    )
    tool_record = next(
        record for record in records if record.metadata["kind"] == "tool_reliability"
    )
    verification_record = next(
        record for record in records if record.metadata["kind"] == "verification_outcome"
    )
    assert policy_record.metadata["decision_status"] == "require_approval"
    assert policy_record.metadata["action"] == "s1.execute"
    assert tool_record.metadata["tool_id"] == "tool.guard"
    assert tool_record.metadata["outcome"] == "blocked"
    assert verification_record.metadata["verification_status"] == "conditional_pass"
    assert verification_record.challenged_by == ["s1"]


def test_orchestrator_trace_enriches_decision_log_with_prior_precedents(tmp_path: Path) -> None:
    db_path = tmp_path / "events.db"
    run_migrations(db_path)
    event_log = EventLog(db_path)
    trace_store = DecisionTraceStore(db_path)
    institutional_store = InstitutionalMemoryStore(db_path)
    seeded = institutional_store.put(
        InstitutionalMemoryRecord(
            statement="Approval precedent for guarded execution.",
            provenance=["trace_seed_1", "tg_runtime_inst_3", "s1.execute"],
            confidence=0.9,
            accepted_by=["policy_guard"],
            protocol_id="constitutional_society_v1",
            metadata={
                "kind": "policy_precedent",
                "action": "s1.execute",
                "decision_status": "require_approval",
                "tool_id": "tool.guard",
                "constraints": ["tool:tool.guard", "approval_gate:user_confirmation"],
            },
        ),
        source_trace_id="trace_seed_1",
        source_run_id="run_seed_1",
    )
    runtime = OrchestratorRuntime(
        planner=None,  # type: ignore[arg-type]
        gateway=None,  # type: ignore[arg-type]
        event_log=event_log,
        trace_store=trace_store,
    )
    graph = TaskGraph(
        task_graph_id="tg_runtime_inst_3",
        goal="Reuse guarded execution precedent",
        steps=[TaskStep(step_id="s1", title="Guarded execution")],
        status="blocked",
    )

    runtime._record_trace(
        graph=graph,
        session_id="sess_runtime_lookup",
        started_at="2026-03-29T10:10:00+00:00",
        run_start=0.0,
        status="blocked",
        policy_manifest=[],
        tool_manifest=[],
        evidence_manifest=[],
        decision_log=[
            {
                "decision_id": "s1.execute",
                "result": "escalate",
                "tool_id": "tool.guard",
                "approval_gate": "user_confirmation",
                "reason": "Approval required before external mutation",
            }
        ],
        tool_calls=[],
        step_results=[{"step_id": "s1", "status": "blocked"}],
        error={"code": "approval_required"},
        yes=False,
        compiled_controls_used=False,
        resume_from_existing=False,
        resume_from_step=None,
        force_step=None,
    )

    rows = trace_store.list(limit=1, task_graph_id="tg_runtime_inst_3")
    assert rows
    payload = trace_store.get(rows[0]["trace_id"])
    assert payload is not None
    assert payload["decision_log"][0]["precedent_refs"] == [seeded.record_id]
    assert payload["institutional"]["policy_decisions"][0]["precedent_refs"] == [seeded.record_id]


def test_agentic_trace_persists_blocked_recursive_budget_status(tmp_path: Path) -> None:
    db_path = tmp_path / "events.db"
    run_migrations(db_path)
    event_log = EventLog(db_path)
    trace_store = DecisionTraceStore(db_path)
    runtime = AgenticRuntime(event_log=event_log)
    ctx = RunContext.create(
        agent_name="agentic",
        session_id="sess_agentic_inst",
        metadata={"institutional_reasoning_mode": "recursive"},
    )
    record = AgenticRunRecord(
        run_id="ag_runtime_inst_1",
        goal="Persist blocked recursive trace",
        plan=Plan(
            plan_id="plan_runtime_inst_1",
            goal="Persist blocked recursive trace",
            steps=[
                PlanStep(
                    step_id="spawn_1",
                    description="Spawn bounded recursive helper",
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
        critique=Critique(plan_id="plan_runtime_inst_1", passed=True),
        final_answer="Partial answer",
        wall_ms=75,
    )

    runtime._persist_trace(record, ctx)

    rows = trace_store.list(limit=1, task_graph_id="plan_runtime_inst_1")
    assert rows
    assert rows[0]["recursive_budget_block_count"] == 1
    assert rows[0]["has_recursive_budget_block"] is True
    payload = trace_store.get(rows[0]["trace_id"])
    assert payload is not None
    assert payload["status"] == "blocked"
    assert payload["decision_log"][1]["result"] == "deny"
    assert payload["decision_log"][1]["tool_id"] == "spawn_subagent"
    assert payload["tool_calls"][0]["status"] == "blocked"
    assert payload["step_results"][0]["status"] == "blocked"
    assert payload["error"]["blocked_steps"][0]["reason"] == "delegation_budget"

    recent_events = event_log.get_recent_events(limit=5, event_type="trace.persisted")
    assert recent_events
    outputs = recent_events[0]["outputs_json"]
    assert '"recursive_budget_block_count": 1' in outputs
    assert '"has_recursive_budget_block": true' in outputs


def test_agentic_trace_persists_institutional_precedents(tmp_path: Path) -> None:
    db_path = tmp_path / "events.db"
    run_migrations(db_path)
    event_log = EventLog(db_path)
    trace_store = DecisionTraceStore(db_path)
    institutional_store = InstitutionalMemoryStore(db_path)
    runtime = AgenticRuntime(event_log=event_log)
    ctx = RunContext.create(
        agent_name="agentic",
        session_id="sess_agentic_precedents",
        metadata={"institutional_reasoning_mode": "deliberative"},
    )
    record = AgenticRunRecord(
        run_id="ag_runtime_inst_3",
        goal="Persist institutional precedents",
        plan=Plan(
            plan_id="plan_runtime_inst_3",
            goal="Persist institutional precedents",
            steps=[
                PlanStep(
                    step_id="exec_1",
                    description="Execute planner-owned step",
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
        critique=Critique(plan_id="plan_runtime_inst_3", passed=True),
        final_answer="No answer",
        wall_ms=55,
    )

    runtime._persist_trace(record, ctx)

    rows = trace_store.list(limit=1, task_graph_id="plan_runtime_inst_3")
    assert rows
    records = institutional_store.list(source_trace_id=rows[0]["trace_id"], limit=10)
    assert len(records) == 3
    assert {record.metadata["kind"] for record in records} == {
        "policy_precedent",
        "tool_reliability",
        "verification_outcome",
    }
    policy_record = next(
        record for record in records if record.metadata["kind"] == "policy_precedent"
    )
    tool_record = next(
        record for record in records if record.metadata["kind"] == "tool_reliability"
    )
    verification_record = next(
        record for record in records if record.metadata["kind"] == "verification_outcome"
    )
    assert policy_record.metadata["decision_status"] == "deny"
    assert policy_record.metadata["action"] == "exec_1:tool.a"
    assert tool_record.metadata["tool_id"] == "tool.a"
    assert tool_record.metadata["outcome"] == "blocked"
    assert verification_record.metadata["verification_status"] == "fail"
    assert verification_record.challenged_by == ["exec_1"]


def test_agentic_trace_enriches_decision_log_with_prior_precedents(tmp_path: Path) -> None:
    db_path = tmp_path / "events.db"
    run_migrations(db_path)
    event_log = EventLog(db_path)
    trace_store = DecisionTraceStore(db_path)
    institutional_store = InstitutionalMemoryStore(db_path)
    seeded = institutional_store.put(
        InstitutionalMemoryRecord(
            statement="Deny precedent for planner-owned tool execution.",
            provenance=["trace_seed_2", "plan_runtime_inst_4", "exec_1:tool.a"],
            confidence=0.92,
            accepted_by=["policy_guard"],
            protocol_id="constitutional_society_v1",
            metadata={
                "kind": "policy_precedent",
                "action": "plan_runtime_inst_4.exec_1.protocol_guard",
                "decision_status": "deny",
                "tool_id": "tool.a",
                "constraints": ["tool:tool.a", "protocol_guard:protocol_execution"],
            },
        ),
        source_trace_id="trace_seed_2",
        source_run_id="run_seed_2",
    )
    runtime = AgenticRuntime(event_log=event_log)
    ctx = RunContext.create(
        agent_name="agentic",
        session_id="sess_agentic_lookup",
        metadata={"institutional_reasoning_mode": "deliberative"},
    )
    record = AgenticRunRecord(
        run_id="ag_runtime_inst_4",
        goal="Reuse denial precedent",
        plan=Plan(
            plan_id="plan_runtime_inst_4",
            goal="Reuse denial precedent",
            steps=[
                PlanStep(
                    step_id="exec_1",
                    description="Execute planner-owned step",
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
        critique=Critique(plan_id="plan_runtime_inst_4", passed=True),
        final_answer="No answer",
        wall_ms=58,
    )

    runtime._persist_trace(record, ctx)

    rows = trace_store.list(limit=1, task_graph_id="plan_runtime_inst_4")
    assert rows
    payload = trace_store.get(rows[0]["trace_id"])
    assert payload is not None
    assert payload["decision_log"][1]["precedent_refs"] == [seeded.record_id]
    assert payload["institutional"]["policy_decisions"][0]["precedent_refs"] == [seeded.record_id]


def test_agentic_trace_persists_protocol_execution_denial_as_blocked(tmp_path: Path) -> None:
    db_path = tmp_path / "events.db"
    run_migrations(db_path)
    event_log = EventLog(db_path)
    trace_store = DecisionTraceStore(db_path)
    runtime = AgenticRuntime(event_log=event_log)
    ctx = RunContext.create(
        agent_name="agentic",
        session_id="sess_agentic_protocol",
        metadata={"institutional_reasoning_mode": "deliberative"},
    )
    record = AgenticRunRecord(
        run_id="ag_runtime_inst_2",
        goal="Persist protocol-denied trace",
        plan=Plan(
            plan_id="plan_runtime_inst_2",
            goal="Persist protocol-denied trace",
            steps=[
                PlanStep(
                    step_id="exec_1",
                    description="Execute planner-owned step",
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
        critique=Critique(plan_id="plan_runtime_inst_2", passed=True),
        final_answer="No answer",
        wall_ms=50,
    )

    runtime._persist_trace(record, ctx)

    rows = trace_store.list(limit=1, task_graph_id="plan_runtime_inst_2")
    assert rows
    payload = trace_store.get(rows[0]["trace_id"])
    assert payload is not None
    assert payload["status"] == "blocked"
    assert payload["decision_log"][1]["result"] == "deny"
    assert payload["decision_log"][1]["tool_id"] == "tool.a"
    assert payload["tool_calls"][0]["status"] == "blocked"
    assert payload["step_results"][0]["status"] == "blocked"
    assert payload["error"]["blocked_steps"][0]["reason"] == "protocol_execution"
