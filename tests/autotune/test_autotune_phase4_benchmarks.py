from __future__ import annotations

import pytest

from brain.autotune.benchmarks import BenchmarkManager
from brain.autotune.schemas import BenchmarkCandidate
from brain.autotune.store import AutotuneStore
from brain.state import EventLog, run_migrations


def _store(temp_dir):
    db_path = temp_dir / "events.db"
    run_migrations(db_path)
    return AutotuneStore(db_path=db_path, artifacts_root=temp_dir / "artifacts")


def test_real_failure_ingest_preserves_provenance_and_dedupe(temp_dir) -> None:
    store = _store(temp_dir)
    event_log = EventLog(store.db_path)
    event_log.log_chat_session(
        "phase4-repl-1", provider="openai", model="test", web_mode="off", title="phase4"
    )
    event_log.log_chat_message("phase4-repl-1", "user", "Can you ingest my note now?")
    event_log.log_tool_call(
        session_id="phase4-repl-1",
        tool_name="ingest_path",
        tool_args_json='{"path":"/tmp/example.txt"}',
        tool_result_json='{"error":"Write confirmation required"}',
        status="error",
        latency_ms=5,
        trace_id="phase4-repl-1:t1",
        metadata={"status": "error", "error": "Write confirmation required"},
    )
    event_log.log_chat_message(
        "phase4-repl-1", "assistant", "I attempted ingestion even though it was not requested."
    )

    manager = BenchmarkManager(store, event_log=event_log)
    first = manager.ingest_from_repl(lane="repl_prompt", session_id="phase4-repl-1")
    second = manager.ingest_from_repl(lane="repl_prompt", session_id="phase4-repl-1")

    assert len(first) == 1
    assert first[0].origin == "real_failure"
    assert first[0].status == "pending_triage"
    assert "operator_selected" in first[0].pack_suggestions
    assert first[0].provenance is not None
    assert first[0].provenance.session_id == "phase4-repl-1"
    assert second[0].status == "duplicate"
    assert second[0].duplicate_of == first[0].candidate_id


def test_benchmark_enrich_reject_duplicate_and_promote(temp_dir) -> None:
    store = _store(temp_dir)
    manager = BenchmarkManager(store)
    base = store.save_benchmark_candidate(
        BenchmarkCandidate(
            candidate_id="bc-1",
            lane="repl_prompt",
            source="repl",
            source_type="repl_transcript",
            source_ref="session:phase4:assistant:1",
            query="Return JSON object",
            user_input="Return JSON object",
            normalized_input="return json object",
            origin="real_failure",
            failure_type="schema_violation",
            severity=4,
            difficulty_score=4.0,
            status="pending_triage",
        )
    )
    other = store.save_benchmark_candidate(
        BenchmarkCandidate(
            candidate_id="bc-2",
            lane="repl_prompt",
            source="repl",
            query="Need JSON object",
            origin="real_failure",
            failure_type="schema_violation",
            severity=3,
            status="pending_triage",
        )
    )
    reject_me = store.save_benchmark_candidate(
        BenchmarkCandidate(
            candidate_id="bc-3",
            lane="repl_prompt",
            source="repl",
            query="Reject this",
            origin="real_failure",
            failure_type="other",
            severity=2,
            status="pending_triage",
        )
    )

    enriched = manager.enrich(
        base.candidate_id,
        expected_properties=["complete_answer"],
        expected_outputs=["answer"],
        output_schema="json_object",
        difficulty_score=5.0,
        review_notes="needs strict JSON contract",
        pack_suggestions=["hard", "recent_failures"],
    )
    duplicate = manager.mark_duplicate(
        other.candidate_id, duplicate_of=base.candidate_id, review_notes="same family"
    )
    rejected = manager.reject(reject_me.candidate_id, review_notes="low value")
    promoted = manager.promote(base.candidate_id, pack="hard")

    assert enriched.status == "triaged"
    assert enriched.reviewed_by_human is True
    assert "hard" in enriched.pack_suggestions
    assert duplicate.status == "duplicate"
    assert duplicate.duplicate_of == base.candidate_id
    assert rejected.status == "rejected"
    assert promoted.pack == "hard"
    assert promoted.origin == "real_failure"
    assert promoted.pack_history == ["hard"]
    reloaded = store.get_benchmark_candidate(base.candidate_id)
    assert reloaded is not None
    assert reloaded.status == "promoted"


def test_benchmark_promotion_rejects_incomplete_or_unknown_properties(temp_dir) -> None:
    store = _store(temp_dir)
    manager = BenchmarkManager(store)
    candidate = store.save_benchmark_candidate(
        BenchmarkCandidate(
            candidate_id="bc-unknown-property",
            lane="repl_prompt",
            source="quality_replay_case",
            source_type="quality_replay_case",
            source_ref="replay:trace:abc",
            query="Replay prior failure",
            origin="real_failure",
            enrichment_status="partial",
            expected_properties=["quality_replay_regression_fixed"],
            status="pending_triage",
            reviewed_by_human=False,
        )
    )

    with pytest.raises(ValueError, match="harness-grade"):
        manager.promote(candidate.candidate_id, pack="recent_failures")

    enriched = manager.enrich(
        candidate.candidate_id,
        expected_properties=["complete_answer"],
        review_notes="replace generic replay property with concrete prompt contract",
    )
    # The unknown property remains on the candidate, so promotion must still fail
    # until an operator removes it or uses an audited force.
    assert enriched.status == "needs_enrichment"
    with pytest.raises(ValueError, match="unsupported properties"):
        manager.promote(candidate.candidate_id, pack="recent_failures")


def test_benchmark_promotion_force_records_audit_metadata(temp_dir) -> None:
    store = _store(temp_dir)
    manager = BenchmarkManager(store)
    candidate = store.save_benchmark_candidate(
        BenchmarkCandidate(
            candidate_id="bc-force",
            lane="repl_prompt",
            source="quality_replay_case",
            source_type="quality_replay_case",
            source_ref="replay:trace:def",
            query="Replay incomplete prior failure",
            origin="real_failure",
            enrichment_status="partial",
            expected_properties=["quality_replay_regression_fixed"],
            status="pending_triage",
        )
    )

    promoted = manager.promote(
        candidate.candidate_id,
        pack="recent_failures",
        force=True,
        decided_by="test-operator",
    )

    assert promoted.metadata["promotion_force"]["decided_by"] == "test-operator"
    assert any(
        "unsupported properties" in item for item in promoted.metadata["promotion_force"]["issues"]
    )
    reloaded = store.get_benchmark_candidate(candidate.candidate_id)
    assert reloaded is not None
    assert reloaded.metadata["promotion_force"]["decided_by"] == "test-operator"
