"""Schemas for Ask My Life briefing output (context pack + questions + trust + cognition)."""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


class SuggestedQuestion(BaseModel):
    """A question to ask in the moment, with grounding and trust metadata."""

    question: str
    confidence: Literal["high", "medium", "low"] = "medium"
    source_anchor: Optional[str] = None  # cite where this comes from
    ask_if_missing: bool = False  # True = "I couldn't find X—ask this question"
    door_type: Literal["one_way", "two_way", "unknown"] = "unknown"  # one-way vs two-way door


class GapSuggestion(BaseModel):
    """Something we couldn't find in the corpus; suggest asking about it."""

    topic: str
    suggested_question: str
    reason: str = "No relevant content found in your notes."


class InteractionPoint(BaseModel):
    """A past interaction or event (timeline entry)."""

    when: str = ""  # e.g. "Last week", "2024-01-15"
    summary: str = ""
    source_anchor: Optional[str] = None


class LiveSource(BaseModel):
    """A live data source that contributed context to this briefing."""

    name: str  # e.g. "apple_mail", "apple_calendar", "apple_reminders"
    label: str = ""  # human-readable, e.g. "Apple Mail"
    items_fetched: int = 0
    available: bool = True


class CognitiveMeta(BaseModel):
    """Antahkarana cognitive metadata attached to a briefing."""

    trace_id: str = ""
    confidence: float = 0.0
    strategy: str = ""  # "direct_answer", "synthesize", "search_more"
    salience_score: float = 0.0
    memory_recalled: list[str] = Field(default_factory=list)
    goal_alignment: list[dict[str, Any]] = Field(default_factory=list)
    identity_context: dict[str, Any] = Field(default_factory=dict)
    ethics_verdict: dict[str, Any] | None = None
    karma_id: str | None = None
    atman_report: dict[str, Any] | None = None
    blocked: bool = False
    block_reason: str | None = None
    impression_count: int = 0


class BriefingPack(BaseModel):
    """
    One-screen context pack for a moment: who, last time, pending, questions.
    All claims grounded and cited; explicit gaps for trust.
    Live sources (Apple Mail/Calendar) are listed when active.
    Cognitive metadata from the Antahkarana stack tracks reasoning provenance.
    """

    intent: str = ""
    summary_90s: str = ""  # 90-second briefing text
    who: str = ""  # who is this person / what is this about
    last_interactions: list[InteractionPoint] = Field(default_factory=list)  # last 3 or so
    decisions: list[str] = Field(default_factory=list)
    open_loops: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    suggested_questions: list[SuggestedQuestion] = Field(default_factory=list)
    gaps: list[GapSuggestion] = Field(default_factory=list)  # "I couldn't find X—ask this"
    citations: list[str] = Field(default_factory=list)  # source anchors used
    live_sources: list[LiveSource] = Field(default_factory=list)  # Apple Mail, Calendar, etc.
    cognitive: CognitiveMeta = Field(default_factory=CognitiveMeta)  # Antahkarana trace
