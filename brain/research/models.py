"""Typed data models for research workflows."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# ---------------------------------------------------------------------------
# Source layer
# ---------------------------------------------------------------------------


@dataclass
class SourceItem:
    """A single item fetched from any source (RSS, URL, local file)."""

    title: str
    content: str
    url: str = ""
    source_type: str = ""  # "rss", "web", "local"
    fetched_at: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def fingerprint(self) -> str:
        """Content-based dedup key."""
        import hashlib

        blob = (self.title + self.url + self.content[:500]).encode()
        return hashlib.sha256(blob).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Daily Brief models
# ---------------------------------------------------------------------------


@dataclass
class BriefItem:
    """One bullet in the daily brief."""

    headline: str
    summary: str  # 1-2 sentences
    so_what: str  # impact / actionability
    confidence: float = 0.0  # 0.0-1.0
    citations: list[str] = field(default_factory=list)  # URLs or paths
    charter_tags: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "headline": self.headline,
            "summary": self.summary,
            "so_what": self.so_what,
            "confidence": self.confidence,
            "citations": self.citations,
            "charter_tags": self.charter_tags,
        }


@dataclass
class BriefCluster:
    """A cluster of related source items before final bullet selection."""

    label: str
    items: list[SourceItem] = field(default_factory=list)
    relevance_score: float = 0.0
    charter_tags: list[str] = field(default_factory=list)


@dataclass
class CompetitiveDelta:
    """What changed vs the previous brief."""

    new_entries: list[str] = field(default_factory=list)
    dropped_entries: list[str] = field(default_factory=list)
    why_it_matters: str = ""


@dataclass
class DailyBrief:
    """Complete daily 'What Matters' brief."""

    date: str
    items: list[BriefItem] = field(default_factory=list)
    delta: CompetitiveDelta | None = None
    source_count: int = 0
    charters: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "date": self.date,
            "items": [i.to_dict() for i in self.items],
            "delta": {
                "new_entries": self.delta.new_entries,
                "dropped_entries": self.delta.dropped_entries,
                "why_it_matters": self.delta.why_it_matters,
            }
            if self.delta
            else None,
            "source_count": self.source_count,
            "charters": self.charters,
        }


# ---------------------------------------------------------------------------
# Paper-to-Prototype models
# ---------------------------------------------------------------------------


@dataclass
class PrototypeExtraction:
    """Core algorithm extraction from a paper or blog."""

    problem: str = ""
    method: str = ""
    assumptions: list[str] = field(default_factory=list)
    inputs: list[str] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)
    constraints: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "problem": self.problem,
            "method": self.method,
            "assumptions": self.assumptions,
            "inputs": self.inputs,
            "outputs": self.outputs,
            "constraints": self.constraints,
        }


@dataclass
class StackFitAnalysis:
    """How the extracted idea fits current SecondBrain modules."""

    integration_points: list[str] = field(default_factory=list)
    risks: list[str] = field(default_factory=list)
    relevant_modules: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "integration_points": self.integration_points,
            "risks": self.risks,
            "relevant_modules": self.relevant_modules,
        }


@dataclass
class SpikeMilestone:
    """A milestone in a spike plan."""

    title: str
    tasks: list[str] = field(default_factory=list)
    acceptance_criteria: list[str] = field(default_factory=list)


@dataclass
class SpikePlan:
    """Implementation spike plan."""

    slug: str
    timebox: str = ""  # e.g. "2 days"
    milestones: list[SpikeMilestone] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "slug": self.slug,
            "timebox": self.timebox,
            "milestones": [
                {
                    "title": m.title,
                    "tasks": m.tasks,
                    "acceptance_criteria": m.acceptance_criteria,
                }
                for m in self.milestones
            ],
        }


@dataclass
class DeepCitation:
    """One web source that backed the deep-research report."""

    url: str
    title: str = ""
    fetched_at: str = ""
    char_count: int = 0
    snippet: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "title": self.title,
            "fetched_at": self.fetched_at,
            "char_count": self.char_count,
            "snippet": self.snippet,
        }


@dataclass
class DeepResearchReport:
    """Output of `sb research deep <topic>` — a cited web-research note."""

    topic: str
    slug: str
    queries: list[str] = field(default_factory=list)
    citations: list[DeepCitation] = field(default_factory=list)
    summary: str = ""
    sections: list[dict[str, str]] = field(default_factory=list)  # [{heading, body}]
    open_questions: list[str] = field(default_factory=list)
    report_path: str | None = None
    backend_names: list[str] = field(default_factory=list)
    fetched_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "topic": self.topic,
            "slug": self.slug,
            "queries": self.queries,
            "citations": [c.to_dict() for c in self.citations],
            "summary": self.summary,
            "sections": self.sections,
            "open_questions": self.open_questions,
            "report_path": self.report_path,
            "backend_names": self.backend_names,
            "fetched_count": self.fetched_count,
        }


@dataclass
class PrototypeArtifact:
    """Complete paper-to-prototype analysis."""

    slug: str
    source: str  # URL or local path
    title: str = ""
    extraction: PrototypeExtraction = field(default_factory=PrototypeExtraction)
    stack_fit: StackFitAnalysis = field(default_factory=StackFitAnalysis)
    spike_plan: SpikePlan | None = None
    scaffold_path: str | None = None  # path if scaffold was generated
    analysis_path: str | None = None  # vault artifact path

    def to_dict(self) -> dict[str, Any]:
        return {
            "slug": self.slug,
            "source": self.source,
            "title": self.title,
            "extraction": self.extraction.to_dict(),
            "stack_fit": self.stack_fit.to_dict(),
            "spike_plan": self.spike_plan.to_dict() if self.spike_plan else None,
            "scaffold_path": self.scaffold_path,
            "analysis_path": self.analysis_path,
        }
