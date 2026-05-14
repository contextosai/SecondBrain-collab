"""Decision trace storage and replay tests."""

from __future__ import annotations

from brain.config import get_settings
from brain.obs import DecisionTraceStore
from brain.state import run_migrations


def test_decision_trace_store_roundtrip(test_env) -> None:
    _ = test_env
    settings = get_settings()
    run_migrations(settings.paths.db_path)

    store = DecisionTraceStore(settings.paths.db_path)
    trace_id = store.record(
        request_id="req_1",
        task_graph_id="tg_1",
        goal="Prepare sprint agenda",
        status="completed",
        started_at="2026-02-09T10:00:00+00:00",
        ended_at="2026-02-09T10:00:01+00:00",
        latency_ms=1000,
        session_id="sess_1",
        correlation_id="corr_1",
        policy_manifest=[{"bundle_id": "active_set", "rule_ids": ["R1"]}],
        tool_manifest=[{"adapter_id": "local", "capabilities": ["vault_search"]}],
        decision_log=[{"decision_id": "s1.execute", "result": "allow"}],
        tool_calls=[{"tool_id": "vault_search", "status": "success"}],
        step_results=[{"step_id": "s1", "status": "completed"}],
        metadata={"write_confirmed": False},
    )

    stored = store.get(trace_id)
    assert stored is not None
    assert stored["task_graph_id"] == "tg_1"
    assert stored["status"] == "completed"
    assert stored["decision_log"][0]["decision_id"] == "s1.execute"

    replay = store.replay(trace_id)
    assert replay is not None
    assert replay["trace_id"] == trace_id
    assert replay["goal"] == "Prepare sprint agenda"
    assert replay["plan"] == ["s1"]
    assert replay["manifests"]["policy_manifest"][0]["bundle_id"] == "active_set"
