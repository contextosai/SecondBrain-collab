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
6. insufficient_scientific_evidence: paired-case evidence is required but weak
7. lane_paused: the lane is actively paused
8. lane_invalidated: the lane was invalidated by upstream dependency changes
9. replay_obligation: target-bound replay evidence was missing or failed

Non-blocking warnings:
- low_judge_confidence: confidence < 0.5 with no disagreement
- missing_scientific_evidence: legacy run has no paired-case evidence summary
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

    evidence = run.metadata.get("scientific_evidence") if isinstance(run.metadata, dict) else None
    checks["scientific_evidence"] = _scientific_evidence_checks(evidence)
    if isinstance(evidence, dict):
        required = bool(evidence.get("required", True))
        promotion_ready = bool(evidence.get("promotion_ready"))
        reasons = [str(item) for item in evidence.get("reasons", []) if str(item)]
        if required and not promotion_ready:
            blocking.append(
                "insufficient_scientific_evidence: paired-case evidence is not "
                "strong enough for automatic promotion"
                + (f" ({'; '.join(reasons[:4])})" if reasons else "")
            )
    else:
        warnings.append(
            "missing_scientific_evidence: run metadata has no paired-case evidence "
            "summary; legacy promotions should be reviewed manually"
        )

    replay_blocks = _replay_obligation_blocks(
        run.metadata if isinstance(run.metadata, dict) else {}
    )
    checks["replay_obligations"] = replay_blocks["checks"]
    blocking.extend(replay_blocks["blocking"])
    warnings.extend(replay_blocks["warnings"])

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


def _replay_obligation_blocks(metadata: dict[str, Any]) -> dict[str, Any]:
    plan = metadata.get("target_execution_plan")
    if not isinstance(plan, dict):
        plan = {}
    checks: dict[str, Any] = {
        "target_plan_present": bool(plan),
        "required_pack": plan.get("required_pack"),
        "effective_pack": metadata.get("effective_pack"),
    }
    blocking: list[str] = []
    warnings: list[str] = []

    required_pack = str(plan.get("required_pack") or "").strip()
    effective_pack = str(
        metadata.get("effective_pack") or metadata.get("requested_pack") or ""
    ).strip()
    if required_pack and effective_pack and required_pack != effective_pack:
        blocking.append(
            "missing_target_bound_pack: target required pack "
            f"{required_pack!r} but run evaluated pack {effective_pack!r}"
        )

    required_replays = _str_set(plan.get("source_replay_case_ids"))
    replayed = _str_set(metadata.get("replayed_case_ids")) | _result_case_ids(
        metadata.get("replay_results")
    )
    passed = _str_set(metadata.get("passed_replay_case_ids")) | _passed_result_case_ids(
        metadata.get("replay_results")
    )
    failed = _str_set(metadata.get("failed_replay_case_ids")) | (replayed - passed)
    checks["required_replay_case_ids"] = sorted(required_replays)
    checks["replayed_case_ids"] = sorted(replayed)
    checks["passed_replay_case_ids"] = sorted(passed)
    if required_replays:
        missing = sorted(required_replays - replayed)
        if missing:
            blocking.append(
                "missing_replay_reexecution: source replay case(s) were not rerun: "
                + ", ".join(missing)
            )
        not_passing = sorted((required_replays & replayed) - passed)
        if not_passing:
            blocking.append(
                "failed_replay_obligation: source replay case(s) did not pass: "
                + ", ".join(not_passing)
            )

    unresolved_suites = _string_list(metadata.get("unresolved_failed_replay_suites"))
    checks["unresolved_failed_replay_suites"] = unresolved_suites
    if unresolved_suites:
        blocking.append(
            "unresolved_failed_replay_suites: lane has unresolved failed replay suite(s): "
            + ", ".join(unresolved_suites)
        )

    source_candidates = _str_set(plan.get("source_candidate_ids"))
    covered_candidates = _str_set(metadata.get("covered_candidate_ids"))
    checks["source_candidate_ids"] = sorted(source_candidates)
    checks["covered_candidate_ids"] = sorted(covered_candidates)
    if source_candidates and not covered_candidates:
        blocking.append(
            "missing_benchmark_candidate_coverage: source benchmark candidate(s) "
            "had no coverage record: " + ", ".join(sorted(source_candidates))
        )
    elif source_candidates and covered_candidates:
        missing_candidates = sorted(source_candidates - covered_candidates)
        if missing_candidates:
            blocking.append(
                "missing_benchmark_candidate_coverage: source benchmark candidate(s) "
                "were not covered: " + ", ".join(missing_candidates)
            )

    unsupported = _string_list(metadata.get("unsupported_candidate_properties"))
    checks["unsupported_candidate_properties"] = unsupported
    if unsupported:
        blocking.append(
            "unsupported_candidate_properties: candidate properties lack executable "
            "contracts: " + ", ".join(unsupported)
        )

    force_promoted = _string_list(metadata.get("force_promoted_candidate_ids"))
    explicit_review = bool(metadata.get("explicit_candidate_review"))
    checks["force_promoted_candidate_ids"] = force_promoted
    checks["explicit_candidate_review"] = explicit_review
    if force_promoted and not explicit_review:
        blocking.append(
            "force_promoted_candidate_without_review: candidate(s) were force-promoted "
            "without explicit review: " + ", ".join(force_promoted)
        )

    if failed and not required_replays:
        warnings.append(
            "failed_non_required_replay: non-required replay case(s) failed: "
            + ", ".join(sorted(failed)[:6])
        )
    return {"checks": checks, "blocking": blocking, "warnings": warnings}


def _str_set(value: Any) -> set[str]:
    return set(_string_list(value))


def _string_list(value: Any) -> list[str]:
    if isinstance(value, list | tuple | set):
        return [str(item).strip() for item in value if str(item).strip()]
    text = str(value or "").strip()
    return [text] if text else []


def _result_case_ids(value: Any) -> set[str]:
    ids: set[str] = set()
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict):
            continue
        result = item.get("result") if isinstance(item.get("result"), dict) else {}
        case_id = str(result.get("case_id") or item.get("case_id") or "").strip()
        if case_id:
            ids.add(case_id)
    return ids


def _passed_result_case_ids(value: Any) -> set[str]:
    ids: set[str] = set()
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict):
            continue
        result = item.get("result") if isinstance(item.get("result"), dict) else {}
        status = str(item.get("status") or result.get("status") or "").strip()
        passed = bool(result.get("passed")) or status == "passed"
        case_id = str(result.get("case_id") or item.get("case_id") or "").strip()
        if passed and case_id:
            ids.add(case_id)
    return ids


def _scientific_evidence_checks(evidence: Any) -> dict[str, Any] | None:
    if not isinstance(evidence, dict):
        return None
    return {
        "required": bool(evidence.get("required", True)),
        "promotion_ready": bool(evidence.get("promotion_ready")),
        "paired_case_count": evidence.get("paired_case_count"),
        "min_paired_cases": evidence.get("min_paired_cases"),
        "primary_delta": evidence.get("primary_delta"),
        "mean_case_delta": evidence.get("mean_case_delta"),
        "lower_confidence_bound": evidence.get("lower_confidence_bound"),
        "case_win_count": evidence.get("case_win_count"),
        "case_loss_count": evidence.get("case_loss_count"),
        "case_tie_count": evidence.get("case_tie_count"),
        "reasons": list(evidence.get("reasons", []) or []),
    }
