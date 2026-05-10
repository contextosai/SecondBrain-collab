"""Buddhi — template-based decision memo generation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class DecisionMemo:
    """A structured decision memo."""

    title: str
    context: str
    options: list[str] = field(default_factory=list)
    recommendation: str = ""
    confidence: float = 0.5
    risks: list[str] = field(default_factory=list)
    precedents: list[str] = field(default_factory=list)

    def render(self) -> str:
        lines = [
            f"# Decision: {self.title}",
            "",
            f"## Context\n{self.context}",
            "",
            "## Options",
        ]
        for i, opt in enumerate(self.options, 1):
            lines.append(f"{i}. {opt}")
        lines.append("")
        lines.append(f"## Recommendation\n{self.recommendation}")
        lines.append(f"\n**Confidence:** {self.confidence:.0%}")
        if self.risks:
            lines.append("\n## Risks")
            for r in self.risks:
                lines.append(f"- {r}")
        if self.precedents:
            lines.append("\n## Precedents")
            for p in self.precedents:
                lines.append(f"- {p}")
        return "\n".join(lines)


class DecisionMemoGenerator:
    """Generate a structured decision memo from Buddhi plan data."""

    def generate(
        self,
        query: str,
        plan: dict[str, Any],
        karma_lessons: list[Any] | None = None,
    ) -> DecisionMemo:
        karma_lessons = karma_lessons or []
        strategy = plan.get("strategy", "unknown")
        confidence = plan.get("confidence", 0.5)
        contradictions = plan.get("contradictions", [])
        steps = plan.get("steps", [])

        risks: list[str] = []
        if contradictions:
            risks.append(f"{len(contradictions)} contradictions in evidence")
        if confidence < 0.3:
            risks.append("Low confidence — consider gathering more data")

        precedents: list[str] = []
        for entry in karma_lessons:
            lesson = getattr(entry, "lesson", None) or (
                entry.get("lesson") if isinstance(entry, dict) else None
            )
            if lesson:
                precedents.append(str(lesson))

        recommendation = (
            f"Proceed with '{strategy}' strategy"
            if strategy != "search_more"
            else "Gather more context before deciding"
        )

        return DecisionMemo(
            title=query[:100],
            context=f"Strategy: {strategy}. Steps: {', '.join(steps)}.",
            options=steps or [strategy],
            recommendation=recommendation,
            confidence=confidence,
            risks=risks,
            precedents=precedents[:5],
        )
