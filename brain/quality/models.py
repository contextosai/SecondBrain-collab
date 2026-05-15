"""Canonical quality-domain models for observability and evals."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


GateValue = Literal["ALLOW", "DEGRADE", "HITL", "BLOCK"]


class QualityRunRef(BaseModel):
    quality_run_id: str
    trace_id: str | None = None
    session_id: str | None = None
    run_id: str | None = None
    route: str | None = None
    lane: str | None = None
    source_kind: str = ""


class QualityDimensions(BaseModel):
    completion_rate: float | None = None
    failure_rate: float | None = None
    blocked_rate: float | None = None
    latency_p50_ms: float | None = None
    latency_p95_ms: float | None = None
    retrieval_quality: float | None = None
    groundedness: float | None = None
    faithfulness: float | None = None
    tool_correctness: float | None = None
    tool_restraint: float | None = None
    clarity: float | None = None
    overall_score: float | None = None


class QualitySignal(BaseModel):
    signal_id: str
    family: str
    source_type: str
    source_kind: str
    name: str
    status: str = "unknown"
    score: float | None = None
    weight: float = 1.0
    ts: str = Field(default_factory=utc_now)
    quality_run_id: str | None = None
    trace_id: str | None = None
    session_id: str | None = None
    run_id: str | None = None
    batch_id: str | None = None
    route: str | None = None
    lane: str | None = None
    suite_id: str | None = None
    task_family: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class QualityRunSummary(BaseModel):
    quality_run_id: str
    ref: QualityRunRef
    status: str = "unknown"
    gate: GateValue | None = None
    overall_score: float = 0.0
    dimensions: QualityDimensions = Field(default_factory=QualityDimensions)
    source_kinds: list[str] = Field(default_factory=list)
    regression_flags: list[str] = Field(default_factory=list)
    signal_count: int = 0
    event_count: int = 0
    tool_call_count: int = 0
    approvals_count: int = 0
    latest_update: str = Field(default_factory=utc_now)
    title: str = ""
    subtitle: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


class QualitySuiteSummary(BaseModel):
    suite_id: str
    family: str
    suite_name: str
    status: str
    total: int = 0
    passed: int = 0
    failed: int = 0
    avg_score: float = 0.0
    coverage_targets: list[str] = Field(default_factory=list)
    updated_at: str = Field(default_factory=utc_now)
    metadata: dict[str, Any] = Field(default_factory=dict)


class QualityReplayCase(BaseModel):
    case_id: str
    source_quality_run_id: str
    trace_id: str | None = None
    session_id: str | None = None
    route: str | None = None
    lane: str | None = None
    eval_family: str = "scenario"
    target_suite: str = "internal_replay"
    status: str = "proposed"
    priority: float = 0.0
    failure_signatures: list[str] = Field(default_factory=list)
    why: str = ""
    eval_run_id: str | None = None
    created_at: str | None = None
    promoted_at: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class QualityImprovementIssue(BaseModel):
    issue_id: str
    title: str
    status: str = "open"
    severity: str = "medium"
    recurrence_count: int = 1
    route: str | None = None
    lane: str | None = None
    target_suite: str = "internal_replay"
    source_quality_run_ids: list[str] = Field(default_factory=list)
    replay_case_ids: list[str] = Field(default_factory=list)
    trace_ids: list[str] = Field(default_factory=list)
    session_ids: list[str] = Field(default_factory=list)
    failure_signatures: list[str] = Field(default_factory=list)
    suspected_root_cause: str = ""
    candidate_fix: str = ""
    proposed_online_evaluator: dict[str, Any] = Field(default_factory=dict)
    proposed_offline_replay_cases: list[str] = Field(default_factory=list)
    gate_status: GateValue | None = None
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    created_at: str = Field(default_factory=utc_now)
    updated_at: str = Field(default_factory=utc_now)
    metadata: dict[str, Any] = Field(default_factory=dict)


class QualityGateDecision(BaseModel):
    gate_id: str
    gate: GateValue
    relevant_surface: str = "all"
    total_traces: int = 0
    failure_rate: float = 0.0
    blocked_rate: float = 0.0
    recursive_budget_block_count: int = 0
    recursive_budget_block_rate: float = 0.0
    p95_latency_ms: int = 0
    reasons: list[str] = Field(default_factory=list)
    metrics: dict[str, Any] = Field(default_factory=dict)
    updated_at: str = Field(default_factory=utc_now)


class QualityCoverageRow(BaseModel):
    surface: str
    route_or_lane: str
    source_of_truth: str
    deterministic_checks: list[str] = Field(default_factory=list)
    judge_checks: list[str] = Field(default_factory=list)
    scenario_checks: list[str] = Field(default_factory=list)
    release_gate_inputs: list[str] = Field(default_factory=list)
    coverage_gap: bool = False


class QualityGateInput(BaseModel):
    relevant_surface: str = "all"
    trace_rows: list[dict[str, Any]] = Field(default_factory=list)
    trace_coverage: dict[str, Any] = Field(default_factory=dict)
    suites: list[QualitySuiteSummary] = Field(default_factory=list)
    judge_scores: dict[str, float] = Field(default_factory=dict)
    regression_flags: list[str] = Field(default_factory=list)
