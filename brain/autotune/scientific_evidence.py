"""Deterministic evidence summaries for autotune promotion decisions."""

from __future__ import annotations

import math
from statistics import mean, stdev
from typing import Any

from brain.autotune.schemas import EvaluationResult, LaneSpec

_CONFIDENCE_Z_95 = 1.96
_DEFAULT_MIN_PAIRED_CASES = 2
_EPSILON = 1e-9


def build_scientific_evidence(
    *,
    spec: LaneSpec,
    baseline: EvaluationResult,
    candidate: EvaluationResult,
    min_paired_cases: int = _DEFAULT_MIN_PAIRED_CASES,
) -> dict[str, Any]:
    """Build a paired-case evidence summary for a candidate evaluation.

    The output is intentionally plain JSON so it can live inside
    ``CandidateRun.metadata`` and be consumed by gates, reports, and quality
    projections without coupling those layers to evaluator objects.
    """
    direction = spec.metric.direction
    baseline_primary = _float_or_none(baseline.primary_metric_value)
    candidate_primary = _float_or_none(candidate.primary_metric_value)
    primary_delta = (
        _directional_delta(baseline_primary, candidate_primary, direction)
        if baseline_primary is not None and candidate_primary is not None
        else None
    )
    paired = _paired_case_deltas(
        baseline=baseline,
        candidate=candidate,
        direction=direction,
    )
    deltas = [item["delta"] for item in paired]
    paired_count = len(deltas)
    mean_delta = mean(deltas) if deltas else None
    delta_stdev = stdev(deltas) if len(deltas) > 1 else 0.0 if deltas else None
    stderr = (
        float(delta_stdev) / math.sqrt(paired_count)
        if delta_stdev is not None and paired_count > 0
        else None
    )
    lower_bound = (
        float(mean_delta) - (_CONFIDENCE_Z_95 * float(stderr))
        if mean_delta is not None and stderr is not None
        else None
    )
    wins = sum(1 for value in deltas if value > _EPSILON)
    losses = sum(1 for value in deltas if value < -_EPSILON)
    ties = paired_count - wins - losses
    reasons = _evidence_blockers(
        primary_delta=primary_delta,
        paired_count=paired_count,
        min_paired_cases=min_paired_cases,
        lower_bound=lower_bound,
    )
    return {
        "schema_version": 1,
        "required": True,
        "metric_name": spec.metric.primary,
        "metric_direction": direction,
        "confidence_level": 0.95,
        "confidence_z": _CONFIDENCE_Z_95,
        "min_paired_cases": int(min_paired_cases),
        "baseline_primary_value": baseline_primary,
        "candidate_primary_value": candidate_primary,
        "primary_delta": _rounded(primary_delta),
        "paired_case_count": paired_count,
        "case_win_count": wins,
        "case_loss_count": losses,
        "case_tie_count": ties,
        "mean_case_delta": _rounded(mean_delta),
        "stdev_case_delta": _rounded(delta_stdev),
        "stderr_case_delta": _rounded(stderr),
        "lower_confidence_bound": _rounded(lower_bound),
        "promotion_ready": not reasons,
        "reasons": reasons,
        "paired_case_deltas": paired[:25],
    }


def _paired_case_deltas(
    *,
    baseline: EvaluationResult,
    candidate: EvaluationResult,
    direction: str,
) -> list[dict[str, Any]]:
    baseline_cases = {detail.case_id: detail for detail in baseline.case_details}
    rows: list[dict[str, Any]] = []
    for detail in candidate.case_details:
        base = baseline_cases.get(detail.case_id)
        if base is None:
            continue
        baseline_score = _float_or_none(base.score)
        candidate_score = _float_or_none(detail.score)
        if baseline_score is None or candidate_score is None:
            continue
        delta = _directional_delta(baseline_score, candidate_score, direction)
        rows.append(
            {
                "case_id": detail.case_id,
                "baseline_score": _rounded(baseline_score),
                "candidate_score": _rounded(candidate_score),
                "delta": _rounded(delta),
                "outcome": _case_outcome(delta),
            }
        )
    rows.sort(key=lambda item: str(item["case_id"]))
    return rows


def _evidence_blockers(
    *,
    primary_delta: float | None,
    paired_count: int,
    min_paired_cases: int,
    lower_bound: float | None,
) -> list[str]:
    reasons: list[str] = []
    if primary_delta is None:
        reasons.append("missing_primary_delta")
    elif primary_delta <= _EPSILON:
        reasons.append("non_positive_primary_delta")
    if paired_count < min_paired_cases:
        reasons.append(f"paired_case_count_below_min:{paired_count}<{min_paired_cases}")
    if lower_bound is None:
        reasons.append("missing_lower_confidence_bound")
    elif lower_bound <= _EPSILON:
        reasons.append("lower_confidence_bound_not_positive")
    return reasons


def _directional_delta(baseline: float, candidate: float, direction: str) -> float:
    if direction == "min":
        return baseline - candidate
    return candidate - baseline


def _float_or_none(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _rounded(value: float | None) -> float | None:
    return None if value is None else round(float(value), 6)


def _case_outcome(delta: float) -> str:
    if delta > _EPSILON:
        return "win"
    if delta < -_EPSILON:
        return "loss"
    return "tie"


__all__ = ["build_scientific_evidence"]
