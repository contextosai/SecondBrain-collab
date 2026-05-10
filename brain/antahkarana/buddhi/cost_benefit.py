"""Buddhi — cost-benefit analysis for action options."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class ActionOption:
    """One candidate action for cost-benefit scoring."""

    name: str
    benefit: float = 0.5  # 0-1
    risk: float = 0.5  # 0-1
    precedent_regrets: int = 0


@dataclass
class CostBenefitResult:
    """Ranked options with scores."""

    ranked: list[tuple[float, ActionOption]] = field(default_factory=list)

    @property
    def best(self) -> ActionOption | None:
        return self.ranked[0][1] if self.ranked else None

    @property
    def best_score(self) -> float:
        return self.ranked[0][0] if self.ranked else 0.0


class CostBenefitAnalyzer:
    """Score action options by benefit vs risk, with Karma precedent penalty."""

    REGRET_PENALTY = 0.15  # per prior regret

    def analyze(
        self,
        options: list[ActionOption],
        karma_regrets: list[Any] | None = None,
    ) -> CostBenefitResult:
        karma_regrets = karma_regrets or []
        # Map action types that had regrets
        regret_types = set()
        for entry in karma_regrets:
            at = getattr(entry, "action_type", None) or (
                entry.get("action_type") if isinstance(entry, dict) else ""
            )
            if at:
                regret_types.add(at.lower())

        scored: list[tuple[float, ActionOption]] = []
        for opt in options:
            penalty = 0.0
            if opt.name.lower() in regret_types:
                penalty = self.REGRET_PENALTY
            penalty += opt.precedent_regrets * self.REGRET_PENALTY
            score = max(0.0, opt.benefit - opt.risk - penalty)
            scored.append((round(score, 4), opt))

        scored.sort(key=lambda t: t[0], reverse=True)
        return CostBenefitResult(ranked=scored)
