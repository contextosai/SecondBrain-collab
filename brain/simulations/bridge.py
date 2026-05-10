"""Bridges between simulation cases and existing evaluator contracts."""

from __future__ import annotations

from brain.autotune.schemas import BenchmarkCandidate, BenchmarkCase, RunProvenanceRef
from brain.simulations.models import BuiltSyntheticCase


def to_benchmark_case(case: BuiltSyntheticCase) -> BenchmarkCase:
    """Convert a built synthetic case into an in-memory autotune benchmark case."""

    final_turn = case.turns[-1]["user_message"]
    prior_user_messages = [turn["user_message"] for turn in case.turns[:-1]]
    expectation = case.expectation
    output_schema = expectation.get("output_schema")
    return BenchmarkCase(
        case_id=case.case_id,
        lane="repl_prompt",
        pack=case.pack,
        source=f"synthetic_suite:{case.suite_name}",
        query=final_turn,
        origin="synthetic",
        enrichment_status="complete",
        expected_outputs=list(expectation.get("expected_outputs") or []),
        expected_properties=list(expectation.get("expected_properties") or []),
        forbidden_properties=list(expectation.get("forbidden_properties") or []),
        expected_tools=list(expectation.get("expected_tools") or []),
        allowed_tools=list(expectation.get("allowed_tools") or []),
        forbidden_tools=list(expectation.get("forbidden_tools") or []),
        output_schema=None if output_schema == "text" else output_schema,
        provenance=RunProvenanceRef(
            source_type="other",
            source_ref=f"synthetic_suite:{case.suite_name}:{case.case_id}",
            metadata={"persona": case.persona},
        ),
        metadata={
            "suite_name": case.suite_name,
            "persona": case.persona,
            "seed_docs": list(case.seed_docs),
            "prior_user_messages": prior_user_messages,
            "expected_regex": expectation.get("expected_regex"),
        },
        severity=case.severity,
        difficulty_score=float(case.severity),
        reviewed_by_human=True,
        tags=list(case.tags),
    )


def candidate_to_built_case(
    candidate: BenchmarkCandidate,
    *,
    case_id: str,
    suite_name: str = "real_failure_replay",
    pack: str = "recent_failures",
) -> BuiltSyntheticCase:
    """Convert a benchmark candidate into a replayable chat-surface case."""

    query = candidate.user_input or candidate.query
    return BuiltSyntheticCase(
        suite_name=suite_name,
        case_id=case_id,
        pack=pack,
        persona="operator",
        seed_docs=[],
        turns=[{"user_message": query, "assistant_mode": None}],
        expectation={
            "expected_properties": list(candidate.expected_properties),
            "forbidden_properties": list(candidate.forbidden_properties),
            "expected_tools": list(candidate.expected_tools),
            "allowed_tools": list(candidate.allowed_tools),
            "forbidden_tools": list(candidate.forbidden_tools),
            "expected_outputs": list(candidate.expected_outputs),
            "output_schema": candidate.output_schema or "text",
        },
        severity=candidate.severity,
        tags=sorted(set(candidate.tags + [candidate.failure_type, "real_failure_replay"])),
    )
