"""Process-wide compression metrics — what is the layer actually saving?

Each :class:`~brain.kernel.compression.router.CompressionResult` reports its own
savings, but an operator (or a harness audit) wants the aggregate: how often each
strategy fired, how many tokens it removed, and how often a compression attempt
wasn't worth keeping. This is that tally.

It is deliberately tiny and dependency-free: a thread-safe per-strategy counter
with a snapshot view. The router records into the process-wide singleton
(:func:`get_compression_metrics`) after every *fresh* compression attempt — cache
hits and below-threshold skips are not counted, so the numbers reflect real work.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass


@dataclass(frozen=True)
class StrategyStat:
    """Aggregate for one strategy (e.g. ``json_crush``, ``passthrough``)."""

    count: int
    tokens_before: int
    tokens_after: int

    @property
    def tokens_saved(self) -> int:
        return max(0, self.tokens_before - self.tokens_after)

    @property
    def avg_ratio(self) -> float:
        """Mean fraction of tokens removed across this strategy's attempts."""
        if self.tokens_before <= 0:
            return 0.0
        return self.tokens_saved / self.tokens_before


class CompressionMetrics:
    """Thread-safe per-strategy savings aggregator.

    Construct your own for isolated use, or call :func:`get_compression_metrics`
    for the process-wide singleton the router records into by default.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # strategy -> [count, tokens_before, tokens_after]
        self._by_strategy: dict[str, list[int]] = {}

    def record(self, *, strategy: str, tokens_before: int, tokens_after: int) -> None:
        """Record one compression attempt's outcome."""
        with self._lock:
            row = self._by_strategy.setdefault(strategy, [0, 0, 0])
            row[0] += 1
            row[1] += max(0, int(tokens_before))
            row[2] += max(0, int(tokens_after))

    def snapshot(self) -> dict[str, StrategyStat]:
        """Return an immutable per-strategy view."""
        with self._lock:
            return {
                name: StrategyStat(count=row[0], tokens_before=row[1], tokens_after=row[2])
                for name, row in sorted(self._by_strategy.items())
            }

    @property
    def totals(self) -> StrategyStat:
        """Aggregate across every strategy."""
        with self._lock:
            count = sum(r[0] for r in self._by_strategy.values())
            before = sum(r[1] for r in self._by_strategy.values())
            after = sum(r[2] for r in self._by_strategy.values())
        return StrategyStat(count=count, tokens_before=before, tokens_after=after)

    def reset(self) -> None:
        with self._lock:
            self._by_strategy.clear()


_default_metrics: CompressionMetrics | None = None
_default_lock = threading.Lock()


def get_compression_metrics() -> CompressionMetrics:
    """Return the process-wide :class:`CompressionMetrics` singleton."""
    global _default_metrics
    if _default_metrics is not None:
        return _default_metrics
    with _default_lock:
        if _default_metrics is None:
            _default_metrics = CompressionMetrics()
        return _default_metrics


__all__ = ["StrategyStat", "CompressionMetrics", "get_compression_metrics"]
