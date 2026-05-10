"""Versioned Context Pack schema (ContextOS-aligned)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field


class RelevantFactV2(BaseModel):
    path: str
    anchor: str
    text: str
    score: float = 0.0
    provenance: str = "retrieval_hit"


class DurableFactV2(BaseModel):
    memory_id: str
    category: str
    text: str
    score: float = 0.0
    evidence_refs: list[str] = Field(default_factory=list)
    provenance: str = "memory_record"


class DecisionRef(BaseModel):
    decision_id: str
    title: str
    rationale: str | None = None
    source_path: str | None = None


class TaskStepPlan(BaseModel):
    step_id: str
    title: str
    dependencies: list[str] = Field(default_factory=list)
    tool_requirements: list[str] = Field(default_factory=list)
    risk_level: Literal["low", "medium", "high"] = "low"


class RoutingHints(BaseModel):
    """Codified-context routing hints for specialist selection."""

    subsystems: list[str] = Field(default_factory=list)
    suggested_agent: str | None = None
    confidence: float = 0.0
    reason: str = ""


class EpisodeStateItem(BaseModel):
    episode_id: str
    summary: str
    score: float = 0.0


class ConflictItemV2(BaseModel):
    artifact_id: str
    text: str
    score: float = 0.0


class ContextPackV2(BaseModel):
    schema_version: str = "context_pack.v2"
    pack_id: str
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    intent: str
    constraints: list[str] = Field(default_factory=list)
    preferences: list[str] = Field(default_factory=list)
    durable_facts: list[DurableFactV2] = Field(default_factory=list)
    relevant_facts: list[RelevantFactV2] = Field(default_factory=list)
    prior_decisions: list[DecisionRef] = Field(default_factory=list)
    open_loops: list[str] = Field(default_factory=list)
    episode_state: list[EpisodeStateItem] = Field(default_factory=list)
    evidence: list[RelevantFactV2] = Field(default_factory=list)
    conflicts: list[ConflictItemV2] = Field(default_factory=list)
    pack_strategy: str = "memory_first"
    suggested_plan: list[TaskStepPlan] = Field(default_factory=list)
    allowed_actions: list[str] = Field(default_factory=list)
    success_criteria: list[str] = Field(default_factory=list)
    policy_controls: dict[str, Any] = Field(default_factory=dict)
    routing_hints: RoutingHints | None = None
    web_mode: Literal["off", "auto", "on"] = "off"
    functional_state: dict[str, Any] | None = None  # BhavaMonitor snapshot (local_turn scope)

    def enforce_budget(self, token_budget: int) -> list[str]:
        """Drop lowest-scored facts until total token estimate fits within token_budget.

        Token estimate: len(fact.text) // 4 (chars-per-token approximation).
        Returns the list of dropped fact paths for caller logging.
        """
        self.relevant_facts.sort(key=lambda f: f.score, reverse=True)
        self.evidence.sort(key=lambda f: f.score, reverse=True)
        self.durable_facts.sort(key=lambda f: f.score, reverse=True)
        kept: list[RelevantFactV2] = []
        total_tokens = 0
        dropped: list[str] = []
        for fact in self.durable_facts:
            est = len(fact.text) // 4
            if total_tokens + est > token_budget:
                break
            total_tokens += est
        for fact in self.relevant_facts:
            est = len(fact.text) // 4
            if total_tokens + est <= token_budget:
                kept.append(fact)
                total_tokens += est
            else:
                dropped.append(fact.path)
        self.relevant_facts = kept
        kept_evidence: list[RelevantFactV2] = []
        for fact in self.evidence:
            est = len(fact.text) // 4
            if total_tokens + est <= token_budget:
                kept_evidence.append(fact)
                total_tokens += est
            else:
                dropped.append(fact.path)
        self.evidence = kept_evidence
        return dropped

    def to_json(self, indent: int = 2) -> str:
        return self.model_dump_json(indent=indent)
