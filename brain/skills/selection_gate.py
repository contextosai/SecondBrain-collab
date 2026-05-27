"""Selection-gate helpers for SkillOpt-style candidate skills."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

SCHEMA_VERSION = "secondbrain.skill_selection_gate.v1"
REJECTED_BUFFER_SCHEMA_VERSION = "secondbrain.skill_rejected_edit_buffer.v1"
GateReason = Literal["strict_improvement", "tie_rejected", "score_regressed"]


@dataclass(frozen=True)
class SkillSelectionGateResult:
    """Strict held-out selection result for one candidate skill."""

    baseline_score: float
    candidate_score: float
    accepted: bool
    reason: GateReason
    min_delta: float = 0.0

    @property
    def delta(self) -> float:
        return self.candidate_score - self.baseline_score

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "policy": "strictly_improves_selection_score",
            "baseline_score": self.baseline_score,
            "candidate_score": self.candidate_score,
            "delta": round(self.delta, 12),
            "min_delta": self.min_delta,
            "accepted": self.accepted,
            "reason": self.reason,
        }


def evaluate_selection_gate(
    *,
    baseline_score: float,
    candidate_score: float,
    min_delta: float = 0.0,
) -> SkillSelectionGateResult:
    """Return a strict improvement gate result.

    A candidate must exceed baseline by more than ``min_delta``. Ties and
    smaller deltas are explicit rejections so rejected edits remain useful
    negative feedback.
    """
    baseline = _finite_score(baseline_score, "baseline_score")
    candidate = _finite_score(candidate_score, "candidate_score")
    threshold = max(0.0, _finite_score(min_delta, "min_delta"))
    delta = candidate - baseline
    if delta > threshold:
        return SkillSelectionGateResult(
            baseline_score=baseline,
            candidate_score=candidate,
            min_delta=threshold,
            accepted=True,
            reason="strict_improvement",
        )
    reason: GateReason = "tie_rejected" if abs(delta) <= threshold else "score_regressed"
    return SkillSelectionGateResult(
        baseline_score=baseline,
        candidate_score=candidate,
        min_delta=threshold,
        accepted=False,
        reason=reason,
    )


def build_rejected_edit_buffer_entry(
    *,
    skill: dict[str, Any],
    gate: SkillSelectionGateResult,
    candidate: dict[str, Any] | None = None,
    edit_report: dict[str, Any] | None = None,
    failure_patterns: list[str] | None = None,
    created_at: str | None = None,
) -> dict[str, Any]:
    """Build a rejected-edit buffer entry from a failed selection gate."""
    if gate.accepted:
        raise ValueError("accepted candidates do not produce rejected-edit buffer entries")
    return {
        "schema_version": REJECTED_BUFFER_SCHEMA_VERSION,
        "created_at": created_at or datetime.now(UTC).isoformat(),
        "skill": dict(skill),
        "candidate": dict(candidate or {}),
        "gate": gate.to_dict(),
        "failure_patterns": list(failure_patterns or []),
        "edit_report": dict(edit_report or {}),
    }


def _finite_score(value: float, name: str) -> float:
    score = float(value)
    if not math.isfinite(score):
        raise ValueError(f"{name} must be finite")
    return score


__all__ = [
    "REJECTED_BUFFER_SCHEMA_VERSION",
    "SCHEMA_VERSION",
    "SkillSelectionGateResult",
    "build_rejected_edit_buffer_entry",
    "evaluate_selection_gate",
]
