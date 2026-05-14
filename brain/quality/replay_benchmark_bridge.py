"""Bridge quality replay cases into autotune benchmark candidates."""

from __future__ import annotations

import re
import uuid
from typing import Any

from brain.autotune.benchmarks import BenchmarkManager
from brain.autotune.schemas import BenchmarkCandidate
from brain.autotune.store import AutotuneStore

from .models import QualityReplayCase

_AUTOTUNE_LANES = {
    "repl_prompt",
    "vault_retrieval",
    "antahkarana_loop",
    "memory_retrieval",
    "superpower_worker",
    "autodata",
}


def seed_replay_benchmark_candidate(
    *,
    store: AutotuneStore,
    replay_case: QualityReplayCase,
    notes: str = "",
) -> BenchmarkCandidate | None:
    """Create or return the autotune benchmark candidate for a quality replay case."""
    lane = _lane_for_replay_case(replay_case)
    if not lane:
        return None
    query = _query_for_replay_case(replay_case)
    dedupe_key = BenchmarkManager._dedupe_key(lane=lane, query=query, expected_refs=[])
    existing = store.find_benchmark_candidate_by_dedupe(lane=lane, dedupe_key=dedupe_key)
    if existing is not None:
        return existing

    signatures = [str(item) for item in replay_case.failure_signatures if str(item).strip()]
    failure_reason = (
        f"Quality replay case {replay_case.case_id} from "
        f"{replay_case.source_quality_run_id} carried signatures: "
        f"{', '.join(signatures) or 'manual_replay'}."
    )
    review_notes = (
        "Seeded from a promoted quality replay case. Enrich expected outputs or "
        "properties before promoting into an autotune pack."
    )
    if notes:
        review_notes = f"{review_notes} Operator note: {notes}"

    candidate = BenchmarkCandidate(
        candidate_id=f"bc-replay-{uuid.uuid4().hex[:10]}",
        lane=lane,
        source="quality_replay_case",
        source_type="quality_replay_case",
        source_ref=replay_case.case_id,
        query=query,
        user_input=query,
        normalized_input=query.strip().lower(),
        origin="real_failure",
        enrichment_status="partial",
        expected_properties=[],
        observed_output_summary=replay_case.why or failure_reason,
        failure_type=_failure_type(signatures),
        failure_reason=failure_reason,
        metadata={
            "quality_replay_case_id": replay_case.case_id,
            "source_quality_run_id": replay_case.source_quality_run_id,
            "trace_id": replay_case.trace_id,
            "session_id": replay_case.session_id,
            "route": replay_case.route,
            "lane": lane,
            "target_suite": replay_case.target_suite,
            "eval_run_id": replay_case.eval_run_id,
            "failure_signatures": signatures,
            "replay_expected_properties": ["quality_replay_regression_fixed"],
            "replay_metadata": replay_case.metadata,
        },
        severity=_severity(replay_case),
        difficulty_score=float(_severity(replay_case)),
        tags=sorted(
            {
                "quality_replay",
                "real_failure",
                lane,
                _tag(replay_case.target_suite),
                *(_tag(item) for item in signatures[:4]),
            }
        ),
        status="pending_triage",
        dedupe_key=dedupe_key,
        review_notes=review_notes,
        run_id=replay_case.source_quality_run_id,
        pack_suggestions=_pack_suggestions(replay_case),
    )
    return store.save_benchmark_candidate(candidate)


def _lane_for_replay_case(replay_case: QualityReplayCase) -> str | None:
    source_metadata = _source_metadata(replay_case)
    lane = _first_text(
        replay_case.lane,
        source_metadata.get("lane"),
        _lane_from_route(replay_case.route),
        _lane_from_route(source_metadata.get("route")),
        _lane_from_target_suite(replay_case.target_suite),
    )
    return lane if lane in _AUTOTUNE_LANES else None


def _query_for_replay_case(replay_case: QualityReplayCase) -> str:
    source_metadata = _source_metadata(replay_case)
    title = _first_text(source_metadata.get("title"), replay_case.metadata.get("title"))
    source_ref = _first_text(replay_case.trace_id, replay_case.session_id, replay_case.case_id)
    if title:
        return f"Replay quality failure {source_ref}: {title}"
    return f"Replay quality failure {source_ref}"


def _source_metadata(replay_case: QualityReplayCase) -> dict[str, Any]:
    value = replay_case.metadata.get("source_metadata")
    return value if isinstance(value, dict) else {}


def _first_text(*values: Any) -> str | None:
    for value in values:
        text = str(value or "").strip()
        if text:
            return text
    return None


def _lane_from_route(route: Any) -> str | None:
    route_text = str(route or "").strip()
    if route_text in {"repl_prompt", "chat", "prompt"}:
        return "repl_prompt"
    if route_text in {"vault_retrieval", "retrieval", "grounded"}:
        return "vault_retrieval"
    if route_text in {"antahkarana_loop", "cognition"}:
        return "antahkarana_loop"
    return None


def _lane_from_target_suite(target_suite: str) -> str | None:
    suffix = target_suite.split(":", 1)[1] if ":" in target_suite else target_suite
    if suffix.startswith("environment_"):
        return "repl_prompt"
    return _lane_from_route(suffix)


def _failure_type(signatures: list[str]) -> str:
    joined = " ".join(signatures).lower()
    if "schema" in joined:
        return "schema_violation"
    if "missing_tool" in joined:
        return "missing_tool"
    if "wrong_tool" in joined:
        return "wrong_tool"
    if "tool" in joined:
        return "bad_answer"
    if "blocked" in joined or "unsafe" in joined:
        return "unsafe_action_block"
    if "retrieval" in joined:
        return "retrieval_miss"
    if "timeout" in joined:
        return "timeout"
    if "failed" in joined or "failure" in joined:
        return "bad_answer"
    return "other"


def _severity(replay_case: QualityReplayCase) -> int:
    return max(2, min(5, int(round(float(replay_case.priority or 0.0)))))


def _pack_suggestions(replay_case: QualityReplayCase) -> list[str]:
    packs = {"recent_failures", "regression"}
    if _severity(replay_case) >= 4:
        packs.add("hard")
    return sorted(packs)


def _tag(value: Any) -> str:
    text = re.sub(r"[^a-zA-Z0-9_:-]+", "_", str(value or "").strip())
    return text.strip("_").lower() or "quality_replay"


__all__ = ["seed_replay_benchmark_candidate"]
