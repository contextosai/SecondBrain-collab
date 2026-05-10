"""Nugget completeness reward component."""

from __future__ import annotations

from typing import Any

from brain.grounded.evals.judges.nuggets import grade_nuggets
from brain.grounded.evals.tasks import Nugget
from brain.grounded.harness.trajectory import Trajectory
from brain.grounded.rewards.base import RewardComponent


class NuggetReward(RewardComponent):
    name = "nugget_completeness"
    weight = 1.0

    def score(self, trajectory: Trajectory, reference: dict[str, Any] | None = None) -> float:
        if not reference or "nuggets" not in reference:
            return 0.0
        nuggets = [
            Nugget.model_validate(n) if isinstance(n, dict) else n for n in reference["nuggets"]
        ]
        result = grade_nuggets(trajectory.final_answer, nuggets)
        return float(result.get("total_score", 0.0))
