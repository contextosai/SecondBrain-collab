"""Buddhi — data models for reasoning artifacts."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ConfidenceAssessment:
    """Aggregated confidence score over a set of context items."""

    score: float
    source_count: int = 0
    has_contradictions: bool = False
    gaps: list[str] = field(default_factory=list)
    staleness_days: float = 0.0


@dataclass
class Contradiction:
    """A detected conflict between two pieces of information."""

    kind: str  # "temporal", "factual", "semantic"
    item_a: str
    item_b: str
    description: str = ""


@dataclass
class BuddhiPlan:
    """The reasoning plan produced by the Buddhi engine."""

    strategy: str  # "direct_answer", "search_more", "synthesize", "defer"
    confidence: float
    steps: list[str] = field(default_factory=list)
    contradictions: list[Contradiction] = field(default_factory=list)
    identity_context: dict = field(default_factory=dict)
    change_report: dict = field(default_factory=dict)
    cost_benefit: dict = field(default_factory=dict)
    decision_memo: str = ""
