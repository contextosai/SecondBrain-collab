"""Task graph models — heuristic TaskGraph/TaskStep + LLM-directed Plan/Critique."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from brain.institutional.models import (
    AgentRole,
    DecisionRight,
    ReasoningMode,
    ReconciliationStatus,
)


class TaskStep(BaseModel):
    step_id: str
    title: str
    description: str = ""
    dependencies: list[str] = Field(default_factory=list)
    tool_requirements: list[str] = Field(default_factory=list)
    owner_role: AgentRole = AgentRole.EXECUTOR
    decision_right: DecisionRight = DecisionRight.EXECUTE
    write_action: bool = False
    risk_level: Literal["low", "medium", "high"] = "low"
    status: Literal["pending", "running", "completed", "blocked", "failed"] = "pending"
    approval_gate: str | None = None
    challenge_refs: list[str] = Field(default_factory=list)
    verification_refs: list[str] = Field(default_factory=list)
    uncertainty: list[str] = Field(default_factory=list)
    contradictions: list[str] = Field(default_factory=list)
    reconciliation_status: ReconciliationStatus = ReconciliationStatus.NONE
    output: dict | None = None


class TaskGraph(BaseModel):
    task_graph_id: str
    goal: str
    mode: ReasoningMode = ReasoningMode.DELIBERATIVE
    owner_role: AgentRole = AgentRole.ORCHESTRATOR
    decision_right: DecisionRight = DecisionRight.PROPOSE
    risk_level: Literal["low", "medium", "high"] = "low"
    status: Literal["planned", "running", "completed", "failed", "blocked"] = "planned"
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    approval_gate: str | None = None
    evidence_refs: list[str] = Field(default_factory=list)
    challenge_refs: list[str] = Field(default_factory=list)
    verification_refs: list[str] = Field(default_factory=list)
    uncertainty: list[str] = Field(default_factory=list)
    contradictions: list[str] = Field(default_factory=list)
    reconciliation_status: ReconciliationStatus = ReconciliationStatus.NONE
    metadata: dict = Field(default_factory=dict)
    steps: list[TaskStep] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# LLM-directed plan contracts (used by LLMPlanner + AgenticRuntime)
# ---------------------------------------------------------------------------


class PlanStep(BaseModel):
    """A single step in an LLM-generated Plan."""

    step_id: str = Field(default_factory=lambda: f"step_{uuid4().hex[:8]}")
    description: str
    tool_id: str | None = None
    args: dict[str, Any] = Field(default_factory=dict)
    depends_on: list[str] = Field(default_factory=list)
    success_criteria: str = ""
    estimated_tokens: int = 0
    owner_role: AgentRole = AgentRole.EXECUTOR
    decision_right: DecisionRight = DecisionRight.EXECUTE
    approval_gate: str | None = None


class Plan(BaseModel):
    """LLM-generated execution plan."""

    plan_id: str = Field(default_factory=lambda: f"plan_{uuid4().hex[:12]}")
    goal: str
    mode: ReasoningMode = ReasoningMode.DELIBERATIVE
    owner_role: AgentRole = AgentRole.PLANNER
    decision_right: DecisionRight = DecisionRight.PROPOSE
    steps: list[PlanStep] = Field(default_factory=list)
    stop_conditions: list[str] = Field(default_factory=list)
    max_iterations: int = 5
    evidence_refs: list[str] = Field(default_factory=list)
    challenge_refs: list[str] = Field(default_factory=list)
    verification_refs: list[str] = Field(default_factory=list)
    uncertainty: list[str] = Field(default_factory=list)
    contradictions: list[str] = Field(default_factory=list)
    reconciliation_status: ReconciliationStatus = ReconciliationStatus.NONE
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class StepArtifact(BaseModel):
    """Result of executing a single PlanStep."""

    step_id: str
    tool_result: dict[str, Any] | None = None
    text_output: str = ""
    ok: bool = True
    error: str | None = None
    owner_role: AgentRole = AgentRole.EXECUTOR


class Critique(BaseModel):
    """Critic's evaluation of plan artifacts against success criteria."""

    plan_id: str
    passed: bool
    owner_role: AgentRole = AgentRole.CRITIC
    decision_right: DecisionRight = DecisionRight.CHALLENGE
    failures: list[str] = Field(default_factory=list)
    repair_steps: list[PlanStep] = Field(default_factory=list)  # bounded: max 3
    constitutional_issues: list[str] = Field(default_factory=list)


class AgentContextJournalEntry(BaseModel):
    """Structured working memory entry for long-running agentic runs."""

    entry_id: str = Field(default_factory=lambda: f"journal_{uuid4().hex[:10]}")
    entry_type: Literal[
        "decision",
        "observation",
        "finding",
        "question",
        "action",
        "hypothesis",
    ]
    text: str
    priority: Literal["low", "medium", "high", "critical"] = "medium"
    phase: str = "run"
    round_number: int = 0
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    refs: list[str] = Field(default_factory=list)
    source: str = "agentic_runtime"


class AgentContextReviewFinding(BaseModel):
    """Credibility-scored finding derived from executed agentic work."""

    finding_id: str = Field(default_factory=lambda: f"finding_{uuid4().hex[:10]}")
    text: str
    credibility: float = Field(ge=0.0, le=1.0)
    label: Literal[
        "trustworthy",
        "highly_plausible",
        "plausible",
        "speculative",
        "misguided",
    ]
    evidence_refs: list[str] = Field(default_factory=list)
    source_step_ids: list[str] = Field(default_factory=list)
    contradictions: list[str] = Field(default_factory=list)
    rationale: str = ""


class AgentContextTimelineEvent(BaseModel):
    """Deduplicated chronological event retained from credible findings."""

    event_id: str = Field(default_factory=lambda: f"event_{uuid4().hex[:10]}")
    text: str
    round_number: int = 0
    credibility: float = Field(ge=0.0, le=1.0)
    evidence_refs: list[str] = Field(default_factory=list)
    source_finding_ids: list[str] = Field(default_factory=list)


class AgentContextChannels(BaseModel):
    """Compact state channels that replace unbounded run history."""

    journal: list[AgentContextJournalEntry] = Field(default_factory=list)
    review: list[AgentContextReviewFinding] = Field(default_factory=list)
    timeline: list[AgentContextTimelineEvent] = Field(default_factory=list)
    timeline_confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    timeline_summary: str = ""
    gaps: list[str] = Field(default_factory=list)
    updated_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class AgenticRunRecord(BaseModel):
    """Complete record of one AgenticRuntime.run() execution."""

    run_id: str = Field(default_factory=lambda: f"ag_{uuid4().hex[:12]}")
    goal: str
    plan: Plan
    artifacts: list[StepArtifact] = Field(default_factory=list)
    critique: Critique
    mode: ReasoningMode = ReasoningMode.DELIBERATIVE
    owner_role: AgentRole = AgentRole.ORCHESTRATOR
    decision_right: DecisionRight = DecisionRight.PROPOSE
    approval_gate: str | None = None
    evidence_refs: list[str] = Field(default_factory=list)
    challenge_refs: list[str] = Field(default_factory=list)
    verification_refs: list[str] = Field(default_factory=list)
    uncertainty: list[str] = Field(default_factory=list)
    contradictions: list[str] = Field(default_factory=list)
    reconciliation_status: ReconciliationStatus = ReconciliationStatus.NONE
    institutional_artifacts: dict[str, Any] = Field(default_factory=dict)
    context_channels: AgentContextChannels = Field(default_factory=AgentContextChannels)
    final_answer: str = ""
    episode_summary: str = ""
    total_tokens: int = 0
    wall_ms: int = 0
    dry_run: bool = False
    iterations: int = 1
    parallel_steps: int = 0  # steps dispatched concurrently (across all waves)


class AgenticPlanError(RuntimeError):
    """Raised when LLM plan generation fails after retries."""
