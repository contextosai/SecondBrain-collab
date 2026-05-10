"""Reporting utilities for grounded reasoning eval results."""

from __future__ import annotations

from typing import Any


def format_summary_text(summary: dict[str, Any]) -> str:
    """Format eval summary as human-readable text."""
    lines = [
        f"Eval Suite: {summary.get('suite_id', 'unknown')}",
        f"Total: {summary['total']}  Passed: {summary['passed']}  Failed: {summary['failed']}",
        f"Overall Score: {summary['overall_score']:.4f}",
        "",
        "By Family:",
    ]
    for fam, stats in summary.get("by_family", {}).items():
        lines.append(
            f"  {fam}: {stats['passed']}/{stats['count']} passed, "
            f"avg_score={stats['avg_score']:.4f}"
        )
    return "\n".join(lines)
