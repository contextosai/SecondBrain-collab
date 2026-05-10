"""Typed models for codified-context registry, routing, and drift detection."""

from __future__ import annotations

from enum import Enum
from typing import Any
from typing import Literal

from pydantic import BaseModel, Field, field_validator


class SubsystemSpec(BaseModel):
    """Registry entry describing one codified subsystem."""

    id: str = Field(..., min_length=1, max_length=64)
    description: str = Field(..., min_length=1, max_length=512)
    file_globs: list[str] = Field(default_factory=list)
    spec_docs: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    preferred_agent_profiles: list[str] = Field(default_factory=list)

    @field_validator("id")
    @classmethod
    def _normalize_id(cls, value: str) -> str:
        return value.strip()


class ContextSubsystemRegistry(BaseModel):
    """Top-level YAML payload for codified subsystem definitions."""

    version: str = "1.0"
    subsystems: list[SubsystemSpec] = Field(default_factory=list)

    @field_validator("subsystems")
    @classmethod
    def _validate_unique_ids(cls, value: list[SubsystemSpec]) -> list[SubsystemSpec]:
        seen: set[str] = set()
        for item in value:
            key = item.id.strip().lower()
            if key in seen:
                raise ValueError(f"Duplicate subsystem id: {item.id}")
            seen.add(key)
        return value


class ContextHit(BaseModel):
    """One retrieval hit used by codified-context APIs."""

    path: str
    anchor: str
    text: str
    score: float = 0.0
    source_type: str = "unknown"


class ContextLayer(str, Enum):
    USAGE = "USAGE"
    ANNOTATION = "ANNOTATION"
    CODE_ENRICHMENT = "CODE_ENRICHMENT"
    INSTITUTIONAL = "INSTITUTIONAL"
    MEMORY = "MEMORY"
    RUNTIME = "RUNTIME"
    DECISION = "DECISION"


class ContextItem(BaseModel):
    id: str
    type: str
    title: str
    body: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    layer: ContextLayer
    source_uri: str | None = None
    hash: str
    created_at: str
    updated_at: str


class RetrievalQuery(BaseModel):
    query: str
    intent: str = ""
    constraints: dict[str, Any] = Field(default_factory=dict)
    time_window: str | None = None


class ContextPyramidResult(BaseModel):
    query: RetrievalQuery
    items: list[ContextItem] = Field(default_factory=list)
    used_tokens: int = 0
    token_budget: int = 0
    debug: dict[str, Any] = Field(default_factory=dict)


class SubsystemMatch(BaseModel):
    """Scored subsystem match for a task query."""

    subsystem_id: str
    score: float
    matched_keywords: list[str] = Field(default_factory=list)
    matched_files: list[str] = Field(default_factory=list)
    suggested_agent: str | None = None


class AgentSuggestion(BaseModel):
    """Suggested profile for handling a task."""

    agent_profile: str
    subsystem_id: str | None = None
    confidence: float = 0.0
    reason: str = ""


class DriftSubsystem(BaseModel):
    """Drift details for one stale subsystem."""

    subsystem_id: str
    changed_source_files: list[str] = Field(default_factory=list)
    spec_docs: list[str] = Field(default_factory=list)
    changed_spec_docs: list[str] = Field(default_factory=list)


class DriftReport(BaseModel):
    """Git drift report comparing changed source files vs subsystem specs."""

    status: Literal["clean", "warning"] = "clean"
    base_ref: str
    changed_files: list[str] = Field(default_factory=list)
    stale_subsystems: list[DriftSubsystem] = Field(default_factory=list)
    strict_blocked: bool = False
