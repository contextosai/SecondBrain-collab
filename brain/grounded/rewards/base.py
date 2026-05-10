"""Base reward interface and composite reward."""

from __future__ import annotations

from typing import Any

from brain.grounded.harness.trajectory import Trajectory


class RewardComponent:
    """Base class for reward signal components."""

    name: str = "base"
    weight: float = 1.0

    def score(self, trajectory: Trajectory, reference: dict[str, Any] | None = None) -> float:
        """Return a score in [0, 1] or negative for penalties."""
        return 0.0


class CompositeReward:
    """Combine multiple reward components into a weighted total."""

    def __init__(self, components: list[RewardComponent]):
        self.components = components

    def score(
        self, trajectory: Trajectory, reference: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        scores: dict[str, float] = {}
        total = 0.0
        total_weight = 0.0
        for comp in self.components:
            s = comp.score(trajectory, reference)
            scores[comp.name] = s
            total += s * comp.weight
            total_weight += abs(comp.weight)
        normalized = total / total_weight if total_weight > 0 else 0.0
        return {
            "components": scores,
            "total": round(total, 4),
            "normalized": round(max(0.0, min(1.0, normalized)), 4),
        }
