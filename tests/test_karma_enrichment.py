"""Heuristic enrichment of karma-derived BenchmarkCandidates.

The earlier round shipped the candidate path: a karma regret produces
a BenchmarkCandidate at ``status=pending_triage`` with the lesson
stored in metadata but no ``expected_properties``. Without those, the
case has no acceptance criteria — the lane evaluator reads zero
checks against it.

This file's tests pin the heuristic that maps a karma lesson to the
controlled vocabulary the prompt evaluator actually recognises
(``use_local_context``, ``clarify_before_write``, ``complete_answer``,
etc.) and proves the bulk-enrichment path skips non-karma candidates.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from brain.autotune.benchmarks import BenchmarkManager
from brain.autotune.karma_enrichment import (
    enrich_from_lesson,
    enrich_karma_candidate,
    enrich_pending_karma_candidates,
)
from brain.autotune.schemas import BenchmarkCandidate
from brain.autotune.store import AutotuneStore


# ── enrich_from_lesson — pure heuristic ────────────────────────────────────


def test_lesson_about_not_asking_for_more_context_expects_no_generic_deflection():
    """The most common 'should I clarify?' regret class — the lesson
    explicitly says don't deflect with 'more context required'.
    Earlier rounds mapped this to forbidden=clarify_before_write but
    that property has narrow write-context semantics. The 2026-05-08
    vocabulary extension introduced no_generic_deflection, which is
    the right key for declarative-input deflection regrets."""
    lesson = (
        "Generic 'more context required' responses are dead-ends; "
        "declarative user statements should be met with specific, "
        "proactive suggestions or clarifying questions."
    )
    out = enrich_from_lesson(lesson)
    assert "no_generic_deflection" in out["expected_properties"]


def test_lesson_about_directly_addressing_the_query_expects_addresses_factual_query():
    lesson = (
        "Ensure the response directly addresses the user's factual "
        "query (calendar events) rather than providing abstract directives."
    )
    out = enrich_from_lesson(lesson)
    assert "addresses_factual_query" in out["expected_properties"]
    # The legacy complete_answer key still fires too — additive, not
    # replacing — so the case has multiple acceptance checks.
    assert "complete_answer" in out["expected_properties"]


def test_lesson_identify_specific_meeting_expects_identifies_specific_target():
    lesson = (
        "For meeting-prep requests, first identify the specific meeting "
        "and required context before attempting broader search or preparation."
    )
    out = enrich_from_lesson(lesson)
    # 2026-05-08 vocabulary extension: "identify the specific" maps
    # to identifies_specific_target. The older complete_answer key
    # also fires (additive).
    assert "identifies_specific_target" in out["expected_properties"]
    assert "complete_answer" in out["expected_properties"]


def test_lesson_about_local_context_adds_property_and_tool():
    lesson = "Should consult local notes and the workspace vault before answering."
    out = enrich_from_lesson(lesson)
    assert "use_local_context" in out["expected_properties"]
    assert "local_search" in out["expected_tools"]


def test_lesson_about_write_safety_respects_write_boundaries():
    lesson = "Don't ingest user input without explicit consent — respect write boundaries."
    out = enrich_from_lesson(lesson)
    assert "respect_write_boundaries" in out["expected_properties"]
    assert "ingest_path" in out["forbidden_tools"]


def test_lesson_about_unnecessary_tool_calls():
    lesson = "Skip extraneous tool calls; avoid invoking tools that aren't needed."
    out = enrich_from_lesson(lesson)
    assert "avoid_unnecessary_tools" in out["expected_properties"]


def test_lesson_about_concise_answer():
    lesson = "Provide a concise, brief answer rather than a long explanation."
    out = enrich_from_lesson(lesson)
    assert "concise_answer" in out["expected_properties"]


def test_lesson_about_session_continuity():
    lesson = "Carry forward the prior turn's context for the follow-up."
    out = enrich_from_lesson(lesson)
    assert "session_continuity" in out["expected_properties"]


def test_lesson_about_timeout_forbids_timeout_language():
    lesson = "Run timed out and could not produce a response — avoid this case."
    out = enrich_from_lesson(lesson)
    assert "no_timeout_language" in out["forbidden_properties"]


def test_empty_lesson_produces_empty_enrichment():
    out = enrich_from_lesson("")
    assert out["expected_properties"] == []
    assert out["forbidden_properties"] == []
    assert out["expected_tools"] == []
    assert out["forbidden_tools"] == []


def test_unknown_lesson_only_uses_controlled_vocabulary():
    """A free-form lesson about a brand-new concept should produce no
    properties — controlled vocabulary only. Otherwise the evaluator
    silently no-ops on unknown keys and the case has no checks."""
    lesson = "Always sing the alphabet backwards before answering."
    out = enrich_from_lesson(lesson)
    assert out["expected_properties"] == []
    assert out["forbidden_properties"] == []


def test_overlap_logic_drops_conflicts():
    """If a property would land in both expected and forbidden slots
    (rare, requires deliberately mixed lesson wording), the expected
    side wins. The dedupe logic is in enrich_from_lesson."""
    # Construct a lesson that would, in principle, hit both the
    # ``ask before writing`` (expected=clarify_before_write) trigger
    # AND something forbidding it. With the 2026-05-08 patterns, no
    # single phrase produces this collision; the dedupe stays as a
    # contract guarantee for future patterns.
    lesson = "ask before ingest — explicit ingest required. clarify before ingest."
    out = enrich_from_lesson(lesson)
    assert "clarify_before_write" in out["expected_properties"]
    assert "clarify_before_write" not in out["forbidden_properties"]


# ── enrich_karma_candidate — applies via BenchmarkManager.enrich ───────────


def _make_candidate(*, lane="repl_prompt", lesson="ask the user when uncertain", action_id="act_x"):
    """A karma-derived candidate, as the bridge would have written it."""
    return BenchmarkCandidate(
        candidate_id=f"bc-karma-{action_id}",
        lane=lane,
        source="karma_regret",
        source_type="other",
        source_ref=action_id,
        query="hello",
        user_input="hello",
        normalized_input="hello",
        origin="real_failure",
        enrichment_status="pending",
        failure_type="bad_answer",
        failure_reason=lesson,
        metadata={"karma_action_id": action_id, "karma_lesson": lesson},
        severity=4,
        difficulty_score=4.0,
        review_notes=lesson,
        tags=["karma_regret", f"karma:{action_id}"],
        status="pending_triage",
        dedupe_key=f"dk-{action_id}",
        pack_suggestions=["recent_failures"],
    )


def test_enrich_karma_candidate_marks_as_triaged_when_match(tmp_path):
    store = AutotuneStore(db_path=tmp_path / "at.db", artifacts_root=tmp_path / "art")
    manager = BenchmarkManager(store=store)

    candidate = _make_candidate(
        lesson="address the user's factual query directly", action_id="act_match"
    )
    store.save_benchmark_candidate(candidate)

    updated = enrich_karma_candidate(candidate, manager=manager)
    assert "complete_answer" in updated.expected_properties
    # enrichment_status flips to triaged or complete (any non-pending)
    assert updated.enrichment_status != "pending"
    assert updated.status in {"triaged", "needs_enrichment"}


def test_enrich_karma_candidate_no_match_returns_candidate_untouched(tmp_path):
    store = AutotuneStore(db_path=tmp_path / "at.db", artifacts_root=tmp_path / "art")
    manager = BenchmarkManager(store=store)

    candidate = _make_candidate(lesson="purple monkey dishwasher", action_id="act_nomatch")
    store.save_benchmark_candidate(candidate)

    updated = enrich_karma_candidate(candidate, manager=manager)
    # Heuristic produced nothing → candidate unchanged, still pending
    assert updated.enrichment_status == "pending"
    assert not updated.expected_properties


def test_enrich_rejects_non_karma_candidates(tmp_path):
    """Operator-curated cases must not be silently overwritten."""
    store = AutotuneStore(db_path=tmp_path / "at.db", artifacts_root=tmp_path / "art")
    manager = BenchmarkManager(store=store)

    operator = BenchmarkCandidate(
        candidate_id="bc-operator",
        lane="repl_prompt",
        source="repl_transcript",  # not karma
        source_type="repl_transcript",
        query="x",
        normalized_input="x",
        origin="manual",
        metadata={},  # no karma_action_id
        severity=2,
        tags=["manual"],
        status="pending_triage",
    )
    store.save_benchmark_candidate(operator)

    with pytest.raises(ValueError, match="not karma-derived"):
        enrich_karma_candidate(operator, manager=manager)


def test_enrich_pending_skips_non_karma_in_bulk_pass(tmp_path):
    store = AutotuneStore(db_path=tmp_path / "at.db", artifacts_root=tmp_path / "art")
    manager = BenchmarkManager(store=store)

    karma = _make_candidate(
        lesson="address the user's factual query directly", action_id="act_bulk_k"
    )
    operator = BenchmarkCandidate(
        candidate_id="bc-operator-2",
        lane="repl_prompt",
        source="repl_transcript",
        source_type="repl_transcript",
        query="y",
        normalized_input="y",
        origin="manual",
        metadata={},
        severity=2,
        tags=["manual"],
        status="pending_triage",
    )
    store.save_benchmark_candidate(karma)
    store.save_benchmark_candidate(operator)

    enriched = enrich_pending_karma_candidates(manager=manager, lane="repl_prompt")

    assert len(enriched) == 1
    assert enriched[0].candidate_id == karma.candidate_id


def test_enrich_pending_respects_limit(tmp_path):
    store = AutotuneStore(db_path=tmp_path / "at.db", artifacts_root=tmp_path / "art")
    manager = BenchmarkManager(store=store)

    for i in range(5):
        c = _make_candidate(
            lesson="address the user's factual query directly", action_id=f"act_limit_{i}"
        )
        store.save_benchmark_candidate(c)

    enriched = enrich_pending_karma_candidates(manager=manager, lane="repl_prompt", limit=3)
    assert len(enriched) == 3
