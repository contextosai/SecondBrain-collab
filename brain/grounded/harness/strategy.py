"""Reasoning strategies for grounded reasoning harness."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .trajectory import Trajectory


class GroundedStrategy:
    """Base class for reasoning strategies."""

    strategy_id: str = "base"

    def should_retrieve(self, trajectory: Trajectory) -> str | None:
        """Return a retrieval query if the agent should search, else None."""
        return None

    def should_answer(self, trajectory: Trajectory) -> bool:
        """Return True when the agent has enough evidence to answer."""
        return False

    def format_answer_prompt(self, trajectory: Trajectory) -> str:
        """Build the final answer-synthesis prompt."""
        return ""


class DefaultStrategy(GroundedStrategy):
    """Simple strategy: think, retrieve once per think, answer after evidence or max steps."""

    strategy_id: str = "default"

    def __init__(self, max_searches: int = 3):
        self.max_searches = max_searches

    def should_retrieve(self, trajectory: Trajectory) -> str | None:
        if trajectory.search_count() >= self.max_searches:
            return None
        thinks = [s for s in trajectory.steps if s.kind.value == "think"]
        retrieves = [s for s in trajectory.steps if s.kind.value == "retrieve"]
        if len(thinks) > len(retrieves):
            last_think = thinks[-1]
            return last_think.content[:500] if last_think.content else None
        return None

    def should_answer(self, trajectory: Trajectory) -> bool:
        return trajectory.search_count() >= 1 and (
            trajectory.search_count() >= self.max_searches
            or any(s.kind.value == "observe" for s in trajectory.steps)
        )

    def format_answer_prompt(self, trajectory: Trajectory) -> str:
        # Collect full evidence text from OBSERVE steps
        evidence_blocks: list[str] = []
        for step in trajectory.steps:
            if step.kind.value == "observe" and step.content:
                evidence_blocks.append(step.content)

        if evidence_blocks:
            evidence_text = "\n\n---\n\n".join(evidence_blocks)
        else:
            # Fallback to listing chunk IDs
            parts: list[str] = []
            for step in trajectory.steps:
                if step.retrieval:
                    for i, cid in enumerate(step.retrieval.chunk_ids):
                        parts.append(f"[{cid}] (score={step.retrieval.scores[i]:.3f})")
            evidence_text = "\n".join(parts) if parts else "(no evidence retrieved)"

        return (
            f"Question: {trajectory.prompt}\n\n"
            f"Retrieved evidence:\n{evidence_text[:6000]}\n\n"
            "Using ONLY the retrieved evidence, provide a grounded answer. "
            "Cite chunk IDs in square brackets for every claim."
        )
