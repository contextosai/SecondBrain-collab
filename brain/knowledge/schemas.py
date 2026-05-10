"""Schemas for the source-aware knowledge assimilation lifecycle."""

from __future__ import annotations

from enum import Enum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field


def make_knowledge_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex}"


class SourceAuthority(str, Enum):
    PRIMARY = "primary"
    SECONDARY = "secondary"
    OPINION = "opinion"
    UNKNOWN = "unknown"


class ImplementationType(str, Enum):
    HABIT = "habit"
    TASK = "task"
    RULE = "rule"
    CHECKLIST = "checklist"
    PROJECT = "project"
    PRINCIPLE = "principle"


class KnowledgeSource(BaseModel):
    type: str
    title: str
    authority_level: SourceAuthority = SourceAuthority.UNKNOWN
    lineage: str | None = None
    source_ref: str | None = None
    trust_score: float = 0.0
    freshness_score: float = 0.5
    relevance_score: float = 0.5


class ShravanRecord(BaseModel):
    stage: str = "shravan"
    shravan_id: str = Field(default_factory=lambda: make_knowledge_id("shravan"))
    capture_id: str | None = None
    source: KnowledgeSource
    raw_content: str
    initial_summary: str
    why_it_matters: str
    open_questions: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str | None = None
    updated_at: str | None = None


class MananRecord(BaseModel):
    stage: str = "manan"
    manan_id: str = Field(default_factory=lambda: make_knowledge_id("manan"))
    linked_shravan_id: str
    core_claims: list[str] = Field(default_factory=list)
    questions: list[str] = Field(default_factory=list)
    counterpoints: list[str] = Field(default_factory=list)
    connections: list[str] = Field(default_factory=list)
    resolved_understanding: str
    principles: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str | None = None
    updated_at: str | None = None


class NididhyasanRecord(BaseModel):
    stage: str = "nididhyasan"
    nididhyasan_id: str = Field(default_factory=lambda: make_knowledge_id("nididhyasan"))
    linked_manan_id: str
    implementation_type: ImplementationType
    action: dict[str, Any] = Field(default_factory=dict)
    practice_loop: dict[str, Any] = Field(default_factory=dict)
    memory_upgrade: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str | None = None
    updated_at: str | None = None


class KnowledgeMaturity(BaseModel):
    shravan_score: float
    manan_score: float
    nididhyasan_score: float
    overall_state: str
    memory_type: str


__all__ = [
    "ImplementationType",
    "KnowledgeMaturity",
    "KnowledgeSource",
    "MananRecord",
    "NididhyasanRecord",
    "ShravanRecord",
    "SourceAuthority",
    "make_knowledge_id",
]
