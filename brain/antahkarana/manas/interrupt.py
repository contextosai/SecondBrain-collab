"""Manas — InterruptQueue.

A priority-based heap of impulses whose salience exceeds the preemption
threshold.  The attention router checks this queue before processing
new impulses.
"""

from __future__ import annotations

import heapq

from brain.antahkarana.contracts import Impulse


class InterruptQueue:
    """Min-heap (negated priority) interrupt queue for high-salience impulses."""

    def __init__(self, preemption_threshold: float = 0.85) -> None:
        self._threshold = preemption_threshold
        self._heap: list[tuple[float, int, Impulse]] = []
        self._counter = 0  # tie-breaker for heap ordering

    def push(self, impulse: Impulse, salience: float) -> bool:
        """Push *impulse* if *salience* >= preemption threshold.

        Returns True if the impulse qualified as an interrupt, False otherwise.
        """
        if salience < self._threshold:
            return False
        self._counter += 1
        heapq.heappush(self._heap, (-salience, self._counter, impulse))
        return True

    def pop(self) -> Impulse | None:
        """Pop the highest-salience interrupt, or None if empty."""
        if not self._heap:
            return None
        _, _, impulse = heapq.heappop(self._heap)
        return impulse

    def pending_count(self) -> int:
        """Number of pending interrupts."""
        return len(self._heap)

    def drain(self) -> list[Impulse]:
        """Return all pending interrupts (highest salience first), clearing the queue."""
        items: list[Impulse] = []
        while self._heap:
            _, _, impulse = heapq.heappop(self._heap)
            items.append(impulse)
        return items
