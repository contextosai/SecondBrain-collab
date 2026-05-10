"""Judge ensemble policies for Phase 2 autotune decisions."""

from __future__ import annotations

from collections import defaultdict

from brain.autotune.judge import judge_candidate
from brain.autotune.schemas import EnsembleResult, EvaluationResult, JudgeResult, LaneSpec


def evaluate_ensemble(
    *,
    spec: LaneSpec,
    baseline: EvaluationResult,
    candidate: EvaluationResult,
    files_touched: list[str],
    lines_added: int,
    paths_allowed: bool,
) -> tuple[EnsembleResult, dict[str, float]]:
    decision = judge_candidate(
        spec=spec,
        baseline=baseline,
        candidate=candidate,
        files_touched=files_touched,
        lines_added=lines_added,
        paths_allowed=paths_allowed,
    )
    policy = spec.judge_policy
    required_names = set(policy.required_judges or ["metric"])
    weighted = {item.judge: item.weight for item in policy.weighted_judges}
    if not weighted:
        weighted = {"metric": 1.0}

    judges: list[JudgeResult] = []
    judges.append(
        JudgeResult(
            judge="metric",
            status="pass" if decision.accepted else "fail",
            score=max(decision.effective_primary_gain or 0.0, -1.0),
            confidence=1.0,
            explanation="scalar acceptance with complexity tax and guardrails",
            details=decision.model_dump(mode="json"),
            required="metric" in required_names,
            weight=weighted.get("metric", 1.0),
        )
    )

    judges.append(
        _contract_judge(
            spec=spec,
            candidate=candidate,
            required="contract" in required_names,
            weight=weighted.get("contract", 1.0),
        )
    )
    judges.append(
        _regression_judge(
            spec=spec,
            baseline=baseline,
            candidate=candidate,
            required="regression" in required_names,
            weight=weighted.get("regression", 1.0),
        )
    )
    pairwise = _pairwise_judge(
        spec=spec,
        baseline=baseline,
        candidate=candidate,
        activate=(
            policy.pairwise_band is None or abs(decision.raw_primary_gain) <= policy.pairwise_band
        ),
        required="pairwise" in required_names,
        weight=weighted.get("pairwise", 1.0),
    )
    if pairwise is not None:
        judges.append(pairwise)

    required_failures = [
        judge.judge for judge in judges if judge.required and judge.status != "pass"
    ]
    score = _weighted_score(judges)
    confidence = round(sum(j.confidence for j in judges) / max(len(judges), 1), 6)
    disagreement = _judge_disagreement(judges)
    reasons = []
    if required_failures:
        reasons.append(f"required judges failed: {', '.join(required_failures)}")
    if policy.min_confidence is not None and confidence < policy.min_confidence:
        reasons.append(
            f"ensemble confidence {confidence:.3f} below min_confidence {policy.min_confidence:.3f}"
        )
    if disagreement and policy.rerun_on_disagreement:
        reasons.append("judge disagreement suggests confirmation rerun")
    accepted = not reasons and judges[0].status == "pass"
    if not accepted and not reasons:
        reasons.append("metric judge failed")

    metrics = {
        "ensemble_score": round(score, 6),
        "ensemble_confidence": confidence,
        "judge_disagreement": 1.0 if disagreement else 0.0,
    }
    return (
        EnsembleResult(
            accepted=accepted,
            required_passed=not required_failures,
            score=round(score, 6),
            confidence=confidence,
            disagreement=disagreement,
            reasons=reasons or ["ensemble accepted"],
            judges=judges,
        ),
        metrics,
    )


def _contract_judge(
    *, spec: LaneSpec, candidate: EvaluationResult, required: bool, weight: float
) -> JudgeResult:
    bool_guards = [guard.name for guard in spec.guards if guard.direction == "bool"]
    missing = [name for name in bool_guards if name not in candidate.guard_metrics]
    failed = [
        name
        for name in bool_guards
        if name in candidate.guard_metrics and bool(candidate.guard_metrics[name]) is not True
    ]
    status = "pass" if not missing and not failed else "fail"
    explanation = "all boolean contract guards passed"
    if missing:
        explanation = f"missing bool guards: {', '.join(missing)}"
    elif failed:
        explanation = f"failed bool guards: {', '.join(failed)}"
    return JudgeResult(
        judge="contract",
        status=status,
        score=1.0 if status == "pass" else 0.0,
        confidence=1.0,
        explanation=explanation,
        details={"missing": missing, "failed": failed},
        required=required,
        weight=weight,
    )


def _regression_judge(
    *,
    spec: LaneSpec,
    baseline: EvaluationResult,
    candidate: EvaluationResult,
    required: bool,
    weight: float,
) -> JudgeResult:
    base_scores = {detail.case_id: detail.score for detail in baseline.case_details}
    candidate_scores = {detail.case_id: detail.score for detail in candidate.case_details}
    regressions = [
        case_id
        for case_id, score in base_scores.items()
        if case_id in candidate_scores
        and _case_regressed(
            direction=spec.metric.direction,
            baseline_score=score,
            candidate_score=candidate_scores[case_id],
        )
    ]
    status = "pass" if not regressions else "fail"
    return JudgeResult(
        judge="regression",
        status=status,
        score=1.0 - min(len(regressions) / max(len(base_scores), 1), 1.0),
        confidence=1.0,
        explanation="no per-case regression"
        if status == "pass"
        else f"{len(regressions)} cases regressed",
        details={"regressed_cases": regressions},
        required=required,
        weight=weight,
    )


def _pairwise_judge(
    *,
    spec: LaneSpec,
    baseline: EvaluationResult,
    candidate: EvaluationResult,
    activate: bool,
    required: bool,
    weight: float,
) -> JudgeResult | None:
    if not activate:
        return None
    base_scores = {detail.case_id: detail.score for detail in baseline.case_details}
    wins = 0
    losses = 0
    for detail in candidate.case_details:
        previous = base_scores.get(detail.case_id)
        if previous is None:
            continue
        if _case_improved(
            direction=spec.metric.direction,
            baseline_score=previous,
            candidate_score=detail.score,
        ):
            wins += 1
        elif _case_regressed(
            direction=spec.metric.direction,
            baseline_score=previous,
            candidate_score=detail.score,
        ):
            losses += 1
    total = wins + losses
    win_rate = wins / total if total else 0.5
    threshold = 0.5 if spec.metric.direction == "max" else 0.5
    status = "pass" if win_rate >= threshold else "fail"
    return JudgeResult(
        judge="pairwise",
        status=status,
        score=round(win_rate, 6),
        confidence=1.0 if total else 0.5,
        explanation="candidate wins per-case pairwise comparison"
        if total
        else "insufficient comparable cases",
        details={"wins": wins, "losses": losses},
        required=required,
        weight=weight,
    )


def _case_improved(*, direction: str, baseline_score: float, candidate_score: float) -> bool:
    if direction == "min":
        return candidate_score + 1e-9 < baseline_score
    return candidate_score > baseline_score + 1e-9


def _case_regressed(*, direction: str, baseline_score: float, candidate_score: float) -> bool:
    if direction == "min":
        return candidate_score > baseline_score + 1e-9
    return candidate_score + 1e-9 < baseline_score


def _weighted_score(judges: list[JudgeResult]) -> float:
    total_weight = 0.0
    total_score = 0.0
    for judge in judges:
        if judge.status == "abstain" or judge.weight <= 0:
            continue
        total_weight += judge.weight
        total_score += judge.score * judge.weight
    return total_score / total_weight if total_weight else 0.0


def _judge_disagreement(judges: list[JudgeResult]) -> bool:
    grouped: dict[str, set[str]] = defaultdict(set)
    for judge in judges:
        grouped["decision"].add(judge.status)
    return len(grouped["decision"]) > 1
