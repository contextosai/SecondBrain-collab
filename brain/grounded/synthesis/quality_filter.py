"""Quality filter for synthetic QA datasets."""

from __future__ import annotations

from brain.grounded.synthesis.solver_rollouts import RolloutResult


def filter_rollouts(
    results: list[RolloutResult],
    *,
    min_pass_rate: float = 0.1,
    max_pass_rate: float = 0.9,
    min_evidence_chunks: int = 1,
) -> list[RolloutResult]:
    """Filter rollout results by difficulty and evidence quality."""
    filtered: list[RolloutResult] = []
    for r in results:
        if r.pass_rate < min_pass_rate:
            continue
        if r.pass_rate > max_pass_rate:
            continue
        if len(r.qa.evidence_chunk_ids) < min_evidence_chunks:
            continue
        filtered.append(r)
    return filtered
