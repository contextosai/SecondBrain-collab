"""Buddhi — deterministic contradiction detection (no LLM)."""

from __future__ import annotations

import re
from collections import defaultdict

from brain.antahkarana.buddhi.models import Contradiction

# Patterns for extracting dates and numbers
_DATE_PATTERN = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_NUMBER_PATTERN = re.compile(
    r"(\$?\d[\d,]*\.?\d*)\s*(%|dollars?|USD|EUR|GBP|units?|hours?|days?)?", re.IGNORECASE
)


def _extract_topic(item: dict) -> str:
    """Best-effort topic key for grouping."""
    return (item.get("topic") or item.get("title") or item.get("source", "")).strip().lower()


class ContradictionDetector:
    """Find contradictions between context items using deterministic heuristics."""

    def find(self, context_items: list[dict]) -> list[Contradiction]:
        """Return a list of detected contradictions."""
        contradictions: list[Contradiction] = []
        if len(context_items) < 2:
            return contradictions

        contradictions.extend(self._check_date_conflicts(context_items))
        contradictions.extend(self._check_numeric_conflicts(context_items))
        return contradictions

    # ------------------------------------------------------------------
    # Date conflicts: same topic, different dates
    # ------------------------------------------------------------------

    def _check_date_conflicts(self, items: list[dict]) -> list[Contradiction]:
        results: list[Contradiction] = []
        by_topic: dict[str, list[tuple[str, str]]] = defaultdict(list)

        for item in items:
            topic = _extract_topic(item)
            if not topic:
                continue
            text = item.get("content") or item.get("text") or ""
            dates = _DATE_PATTERN.findall(text)
            item_id = item.get("id") or item.get("source") or text[:40]
            for d in dates:
                by_topic[topic].append((str(item_id), d))

        for topic, entries in by_topic.items():
            if len(entries) < 2:
                continue
            unique_dates = {d for _, d in entries}
            if len(unique_dates) > 1:
                ids = [e[0] for e in entries]
                results.append(
                    Contradiction(
                        kind="temporal",
                        item_a=ids[0],
                        item_b=ids[1],
                        description=f"Topic '{topic}' has conflicting dates: {sorted(unique_dates)}",  # noqa: E501
                    )
                )

        return results

    # ------------------------------------------------------------------
    # Numeric conflicts: same topic, different values
    # ------------------------------------------------------------------

    def _check_numeric_conflicts(self, items: list[dict]) -> list[Contradiction]:
        results: list[Contradiction] = []
        by_topic: dict[str, list[tuple[str, str]]] = defaultdict(list)

        for item in items:
            topic = _extract_topic(item)
            if not topic:
                continue
            text = item.get("content") or item.get("text") or ""
            numbers = _NUMBER_PATTERN.findall(text)
            item_id = item.get("id") or item.get("source") or text[:40]
            for num, unit in numbers:
                # Normalise: strip $ and commas
                clean = num.replace("$", "").replace(",", "")
                by_topic[topic].append((str(item_id), f"{clean} {unit}".strip()))

        for topic, entries in by_topic.items():
            if len(entries) < 2:
                continue
            unique_vals = {v for _, v in entries}
            if len(unique_vals) > 1:
                ids = [e[0] for e in entries]
                results.append(
                    Contradiction(
                        kind="factual",
                        item_a=ids[0],
                        item_b=ids[1],
                        description=f"Topic '{topic}' has conflicting values: {sorted(unique_vals)}",  # noqa: E501
                    )
                )

        return results
