"""Runtime bridge behavior for ActionGateway invoke_with_context."""

from __future__ import annotations

from dataclasses import dataclass, field

from brain.config import get_settings
from brain.kernel import RunContext
from brain.orchestrator import OrchestratorRuntime
from brain.runtime import ToolResult
from brain.state import EventLog, run_migrations
from brain.tasks import TaskPlanner


class _StubRegistry:
    def get_contract(self, capability: str):
        _ = capability
        return None


@dataclass
class _ContextGateway:
    registry: _StubRegistry
    calls: list[RunContext] = field(default_factory=list)

    def invoke_with_context(
        self,
        capability: str,
        args: dict,
        *,
        run_context: RunContext,
        confirm_write: bool = False,
    ) -> ToolResult:
        _ = (args, confirm_write)
        self.calls.append(run_context)
        return ToolResult(
            tool_name=capability,
            status="ok",
            output={"status": "ok", "capability": capability},
        )

    def invoke(
        self,
        capability: str,
        args: dict,
        session_id: str | None = None,
        confirm_write: bool = False,
    ):
        _ = (capability, args, session_id, confirm_write)
        raise AssertionError(
            "OrchestratorRuntime should prefer invoke_with_context when available."
        )


def test_runtime_prefers_gateway_invoke_with_context(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)

    planner = TaskPlanner(settings.paths.db_path)
    graph = planner.plan("Prepare release checklist")
    gateway = _ContextGateway(registry=_StubRegistry())
    runtime = OrchestratorRuntime(
        planner=planner,
        gateway=gateway,
        event_log=EventLog(settings.paths.db_path),
    )

    result = runtime.run(graph.task_graph_id, session_id=graph.task_graph_id)
    assert result.status == "completed"
    assert gateway.calls
    assert any(ctx.trace_id for ctx in gateway.calls)
