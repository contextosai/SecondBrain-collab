"""Citation correctness reward component."""

from __future__ import annotations

from typing import Any

from brain.grounded.evals.judges.citations import grade_citations
from brain.grounded.harness.trajectory import Trajectory
from brain.grounded.rewards.base import RewardComponent


class CitationReward(RewardComponent):
    name = "citation_correctness"
    weight = 1.0

    def score(self, trajectory: Trajectory, reference: dict[str, Any] | None = None) -> float:
        retrieved = trajectory.unique_chunk_ids()
        expected = reference.get("expected_evidence_ids", []) if reference else []
        result = grade_citations(
            trajectory.final_answer, retrieved, expected_evidence_ids=expected or None
        )
        return float(result.get("precision", 0.0))
