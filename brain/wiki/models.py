"""Data models for the LLM Wiki subsystem."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum

from pydantic import BaseModel, Field


class WikiPageType(str, Enum):
    ENTITY = "entity"  # A person, place, project, tool, company, technology
    CONCEPT = "concept"  # An idea, pattern, technique, methodology, principle
    SOURCE = "source"  # Summary of an ingested source document or URL
    SYNTHESIS = "synthesis"  # LLM-generated cross-source analysis
    ANSWER = "answer"  # A filed query answer


class WikiRelationship(BaseModel):
    """A typed, confidence-weighted relationship between wiki pages."""

    source_slug: str | None = None
    source_title: str | None = None
    target_slug: str
    target_title: str
    relation: str = "related_to"
    confidence: float = 0.5
    evidence_count: int = 1
    last_confirmed_at: datetime | None = None
    source_refs: list[str] = Field(default_factory=list)


class WikiPage(BaseModel):
    """A single wiki page."""

    slug: str  # URL-safe identifier (e.g. "transformer-architecture")
    title: str
    page_type: WikiPageType
    body: str  # Full markdown content (no frontmatter)
    tags: list[str] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)  # Source paths/URLs that contributed
    created_at: datetime
    updated_at: datetime
    confidence: float = 0.55
    quality_score: float = 0.5
    evidence_count: int = 0
    access_count: int = 0
    last_accessed_at: datetime | None = None
    retention_days: int = 90
    tier: str = "semantic"
    supersedes: list[str] = Field(default_factory=list)
    superseded_by: list[str] = Field(default_factory=list)
    relationships: list[WikiRelationship] = Field(default_factory=list)

    def effective_confidence(self, now: datetime | None = None) -> float:
        """Confidence after lifecycle decay and reinforcement."""
        now = now or datetime.now(tz=timezone.utc)
        anchor = self.last_accessed_at or self.updated_at
        age_days = max((now - anchor).total_seconds() / 86400.0, 0.0)
        half_life_days = max(float(self.retention_days), 14.0)
        decay = 0.5 ** (age_days / half_life_days)
        reinforcement = min(self.evidence_count, 8) * 0.03 + min(self.access_count, 10) * 0.01
        penalty = 0.35 if self.superseded_by else 1.0
        return clamp_score((self.confidence + reinforcement) * decay * penalty)

    def is_stale(self, now: datetime | None = None) -> bool:
        now = now or datetime.now(tz=timezone.utc)
        anchor = self.last_accessed_at or self.updated_at
        return (now - anchor).total_seconds() > max(self.retention_days, 1) * 86400

    def is_superseded(self) -> bool:
        return bool(self.superseded_by)


class WikiIngestResult(BaseModel):
    """Result of ingesting a source into the wiki."""

    source_path: str
    source_title: str
    pages_created: list[str] = Field(default_factory=list)  # slugs
    pages_updated: list[str] = Field(default_factory=list)  # slugs
    source_page_slug: str = ""
    entities_found: list[str] = Field(default_factory=list)
    concepts_found: list[str] = Field(default_factory=list)
    relationships_found: list[str] = Field(default_factory=list)
    llm_calls: int = 0
    duration_s: float = 0.0


class WikiQueryResult(BaseModel):
    """Result of querying the wiki."""

    question: str
    answer: str
    pages_consulted: list[str] = Field(default_factory=list)  # slugs
    filed_as: str | None = None  # slug if the answer was filed as a page
    confidence: float = 0.0


class WikiLintIssue(BaseModel):
    """A single linting issue found in the wiki."""

    severity: str  # "error" | "warning" | "info"
    kind: str  # "orphan" | "missing_page" | "contradiction" | "stale" | "gap"
    page: str | None = None
    detail: str


class WikiLintResult(BaseModel):
    """Full lint report for the wiki."""

    issues: list[WikiLintIssue] = Field(default_factory=list)
    repair_actions: list[str] = Field(default_factory=list)
    orphan_pages: list[str] = Field(default_factory=list)
    missing_concept_pages: list[str] = Field(default_factory=list)
    contradiction_hints: list[str] = Field(default_factory=list)
    suggestions: list[str] = Field(default_factory=list)
    stale_pages: list[str] = Field(default_factory=list)
    low_confidence_pages: list[str] = Field(default_factory=list)
    superseded_pages: list[str] = Field(default_factory=list)
    total_pages: int = 0
    healthy: bool = True


class WikiGraphStats(BaseModel):
    """Statistics and analysis from a wiki knowledge graph."""

    total_pages: int = 0
    total_edges: int = 0
    num_communities: int = 0
    god_nodes: list[dict] = Field(default_factory=list)
    surprising_connections: list[dict] = Field(default_factory=list)
    suggested_questions: list[dict] = Field(default_factory=list)
    isolated_pages: list[str] = Field(default_factory=list)
    relation_counts: dict[str, int] = Field(default_factory=dict)


class WikiCompareResult(BaseModel):
    """Result of comparing two wiki topics via graph + LLM synthesis."""

    slug_a: str
    title_a: str
    slug_b: str
    title_b: str
    graph_distance: int | None = None  # shortest path length; None = disconnected
    shared_neighbors: list[str] = Field(default_factory=list)  # slugs
    comparison: str = ""  # LLM-generated comparison text
    pages_consulted: list[str] = Field(default_factory=list)


def clamp_score(value: float) -> float:
    return max(0.0, min(1.0, round(float(value), 4)))
