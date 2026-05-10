"""Search efficiency reward component."""

from __future__ import annotations

from typing import Any

from brain.grounded.harness.trajectory import Trajectory
from brain.grounded.observability.metrics import compute_trajectory_metrics
from brain.grounded.rewards.base import RewardComponent


class EfficiencyReward(RewardComponent):
    """Reward efficient search behavior — penalize wasted searches."""

    name = "search_efficiency"
    weight = 0.5

    def __init__(self, max_wasted: int = 2):
        self.max_wasted = max_wasted

    def score(self, trajectory: Trajectory, reference: dict[str, Any] | None = None) -> float:
        metrics = compute_trajectory_metrics(trajectory)
        wasted = metrics.get("wasted_searches", 0)
        if wasted <= 0:
            return 1.0
        if wasted >= self.max_wasted:
            return 0.0
        return 1.0 - (wasted / self.max_wasted)
