"""Nugget-based grading for synthesis-heavy grounded answers."""

from __future__ import annotations

from typing import Any

from brain.grounded.evals.tasks import Nugget


def grade_nuggets(
    answer: str,
    nuggets: list[Nugget],
    *,
    case_sensitive: bool = False,
) -> dict[str, Any]:
    """Grade an answer against nuggets.

    Returns a dict with:
      - nugget_scores: per-nugget match results
      - completeness: fraction of nuggets found (weighted by importance)
      - required_met: whether all required nuggets were found
      - total_score: overall score [0, 1]
    """
    if not nuggets:
        return {
            "nugget_scores": [],
            "completeness": 1.0,
            "required_met": True,
            "total_score": 1.0,
        }

    text = answer if case_sensitive else answer.lower()
    results: list[dict[str, Any]] = []
    total_weight = 0.0
    matched_weight = 0.0
    all_required_met = True

    for nugget in nuggets:
        target = nugget.text if case_sensitive else nugget.text.lower()
        found = target in text
        results.append(
            {
                "nugget_id": nugget.nugget_id,
                "text": nugget.text,
                "found": found,
                "importance": nugget.importance,
                "required": nugget.required,
            }
        )
        total_weight += nugget.importance
        if found:
            matched_weight += nugget.importance
        elif nugget.required:
            all_required_met = False

    completeness = matched_weight / total_weight if total_weight > 0 else 0.0

    return {
        "nugget_scores": results,
        "completeness": completeness,
        "required_met": all_required_met,
        "total_score": completeness if all_required_met else completeness * 0.5,
    }
