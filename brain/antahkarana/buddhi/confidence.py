"""Buddhi — confidence calibration (deterministic, no LLM)."""

from __future__ import annotations

from datetime import datetime, timezone

from brain.antahkarana.buddhi.models import ConfidenceAssessment


class ConfidenceCalibrator:
    """Assess aggregate confidence over a set of context items."""

    def assess(self, context_items: list[dict]) -> ConfidenceAssessment:
        """Return a ConfidenceAssessment for the given context items.

        Each item may contain:
          - ``confidence`` (float): per-item confidence score
          - ``source`` (str): source identifier
          - ``created_at`` or ``date`` (ISO str): timestamp
        """
        if not context_items:
            return ConfidenceAssessment(score=0.0, source_count=0, gaps=["no context items"])

        # Aggregate confidence
        confidences = [item.get("confidence", 0.5) for item in context_items]
        avg_conf = sum(confidences) / len(confidences)

        # Unique sources
        sources: set[str] = set()
        for item in context_items:
            src = item.get("source") or item.get("path") or ""
            if src:
                sources.add(src)
        source_count = len(sources)

        # Gaps
        gaps: list[str] = []
        if source_count < 2:
            gaps.append("limited sources")
        if len(context_items) == 1:
            gaps.append("single item")

        # Staleness
        staleness_days = 0.0
        ages: list[float] = []
        now = datetime.now(timezone.utc)
        for item in context_items:
            date_str = item.get("created_at") or item.get("date")
            if date_str:
                try:
                    dt = datetime.fromisoformat(str(date_str).replace("Z", "+00:00"))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    ages.append((now - dt).total_seconds() / 86400)
                except (ValueError, TypeError):
                    pass
        if ages:
            staleness_days = sum(ages) / len(ages)

        return ConfidenceAssessment(
            score=round(avg_conf, 4),
            source_count=source_count,
            has_contradictions=False,  # set by engine after contradiction detection
            gaps=gaps,
            staleness_days=round(staleness_days, 2),
        )
