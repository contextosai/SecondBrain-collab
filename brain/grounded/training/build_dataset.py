"""Build replay datasets from stored rollouts."""

from __future__ import annotations

from typing import Any

from brain.grounded.store.rollouts import RolloutStore


def build_replay_dataset(
    store: RolloutStore,
    *,
    task_family: str = "",
    min_score: float = 0.0,
    max_score: float = 1.0,
    limit: int = 1000,
) -> list[dict[str, Any]]:
    """Extract filtered trajectories as training examples."""
    rows = store.list_trajectories(task_family=task_family, limit=limit)
    dataset: list[dict[str, Any]] = []

    for row in rows:
        score = float(row.get("score", 0.0))
        if score < min_score or score > max_score:
            continue
        traj = store.load(row["trajectory_id"])
        if traj is None:
            continue
        dataset.append(
            {
                "trajectory_id": traj.trajectory_id,
                "prompt": traj.prompt,
                "task_family": traj.task_family,
                "final_answer": traj.final_answer,
                "score": score,
                "step_count": len(traj.steps),
                "search_count": traj.search_count(),
                "citations": [c.model_dump() for c in traj.citations],
            }
        )

    return dataset
