from __future__ import annotations

from brain.autotune.benchmarks import BenchmarkManager
from brain.autotune.store import AutotuneStore
from brain.state import EventLog, run_migrations


def _store(temp_dir):
    db_path = temp_dir / "events.db"
    run_migrations(db_path)
    return AutotuneStore(db_path=db_path, artifacts_root=temp_dir / "artifacts")


def test_repl_ingest_preserves_provenance_and_dedupes(temp_dir) -> None:
    store = _store(temp_dir)
    event_log = EventLog(store.db_path)
    manager = BenchmarkManager(store, event_log=event_log)

    event_log.log_chat_session(
        "sess-1", provider="openai", model="test", web_mode="off", title="test"
    )
    user_id = event_log.log_chat_message(
        "sess-1", "user", "Can you summarize ingestion policy for me?"
    )
    event_log.log_tool_call(
        session_id="sess-1",
        tool_name="ingest_path",
        tool_args_json='{"path":"/tmp/example.txt"}',
        tool_result_json='{"error":"Write confirmation required"}',
        status="error",
        latency_ms=10,
        trace_id="sess-1:t1",
        metadata={"status": "error", "error": "Write confirmation required"},
    )
    assistant_id = event_log.log_chat_message(
        "sess-1",
        "assistant",
        "I attempted ingestion even though it was not requested.",
    )

    first = manager.ingest_from_repl(lane="repl_prompt", session_id="sess-1")
    second = manager.ingest_from_repl(lane="repl_prompt", session_id="sess-1")

    assert len(first) == 1
    candidate = first[0]
    assert candidate.source_type == "repl_transcript"
    assert candidate.failure_type == "unnecessary_tooling"
    assert candidate.provenance is not None
    assert candidate.provenance.session_id == "sess-1"
    assert candidate.provenance.message_ids == [str(user_id), str(assistant_id)]
    assert "ingest_path" in candidate.forbidden_tools
    assert second[0].duplicate_of == candidate.candidate_id


def test_event_ingest_and_promotion_flow(temp_dir) -> None:
    store = _store(temp_dir)
    event_log = EventLog(store.db_path)
    manager = BenchmarkManager(store, event_log=event_log)

    event_log.log_chat_session(
        "sess-2", provider="openai", model="test", web_mode="off", title="test"
    )
    event_log.log_chat_message("sess-2", "user", "What did we decide about SQLite?")
    event_log.log_chat_message(
        "sess-2", "assistant", "Timed out while reasoning through tools. Please retry."
    )
    event_id = event_log.log_event(
        event_type="runtime.turn",
        actor="agent_harness",
        session_id="sess-2",
        inputs={"query": "What did we decide about SQLite?"},
        outputs={"error": "timeout"},
        status="timeout",
        latency_ms=1200,
        trace_id="sess-2",
    )

    candidates = manager.ingest_from_events(lane="repl_prompt", session_id="sess-2")
    assert candidates
    candidate = candidates[0]
    assert candidate.source_type == "event_log"
    assert candidate.source_ref == event_id
    assert candidate.failure_type == "timeout"

    triaged = manager.triage(candidate.candidate_id, status="triaged", review_notes="promote")
    promoted = manager.promote(triaged.candidate_id, pack="recent_failures")
    assert promoted.pack == "recent_failures"
    assert promoted.provenance is not None
    assert promoted.provenance.source_ref == event_id
