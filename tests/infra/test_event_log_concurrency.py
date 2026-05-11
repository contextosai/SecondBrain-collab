"""Regression test for concurrent sub-agent event logging."""

from __future__ import annotations

from pathlib import Path

from brain.agent.harness import TurnResult
from brain.agent.subagent import SubAgentConfig, SubAgentRegistry, SubAgentStatus
from brain.db.topology import StateDatabase, resolve_db_path
from brain.state import EventLog
from brain.state.db import get_connection, reset_write_queue


class _LoggingHarness:
    """Simple harness that emits many event log writes per task."""

    def __init__(self, event_log: EventLog, events_per_task: int):
        self._event_log = event_log
        self._events_per_task = events_per_task

    def run_turn(
        self,
        session_id: str,
        history,
        user_message: str,
        top_k: int,
        web_mode: str,
        show_citations: bool,
    ) -> TurnResult:
        _ = (history, user_message, top_k, web_mode, show_citations)
        for idx in range(self._events_per_task):
            self._event_log.log_event(
                event_type="subagent.progress",
                actor="subagent",
                session_id=session_id,
                inputs={"step": idx},
                outputs={"ok": True},
            )
        return TurnResult(text="done")


def test_subagent_concurrent_logging_does_not_lock(temp_dir):
    db_path = Path(temp_dir) / "events.db"
    runtime_db_path = resolve_db_path(db_path, StateDatabase.RUNTIME)
    event_log = EventLog(db_path)

    task_count = 16
    events_per_task = 30
    registry = SubAgentRegistry(max_concurrent=task_count)

    try:

        def harness_factory(_config: SubAgentConfig) -> _LoggingHarness:
            return _LoggingHarness(event_log=event_log, events_per_task=events_per_task)

        handles = [
            registry.spawn(
                SubAgentConfig(
                    name=f"agent-{idx}",
                    task=f"task-{idx}",
                    lane="fast",
                ),
                harness_factory,
            )
            for idx in range(task_count)
        ]

        results = []
        for handle in handles:
            assert handle._lane_task is not None
            assert handle._lane_task.future is not None
            results.append(handle._lane_task.future.result(timeout=30))

        failures = [r for r in results if r.status == SubAgentStatus.FAILED]
        assert not failures, f"sub-agent failures: {[f.error for f in failures]}"
        assert not any("database is locked" in (r.error or "").lower() for r in results)

        with get_connection(runtime_db_path) as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM events WHERE event_type = 'subagent.progress'"
            ).fetchone()[0]
        assert count == task_count * events_per_task
    finally:
        registry.shutdown()
        reset_write_queue(runtime_db_path)
