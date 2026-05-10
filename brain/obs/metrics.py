"""In-process metrics registry for counters and timings."""

from __future__ import annotations

from collections import defaultdict


class MetricsRegistry:
    def __init__(self):
        self.counters: dict[str, int] = defaultdict(int)
        self.timings_ms: dict[str, list[int]] = defaultdict(list)

    def incr(self, name: str, value: int = 1) -> None:
        self.counters[name] += value

    def timing(self, name: str, value_ms: int) -> None:
        self.timings_ms[name].append(max(0, int(value_ms)))

    def snapshot(self) -> dict:
        return {
            "counters": dict(self.counters),
            "timings": {
                name: {
                    "count": len(vals),
                    "avg_ms": int(sum(vals) / len(vals)) if vals else 0,
                    "max_ms": max(vals) if vals else 0,
                }
                for name, vals in self.timings_ms.items()
            },
        }


GLOBAL_METRICS = MetricsRegistry()


def record_tool_call(tool_id: str, status: str) -> None:
    """Forward to Prometheus counter in brain.serve.metrics when available."""
    GLOBAL_METRICS.incr(f"tool_calls.{status}")
    try:
        from brain.serve.metrics import record_tool_call as _prom  # type: ignore[import]

        _prom(tool_id, status)
    except Exception:
        pass
