"""Chitta layer — memory reconsolidation (deterministic)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from brain.antahkarana.chitta.decay import ForgettingCurve
from brain.antahkarana.chitta.models import ChittaMemory


class Reconsolidator:
    """Reconsolidate a memory when it is recalled in a new context.

    Reconsolidation refreshes strength (via the forgetting curve's on_access)
    and optionally updates content when a correction is supplied.
    """

    def __init__(self, forgetting_curve: ForgettingCurve) -> None:
        self._curve = forgetting_curve

    def reconsolidate(
        self,
        memory: ChittaMemory,
        new_context: dict[str, Any],
    ) -> ChittaMemory:
        """Return the reconsolidated memory (mutated in place).

        Parameters
        ----------
        memory:
            The memory to reconsolidate.
        new_context:
            Contextual information. If it contains a ``"correction"`` key the
            memory content is replaced with that value.
        """
        # Refresh strength via access
        memory = self._curve.on_access(memory)

        # Apply correction if present
        correction = new_context.get("correction")
        if correction is not None:
            memory.content = str(correction)
            memory.updated_at = datetime.now(timezone.utc)

        # Merge any extra metadata from the new context (except "correction")
        for key, value in new_context.items():
            if key != "correction":
                memory.metadata[key] = value

        return memory
