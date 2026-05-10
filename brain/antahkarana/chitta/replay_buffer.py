"""Chitta — experience replay buffer.

Re-evaluates the weakest memories in batch, pruning those below
threshold and strengthening those that are still relevant.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from brain.antahkarana.chitta.models import ChittaMemory


@dataclass
class ReplayResult:
    """Result of an experience replay pass."""

    reviewed: int = 0
    pruned: list[str] = field(default_factory=list)
    strengthened: list[str] = field(default_factory=list)


class ExperienceReplayBuffer:
    """Batch re-evaluate weakest memories — prune or strengthen."""

    def __init__(self, min_strength: float = 0.1, boost: float = 0.1) -> None:
        self._min_strength = min_strength
        self._boost = boost

    def replay(
        self,
        memories: list[ChittaMemory],
        active_queries: list[str] | None = None,
    ) -> tuple[ReplayResult, list[ChittaMemory]]:
        """Review memories, returning a result and list of updated memories.

        Memories below min_strength with no relevance to active_queries
        are marked for pruning (strength set to 0). Others get a small boost.
        """
        active_queries = active_queries or []
        active_lower = {q.lower() for q in active_queries}
        result = ReplayResult()
        updated: list[ChittaMemory] = []

        for mem in memories:
            result.reviewed += 1
            # Check if still relevant to any active query
            relevant = (
                any(q in mem.content.lower() for q in active_lower) if active_lower else False
            )

            guna = mem.metadata.get("guna")
            is_pruned = False

            # Phase 6 - Tapas (Austerity): Aggressively burn Tamasic noise
            if guna == "TAMAS":
                mem.strength = max(0.0, mem.strength - 0.2)
                if mem.strength == 0.0:
                    result.pruned.append(mem.id)
                    is_pruned = True

            min_thresh = self._min_strength
            # Phase 6 - Svadhyaya (Self-study): Protect Sattvic wisdom
            if guna == "SATTVA":
                min_thresh = min_thresh * 0.2  # 80% harder to forget truth

            if not is_pruned:
                if mem.strength < min_thresh and not relevant:
                    mem.strength = 0.0
                    result.pruned.append(mem.id)
                else:
                    # Boost for surviving replay
                    boost = 0.2 if guna == "SATTVA" else self._boost
                    mem.strength = min(1.0, mem.strength + boost)
                    result.strengthened.append(mem.id)

            updated.append(mem)

        return result, updated
