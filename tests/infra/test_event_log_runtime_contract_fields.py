"""Event log contract trace-field behavior."""

from __future__ import annotations

import json
import sqlite3

from brain.db.topology import StateDatabase, resolve_db_path
from brain.state import EventLog


def test_event_log_persists_trace_and_metadata_for_event_and_tool_call(test_env) -> None:
    db_path = test_env["state"] / "events.db"
    runtime_db_path = resolve_db_path(db_path, StateDatabase.RUNTIME)
    event_log = EventLog(db_path)

    event_log.log_event(
        event_type="runtime.test",
        actor="agent",
        session_id="sess_evt_1",
        inputs={"x": 1},
        outputs={"ok": True},
        status="completed",
        trace_id="trace_evt_1",
        metadata={"source": "test"},
    )
    event_log.log_tool_call(
        session_id="sess_evt_1",
        tool_name="local_search",
        tool_args_json='{"query":"hello"}',
        tool_result_json='{"ok":true}',
        status="ok",
        latency_ms=3,
        trace_id="trace_evt_1:tool_1",
        metadata={"risk_tags": []},
    )

    with sqlite3.connect(runtime_db_path) as conn:
        event_row = conn.execute(
            """
            SELECT trace_id, metadata_json
            FROM events
            WHERE event_type = 'runtime.test'
            ORDER BY ts DESC
            LIMIT 1
            """
        ).fetchone()
        tool_row = conn.execute(
            """
            SELECT trace_id, metadata_json
            FROM tool_calls
            WHERE session_id = 'sess_evt_1'
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()

    assert event_row is not None
    assert str(event_row[0]) == "trace_evt_1"
    event_metadata = json.loads(str(event_row[1] or "{}"))
    assert event_metadata.get("source") == "test"

    assert tool_row is not None
    assert str(tool_row[0]) == "trace_evt_1:tool_1"
    tool_metadata = json.loads(str(tool_row[1] or "{}"))
    assert isinstance(tool_metadata.get("risk_tags"), list)
