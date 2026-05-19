"""Pydantic contracts for the autotune subsystem."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _clean_str_list(value: list[str]) -> list[str]:
    return [item.strip() for item in value if item and item.strip()]


class BudgetSpec(BaseModel):
    wall_clock_sec: int = Field(..., ge=1)
    max_attempts: int = Field(..., ge=1)
    max_cost_usd: float | None = Field(default=None, ge=0.0)
    max_tokens: int | None = Field(default=None, ge=1)


class MetricSpec(BaseModel):
    primary: str
    direction: Literal["max", "min"]


class GuardSpec(BaseModel):
    name: str
    operator: Literal["<=", ">=", "==", "!="] = "<="
    threshold: float | int | bool | str = 0
    direction: Literal["max", "min", "bool"] = "min"


class AcceptanceSpec(BaseModel):
    min_primary_gain: float = Field(default=0.0)
    no_guard_regression: bool = True
    max_lines_added: int | None = Field(default=None, ge=0)
    max_files_touched: int | None = Field(default=None, ge=0)
    complexity_tax_weight: float = Field(default=0.05, ge=0.0)


class BenchmarkPackRef(BaseModel):
    name: str
    stage: Literal["smoke", "core", "regression", "hard", "recent_failures", "full"] = "core"
    max_cases: int | None = Field(default=None, ge=1)
    active: bool = True


class WeightedJudge(BaseModel):
    judge: str
    weight: float = Field(default=1.0, ge=0.0)


class JudgePolicy(BaseModel):
    required_judges: list[str] = Field(default_factory=list)
    weighted_judges: list[WeightedJudge] = Field(default_factory=list)
    pairwise_band: float | None = Field(default=None, ge=0.0)
    min_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    rerun_on_disagreement: bool = False


class ConfirmationPolicy(BaseModel):
    mode: Literal[
        "none",
        "rerun",
        "expanded_pack",
        "pairwise",
        "hybrid",
        "rerun_once",
        "extended_pack",
        "pairwise_repeat",
    ] = "none"
    trigger: Literal["always", "near_threshold_gain", "high_impact_change"] = "near_threshold_gain"
    min_gain_for_skip_confirmation: float = Field(default=0.05, ge=0.0)
    rerun_count: int = Field(default=1, ge=1)
    expanded_pack_name: str | None = None
    require_same_or_better_on_confirmation: bool = True
    max_confirmation_cost: float | None = Field(default=None, ge=0.0)
    max_confirmation_duration_sec: int | None = Field(default=None, ge=1)
    near_threshold_band: float = Field(default=0.0, ge=0.0)
    uncertainty_band: float = Field(default=0.0, ge=0.0)
    required_repeats: int = Field(default=1, ge=1)
    pack: str | None = None

    @model_validator(mode="after")
    def _normalize_legacy_fields(self) -> "ConfirmationPolicy":
        mode_map = {
            "rerun_once": "rerun",
            "extended_pack": "expanded_pack",
            "pairwise_repeat": "pairwise",
        }
        self.mode = mode_map.get(self.mode, self.mode)
        if self.rerun_count == 1 and self.required_repeats != 1:
            self.rerun_count = self.required_repeats
        if self.expanded_pack_name is None and self.pack:
            self.expanded_pack_name = self.pack
        if self.near_threshold_band == 0.0 and self.uncertainty_band != 0.0:
            self.near_threshold_band = self.uncertainty_band
        return self


class SessionDefaults(BaseModel):
    scheduler: Literal["priority", "round_robin"] = "priority"
    pack: str = "smoke"
    max_parallel: int = Field(default=1, ge=1)


class CircuitBreakerSpec(BaseModel):
    failure_threshold: int = Field(default=3, ge=1)
    cooldown_sec: int = Field(default=900, ge=1)
    max_failure_rate: float | None = Field(default=None, ge=0.0, le=1.0)


class LaneSpec(BaseModel):
    name: str
    kind: Literal["retrieval", "prompt", "router", "planner", "worker"]
    description: str | None = None
    mutable_paths: list[str]
    frozen_paths: list[str]
    evaluator: str
    budget: BudgetSpec
    metric: MetricSpec
    guards: list[GuardSpec] = Field(default_factory=list)
    acceptance: AcceptanceSpec
    rollback: Literal["hard_reset", "restore_commit"]
    enabled: bool = True
    tags: list[str] = Field(default_factory=list)
    priority: float = 1.0
    max_parallel_workers: int = Field(default=1, ge=1)
    depends_on: list[str] = Field(default_factory=list)
    invalidated_by: list[str] = Field(default_factory=list)
    benchmark_packs: list[BenchmarkPackRef] = Field(default_factory=list)
    judge_policy: JudgePolicy = Field(default_factory=JudgePolicy)
    confirmation_policy: ConfirmationPolicy | None = None
    idea_sources: list[str] = Field(default_factory=list)
    session_defaults: SessionDefaults | None = None
    circuit_breaker: CircuitBreakerSpec | None = None
    # Free-form per-evaluator configuration. Read by the evaluator at
    # ``evaluate()`` time. Today only ``KernelAgentEvaluator`` consumes
    # this — keys are ``provider`` (e.g. ``"anthropic"``), ``model``
    # (override), ``tool_choice``, ``timeout_s``,
    # ``thinking_budget_tokens``. Empty dict (default) keeps every
    # existing evaluator on its hermetic path. Spec-level config can be
    # overridden per-run via ``SB_KERNEL_AGENT_EVAL_PROVIDER`` and
    # ``SB_KERNEL_AGENT_EVAL_MODEL`` env vars.
    evaluator_config: dict[str, Any] = Field(default_factory=dict)

    @field_validator(
        "mutable_paths", "frozen_paths", "tags", "depends_on", "invalidated_by", "idea_sources"
    )
    @classmethod
    def _strip_paths(cls, value: list[str]) -> list[str]:
        cleaned = _clean_str_list(value)
        if cleaned or value == []:
            return cleaned
        raise ValueError("path list cannot be empty")

    @model_validator(mode="after")
    def _validate_paths(self) -> "LaneSpec":
        if not self.mutable_paths:
            raise ValueError("mutable_paths cannot be empty")
        if not self.frozen_paths:
            raise ValueError("frozen_paths cannot be empty")
        overlap = set(self.mutable_paths) & set(self.frozen_paths)
        if overlap:
            raise ValueError(f"mutable_paths and frozen_paths overlap: {sorted(overlap)}")
        return self


class MutationProposal(BaseModel):
    strategy: str
    summary: str
    files: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class EvaluationCaseDetail(BaseModel):
    case_id: str
    query: str
    score: float = 0.0
    latency_ms: float = 0.0
    top_results: list[str] = Field(default_factory=list)
    relevant_hits: list[str] = Field(default_factory=list)
    output_text: str | None = None
    tools_used: list[str] = Field(default_factory=list)
    schema_valid: bool | None = None
    explanation: str | None = None
    error: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class EvaluationResult(BaseModel):
    primary_metric_name: str
    primary_metric_value: float
    guard_metrics: dict[str, float | int | bool | str] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)
    case_details: list[EvaluationCaseDetail] = Field(default_factory=list)


class AcceptanceDecision(BaseModel):
    accepted: bool
    reasons: list[str] = Field(default_factory=list)
    guard_failures: list[str] = Field(default_factory=list)
    raw_primary_gain: float = 0.0
    normalized_complexity_penalty: float = 0.0
    complexity_penalty: float = 0.0
    effective_primary_gain: float = 0.0


class JudgeResult(BaseModel):
    judge: str
    status: Literal["pass", "fail", "abstain"]
    score: float = 0.0
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    explanation: str = ""
    details: dict[str, Any] = Field(default_factory=dict)
    required: bool = False
    weight: float = Field(default=1.0, ge=0.0)


class EnsembleResult(BaseModel):
    accepted: bool
    required_passed: bool
    score: float = 0.0
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    disagreement: bool = False
    reasons: list[str] = Field(default_factory=list)
    judges: list[JudgeResult] = Field(default_factory=list)


class RunProvenanceRef(BaseModel):
    source_type: Literal[
        "repl_transcript",
        "event_log",
        "tool_trace",
        "run_case",
        "environment_episode",
        "quality_replay_case",
        "other",
    ]
    source_ref: str
    session_id: str | None = None
    trace_id: str | None = None
    event_id: str | None = None
    message_ids: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class PromptExecutionTraceSummary(BaseModel):
    session_id: str
    tool_calls: list[str] = Field(default_factory=list)
    local_citations: list[str] = Field(default_factory=list)
    web_citations: list[str] = Field(default_factory=list)
    output_preview: str = ""
    schema_valid: bool | None = None
    latency_ms: float = 0.0
    token_usage: int | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class ConfirmationAttempt(BaseModel):
    attempt_id: str
    run_id: str
    lane: str
    mode: Literal["rerun", "expanded_pack", "pairwise", "hybrid"]
    pack: str | None = None
    started_at: datetime = Field(default_factory=_utc_now)
    finished_at: datetime | None = None
    status: Literal["pending", "passed", "failed", "error"] = "pending"
    primary_metric_value: float | None = None
    guard_metrics: dict[str, float | int | bool | str] = Field(default_factory=dict)
    judge_summary: EnsembleResult | None = None
    reason: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class ConfirmationResult(BaseModel):
    triggered: bool = False
    policy: ConfirmationPolicy | None = None
    status: Literal["not_required", "passed", "failed", "skipped"] = "not_required"
    basis: str | None = None
    consistent: bool | None = None
    attempts: list[ConfirmationAttempt] = Field(default_factory=list)
    final_metric_value: float | None = None
    final_guard_metrics: dict[str, float | int | bool | str] = Field(default_factory=dict)
    reasons: list[str] = Field(default_factory=list)


class ChangeSummary(BaseModel):
    files: list[str] = Field(default_factory=list)
    config_changes: dict[str, tuple[Any, Any]] = Field(default_factory=dict)
    prompt_sections_changed: list[str] = Field(default_factory=list)
    semantic_summary: list[str] = Field(default_factory=list)
    attribution_hints: list[str] = Field(default_factory=list)


class CandidateRun(BaseModel):
    run_id: str
    lane: str
    started_at: datetime = Field(default_factory=_utc_now)
    finished_at: datetime | None = None
    status: Literal[
        "pending",
        "provisional_win",
        "confirmation_running",
        "kept",
        "reverted",
        "failed",
        "timeout",
    ]
    parent_commit: str
    candidate_commit: str
    candidate_branch: str | None = None
    primary_metric_name: str
    primary_metric_value: float | None = None
    guard_metrics: dict[str, float | int | bool | str] = Field(default_factory=dict)
    idea_summary: str
    diff_summary: list[str] = Field(default_factory=list)
    diff_text: str | None = None
    files_touched: list[str] = Field(default_factory=list)
    lines_added: int = 0
    lines_removed: int = 0
    token_usage: int | None = None
    model: str | None = None
    duration_sec: float = 0.0
    failure_reason: str | None = None
    failure_class: str | None = None
    baseline_primary_value: float | None = None
    raw_primary_gain: float | None = None
    effective_primary_gain: float | None = None
    complexity_penalty: float | None = None
    artifact_path: str | None = None
    session_id: str | None = None
    idea_id: str | None = None
    pack: str | None = None
    worker_id: str | None = None
    worktree_path: str | None = None
    worktree_branch: str | None = None
    judge_summary: EnsembleResult | None = None
    confirmation_result: ConfirmationResult | None = None
    change_summary: ChangeSummary | None = None
    trace_id: str | None = None
    blocked_stage: str | None = None
    blocked_reason: str | None = None
    cognitive_summary: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)


class LaneState(BaseModel):
    lane: str
    baseline_primary_value: float | None = None
    best_primary_value: float | None = None
    best_run_id: str | None = None
    accepted_commit: str | None = None
    accepted_branch: str | None = None
    last_run_id: str | None = None
    promoted_run_id: str | None = None
    dependency_invalidated_at: datetime | None = None
    dependency_reason: str | None = None
    updated_at: datetime = Field(default_factory=_utc_now)


class LaneReport(BaseModel):
    lane: str
    baseline_primary_value: float | None = None
    best_primary_value: float | None = None
    best_run_id: str | None = None
    best_commit: str | None = None
    kept_count: int = 0
    reverted_count: int = 0
    failed_count: int = 0
    average_duration_sec: float = 0.0
    recent_runs: list[CandidateRun] = Field(default_factory=list)
    guard_metric_averages: dict[str, float] = Field(default_factory=dict)
    active_benchmark_counts: dict[str, int] = Field(default_factory=dict)
    benchmark_source_counts: dict[str, int] = Field(default_factory=dict)
    benchmark_origin_counts: dict[str, int] = Field(default_factory=dict)
    active_case_origin_counts: dict[str, int] = Field(default_factory=dict)
    candidate_status_counts: dict[str, int] = Field(default_factory=dict)
    failure_type_counts: dict[str, int] = Field(default_factory=dict)
    confirmation_required_count: int = 0
    confirmation_passed_count: int = 0
    confirmation_failed_count: int = 0
    benchmark_pressure: dict[str, Any] = Field(default_factory=dict)
    atman_reflection: dict[str, Any] = Field(default_factory=dict)


class LaneValidationResult(BaseModel):
    lane: str
    ok: bool = True
    issues: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    git_root: str | None = None
    clean_worktree: bool | None = None


class RunBatchResult(BaseModel):
    lane: str
    base_ref: str
    attempts_requested: int
    attempts_completed: int
    best_run_id: str | None = None
    best_primary_value: float | None = None
    session_id: str | None = None
    runs: list[CandidateRun] = Field(default_factory=list)


class SchedulerDecision(BaseModel):
    scheduler: str
    lane: str
    score: float
    reasons: list[str] = Field(default_factory=list)
    session_id: str | None = None


class ResearchSession(BaseModel):
    session_id: str
    title: str
    created_at: datetime = Field(default_factory=_utc_now)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    objective: str | None = None
    lanes: list[str] = Field(default_factory=list)
    scheduler: Literal["priority", "round_robin"] = "priority"
    max_duration_sec: int = Field(default=1800, ge=1)
    max_total_cost: float | None = Field(default=None, ge=0.0)
    max_total_runs: int = Field(default=10, ge=1)
    notes: str | None = None
    status: Literal["created", "running", "paused", "completed", "failed"] = "created"
    summary: str | None = None
    lane_budgets: dict[str, int] = Field(default_factory=dict)
    pack: str = "smoke"
    max_parallel: int = Field(default=1, ge=1)
    pinned_lanes: list[str] = Field(default_factory=list)
    deprioritized_lanes: list[str] = Field(default_factory=list)


class IdeaRecord(BaseModel):
    idea_id: str
    lane: str
    created_at: datetime = Field(default_factory=_utc_now)
    source: Literal["human", "model", "imported", "derived"]
    title: str
    hypothesis: str
    expected_effect: str | None = None
    mutation_strategy: str
    target_files: list[str] = Field(default_factory=list)
    status: Literal["proposed", "tried", "kept", "rejected", "paused"] = "proposed"
    related_runs: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    priority: float = 1.0

    @field_validator("target_files", "related_runs", "tags")
    @classmethod
    def _clean_lists(cls, value: list[str]) -> list[str]:
        return _clean_str_list(value)


class BenchmarkCase(BaseModel):
    case_id: str
    lane: str
    pack: str
    source: str
    query: str
    source_candidate_id: str | None = None
    origin: Literal["real_failure", "synthetic", "manual", "derived"] = "synthetic"
    enrichment_status: Literal["pending", "partial", "complete", "not_needed"] = "complete"
    expected_outputs: list[str] = Field(default_factory=list)
    expected_refs: list[str] = Field(default_factory=list)
    expected_properties: list[str] = Field(default_factory=list)
    forbidden_properties: list[str] = Field(default_factory=list)
    expected_tools: list[str] = Field(default_factory=list)
    allowed_tools: list[str] = Field(default_factory=list)
    forbidden_tools: list[str] = Field(default_factory=list)
    expected_route: str | None = None
    output_schema: str | None = None
    provenance: RunProvenanceRef | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    severity: int = Field(default=1, ge=1, le=5)
    difficulty_score: float = Field(default=0.0, ge=0.0)
    reviewed_by_human: bool = False
    review_notes: str | None = None
    tags: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=_utc_now)
    promoted_at: datetime | None = None
    active: bool = True
    pack_history: list[str] = Field(default_factory=list)

    @field_validator(
        "expected_outputs",
        "expected_refs",
        "expected_properties",
        "forbidden_properties",
        "expected_tools",
        "allowed_tools",
        "forbidden_tools",
        "tags",
        "pack_history",
    )
    @classmethod
    def _clean_case_lists(cls, value: list[str]) -> list[str]:
        return _clean_str_list(value)


class BenchmarkCandidate(BaseModel):
    candidate_id: str
    lane: str
    created_at: datetime = Field(default_factory=_utc_now)
    source: str
    query: str
    source_type: Literal[
        "repl_transcript",
        "event_log",
        "tool_trace",
        "run_case",
        "environment_episode",
        "quality_replay_case",
        "other",
    ] = "run_case"
    source_ref: str | None = None
    user_input: str | None = None
    normalized_input: str | None = None
    origin: Literal["real_failure", "synthetic", "manual", "derived"] = "derived"
    enrichment_status: Literal["pending", "partial", "complete", "not_needed"] = "pending"
    expected_outputs: list[str] = Field(default_factory=list)
    expected_refs: list[str] = Field(default_factory=list)
    expected_properties: list[str] = Field(default_factory=list)
    forbidden_properties: list[str] = Field(default_factory=list)
    expected_tools: list[str] = Field(default_factory=list)
    allowed_tools: list[str] = Field(default_factory=list)
    forbidden_tools: list[str] = Field(default_factory=list)
    expected_route: str | None = None
    output_schema: str | None = None
    observed_output_summary: str | None = None
    observed_tool_trace_summary: str | None = None
    failure_type: Literal[
        "wrong_tool",
        "missing_tool",
        "schema_violation",
        "bad_answer",
        "incomplete_answer",
        "unnecessary_tooling",
        "timeout",
        "retrieval_miss",
        "unsafe_action_block",
        "contradiction",
        "other",
    ] = "other"
    failure_reason: str | None = None
    provenance: RunProvenanceRef | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    severity: int = Field(default=1, ge=1, le=5)
    difficulty_score: float = Field(default=0.0, ge=0.0)
    reviewed_by_human: bool = False
    tags: list[str] = Field(default_factory=list)
    status: Literal[
        "proposed",
        "pending_triage",
        "triaged",
        "needs_enrichment",
        "accepted",
        "rejected",
        "promoted",
        "duplicate",
    ] = "pending_triage"
    resolved_by_run_id: str | None = None
    resolved_at: datetime | None = None
    resolution_status: Literal[
        "open",
        "fixed",
        "still_failing",
        "invalid",
        "superseded",
    ] = "open"
    resolution_evidence: dict[str, Any] = Field(default_factory=dict)
    duplicate_of: str | None = None
    dedupe_key: str | None = None
    review_notes: str | None = None
    run_id: str | None = None
    decided_at: datetime | None = None
    decided_by: str | None = None
    decision_notes: str | None = None
    pack_suggestions: list[str] = Field(default_factory=list)

    @field_validator(
        "expected_outputs",
        "expected_refs",
        "expected_properties",
        "forbidden_properties",
        "expected_tools",
        "allowed_tools",
        "forbidden_tools",
        "tags",
        "pack_suggestions",
    )
    @classmethod
    def _clean_candidate_lists(cls, value: list[str]) -> list[str]:
        return _clean_str_list(value)


class LaneHealth(BaseModel):
    lane: str
    updated_at: datetime = Field(default_factory=_utc_now)
    status: Literal["healthy", "paused", "invalidated", "degraded"] = "healthy"
    failure_streak: int = 0
    recent_failure_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    active_runs: int = 0
    active_worktrees: int = 0
    total_runs: int = 0
    total_failures: int = 0
    last_failure_class: str | None = None
    paused_until: datetime | None = None
    notes: list[str] = Field(default_factory=list)
    invalidated_by: list[str] = Field(default_factory=list)
    benchmark_pressure: dict[str, Any] = Field(default_factory=dict)
    atman_reflection: dict[str, Any] = Field(default_factory=dict)


class PromotionBundle(BaseModel):
    promotion_id: str
    created_at: datetime = Field(default_factory=_utc_now)
    lane: str
    session_id: str | None = None
    run_id: str
    best_commit: str
    parent_commit: str
    metrics_before: dict[str, Any] = Field(default_factory=dict)
    metrics_after: dict[str, Any] = Field(default_factory=dict)
    benchmark_results: dict[str, Any] = Field(default_factory=dict)
    judge_summary: dict[str, Any] = Field(default_factory=dict)
    risk_notes: list[str] = Field(default_factory=list)
    impacted_lanes: list[str] = Field(default_factory=list)
    diff_summary: list[str] = Field(default_factory=list)
    reproduction_commands: list[str] = Field(default_factory=list)
    checklist: list[str] = Field(default_factory=list)
    review_state: Literal["pending_review", "approved", "rejected", "deferred"] = "pending_review"
    decided_at: datetime | None = None
    decided_by: str | None = None
    decision_notes: str | None = None
    review_priority: float = Field(default=0.0, ge=0.0)
    confirmation_status: Literal["not_required", "passed", "failed", "skipped"] | None = None
    artifact_path: str | None = None


class WorktreeLease(BaseModel):
    lease_id: str
    lane: str
    run_id: str
    session_id: str | None = None
    created_at: datetime = Field(default_factory=_utc_now)
    released_at: datetime | None = None
    status: Literal["active", "released", "leaked"] = "active"
    parent_commit: str
    branch: str | None = None
    worktree_path: str | None = None
    dry_run: bool = False
    worker_id: str | None = None


class AutotuneStatus(BaseModel):
    generated_at: datetime = Field(default_factory=_utc_now)
    lanes: list[LaneHealth] = Field(default_factory=list)
    sessions: list[ResearchSession] = Field(default_factory=list)
    promotions: list[PromotionBundle] = Field(default_factory=list)
    active_worktrees: list[WorktreeLease] = Field(default_factory=list)
