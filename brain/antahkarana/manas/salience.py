"""Manas — SalienceScorer.

Computes a weighted salience score for any impulse using six deterministic
signals: recency, relevance, novelty, urgency, open-loop, and goal-alignment.
No LLM calls — purely algorithmic.
"""

from __future__ import annotations

import hashlib
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any

from brain.antahkarana.contracts import Impulse

# Markers that indicate unresolved work in payload text.
_OPEN_LOOP_MARKERS = {"todo", "fixme", "open-loop", "openloop", "question", "unresolved", "tbd"}

# Max items in the novelty seen-set before evicting oldest.
_NOVELTY_CACHE_MAX = 2048


class SalienceScorer:
    """Deterministic salience scorer for Manas attention routing."""

    def __init__(self, weights: dict[str, float] | None = None) -> None:
        self._weights: dict[str, float] = weights or {
            "recency": 0.20,
            "relevance": 0.25,
            "novelty": 0.15,
            "urgency": 0.15,
            "open_loop": 0.10,
            "goal_align": 0.15,
        }
        # Ordered dict so we can evict oldest entries when cache is full.
        self._seen_hashes: OrderedDict[str, None] = OrderedDict()
        self._last_signals: dict[str, float] = {}

    @property
    def last_signals(self) -> dict[str, float]:
        return dict(self._last_signals)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def score(
        self,
        impulse: Impulse,
        self_model: Any | None = None,
        goals: list[str] | None = None,
    ) -> float:
        """Return a [0, 1] salience score for *impulse*."""
        details = self.score_details(impulse, self_model=self_model, goals=goals)
        return details["final"]

    def score_details(
        self,
        impulse: Impulse,
        self_model: Any | None = None,
        goals: list[str] | None = None,
    ) -> dict[str, float]:
        """Return the full salience signal breakdown for *impulse*."""
        signals = {
            "recency": self._recency_score(impulse),
            "relevance": self._relevance_score(impulse, self_model),
            "novelty": self._novelty_score(impulse),
            "urgency": self._urgency_score(impulse),
            "open_loop": self._open_loop_score(impulse),
            "goal_align": self._goal_alignment(impulse, goals),
        }
        signals["final"] = self._weighted_combine(signals, self._weights)

        # Apply Vairagya (Detachment) based on Triguna
        from brain.antahkarana.contracts import Guna

        if impulse.guna == Guna.TAMAS:
            signals["final"] = max(0.0, signals["final"] - 0.4)
        elif impulse.guna == Guna.SATTVA:
            signals["final"] = min(1.0, signals["final"] + 0.2)

        self._last_signals = dict(signals)
        return signals

    # ------------------------------------------------------------------
    # Individual signal functions (all return 0.0–1.0)
    # ------------------------------------------------------------------

    def _recency_score(self, impulse: Impulse) -> float:
        """Time-based decay: newer impulses score higher."""
        now = datetime.now(timezone.utc)
        age_ms = (now - impulse.timestamp).total_seconds() * 1000
        ttl = max(impulse.ttl_ms, 1)
        # Linear decay from 1.0 (just created) to 0.0 (at TTL).
        return max(0.0, min(1.0, 1.0 - age_ms / ttl))

    def _relevance_score(self, impulse: Impulse, self_model: Any | None) -> float:
        """Keyword overlap between impulse payload and self-model themes/roles."""
        if self_model is None:
            return 0.5  # neutral when no self-model available

        # Extract keywords from self_model — accept dict or object with themes/roles.
        model_words: set[str] = set()
        if isinstance(self_model, dict):
            for key in ("themes", "roles", "interests", "current_themes", "values"):
                items = self_model.get(key, [])
                if isinstance(items, list):
                    for item in items:
                        if isinstance(item, dict):
                            model_words.update(str(item.get("name", "")).lower().split())
                        else:
                            model_words.update(str(item).lower().split())
        elif hasattr(self_model, "current_themes") or hasattr(self_model, "roles"):
            for item in getattr(self_model, "current_themes", []):
                model_words.update(str(item).lower().split())
            for item in getattr(self_model, "values", []):
                model_words.update(str(item).lower().split())
            for role in getattr(self_model, "roles", []):
                role_name = getattr(role, "name", role)
                model_words.update(str(role_name).lower().split())

        if not model_words:
            return 0.5

        payload_words = _payload_words(impulse)
        if not payload_words:
            return 0.0

        overlap = payload_words & model_words
        return min(1.0, len(overlap) / max(1, min(len(payload_words), len(model_words))))

    def _novelty_score(self, impulse: Impulse) -> float:
        """Hash-based novelty check — unseen content scores 1.0, seen scores 0.0."""
        h = _content_hash(impulse)
        if h in self._seen_hashes:
            # Move to end so it isn't evicted soon.
            self._seen_hashes.move_to_end(h)
            return 0.0
        # Add to seen set, evict oldest if full.
        self._seen_hashes[h] = None
        if len(self._seen_hashes) > _NOVELTY_CACHE_MAX:
            self._seen_hashes.popitem(last=False)
        return 1.0

    def _urgency_score(self, impulse: Impulse) -> float:
        """Direct from impulse.priority (already 0–1)."""
        return max(0.0, min(1.0, impulse.priority))

    def _open_loop_score(self, impulse: Impulse) -> float:
        """Check if payload text contains open-loop markers."""
        words = _payload_words(impulse)
        if not words:
            return 0.0
        hits = words & _OPEN_LOOP_MARKERS
        return min(1.0, len(hits) * 0.5)  # each marker adds 0.5, cap at 1.0

    def _goal_alignment(self, impulse: Impulse, goals: list[str] | None) -> float:
        """Keyword overlap between payload and active goal descriptions."""
        if not goals:
            return 0.0
        goal_words: set[str] = set()
        for g in goals:
            if hasattr(g, "title"):
                goal_words.update(str(getattr(g, "title", "")).lower().split())
            else:
                goal_words.update(str(g).lower().split())
        if not goal_words:
            return 0.0
        payload_words = _payload_words(impulse)
        if not payload_words:
            return 0.0
        overlap = payload_words & goal_words
        return min(1.0, len(overlap) / max(1, min(len(payload_words), len(goal_words))))

    # ------------------------------------------------------------------
    # Weighted combination
    # ------------------------------------------------------------------

    @staticmethod
    def _weighted_combine(signals: dict[str, float], weights: dict[str, float]) -> float:
        """Weighted sum of signal scores, normalised to [0, 1]."""
        total_weight = sum(weights.get(k, 0.0) for k in signals)
        if total_weight == 0:
            return 0.0
        weighted_sum = sum(signals[k] * weights.get(k, 0.0) for k in signals)
        return max(0.0, min(1.0, weighted_sum / total_weight))


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------


def _payload_words(impulse: Impulse) -> set[str]:
    """Extract a lowered word-set from impulse payload values."""
    words: set[str] = set()
    for v in impulse.payload.values():
        if isinstance(v, str):
            words.update(v.lower().split())
        elif isinstance(v, list):
            for item in v:
                if isinstance(item, str):
                    words.update(item.lower().split())
    return words


def _content_hash(impulse: Impulse) -> str:
    """Deterministic hash of impulse content for novelty detection."""
    raw = f"{impulse.kind}:{sorted(impulse.payload.items())}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]
