"""Per-tool invocation tracker for an agent run.

Maintains a running tally of how many times each tool was called,
how many succeeded vs failed, and aggregated latency. Useful for:

* enforcing per-tool call caps inside a single run
  (``tracker.call_count("vault.write") < 3``)
* surfacing cost/throughput summaries at the end of a run
* deciding whether the next planner step should re-use a recent
  result rather than re-running the same tool

The tracker is process-local and not thread-safe by default; tests and
single-event-loop runtimes can use it directly. For wave-parallel
runners that mutate from multiple threads, wrap calls with a lock or
pass ``thread_safe=True`` to use an internal :class:`threading.Lock`.

State serialises cleanly to a dict so it can be embedded in
:class:`RunState.metadata` for HITL pause/resume.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any, Mapping

__all__ = ["ToolStats", "ToolUseTracker"]


@dataclass
class ToolStats:
    """Aggregate stats for a single tool over a run."""

    calls: int = 0
    successes: int = 0
    failures: int = 0
    total_latency_ms: float = 0.0
    min_latency_ms: float | None = None
    max_latency_ms: float | None = None

    @property
    def avg_latency_ms(self) -> float:
        return self.total_latency_ms / self.calls if self.calls else 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "calls": self.calls,
            "successes": self.successes,
            "failures": self.failures,
            "total_latency_ms": self.total_latency_ms,
            "min_latency_ms": self.min_latency_ms,
            "max_latency_ms": self.max_latency_ms,
            "avg_latency_ms": self.avg_latency_ms,
        }


class ToolUseTracker:
    """Per-tool call/latency/success accounting for a single run."""

    def __init__(self, *, thread_safe: bool = False) -> None:
        self._stats: dict[str, ToolStats] = {}
        self._lock = threading.Lock() if thread_safe else None

    # ------------------------------------------------------------------
    # Recording
    # ------------------------------------------------------------------

    def record(
        self,
        tool_name: str,
        *,
        success: bool,
        latency_ms: float = 0.0,
    ) -> None:
        """Record one invocation of *tool_name*."""
        if self._lock is not None:
            with self._lock:
                self._record_unlocked(tool_name, success, latency_ms)
        else:
            self._record_unlocked(tool_name, success, latency_ms)

    def _record_unlocked(self, tool_name: str, success: bool, latency_ms: float) -> None:
        stats = self._stats.setdefault(tool_name, ToolStats())
        stats.calls += 1
        if success:
            stats.successes += 1
        else:
            stats.failures += 1
        latency = max(0.0, float(latency_ms))
        stats.total_latency_ms += latency
        if stats.min_latency_ms is None or latency < stats.min_latency_ms:
            stats.min_latency_ms = latency
        if stats.max_latency_ms is None or latency > stats.max_latency_ms:
            stats.max_latency_ms = latency

    # ------------------------------------------------------------------
    # Query
    # ------------------------------------------------------------------

    def stats_for(self, tool_name: str) -> ToolStats:
        """Return stats for *tool_name* (empty :class:`ToolStats` if unseen)."""
        return self._stats.get(tool_name, ToolStats())

    def call_count(self, tool_name: str) -> int:
        return self.stats_for(tool_name).calls

    def total_calls(self) -> int:
        return sum(s.calls for s in self._stats.values())

    def tools_used(self) -> list[str]:
        return sorted(self._stats.keys())

    def __contains__(self, tool_name: str) -> bool:
        return tool_name in self._stats

    def __len__(self) -> int:
        return len(self._stats)

    # ------------------------------------------------------------------
    # Serialisation
    # ------------------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        return {tool_name: stats.to_dict() for tool_name, stats in self._stats.items()}

    def load(self, data: Mapping[str, Mapping[str, Any]]) -> None:
        """Rehydrate state from a previous :meth:`snapshot`.

        Existing entries for tool names present in *data* are replaced;
        other tools' stats are left untouched.
        """
        for tool_name, stats_data in data.items():
            self._stats[tool_name] = ToolStats(
                calls=int(stats_data.get("calls", 0)),
                successes=int(stats_data.get("successes", 0)),
                failures=int(stats_data.get("failures", 0)),
                total_latency_ms=float(stats_data.get("total_latency_ms", 0.0)),
                min_latency_ms=(
                    float(stats_data["min_latency_ms"])
                    if stats_data.get("min_latency_ms") is not None
                    else None
                ),
                max_latency_ms=(
                    float(stats_data["max_latency_ms"])
                    if stats_data.get("max_latency_ms") is not None
                    else None
                ),
            )

    def reset(self) -> None:
        if self._lock is not None:
            with self._lock:
                self._stats.clear()
        else:
            self._stats.clear()
