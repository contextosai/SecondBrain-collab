"""Reporting utilities for grounded reasoning observability."""

from __future__ import annotations

from typing import Any


def format_metrics_text(metrics: dict[str, Any]) -> str:
    """Format metrics dict as human-readable text."""
    lines = []
    for key, value in sorted(metrics.items()):
        if isinstance(value, float):
            lines.append(f"  {key}: {value:.4f}")
        else:
            lines.append(f"  {key}: {value}")
    return "\n".join(lines)
