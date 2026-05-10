"""Chitta layer — Ebbinghaus forgetting curve and access strengthening."""

from __future__ import annotations

import math
from datetime import datetime, timezone

from brain.antahkarana.chitta.models import ChittaMemory


class ForgettingCurve:
    """Computes memory strength decay and handles access-based reinforcement."""

    def current_strength(self, memory: ChittaMemory) -> float:
        """Ebbinghaus exponential decay: strength * exp(-decay_rate * days).

        The result is floored at ``importance * 0.3`` so important memories
        never fully vanish.
        """
        if memory.last_accessed is None:
            # Never accessed — treat creation time as the anchor.
            anchor = memory.created_at
        else:
            anchor = memory.last_accessed

        now = datetime.now(timezone.utc)
        delta = now - anchor
        days = max(delta.total_seconds() / 86_400, 0.0)

        raw = memory.strength * math.exp(-memory.decay_rate * days)
        floor = memory.importance * 0.3
        return max(raw, floor)

    def on_access(self, memory: ChittaMemory) -> ChittaMemory:
        """Strengthen a memory on retrieval.

        * access_count += 1
        * strength boosted by 0.1 (capped at 1.0)
        * last_accessed set to now
        * decay_rate reduced by 10 % (spacing effect)
        """
        memory.access_count += 1
        memory.strength = min(1.0, memory.strength + 0.1)
        memory.last_accessed = datetime.now(timezone.utc)
        memory.decay_rate *= 0.9
        memory.updated_at = datetime.now(timezone.utc)
        return memory
