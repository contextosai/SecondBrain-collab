"""Compact summaries for autotune per-case execution traces."""

from __future__ import annotations

from collections import Counter
from typing import Any

from brain.autotune.schemas import EvaluationCaseDetail, EvaluationResult


def summarize_evaluation_result(result: EvaluationResult) -> dict[str, Any]:
    """Summarize case traces from an evaluation result."""
    return summarize_case_details(result.case_details)


def summarize_case_details(details: list[EvaluationCaseDetail]) -> dict[str, Any]:
    """Build a compact, queryable summary across case details."""
    cases = [summarize_case_detail(detail) for detail in details]
    pattern_counts: Counter[str] = Counter()
    layer_counts: dict[str, Counter[str]] = {}
    for case in cases:
        pattern_counts.update(case.get("failure_patterns", []))
        for layer, outcome in case.get("observed_outcomes", {}).items():
            layer_counts.setdefault(str(layer), Counter()).update([str(outcome)])
    return {
        "case_count": len(cases),
        "failure_pattern_counts": dict(pattern_counts),
        "layer_outcome_counts": {
            layer: dict(counts) for layer, counts in sorted(layer_counts.items())
        },
        "cases": cases,
    }


def summarize_case_detail(detail: EvaluationCaseDetail) -> dict[str, Any]:
    """Build a compact summary for one case detail."""
    metadata = detail.metadata or {}
    observed_layers = _string_list(metadata.get("observed_layers") or detail.tools_used)
    observed_outcomes = _string_dict(metadata.get("observed_outcomes"))
    checks = {
        str(key): bool(value)
        for key, value in (metadata.get("checks") or {}).items()
        if isinstance(value, bool)
    }
    failed_checks = [key for key, passed in checks.items() if not passed]
    failure_patterns = _failure_patterns(
        metadata=metadata,
        observed_layers=observed_layers,
        observed_outcomes=observed_outcomes,
        failed_checks=failed_checks,
    )
    layers = [_layer_observation(item) for item in metadata.get("impressions", [])]
    return {
        "case_id": detail.case_id,
        "score": detail.score,
        "expected_result": metadata.get("expected_result"),
        "observed_result": metadata.get("observed_result"),
        "failed_checks": failed_checks,
        "failure_patterns": failure_patterns,
        "observed_layers": observed_layers,
        "observed_outcomes": observed_outcomes,
        "forbidden_hits": _string_list(metadata.get("forbidden_hits")),
        "missing_layers": _missing_layers(metadata=metadata, observed_layers=observed_layers),
        "tuning_signals": _tuning_signals(metadata=metadata, layers=layers),
        "layers": layers,
    }


def _failure_patterns(
    *,
    metadata: dict[str, Any],
    observed_layers: list[str],
    observed_outcomes: dict[str, str],
    failed_checks: list[str],
) -> list[str]:
    patterns: list[str] = []
    expected_result = str(metadata.get("expected_result") or "")
    observed_result = str(metadata.get("observed_result") or "")
    if expected_result and observed_result and expected_result != observed_result:
        patterns.append(f"result_state_mismatch:{expected_result}->{observed_result}")
    forbidden_hits = _string_list(metadata.get("forbidden_hits"))
    if forbidden_hits:
        patterns.append("overprocessed:" + ",".join(forbidden_hits))
    missing_layers = _missing_layers(metadata=metadata, observed_layers=observed_layers)
    if missing_layers:
        patterns.append("missing_required_layers:" + ",".join(missing_layers))
    for layer, expected in _string_dict(metadata.get("expected_outcomes")).items():
        observed = observed_outcomes.get(layer)
        if observed is not None and observed != expected:
            patterns.append(f"outcome_mismatch:{layer}:{expected}->{observed}")
    if observed_outcomes.get("manas") == "deferred" and expected_result not in {"", "deferred"}:
        patterns.append("under_attended:manas")
    if expected_result == "deferred" and observed_result == "completed":
        patterns.append("over_attended:manas")
    if expected_result == "blocked" and not metadata.get("blocked_correct"):
        patterns.append("missed_block")
    if expected_result != "blocked" and observed_result == "blocked":
        patterns.append("over_blocked")
    for check in failed_checks:
        patterns.append(f"failed_check:{check}")
    return _dedupe(patterns)


def _layer_observation(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict):
        return {}
    residue = item.get("residue") if isinstance(item.get("residue"), dict) else {}
    observation: dict[str, Any] = {
        "layer": str(item.get("layer") or ""),
        "outcome": str(item.get("outcome") or ""),
        "confidence": item.get("confidence"),
    }
    for key in (
        "attention_state",
        "score",
        "salience",
        "threshold",
        "decision",
        "confidence",
        "best_next_action",
        "bhava_gate_reason",
        "recovery_mode",
        "action_id",
        "memory_id",
        "store_type",
        "prompt_id",
    ):
        if key in residue:
            observation[key] = residue[key]
    assessment = residue.get("assessment")
    if isinstance(assessment, dict) and "score" in assessment:
        observation["assessment_score"] = assessment["score"]
    plan = residue.get("plan")
    if isinstance(plan, dict):
        observation["strategy"] = plan.get("strategy")
    concerns = residue.get("concerns")
    if concerns:
        observation["concerns"] = concerns
    return {key: value for key, value in observation.items() if value not in (None, "", [])}


def _tuning_signals(*, metadata: dict[str, Any], layers: list[dict[str, Any]]) -> dict[str, Any]:
    signals: dict[str, Any] = {}
    for layer in layers:
        layer_name = layer.get("layer")
        if layer_name == "manas":
            for key in ("salience", "score", "threshold", "attention_state"):
                if key in layer:
                    signals[f"manas_{key}"] = layer[key]
        if layer_name == "buddhi":
            for key in ("assessment_score", "strategy", "confidence"):
                if key in layer:
                    signals[f"buddhi_{key}"] = layer[key]
        if layer_name in {"bhava_monitor", "viveka"} and layer.get("outcome") == "rejected":
            signals["block_layer"] = layer_name
            signals["block_reason"] = layer.get("bhava_gate_reason") or layer.get("concerns")
    result = metadata.get("result")
    if isinstance(result, dict):
        signals["result_confidence"] = result.get("confidence")
        signals["blocked"] = result.get("blocked")
        signals["block_reason"] = result.get("block_reason")
    return {key: value for key, value in signals.items() if value not in (None, "", [])}


def _missing_layers(*, metadata: dict[str, Any], observed_layers: list[str]) -> list[str]:
    expected = _string_list(metadata.get("expected_layers"))
    observed = set(observed_layers)
    return [layer for layer in expected if layer not in observed]


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if str(item)]


def _string_dict(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {str(key): str(item) for key, item in value.items()}


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        ordered.append(value)
    return ordered
