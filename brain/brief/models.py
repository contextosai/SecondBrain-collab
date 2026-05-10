"""Typed result dataclasses for the brief surfaces."""

from __future__ import annotations

from pydantic import BaseModel, Field


class ConnectionRecord(BaseModel):
    source_slug: str
    source_title: str
    source_type: str = ""
    target_slug: str
    target_title: str
    target_type: str = ""
    why: str = ""


class PatternResult(BaseModel):
    insights: list[str] = Field(default_factory=list)
    cluster_sizes: list[int] = Field(default_factory=list)
    sample_topics: list[str] = Field(default_factory=list)


class OpenQuestion(BaseModel):
    question: str = ""
    source: str = ""  # "open_loop" | "watchlist" | "ingest_topic" | "fallback"
    detail: str = ""


class ThesisResult(BaseModel):
    thesis: str = ""
    top_themes: list[str] = Field(default_factory=list)
    event_count: int = 0


class ContradictionRecord(BaseModel):
    description: str
    severity: float = 0.0
    memory_a: str = ""
    memory_b: str = ""


class GapRecord(BaseModel):
    topic: str
    why: str
    evidence: list[str] = Field(default_factory=list)
