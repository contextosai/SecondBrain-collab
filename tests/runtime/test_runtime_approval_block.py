"""Runtime behavior when approval gates pause a step."""

from __future__ import annotations

from dataclasses import dataclass

from brain.config import get_settings
from brain.institutional import InstitutionalMemoryRecord, InstitutionalMemoryStore
from brain.obs import DecisionTraceStore
from brain.orchestrator import OrchestratorRuntime
from brain.state import EventLog, run_migrations
from brain.tasks import TaskPlanner
from brain.tasks.model import TaskGraph, TaskStep


class _StubRegistry:
    def get_contract(self, capability: str):
        _ = capability
        return None


@dataclass
class _StubGateway:
    registry: _StubRegistry

    def invoke(
        self,
        capability: str,
        args: dict,
        session_id: str | None = None,
        confirm_write: bool = False,
    ):
        _ = (capability, args, session_id, confirm_write)
        return {
            "status": "paused",
            "reason": "approval_required",
            "approval_gate": "GATE_MANUAL",
            "handoff": {"queue": "human_review", "sla_minutes": 30},
        }


@dataclass
class _CountingGateway:
    registry: _StubRegistry
    calls: int = 0

    def invoke(
        self,
        capability: str,
        args: dict,
        session_id: str | None = None,
        confirm_write: bool = False,
    ):
        _ = (capability, args, session_id, confirm_write)
        self.calls += 1
        return {"status": "ok"}


def test_runtime_blocks_on_approval_gate(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)

    planner = TaskPlanner(settings.paths.db_path)
    graph = planner.plan("Prepare release checklist")

    runtime = OrchestratorRuntime(
        planner=planner,
        gateway=_StubGateway(registry=_StubRegistry()),
        event_log=EventLog(settings.paths.db_path),
        trace_store=DecisionTraceStore(settings.paths.db_path),
    )

    result = runtime.run(graph.task_graph_id, session_id=graph.task_graph_id)
    assert result.status == "blocked"

    traces = DecisionTraceStore(settings.paths.db_path).list(
        limit=5, task_graph_id=graph.task_graph_id
    )
    assert traces
    assert traces[0]["status"] == "blocked"


def test_runtime_denies_step_execution_when_role_lacks_execute_right(test_env) -> None:
    _ = test_env
    gateway = _CountingGateway(registry=_StubRegistry())
    runtime = OrchestratorRuntime(
        planner=None,  # type: ignore[arg-type]
        gateway=gateway,
        event_log=EventLog(get_settings().paths.db_path),
        trace_store=None,
    )
    graph = TaskGraph(
        task_graph_id="tg_protocol_exec_1",
        goal="Guard execution by role protocol",
        steps=[],
    )
    step = TaskStep(
        step_id="s1",
        title="Mutating ingest step",
        tool_requirements=["ingest"],
        owner_role="planner",
        decision_right="propose",
        write_action=True,
    )

    capability, result = runtime._execute_step(
        graph,
        step,
        yes=False,
        session_id="sess_protocol_exec_1",
        cache=None,
    )

    assert capability == "ingest"
    assert result["error_code"] == "INSTITUTIONAL_PROTOCOL_EXECUTION_DENIED"
    assert "lacks decision_right=execute" in result["error"]
    assert "may not execute side effects" in result["error"]
    assert gateway.calls == 0


def test_runtime_blocks_write_step_on_institutional_precedent_history(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    InstitutionalMemoryStore(settings.paths.db_path).put(
        InstitutionalMemoryRecord(
            statement="ingest previously blocked under institutional review.",
            provenance=["trace_seed_ingest_1", "task_seed_ingest_1", "step:s1", "ingest"],
            confidence=0.7,
            accepted_by=["memory_steward"],
            protocol_id="constitutional_society_v1",
            metadata={
                "kind": "tool_reliability",
                "tool_id": "ingest",
                "outcome": "blocked",
            },
        ),
        source_trace_id="trace_seed_ingest_1",
        source_run_id="run_seed_ingest_1",
    )
    gateway = _CountingGateway(registry=_StubRegistry())
    runtime = OrchestratorRuntime(
        planner=None,  # type: ignore[arg-type]
        gateway=gateway,
        event_log=EventLog(settings.paths.db_path),
        trace_store=None,
    )
    graph = TaskGraph(
        task_graph_id="tg_precedent_gate_1", goal="Guard write by precedent", steps=[]
    )
    step = TaskStep(
        step_id="s1",
        title="Ingest step",
        tool_requirements=["ingest"],
        write_action=True,
    )

    capability, result = runtime._execute_step(
        graph,
        step,
        yes=False,
        session_id="sess_precedent_gate_1",
        cache=None,
    )

    assert capability == "ingest"
    assert result["status"] == "paused"
    assert result["reason"] == "approval_required"
    assert result["approval_gate"] == "GATE_INSTITUTIONAL_PRECEDENT"
    assert result["precedent_refs"]
    assert gateway.calls == 0


def test_runtime_allows_write_step_after_explicit_confirmation_despite_precedent(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    InstitutionalMemoryStore(settings.paths.db_path).put(
        InstitutionalMemoryRecord(
            statement="ingest previously blocked under institutional review.",
            provenance=["trace_seed_ingest_2", "task_seed_ingest_2", "step:s1", "ingest"],
            confidence=0.7,
            accepted_by=["memory_steward"],
            protocol_id="constitutional_society_v1",
            metadata={
                "kind": "tool_reliability",
                "tool_id": "ingest",
                "outcome": "blocked",
            },
        ),
        source_trace_id="trace_seed_ingest_2",
        source_run_id="run_seed_ingest_2",
    )
    gateway = _CountingGateway(registry=_StubRegistry())
    runtime = OrchestratorRuntime(
        planner=None,  # type: ignore[arg-type]
        gateway=gateway,
        event_log=EventLog(settings.paths.db_path),
        trace_store=None,
    )
    graph = TaskGraph(task_graph_id="tg_precedent_gate_2", goal="Allow confirmed write", steps=[])
    step = TaskStep(
        step_id="s1",
        title="Ingest step",
        tool_requirements=["ingest"],
        write_action=True,
    )

    capability, result = runtime._execute_step(
        graph,
        step,
        yes=True,
        session_id="sess_precedent_gate_2",
        cache=None,
    )

    assert capability == "ingest"
    assert result == {"status": "ok"}
    assert gateway.calls == 1
