"""Observability metrics for grounded reasoning trajectories."""

from __future__ import annotations

from typing import Any

from brain.grounded.harness.trajectory import Trajectory


def compute_trajectory_metrics(trajectory: Trajectory) -> dict[str, Any]:
    """Compute comprehensive metrics for a single trajectory."""
    retrieval_events = trajectory.retrieval_events()
    compression_events = trajectory.compression_events()
    unique_chunks = trajectory.unique_chunk_ids()

    all_scores = []
    for ev in retrieval_events:
        all_scores.extend(ev.scores)

    # Search diversity: unique chunk IDs / total chunks retrieved
    total_retrieved = sum(len(ev.chunk_ids) for ev in retrieval_events)
    search_diversity = len(unique_chunks) / total_retrieved if total_retrieved > 0 else 0.0

    # Wasted searches: searches after all unique evidence was found
    seen_chunks: set[str] = set()
    wasted = 0
    saturated = False
    for ev in retrieval_events:
        new_chunks = set(ev.chunk_ids) - seen_chunks
        seen_chunks.update(ev.chunk_ids)
        if saturated:
            wasted += 1
        elif not new_chunks:
            saturated = True
            wasted += 1

    duration = trajectory.finished_at - trajectory.started_at if trajectory.finished_at > 0 else 0.0

    return {
        "answer_length": len(trajectory.final_answer),
        "step_count": len(trajectory.steps),
        "search_count": trajectory.search_count(),
        "unique_chunks": len(unique_chunks),
        "total_retrieved": total_retrieved,
        "search_diversity": round(search_diversity, 4),
        "wasted_searches": wasted,
        "avg_retrieval_score": round(sum(all_scores) / len(all_scores), 4) if all_scores else 0.0,
        "compression_count": len(compression_events),
        "total_input_tokens": trajectory.total_input_tokens,
        "total_output_tokens": trajectory.total_output_tokens,
        "total_retrieval_tokens": trajectory.total_retrieval_tokens,
        "duration_seconds": round(duration, 3),
        "termination_reason": trajectory.termination_reason,
    }


def compute_suite_metrics(trajectories: list[Trajectory]) -> dict[str, Any]:
    """Compute aggregate metrics across multiple trajectories."""
    if not trajectories:
        return {"count": 0}

    per_traj = [compute_trajectory_metrics(t) for t in trajectories]

    def _avg(key: str) -> float:
        vals = [m[key] for m in per_traj if isinstance(m[key], (int, float))]
        return round(sum(vals) / len(vals), 4) if vals else 0.0

    return {
        "count": len(trajectories),
        "avg_step_count": _avg("step_count"),
        "avg_search_count": _avg("search_count"),
        "avg_unique_chunks": _avg("unique_chunks"),
        "avg_search_diversity": _avg("search_diversity"),
        "avg_wasted_searches": _avg("wasted_searches"),
        "avg_compression_count": _avg("compression_count"),
        "avg_duration_seconds": _avg("duration_seconds"),
        "total_input_tokens": sum(m["total_input_tokens"] for m in per_traj),
        "total_output_tokens": sum(m["total_output_tokens"] for m in per_traj),
    }
