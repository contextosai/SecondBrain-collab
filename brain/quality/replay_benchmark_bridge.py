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
    contract_constraints = _process_contract_constraints(replay_case, lane=lane)
    dedupe_key = BenchmarkManager._dedupe_key(lane=lane, query=query, expected_refs=[])
    existing = store.find_benchmark_candidate_by_dedupe(lane=lane, dedupe_key=dedupe_key)
    if existing is not None:
        return _merge_process_contract_constraints(
            store=store,
            candidate=existing,
            constraints=contract_constraints,
        )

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
    if _has_executable_constraints(contract_constraints):
        review_notes = (
            "Seeded from a promoted quality replay case with executable process-contract "
            "expectations. Review before promoting into an autotune pack."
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
        enrichment_status="complete"
        if _has_executable_constraints(contract_constraints)
        else "partial",
        expected_properties=contract_constraints["expected_properties"],
        forbidden_properties=contract_constraints["forbidden_properties"],
        expected_tools=contract_constraints["expected_tools"],
        forbidden_tools=contract_constraints["forbidden_tools"],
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
            "process_contract_requirements": contract_constraints["metadata"],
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
        _lane_from_source_suite(source_metadata.get("suite_id")),
        _lane_from_coverage_targets(source_metadata.get("coverage_targets")),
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


def _process_contract_constraints(
    replay_case: QualityReplayCase,
    *,
    lane: str,
) -> dict[str, Any]:
    payload = _process_contract_payload(replay_case)
    expected_tools: list[str] = []
    forbidden_tools: list[str] = []
    required_events: list[str] = []
    required_decisions: list[str] = []
    required_evidence: list[str] = []
    required_sequence: list[str] = []

    for check in _process_contract_checks(payload):
        kind = str(check.get("kind") or "").strip()
        expected = check.get("expected")
        if kind == "sequence":
            values = _string_list(expected)
            required_sequence.extend(values)
            for token in values:
                prefix, _, value = token.partition(":")
                if prefix == "tool" and value:
                    expected_tools.append(value)
                elif prefix == "event" and value:
                    required_events.append(value)
                elif prefix == "decision" and value:
                    required_decisions.append(value)
            continue
        values = _string_list(expected)
        if kind == "tool":
            expected_tools.extend(values)
        elif kind == "forbidden_tool":
            forbidden_tools.extend(values)
        elif kind == "event":
            required_events.extend(values)
        elif kind == "decision":
            required_decisions.extend(values)
        elif kind == "evidence":
            required_evidence.extend(values)

    for contract in _raw_process_contracts(payload):
        requirements = (
            contract.get("requires") if isinstance(contract.get("requires"), dict) else {}
        )
        expected_tools.extend(
            _string_list(contract.get("required_tools")) + _string_list(requirements.get("tools"))
        )
        forbidden_tools.extend(
            _string_list(contract.get("forbidden_tools"))
            + _string_list(contract.get("disallowed_tools"))
        )
        required_events.extend(
            _string_list(contract.get("required_events")) + _string_list(requirements.get("events"))
        )
        required_decisions.extend(
            _string_list(contract.get("required_decisions"))
            + _string_list(requirements.get("decisions"))
        )
        required_evidence.extend(
            _string_list(contract.get("required_evidence"))
            + _string_list(requirements.get("evidence"))
        )
        required_sequence.extend(
            _string_list(contract.get("required_sequence"))
            + _string_list(requirements.get("sequence"))
        )

    expected_properties: list[str] = []
    if lane == "repl_prompt" and required_evidence:
        expected_properties.append("use_local_context")

    metadata = {
        "status": str(payload.get("status") or ""),
        "score": payload.get("score"),
        "failed_contract_ids": _string_list(payload.get("failed_contract_ids")),
        "required_events": _dedupe(required_events),
        "required_decisions": _dedupe(required_decisions),
        "required_evidence": _dedupe(required_evidence),
        "required_sequence": _dedupe(required_sequence),
        "expected_tools": _dedupe(expected_tools),
        "forbidden_tools": _dedupe(forbidden_tools),
        "expected_properties": _dedupe(expected_properties),
    }
    return {
        "expected_properties": metadata["expected_properties"],
        "forbidden_properties": [],
        "expected_tools": metadata["expected_tools"],
        "forbidden_tools": metadata["forbidden_tools"],
        "metadata": metadata,
    }


def _merge_process_contract_constraints(
    *,
    store: AutotuneStore,
    candidate: BenchmarkCandidate,
    constraints: dict[str, Any],
) -> BenchmarkCandidate:
    if not _has_process_contract_constraints(constraints):
        return candidate
    metadata = {
        **candidate.metadata,
        "process_contract_requirements": constraints["metadata"],
    }
    updates = {
        "expected_properties": sorted(
            set(candidate.expected_properties + constraints["expected_properties"])
        ),
        "forbidden_properties": sorted(
            set(candidate.forbidden_properties + constraints["forbidden_properties"])
        ),
        "expected_tools": sorted(set(candidate.expected_tools + constraints["expected_tools"])),
        "forbidden_tools": sorted(set(candidate.forbidden_tools + constraints["forbidden_tools"])),
        "metadata": metadata,
    }
    if candidate.enrichment_status == "partial" and _has_executable_constraints(constraints):
        updates["enrichment_status"] = "complete"
    return store.save_benchmark_candidate(candidate.model_copy(update=updates))


def _process_contract_payload(replay_case: QualityReplayCase) -> dict[str, Any]:
    source_metadata = _source_metadata(replay_case)
    for payload in (replay_case.metadata, source_metadata):
        value = payload.get("process_contract")
        if isinstance(value, dict):
            return dict(value)
    return {}


def _process_contract_checks(payload: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for contract in payload.get("contracts") or []:
        if not isinstance(contract, dict):
            continue
        out.extend(check for check in contract.get("checks") or [] if isinstance(check, dict))
    return out


def _raw_process_contracts(payload: dict[str, Any]) -> list[dict[str, Any]]:
    if any(key in payload for key in ("required_tools", "required_events", "requires")):
        return [payload]
    raw = payload.get("process_contracts") or payload.get("process_contract")
    if isinstance(raw, dict):
        return [raw]
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, dict)]
    return []


def _has_process_contract_constraints(constraints: dict[str, Any]) -> bool:
    metadata = constraints.get("metadata")
    if not isinstance(metadata, dict):
        return False
    return any(
        metadata.get(key)
        for key in (
            "required_events",
            "required_decisions",
            "required_evidence",
            "required_sequence",
            "expected_tools",
            "forbidden_tools",
            "expected_properties",
        )
    )


def _has_executable_constraints(constraints: dict[str, Any]) -> bool:
    return bool(
        constraints.get("expected_properties")
        or constraints.get("forbidden_properties")
        or constraints.get("expected_tools")
        or constraints.get("forbidden_tools")
    )


def _string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, list | tuple | set):
        return [str(item).strip() for item in value if str(item).strip()]
    return [str(value).strip()] if str(value).strip() else []


def _dedupe(values: list[str]) -> list[str]:
    return sorted(dict.fromkeys(str(item).strip() for item in values if str(item).strip()))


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


def _lane_from_source_suite(suite_id: Any) -> str | None:
    suite_text = str(suite_id or "").strip()
    if suite_text.startswith("grounded:"):
        return "vault_retrieval"
    return None


def _lane_from_coverage_targets(value: Any) -> str | None:
    if not isinstance(value, list | tuple | set):
        return None
    targets = {str(item or "").strip() for item in value}
    if {"retrieval", "memory_retrieval"} & targets:
        return "vault_retrieval"
    if "chat" in targets:
        return "repl_prompt"
    return None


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
