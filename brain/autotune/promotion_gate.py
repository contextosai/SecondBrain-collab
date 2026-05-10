"""Promotion gate: structured blocking checks before a PromotionBundle is saved.

The gate is a pure function: it inspects a CandidateRun and the current
LaneHealth and returns a PromotionGateResult that records every check that was
evaluated, which ones blocked promotion, and any non-fatal warnings.

Blocking conditions:
1. not_kept: run did not reach kept status
2. missing_baseline: run has no baseline_primary_value
3. missing_primary_metric: run has no primary metric value
4. judge_disagreement: judges disagreed and confirmation was not passed
5. smoke_failed_evidence: run.metadata records an explicit smoke failure
6. lane_paused: the lane is actively paused
7. lane_invalidated: the lane was invalidated by upstream dependency changes

Non-blocking warnings:
- low_judge_confidence: confidence < 0.5 with no disagreement
- lane_was_paused: pause window expired, but status still shows paused
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from brain.autotune.schemas import CandidateRun, LaneHealth


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class PromotionGateResult:
    """Structured result of a promotion gate evaluation."""

    allowed: bool
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    checks: dict[str, Any] = field(default_factory=dict)

    def to_metadata(self) -> dict[str, Any]:
        """Serialisable representation suitable for CandidateRun.metadata."""
        return {
            "allowed": self.allowed,
            "reasons": self.reasons,
            "warnings": self.warnings,
            "checks": self.checks,
        }


def evaluate_promotion_gate(
    run: CandidateRun,
    health: LaneHealth | None = None,
) -> PromotionGateResult:
    """Evaluate whether a kept run is safe to have a PromotionBundle created.

    Args:
        run:    The CandidateRun that just reached status='kept'.
        health: Current LaneHealth for this lane (may be None if no record exists).

    Returns:
        PromotionGateResult with allowed=False and populated reasons when any
        blocking condition is detected.
    """
    blocking: list[str] = []
    warnings: list[str] = []
    checks: dict[str, Any] = {}

    kept = run.status == "kept"
    checks["kept"] = kept
    if not kept:
        blocking.append(f"not_kept: run status is {run.status!r}, expected 'kept'")

    has_baseline = run.baseline_primary_value is not None
    checks["has_baseline"] = has_baseline
    if not has_baseline:
        blocking.append(
            "missing_baseline: run has no baseline_primary_value; "
            "cannot determine whether the candidate actually improves on the baseline"
        )

    has_primary_metric = run.primary_metric_value is not None
    checks["has_primary_metric"] = has_primary_metric
    if not has_primary_metric:
        blocking.append(
            "missing_primary_metric: run has no primary_metric_value; "
            "cannot promote without candidate performance evidence"
        )

    if run.judge_summary is not None:
        disagreement = bool(run.judge_summary.disagreement)
        confidence = float(run.judge_summary.confidence or 0.0)
        confirmation_passed = (
            run.confirmation_result is not None and run.confirmation_result.status == "passed"
        )
        checks["judge_disagreement"] = disagreement
        checks["judge_confidence"] = round(confidence, 6)
        checks["confirmation_passed"] = confirmation_passed
        if disagreement and not confirmation_passed:
            blocking.append(
                "judge_disagreement_without_confirmation: ensemble judges disagreed "
                "and confirmation protocol was not passed; promotion is unsafe without "
                "stronger evidence"
            )
        if not disagreement and confidence < 0.5:
            warnings.append(
                f"low_judge_confidence: ensemble confidence {confidence:.3f} is below "
                "0.5; consider expanding the benchmark pack before promoting"
            )
    else:
        checks["judge_disagreement"] = None
        checks["judge_confidence"] = None
        checks["confirmation_passed"] = (
            run.confirmation_result.status == "passed"
            if run.confirmation_result is not None
            else None
        )

    smoke_failed = False
    if isinstance(run.metadata, dict):
        smoke_failed = bool(
            run.metadata.get("smoke_failed") is True
            or run.metadata.get("smoke_evidence") == "failed"
            or run.metadata.get("smoke_status") in {"failed", "error"}
            or run.metadata.get("smoke_passed") is False
        )
    checks["smoke_failed_evidence"] = smoke_failed
    if smoke_failed:
        blocking.append(
            "smoke_failed_evidence: run metadata contains an explicit smoke test "
            "failure record; do not promote until smoke passes cleanly"
        )

    if health is not None:
        checks["lane_health_status"] = health.status
        if health.status == "paused":
            now = _utc_now()
            paused_still = health.paused_until is not None and health.paused_until > now
            checks["lane_paused_until"] = (
                health.paused_until.isoformat() if health.paused_until else None
            )
            if paused_still:
                blocking.append(
                    f"lane_paused: lane is actively paused until "
                    f"{health.paused_until.isoformat()}; run occurred during the "
                    "pause window, promotion is blocked pending lane recovery"
                )
            else:
                warnings.append(
                    "lane_was_paused: lane shows paused status but the pause "
                    "window has already expired; verify lane health before promoting"
                )
        elif health.status == "invalidated":
            checks["lane_invalidated_by"] = list(health.invalidated_by)
            blocking.append(
                f"lane_invalidated: lane was invalidated by upstream dependency "
                f"changes from {health.invalidated_by}; re-evaluate baseline "
                "against the new upstream state before promoting"
            )
        else:
            checks["lane_paused_until"] = None
            checks["lane_invalidated_by"] = []
    else:
        checks["lane_health_status"] = None
        checks["lane_paused_until"] = None
        checks["lane_invalidated_by"] = []

    return PromotionGateResult(
        allowed=len(blocking) == 0,
        reasons=blocking,
        warnings=warnings,
        checks=checks,
    )
