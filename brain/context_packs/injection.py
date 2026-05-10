"""InjectionPlan — deterministic output of the ContextInjector.

An InjectionPlan is what the orchestrator/agent actually consumes: rendered
prompt blocks, resolved tool arguments, retrieval specifications, and budget
estimates.  It is produced by ContextInjector.build_plan() from a DecisionSpec
+ ContextEnvelope.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class PromptBlock(BaseModel):
    """A single named block of rendered text for prompt injection."""

    name: str
    text: str
    priority: int = Field(ge=0, le=100, default=50)


class ResolvedToolArgs(BaseModel):
    """Resolved tool arguments mapped from pack fields."""

    tool_name: str
    args: dict[str, Any] = Field(default_factory=dict)


class RetrievalPlanVector(BaseModel):
    embedding_ref: str = ""
    top_k: int = Field(ge=1, le=200, default=10)
    metadata_constraints: dict[str, Any] = Field(default_factory=dict)


class RetrievalPlanKG(BaseModel):
    query: str = ""
    params: dict[str, Any] = Field(default_factory=dict)


class RetrievalPlan(BaseModel):
    vector: list[RetrievalPlanVector] = Field(default_factory=list)
    kg: list[RetrievalPlanKG] = Field(default_factory=list)


class InjectionBudgetEstimate(BaseModel):
    prompt_tokens_est: int = 0
    tool_json_bytes_est: int = 0


class InjectionPlan(BaseModel):
    """Deterministic injection plan: same spec + same envelope = same plan."""

    decision_id: str
    system_prompt_blocks: list[PromptBlock] = Field(default_factory=list)
    developer_prompt_blocks: list[PromptBlock] = Field(default_factory=list)
    tool_args: list[ResolvedToolArgs] = Field(default_factory=list)
    retrieval: RetrievalPlan = Field(default_factory=RetrievalPlan)
    budgets: InjectionBudgetEstimate = Field(default_factory=InjectionBudgetEstimate)
