"""Acceptance and guardrail logic for autotune candidates."""

from __future__ import annotations

from brain.autotune.schemas import AcceptanceDecision, EvaluationResult, GuardSpec, LaneSpec


def judge_candidate(
    *,
    spec: LaneSpec,
    baseline: EvaluationResult,
    candidate: EvaluationResult,
    files_touched: list[str],
    lines_added: int,
    paths_allowed: bool,
) -> AcceptanceDecision:
    raw_primary_gain = _primary_gain(
        baseline=baseline.primary_metric_value,
        candidate=candidate.primary_metric_value,
        direction=spec.metric.direction,
    )
    normalized_complexity_penalty = _normalized_complexity_penalty(
        lines_added=lines_added,
        files_touched=len(files_touched),
        max_lines=spec.acceptance.max_lines_added,
        max_files=spec.acceptance.max_files_touched,
    )
    complexity_penalty = spec.acceptance.complexity_tax_weight * normalized_complexity_penalty
    effective_primary_gain = raw_primary_gain - complexity_penalty

    reasons: list[str] = []
    guard_failures: list[str] = []

    if not paths_allowed:
        reasons.append("candidate touched files outside mutable_paths")

    if (
        spec.acceptance.max_lines_added is not None
        and lines_added > spec.acceptance.max_lines_added
    ):
        reasons.append(
            f"lines_added={lines_added} exceeds max_lines_added={spec.acceptance.max_lines_added}"
        )

    if (
        spec.acceptance.max_files_touched is not None
        and len(files_touched) > spec.acceptance.max_files_touched
    ):
        reasons.append(
            f"files_touched={len(files_touched)} exceeds max_files_touched={spec.acceptance.max_files_touched}"  # noqa: E501
        )

    if spec.acceptance.no_guard_regression:
        for guard in spec.guards:
            failure = _guard_failure(
                guard=guard,
                baseline=baseline.guard_metrics.get(guard.name),
                candidate=candidate.guard_metrics.get(guard.name),
            )
            if failure:
                guard_failures.append(failure)

    if effective_primary_gain < spec.acceptance.min_primary_gain:
        reasons.append(
            f"effective_primary_gain={effective_primary_gain:.6f} below min_primary_gain={spec.acceptance.min_primary_gain:.6f}"  # noqa: E501
        )

    accepted = not reasons and not guard_failures
    if accepted:
        reasons.append("candidate accepted")

    return AcceptanceDecision(
        accepted=accepted,
        reasons=reasons,
        guard_failures=guard_failures,
        raw_primary_gain=round(raw_primary_gain, 6),
        normalized_complexity_penalty=round(normalized_complexity_penalty, 6),
        complexity_penalty=round(complexity_penalty, 6),
        effective_primary_gain=round(effective_primary_gain, 6),
    )


def _primary_gain(*, baseline: float, candidate: float, direction: str) -> float:
    if direction == "max":
        return candidate - baseline
    return baseline - candidate


def _normalized_complexity_penalty(
    *,
    lines_added: int,
    files_touched: int,
    max_lines: int | None,
    max_files: int | None,
) -> float:
    lines_budget = max_lines if max_lines is not None and max_lines > 0 else 200
    files_budget = max_files if max_files is not None and max_files > 0 else 3
    line_penalty = min(lines_added / lines_budget, 1.0)
    if files_touched <= 1:
        file_penalty = 0.0
    else:
        file_penalty = min((files_touched - 1) / max(files_budget, 1), 1.0)
    return (line_penalty * 0.7) + (file_penalty * 0.3)


def _guard_failure(
    *,
    guard: GuardSpec,
    baseline: float | int | bool | str | None,
    candidate: float | int | bool | str | None,
) -> str | None:
    if candidate is None:
        return f"guard {guard.name!r} missing from candidate metrics"

    if guard.direction == "bool":
        if not _compare(candidate, guard.operator, guard.threshold):
            return f"guard {guard.name!r} expected {guard.operator} {guard.threshold!r}, got {candidate!r}"  # noqa: E501
        return None

    if baseline is None:
        return None

    try:
        baseline_num = float(baseline)
        candidate_num = float(candidate)
        threshold_num = float(guard.threshold)
    except (TypeError, ValueError):
        return f"guard {guard.name!r} has non-numeric comparison inputs"

    regression = (
        candidate_num - baseline_num if guard.direction == "min" else baseline_num - candidate_num
    )
    if not _compare(regression, guard.operator, threshold_num):
        return f"guard {guard.name!r} regression {regression:.6f} violates {guard.operator} {threshold_num:.6f}"  # noqa: E501
    return None


def _compare(
    left: float | int | bool | str, operator: str, right: float | int | bool | str
) -> bool:
    if operator == "<=":
        return left <= right
    if operator == ">=":
        return left >= right
    if operator == "==":
        return left == right
    if operator == "!=":
        return left != right
    raise ValueError(f"Unsupported operator: {operator}")
