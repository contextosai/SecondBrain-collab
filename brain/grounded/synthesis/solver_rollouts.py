"""Solver rollouts — run N attempts per synthetic question and estimate difficulty."""

from __future__ import annotations

import logging

from brain.grounded.evals.judges.nuggets import grade_nuggets
from brain.grounded.harness.agent import GroundedAgent
from brain.grounded.harness.trajectory import Trajectory
from brain.grounded.synthesis.qa_generator import SyntheticQA

logger = logging.getLogger(__name__)


class RolloutResult:
    def __init__(
        self,
        qa: SyntheticQA,
        trajectories: list[Trajectory],
        scores: list[float],
    ):
        self.qa = qa
        self.trajectories = trajectories
        self.scores = scores

    @property
    def pass_rate(self) -> float:
        if not self.scores:
            return 0.0
        return sum(1 for s in self.scores if s >= 0.5) / len(self.scores)

    @property
    def avg_score(self) -> float:
        return sum(self.scores) / len(self.scores) if self.scores else 0.0

    @property
    def is_too_easy(self) -> bool:
        return self.pass_rate >= 0.95

    @property
    def is_too_hard(self) -> bool:
        return self.pass_rate <= 0.05


def run_solver_rollouts(
    qa: SyntheticQA,
    agent: GroundedAgent,
    *,
    n_attempts: int = 3,
) -> RolloutResult:
    """Run N solver attempts and compute pass rate."""
    trajectories: list[Trajectory] = []
    scores: list[float] = []

    for i in range(n_attempts):
        traj = agent.answer(qa.question, task_family=qa.task_family)
        result = grade_nuggets(traj.final_answer, qa.nuggets)
        score = result.get("total_score", 0.0)
        trajectories.append(traj)
        scores.append(score)

    return RolloutResult(qa=qa, trajectories=trajectories, scores=scores)
