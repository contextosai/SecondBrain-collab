"""Predictive Context Pre-loader — anticipates needed context before it's asked.

Analyses the current focus impulse and recent decision history to predict
what topics will be needed next, then pre-loads them from Chitta into the
working memory context dict.

This exceeds human cognition by maintaining a *zero-latency* context cache —
humans must consciously recall or search; SecondBrain pre-fetches.

Usage:
    loader = PredictiveContextLoader(config)
    extra_context = loader.preload(focus_impulse, chitta_store, decision_store=ds)
    ctx["predicted_context"] = extra_context
"""

from __future__ import annotations

import logging
from typing import Any

from brain.antahkarana.chitta.models import ChittaMemory
from brain.antahkarana.config import AntahkaranaConfig
from brain.antahkarana.utils.text_clustering import jaccard as _jaccard
from brain.antahkarana.utils.text_clustering import keywords as _keywords

log = logging.getLogger(__name__)

_MAX_PREDICTED: int = 5  # max predicted context items to return
_MIN_RELEVANCE: float = 0.15  # minimum Jaccard relevance to include


class PredictiveContextLoader:
    """Pre-loads Chitta context based on the current focus trajectory.

    Algorithm:
    1. Extract topics from current focus impulse
    2. Look up recent decision history for follow-on patterns
    3. Score all relevant Chitta memories by combined relevance
    4. Return top-k predicted context items
    """

    def __init__(
        self,
        config: AntahkaranaConfig | None = None,
        *,
        max_predicted: int = _MAX_PREDICTED,
        min_relevance: float = _MIN_RELEVANCE,
    ) -> None:
        self._config = config or AntahkaranaConfig()
        self._max_predicted = max_predicted
        self._min_relevance = min_relevance

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def preload(
        self,
        focus_impulse: Any,
        chitta_store: Any,
        *,
        decision_store: Any | None = None,
        recent_impressions: list[Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Return predicted context items (formatted for working_memory injection).

        Parameters
        ----------
        focus_impulse:
            The current Impulse that has focus (Manas has accepted it).
        chitta_store:
            ChittaStore to retrieve predicted context from.
        decision_store:
            Optional RuntimeDecisionStore — if provided, mines follow-on patterns.
        recent_impressions:
            Recent Impression objects from prior loop steps.

        Returns
        -------
        list of context-item dicts (schema: {content, source, relevance, type})
        """
        # Step 1: Build current-topic keyword set
        current_topics = self._extract_topics(focus_impulse, recent_impressions)
        if not current_topics:
            self._record_metric("skipped")
            return []

        # Step 2: Derive predicted topics from decision history
        predicted_topics = self._predict_followon_topics(current_topics, decision_store)
        all_topics = current_topics | predicted_topics

        # Step 3: Score Chitta memories against predicted topics
        scored = self._score_memories(chitta_store, all_topics)

        # Outcome label for Prometheus: "hit" if we surfaced predicted
        # context items (Manas brought something back), "miss" if the
        # prediction yielded nothing usable.
        items = [
            {
                "content": mem.content[:400],
                "source": f"chitta.{mem.store_type}",
                "relevance": round(score, 4),
                "type": "predicted",
                "chitta_id": mem.id,
            }
            for score, mem in scored[: self._max_predicted]
        ]
        self._record_metric("hit" if items else "miss")
        return items

    @staticmethod
    def _record_metric(outcome: str) -> None:
        """Best-effort Prometheus emit. Never blocks the predictive path
        on import or registry mutation errors."""
        try:
            from brain.serve.metrics import record_manas_preload

            record_manas_preload(outcome)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _extract_topics(
        self,
        focus_impulse: Any,
        recent_impressions: list[Any] | None,
    ) -> frozenset[str]:
        """Extract keywords from current focus and recent impression residues."""
        texts: list[str] = []

        # Current focus payload
        payload = getattr(focus_impulse, "payload", {}) or {}
        texts.append(str(payload.get("content") or payload.get("query") or ""))
        texts.append(str(payload.get("answer") or payload.get("output_summary") or ""))

        # Recent impression residues
        if recent_impressions:
            for imp in recent_impressions[-5:]:
                residue = getattr(imp, "residue", {}) or {}
                texts.append(str(residue.get("answer") or residue.get("output_summary") or ""))

        combined = " ".join(texts)
        return _keywords(combined)

    def _predict_followon_topics(
        self,
        current_topics: frozenset[str],
        decision_store: Any | None,
    ) -> frozenset[str]:
        """Mine decision history for topics that tend to follow current topics."""
        if decision_store is None or not current_topics:
            return frozenset()

        # Query recent Buddhi judgments
        try:
            records = decision_store.query(
                decision_key="antahkarana.buddhi.judgment",
                limit=30,
            )
        except Exception:
            return frozenset()

        predicted: set[str] = set()
        for record in records:
            intent_text = str(record.get("intent_ref") or "")
            intent_kw = _keywords(intent_text)

            # If this past decision overlaps with current topics...
            if _jaccard(intent_kw, current_topics) >= 0.10:
                # ...harvest the output keywords as predicted follow-on topics
                output = record.get("output") or {}
                if isinstance(output, dict):
                    answer_text = str(output.get("answer") or "")
                    predicted.update(_keywords(answer_text))

        # Exclude words already in current_topics (we want *new* predictions)
        return frozenset(predicted - current_topics)

    def _score_memories(
        self,
        chitta_store: Any,
        query_topics: frozenset[str],
    ) -> list[tuple[float, ChittaMemory]]:
        """Score Chitta memories by Jaccard relevance against query_topics."""
        if not query_topics:
            return []

        try:
            # Recall with empty query → gets all recent high-strength memories
            memories: list[ChittaMemory] = chitta_store.recall(
                query="", top_k=40, min_strength=0.15
            )
        except Exception:
            return []

        scored: list[tuple[float, ChittaMemory]] = []
        for mem in memories:
            mem_kw = _keywords(mem.content)
            relevance = _jaccard(mem_kw, query_topics)
            if relevance >= self._min_relevance:
                # Boost by memory importance
                combined_score = relevance * 0.7 + mem.importance * 0.3
                scored.append((combined_score, mem))

        scored.sort(key=lambda t: t[0], reverse=True)
        return scored
