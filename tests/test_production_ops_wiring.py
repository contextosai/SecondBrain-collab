"""Production-ops wiring: tool calls + vector search + EventLog trace_id.

Three call sites that bridge between Memory API code and the observability
helpers in ``brain/serve/metrics.py`` and ``brain/serve/logging_setup.py``:

  1. ``ToolExecutor._emit`` → ``record_tool_call(tool_id, status)``
  2. ``HybridRetriever.vector_search`` → ``record_vector_search(backend, latency)``
  3. ``EventLog.log_event`` → reads ``current_trace_id()`` when caller omits it

Each test exercises the wire-through end-to-end so the helpers don't
become dead code.
"""

from __future__ import annotations

from unittest.mock import MagicMock


# ── 1. ToolExecutor → record_tool_call ─────────────────────────────────────


def test_executor_emits_tool_call_metric_on_success(monkeypatch):
    captured: list[tuple[str, str]] = []

    def fake_record(tool_id: str, status: str) -> None:
        captured.append((tool_id, status))

    monkeypatch.setattr("brain.serve.metrics.record_tool_call", fake_record, raising=False)

    from brain.kernel import (
        RunBudget,
        RunContext,
        SafetyClass,
        ToolExecutor,
        ToolPolicy,
        ToolRegistry,
        ToolSpec,
    )

    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            tool_id="metric.test.echo",
            name="metric.test.echo",
            description="echo for the metric wiring test",
            safety=SafetyClass.READ_ONLY,
        ),
        lambda value: {"echoed": value},
    )
    executor = ToolExecutor(registry, ToolPolicy.normal())
    ctx = RunContext.create(session_id="metric-test", budget=RunBudget(max_tool_calls=5))

    result = executor.execute(ctx, "metric.test.echo", {"value": "hello"})

    assert result.success is True
    assert ("metric.test.echo", "success") in captured


def test_executor_emits_rejected_status_on_unknown_tool(monkeypatch):
    captured: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "brain.serve.metrics.record_tool_call",
        lambda *a, **kw: captured.append(a),
        raising=False,
    )

    from brain.kernel import (
        RunBudget,
        RunContext,
        ToolExecutor,
        ToolPolicy,
        ToolRegistry,
    )

    registry = ToolRegistry()
    executor = ToolExecutor(registry, ToolPolicy.normal())
    ctx = RunContext.create(session_id="rej-test", budget=RunBudget(max_tool_calls=5))

    result = executor.execute(ctx, "metric.test.does_not_exist", {})
    assert result.success is False
    assert any(args[0] == "metric.test.does_not_exist" for args in captured)
    assert any(args[1] == "rejected" for args in captured)


# ── 2. HybridRetriever.vector_search → record_vector_search ────────────────


def test_vector_search_records_latency_metric(monkeypatch):
    captured: list[tuple[str, float]] = []
    monkeypatch.setattr(
        "brain.serve.metrics.record_vector_search",
        lambda backend, seconds: captured.append((backend, seconds)),
        raising=False,
    )

    from brain.retrieve.hybrid import HybridRetriever

    vs = MagicMock()
    vs.search.return_value = [
        {
            "id": "/v/x.md#abc",
            "content": "x",
            "metadata": {
                "source_path": "/v/x.md",
                "anchor": "a",
                "heading": "A",
                "chunk_hash": "abc",
            },
            "distance": 0.1,
            "score": 0.9,
        }
    ]
    retriever = HybridRetriever(vector_store=vs, vault_path=None, enable_reranker_by_default=False)

    retriever.vector_search("query", top_k=1)

    assert len(captured) == 1
    backend_label, seconds = captured[0]
    assert isinstance(backend_label, str) and backend_label
    assert isinstance(seconds, float)
    assert seconds >= 0


# ── 3. EventLog.log_event → trace_id from ContextVar ────────────────────────


def test_event_log_reads_trace_id_from_context_var_when_caller_omits_it(tmp_path):
    """A caller deep in the Memory API call tree calls ``log_event``
    without an explicit trace_id. The middleware-set ContextVar should
    flow through automatically."""
    from brain.serve.logging_setup import (
        reset_trace_id,
        set_trace_id,
    )
    from brain.state.event_log import EventLog
    from brain.db.topology import StateDatabase, domain_migrations_dir
    from brain.db.migrator import Migrator

    db_path = tmp_path / "runtime.db"
    Migrator(db_path, migrations_dir=domain_migrations_dir(StateDatabase.RUNTIME)).migrate()
    log = EventLog(db_path)

    token = set_trace_id("traj_from_contextvar")
    try:
        event_id = log.log_event(
            event_type="test.production_wiring",
            actor="test",
            session_id="cv-test",
            # NOTE: no trace_id — should be picked up from ContextVar
        )
    finally:
        reset_trace_id(token)

    assert event_id

    # Read it back and assert trace_id flowed through.
    import sqlite3

    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT trace_id FROM events WHERE event_id = ?", (event_id,)).fetchone()
    assert row is not None
    assert row["trace_id"] == "traj_from_contextvar"


def test_event_log_explicit_trace_id_wins_over_context_var(tmp_path):
    """Explicit ``trace_id`` argument wins over the ContextVar — callers
    that want to attribute an event to a different request must be able to."""
    from brain.serve.logging_setup import reset_trace_id, set_trace_id
    from brain.state.event_log import EventLog
    from brain.db.topology import StateDatabase, domain_migrations_dir
    from brain.db.migrator import Migrator

    db_path = tmp_path / "runtime.db"
    Migrator(db_path, migrations_dir=domain_migrations_dir(StateDatabase.RUNTIME)).migrate()
    log = EventLog(db_path)

    token = set_trace_id("traj_ambient")
    try:
        event_id = log.log_event(
            event_type="test.production_wiring",
            actor="test",
            session_id="cv-test",
            trace_id="traj_explicit_override",
        )
    finally:
        reset_trace_id(token)

    import sqlite3

    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT trace_id FROM events WHERE event_id = ?", (event_id,)).fetchone()
    assert row["trace_id"] == "traj_explicit_override"


def test_event_log_outside_request_context_records_empty_trace_id(tmp_path):
    """When no trace_id is set anywhere (CLI / background task), the
    event still logs successfully with an empty trace_id rather than
    blowing up."""
    from brain.state.event_log import EventLog
    from brain.db.topology import StateDatabase, domain_migrations_dir
    from brain.db.migrator import Migrator

    db_path = tmp_path / "runtime.db"
    Migrator(db_path, migrations_dir=domain_migrations_dir(StateDatabase.RUNTIME)).migrate()
    log = EventLog(db_path)

    event_id = log.log_event(
        event_type="test.production_wiring",
        actor="test",
        session_id="no-context",
    )

    import sqlite3

    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT trace_id FROM events WHERE event_id = ?", (event_id,)).fetchone()
    # The column accepts NULL; either NULL or empty string is acceptable
    # — we just need NOT to have crashed.
    assert row is not None
    assert (row["trace_id"] is None) or (row["trace_id"] == "")
