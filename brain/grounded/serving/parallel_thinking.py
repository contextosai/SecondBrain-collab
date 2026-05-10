"""Parallel thinking — run N independent rollouts and aggregate."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed

from brain.grounded.harness.agent import GroundedAgent
from brain.grounded.harness.trajectory import Trajectory
from brain.grounded.serving.aggregator import aggregate_answers

logger = logging.getLogger(__name__)


def parallel_answer(
    question: str,
    agent: GroundedAgent,
    *,
    n_rollouts: int = 3,
    task_family: str = "",
    max_workers: int | None = None,
) -> Trajectory:
    """Run N parallel grounded reasoning rollouts and aggregate.

    Returns a single Trajectory with the aggregated answer. The individual
    rollout trajectories are stored in metadata.
    """
    workers = max_workers or min(n_rollouts, 4)

    def _run_one(idx: int) -> Trajectory:
        return agent.answer(question, task_family=task_family)

    trajectories: list[Trajectory] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_run_one, i): i for i in range(n_rollouts)}
        for future in as_completed(futures):
            try:
                traj = future.result()
                trajectories.append(traj)
            except Exception:
                logger.warning("Parallel rollout %d failed", futures[future], exc_info=True)

    if not trajectories:
        empty = Trajectory(prompt=question, task_family=task_family)
        empty.finalize("No rollouts completed successfully.", "all_rollouts_failed")
        return empty

    if len(trajectories) == 1:
        return trajectories[0]

    return aggregate_answers(question, trajectories, agent=agent)
