"""Chitta layer — deterministic importance weighting."""

from __future__ import annotations

from typing import Any

_URGENCY_KEYWORDS = frozenset(
    {
        "urgent",
        "deadline",
        "critical",
        "asap",
        "immediately",
        "blocker",
        "emergency",
        "time-sensitive",
    }
)

# Weights for each signal (must sum to 1.0).
_WEIGHTS: dict[str, float] = {
    "decision_involvement": 0.30,
    "person_involvement": 0.20,
    "repetition": 0.20,
    "urgency_markers": 0.30,
}

_REPETITION_THRESHOLD = 3


class ImportanceWeighter:
    """Deterministic importance scorer — no LLM required."""

    def compute_importance(self, content: str, metadata: dict[str, Any]) -> float:
        """Return a 0.0-1.0 importance score for a memory candidate.

        Signals
        -------
        * decision_involvement — metadata contains "decision" key
        * person_involvement  — metadata contains a non-empty "people" list
        * repetition          — metadata "access_count" exceeds threshold
        * urgency_markers     — content contains urgency keywords
        """
        scores: dict[str, float] = {}

        # Decision involvement
        scores["decision_involvement"] = 1.0 if "decision" in metadata else 0.0

        # Person involvement
        people = metadata.get("people")
        scores["person_involvement"] = 1.0 if people and len(people) > 0 else 0.0

        # Repetition
        access_count = metadata.get("access_count", 0)
        if access_count >= _REPETITION_THRESHOLD:
            scores["repetition"] = min(access_count / (_REPETITION_THRESHOLD * 3), 1.0)
        else:
            scores["repetition"] = 0.0

        # Urgency markers
        lower = content.lower()
        hits = sum(1 for kw in _URGENCY_KEYWORDS if kw in lower)
        scores["urgency_markers"] = min(hits / 2.0, 1.0)

        # Weighted average
        total = sum(scores[signal] * weight for signal, weight in _WEIGHTS.items())
        return max(0.0, min(1.0, total))
