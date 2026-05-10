"""Runtime enforcement tests for compiled tool manifests."""

from __future__ import annotations

from dataclasses import dataclass

from brain.config import get_settings
from brain.obs import DecisionTraceStore
from brain.orchestrator import OrchestratorRuntime
from brain.state import EventLog, run_migrations
from brain.tasks import TaskPlanner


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
        _ = (args, session_id, confirm_write)
        return {"status": "ok", "capability": capability}


def test_runtime_fails_when_compiled_manifest_denies_required_capability(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)

    planner = TaskPlanner(settings.paths.db_path)
    graph = planner.plan("Prepare weekly team agenda")

    runtime = OrchestratorRuntime(
        planner=planner,
        gateway=_StubGateway(registry=_StubRegistry()),
        event_log=EventLog(settings.paths.db_path),
        trace_store=DecisionTraceStore(settings.paths.db_path),
    )

    compiled_envelope = {
        "manifests": {
            "policy_manifest": [{"bundle_id": "active_set", "rule_ids": ["R_LIMIT_TO_SEARCH"]}],
            "tool_manifest": [{"adapter_id": "local", "capabilities": ["vault_search"]}],
            "evidence_manifest": [],
        }
    }

    result = runtime.run(
        graph.task_graph_id,
        session_id=graph.task_graph_id,
        compiled_envelope=compiled_envelope,
    )
    assert result.status == "failed"

    step_by_id = {step.step_id: step for step in result.steps}
    assert step_by_id["s1"].status == "completed"
    assert step_by_id["s2"].status == "failed"
    assert step_by_id["s2"].output is not None
    assert step_by_id["s2"].output.get("error_code") == "COMPILED_TOOL_DENIED"

    traces = DecisionTraceStore(settings.paths.db_path).list(
        limit=5, task_graph_id=graph.task_graph_id
    )
    assert traces
    trace = DecisionTraceStore(settings.paths.db_path).get(traces[0]["trace_id"])
    assert trace is not None
    assert trace.get("metadata", {}).get("compiled_controls_used") is True
