"""File-backed AgentRunTrace persistence."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from brain.agent_harness.contracts import (
    AgentRunTrace,
    AgentRunTraceEvent,
    Checkpoint,
    ContextBudget,
    PermissionDecision,
    TaskRun,
    VerificationPlan,
    VerificationResultBridge,
)
from brain.config import get_state_dir
from brain.utils.atomic_write import atomic_write_json


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class AgentRunTraceStore:
    """Persist portable agent-run traces as JSON documents under state dir."""

    def __init__(self, state_dir: Path | str | None = None) -> None:
        self.state_dir = Path(state_dir or get_state_dir()).expanduser().resolve()
        self.storage_root = self.state_dir / "agent_harness" / "run_traces"

    def put(self, trace: AgentRunTrace) -> AgentRunTrace:
        """Create or replace a trace JSON file and return the stored trace."""

        trace = trace.model_copy(update={"updated_at": _utc_now()})
        if trace.task_run is not None and trace.task_run.trace_id != trace.trace_id:
            trace.task_run.trace_id = trace.trace_id
        self.storage_root.mkdir(parents=True, exist_ok=True)
        atomic_write_json(
            self._trace_path(trace.trace_id),
            trace.model_dump(mode="json"),
            sort_keys=True,
        )
        return trace

    def create(
        self,
        *,
        task_run: TaskRun,
        events: Iterable[AgentRunTraceEvent] | None = None,
        context_budget: ContextBudget | None = None,
        permission_decisions: Iterable[PermissionDecision] | None = None,
        checkpoints: Iterable[Checkpoint] | None = None,
        verification_plan: VerificationPlan | None = None,
        verification_result: VerificationResultBridge | None = None,
        metadata: dict[str, object] | None = None,
    ) -> AgentRunTrace:
        """Build and persist an ``AgentRunTrace`` around a task-run envelope."""

        trace = AgentRunTrace(
            run_id=task_run.run_id,
            session_id=task_run.session_id,
            task_run=task_run,
            context_budget=context_budget or task_run.context_budget,
            permission_decisions=list(permission_decisions or task_run.permission_decisions),
            checkpoints=list(checkpoints or task_run.checkpoints),
            verification_plan=verification_plan or task_run.verification_plan,
            verification_result=verification_result or task_run.verification_result,
            events=list(events or []),
            metadata=dict(metadata or {}),
        )
        trace.task_run.trace_id = trace.trace_id
        for event in trace.events:
            event.run_id = event.run_id or trace.run_id
            event.session_id = event.session_id or trace.session_id
        return self.put(trace)

    def get(self, trace_id: str) -> AgentRunTrace:
        path = self._trace_path(trace_id)
        if not path.is_file():
            raise FileNotFoundError(f"Agent run trace not found: {trace_id}")
        return AgentRunTrace.model_validate_json(path.read_text(encoding="utf-8"))

    def list(self, *, limit: int | None = None) -> list[AgentRunTrace]:
        if not self.storage_root.exists():
            return []
        traces = [
            AgentRunTrace.model_validate_json(path.read_text(encoding="utf-8"))
            for path in self.storage_root.glob("*.json")
        ]
        traces.sort(key=lambda item: item.updated_at, reverse=True)
        return traces[: max(0, int(limit))] if limit is not None else traces

    def _trace_path(self, trace_id: str) -> Path:
        cleaned = str(trace_id).strip()
        if not cleaned:
            raise ValueError("trace_id is required")
        return self.storage_root / f"{cleaned}.json"
