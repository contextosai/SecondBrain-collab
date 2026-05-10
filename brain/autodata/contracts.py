"""Pydantic contracts for AutoData.

Mirrors the ``result.json`` schema and acceptance gates from the AutoData
paper (Kulikov et al., 2026):

* Rubric criteria: positive integer weights, capped at 7 (post meta-opt).
* Acceptance gates (CS-research defaults): weak_avg ≤ 0.65, max_weak ≤ 0.75,
  strong_avg ∈ [0.60, 0.95], gap = strong_avg − weak_avg ≥ 0.20, no
  zero strong scores.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator


# ──────────────────────────────────────────────────────────────────────────────
# Rubric


class RubricCriterion(BaseModel):
    """Single positively-weighted rubric criterion.

    AutoData's meta-optimizer discovered that negative-weight criteria
    destroy strong-solver scores without improving discrimination, and that
    capping weights at 7 prevents single-criterion domination.
    """

    name: str = Field(..., min_length=1, max_length=120)
    description: str = Field(..., min_length=1)
    weight: int = Field(..., ge=1, le=7)


class Rubric(BaseModel):
    criteria: list[RubricCriterion] = Field(..., min_length=1, max_length=12)

    @model_validator(mode="after")
    def _unique_names(self) -> "Rubric":
        names = [c.name.strip().lower() for c in self.criteria]
        if len(set(names)) != len(names):
            raise ValueError("rubric criterion names must be unique")
        return self

    @property
    def total_weight(self) -> int:
        return sum(c.weight for c in self.criteria)


# ──────────────────────────────────────────────────────────────────────────────
# QA item


QuestionType = Literal[
    "factual",
    "reasoning",
    "synthesis",
    "comparison",
    "application",
    "evaluation",
]


class QAItem(BaseModel):
    """One challenger-generated QA candidate."""

    question: str = Field(..., min_length=8)
    context: str = Field(..., min_length=8)
    reference_answer: str = Field(..., min_length=1)
    rubric: Rubric
    question_type: QuestionType = "reasoning"
    reasoning_skills: list[str] = Field(default_factory=list, max_length=8)


# ──────────────────────────────────────────────────────────────────────────────
# Acceptance gates


class AcceptanceCriteria(BaseModel):
    """Numeric gates separating accepted from rejected items.

    Defaults match Section 3 of the AutoData blog (CS-research task).
    """

    weak_avg_max: float = Field(0.65, ge=0.0, le=1.0)
    weak_max_cap: float = Field(0.75, ge=0.0, le=1.0)
    weak_min_nonzero: bool = True

    strong_avg_min: float = Field(0.60, ge=0.0, le=1.0)
    strong_avg_max: float = Field(0.95, ge=0.0, le=1.0)

    gap_min: float = Field(0.20, ge=0.0, le=1.0)

    require_qv_pass: bool = True

    @model_validator(mode="after")
    def _coherent(self) -> "AcceptanceCriteria":
        if self.strong_avg_min >= self.strong_avg_max:
            raise ValueError("strong_avg_min must be < strong_avg_max")
        if self.weak_avg_max >= self.strong_avg_min:
            # Not a hard requirement, but extremely suspicious — warn loudly.
            # We allow it (meta-optimizer may explore unusual configs) but
            # the gap_min should still keep things sane.
            pass
        return self


# ──────────────────────────────────────────────────────────────────────────────
# Solver scoring


class SolverInvocation(BaseModel):
    """One invocation of a solver (weak or strong) on a QA item."""

    response: str
    score: float = Field(..., ge=0.0, le=1.0)
    error: str | None = None


class SolverScores(BaseModel):
    """Aggregated scores from N invocations of one solver tier."""

    invocations: list[SolverInvocation] = Field(..., min_length=1)

    @property
    def average(self) -> float:
        return sum(i.score for i in self.invocations) / len(self.invocations)

    @property
    def maximum(self) -> float:
        return max(i.score for i in self.invocations)

    @property
    def minimum(self) -> float:
        return min(i.score for i in self.invocations)

    @property
    def has_zero(self) -> bool:
        return any(i.score == 0.0 for i in self.invocations)

    @property
    def n(self) -> int:
        return len(self.invocations)


# ──────────────────────────────────────────────────────────────────────────────
# Round trace


class QualityVerifierReport(BaseModel):
    passed: bool
    feedback: str = ""
    issues: list[str] = Field(default_factory=list)


class RoundRecord(BaseModel):
    """One refinement round for a single QA candidate."""

    refinement_round: int = Field(..., ge=1)
    item: QAItem
    qv: QualityVerifierReport
    weak: SolverScores | None = None
    strong: SolverScores | None = None
    accepted: bool = False
    reject_reasons: list[str] = Field(default_factory=list)
    eval_report: str = ""

    @property
    def weak_avg(self) -> float | None:
        return self.weak.average if self.weak else None

    @property
    def strong_avg(self) -> float | None:
        return self.strong.average if self.strong else None

    @property
    def gap(self) -> float | None:
        if self.weak and self.strong:
            return self.strong.average - self.weak.average
        return None


# ──────────────────────────────────────────────────────────────────────────────
# Final per-source result


class AutoDataResult(BaseModel):
    """Result for a single source document, mirroring AutoData's result.json.

    ``final_accepted_round`` is None if the loop exhausted its budget without
    producing an accepted item.
    """

    source_id: str
    source_title: str = ""
    rounds: list[RoundRecord] = Field(default_factory=list)
    final_accepted_round: int | None = None
    total_rounds: int = 0
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @property
    def accepted(self) -> bool:
        return self.final_accepted_round is not None

    @property
    def accepted_item(self) -> QAItem | None:
        if self.final_accepted_round is None:
            return None
        for r in self.rounds:
            if r.refinement_round == self.final_accepted_round:
                return r.item
        return None


# ──────────────────────────────────────────────────────────────────────────────
# Top-level config


class AutoDataConfig(BaseModel):
    """Top-level config for an AutoData run.

    The orchestrator reads this once at construction time.
    """

    weak_provider: str = "ollama"
    weak_model: str | None = None
    strong_provider: str = "anthropic"
    strong_model: str | None = None
    challenger_provider: str = "anthropic"
    challenger_model: str | None = None
    judge_provider: str = "anthropic"
    judge_model: str | None = None
    qv_provider: str = "anthropic"
    qv_model: str | None = None

    weak_invocations: int = Field(3, ge=1, le=16)
    strong_invocations: int = Field(3, ge=1, le=16)

    max_rounds: int = Field(8, ge=1, le=32)
    """Inner-loop budget per source (paper)."""

    acceptance: AcceptanceCriteria = Field(default_factory=AcceptanceCriteria)

    strong_use_cot: bool = True
    """Strong solver gets a chain-of-thought scaffold; weak does not."""

    enable_event_log: bool = True

    @field_validator("weak_invocations", "strong_invocations")
    @classmethod
    def _odd_preferred(cls, v: int) -> int:
        # AutoData uses 3 invocations per tier — odd counts make majority
        # vote unambiguous. We allow even but document the preference.
        return v


__all__ = [
    "AcceptanceCriteria",
    "AutoDataConfig",
    "AutoDataResult",
    "QAItem",
    "QualityVerifierReport",
    "QuestionType",
    "RoundRecord",
    "Rubric",
    "RubricCriterion",
    "SolverInvocation",
    "SolverScores",
]


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def round_to_dict(record: RoundRecord) -> dict[str, Any]:
    """Serialize a round to AutoData's ``result.json`` round shape."""

    return {
        "refinement_round": record.refinement_round,
        "question": record.item.question,
        "context": record.item.context,
        "reference_answer": record.item.reference_answer,
        "rubric": [c.model_dump() for c in record.item.rubric.criteria],
        "question_type": record.item.question_type,
        "reasoning_skills": record.item.reasoning_skills,
        "accepted": record.accepted,
        "quality_verifier_passed": record.qv.passed,
        "quality_verifier_feedback": record.qv.feedback,
        "quality_verifier_issues": record.qv.issues,
        "weak_solver_avg": record.weak_avg,
        "strong_solver_avg": record.strong_avg,
        "gap": record.gap,
        "reject_reasons": record.reject_reasons,
        "eval_report": record.eval_report,
    }


def result_to_dict(result: AutoDataResult) -> dict[str, Any]:
    """Serialize a result to AutoData's ``result.json`` shape."""

    return {
        "source_id": result.source_id,
        "source_title": result.source_title,
        "created_at": result.created_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "rounds": [round_to_dict(r) for r in result.rounds],
        "final_accepted_round": result.final_accepted_round,
        "total_rounds": result.total_rounds,
    }
