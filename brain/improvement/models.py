"""Models for the continuous conversation improvement loop."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _clean_str_list(value: list[str]) -> list[str]:
    return [item.strip() for item in value if item and item.strip()]


ImprovementRoute = Literal[
    "repl_prompt",
    "vault_retrieval",
    "tools_policy_manual",
    "runtime_manual",
    "needs_review",
]

ImprovementSourceKind = Literal["real_failure", "synthetic_guard"]
ImprovementDecisionState = Literal["approved", "deferred", "rejected"]
ImprovementBatchStatus = Literal["intake_complete", "running", "completed", "failed"]
ImprovementCaseOutcome = Literal["fixed", "no_change", "regressed", "manual_followup"]


class ConversationJudgeScores(BaseModel):
    helpfulness: float = Field(default=0.0, ge=0.0, le=100.0)
    groundedness: float = Field(default=0.0, ge=0.0, le=100.0)
    tool_restraint: float = Field(default=0.0, ge=0.0, le=100.0)
    clarity: float = Field(default=0.0, ge=0.0, le=100.0)
    overall_quality: float = Field(default=0.0, ge=0.0, le=100.0)
    average: float = Field(default=0.0, ge=0.0, le=100.0)
    bottleneck: str = ""
    rationale: str = ""


class SessionImprovementIteration(BaseModel):
    iteration: int = Field(ge=0)
    run_id: str
    status: str
    deterministic_score: float | None = Field(default=None, ge=0.0, le=100.0)
    llm_judge_average: float | None = Field(default=None, ge=0.0, le=100.0)
    judge_scores: ConversationJudgeScores | None = None
    replay_passed: bool | None = None
    replay_score: float | None = None
    guard_regressed: bool = False
    thresholds_met: bool = False
    candidate_commit: str | None = None
    notes: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("notes")
    @classmethod
    def _clean_notes(cls, value: list[str]) -> list[str]:
        return _clean_str_list(value)


class SessionImprovementSummary(BaseModel):
    session_id: str
    route: ImprovementRoute
    lane: str | None = None
    source_case_id: str | None = None
    metric_threshold: float = Field(default=90.0, ge=0.0, le=100.0)
    judge_threshold: float = Field(default=90.0, ge=0.0, le=100.0)
    baseline_deterministic_score: float | None = Field(default=None, ge=0.0, le=100.0)
    baseline_judge: ConversationJudgeScores | None = None
    thresholds_met: bool = False
    best_iteration: int | None = None
    iterations: list[SessionImprovementIteration] = Field(default_factory=list)
    remaining_risks: list[str] = Field(default_factory=list)
    synthetic_guard_summary: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("remaining_risks")
    @classmethod
    def _clean_risks(cls, value: list[str]) -> list[str]:
        return _clean_str_list(value)


class ImprovementCase(BaseModel):
    improvement_case_id: str
    batch_id: str
    created_at: datetime = Field(default_factory=_utc_now)
    source_kind: ImprovementSourceKind
    source_candidate_id: str | None = None
    synthetic_suite_name: str | None = None
    synthetic_case_id: str | None = None
    guard_only: bool = False
    route: ImprovementRoute
    route_reason: str
    route_confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    priority_score: float = 0.0
    auto_runnable: bool = False
    lane: str | None = None
    query: str
    severity: int = Field(default=1, ge=1, le=5)
    failure_type: str | None = None
    provenance: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    replay_artifact_path: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("tags")
    @classmethod
    def _clean_tags(cls, value: list[str]) -> list[str]:
        return _clean_str_list(value)


class ImprovementBatch(BaseModel):
    batch_id: str
    created_at: datetime = Field(default_factory=_utc_now)
    status: ImprovementBatchStatus = "intake_complete"
    real_session_limit: int = Field(default=25, ge=1)
    recent_event_limit: int = Field(default=50, ge=1)
    synthetic_guards: list[str] = Field(default_factory=list)
    synthetic_pack: str = "smoke"
    notes: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("synthetic_guards")
    @classmethod
    def _clean_synthetic_guards(cls, value: list[str]) -> list[str]:
        return _clean_str_list(value)


class ImprovementDecision(BaseModel):
    decision_id: str
    batch_id: str
    improvement_case_id: str
    decided_at: datetime = Field(default_factory=_utc_now)
    decision: ImprovementDecisionState
    decided_by: str = "manual"
    notes: str | None = None


class ImprovementCaseResult(BaseModel):
    improvement_case_id: str
    route: ImprovementRoute
    decision: ImprovementDecisionState | None = None
    outcome: ImprovementCaseOutcome
    baseline_passed: bool | None = None
    candidate_passed: bool | None = None
    notes: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class ImprovementRouteRun(BaseModel):
    route: ImprovementRoute
    lane: str | None = None
    auto_runnable: bool = False
    status: Literal["completed", "failed", "manual_only"] = "completed"
    baseline_metric: float | None = None
    candidate_metric: float | None = None
    benchmark_pack: str | None = None
    run_id: str | None = None
    report_path: str | None = None
    guard_regressed: bool = False
    replay_regressed: bool = False
    synthetic_guard_summary: dict[str, Any] = Field(default_factory=dict)
    replay_summary: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ImprovementRunReport(BaseModel):
    run_id: str
    batch_id: str
    created_at: datetime = Field(default_factory=_utc_now)
    finished_at: datetime | None = None
    status: Literal["completed", "failed"] = "completed"
    artifacts_dir: str
    intake_path: str
    route_runs: list[ImprovementRouteRun] = Field(default_factory=list)
    case_results: list[ImprovementCaseResult] = Field(default_factory=list)
    session_summary: SessionImprovementSummary | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
