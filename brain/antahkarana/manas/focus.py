"""Manas — FocusObject.

Tracks what the attention router is currently focused on, including
competing impulses that scored below the current focus.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from brain.antahkarana.contracts import Impulse


@dataclass
class FocusObject:
    """Mutable focus tracker for the Manas attention layer."""

    current: Impulse | None = None
    score: float = 0.0
    since: datetime | None = None
    competing: list[tuple[Impulse, float]] = field(default_factory=list)

    # Cap competing list to avoid unbounded growth.
    _max_competing: int = field(default=32, repr=False)

    def update(self, impulse: Impulse, new_score: float) -> None:
        """Update focus if *new_score* exceeds current score.

        The displaced impulse (if any) is pushed to *competing*.
        """
        if self.current is None or new_score > self.score:
            if self.current is not None:
                self.competing.append((self.current, self.score))
                if len(self.competing) > self._max_competing:
                    self.competing = self.competing[-self._max_competing :]
            self.current = impulse
            self.score = new_score
            self.since = datetime.now(timezone.utc)
        else:
            # Lower score — just record as competing.
            self.competing.append((impulse, new_score))
            if len(self.competing) > self._max_competing:
                self.competing = self.competing[-self._max_competing :]

    def clear(self) -> None:
        """Reset focus entirely."""
        self.current = None
        self.score = 0.0
        self.since = None
        self.competing.clear()

    def to_dict(self) -> dict[str, Any]:
        """Serialise for CLI / API consumption."""
        return {
            "current": self.current.to_dict() if self.current else None,
            "score": self.score,
            "since": self.since.isoformat() if self.since else None,
            "competing_count": len(self.competing),
            "competing": [
                {"impulse_id": imp.impulse_id, "score": s}
                for imp, s in self.competing[-5:]  # last 5 for brevity
            ],
        }
