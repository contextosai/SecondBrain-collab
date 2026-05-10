"""Goal-Directed Attention Steering — Sankalpa→Manas feedback loop.

Active goals dynamically boost the salience of impulses that mention
goal-relevant topics.  This closes the Sankalpa→Manas feedback loop so the
system genuinely pursues its goals, rather than reacting to whatever is
loudest.

Mechanism:
  1. Load active goals from GoalRegistry, sorted by (priority × remaining progress).
  2. For each goal, extract keyword terms from title + success_criteria.
  3. Compute overlap between impulse content and goal terms.
  4. Return a salience boost ∈ [0, max_boost] — proportional to goal priority
     and term overlap.

SecondBrain advantage over human cognition:
  Humans unconsciously anchor attention on the most recent or emotionally
  charged stimulus.  This module anchors attention on *declared goals* —
  deliberate, quantified intent that persists across sessions.

Usage::

    steerer = GoalAttentionSteerer(goal_registry, config)
    boost = steerer.compute_boost(impulse)
    # salience += boost  (capped to 1.0 by caller)
"""

from __future__ import annotations

import logging
from typing import Any

from brain.antahkarana.config import AntahkaranaConfig

log = logging.getLogger(__name__)

_MAX_BOOST: float = 0.20  # maximum salience boost per impulse
_TOP_GOALS: int = 5  # how many active goals to consider


class GoalAttentionSteerer:
    """Compute a salience boost based on active goal alignment."""

    def __init__(
        self,
        goal_registry: Any,
        config: AntahkaranaConfig | None = None,
        *,
        max_boost: float = _MAX_BOOST,
        top_goals: int = _TOP_GOALS,
    ) -> None:
        self._registry = goal_registry
        self._config = config or AntahkaranaConfig()
        self._max_boost = max(0.0, min(0.50, max_boost))
        self._top_goals = max(1, top_goals)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def compute_boost(self, impulse: Any) -> float:
        """Return a salience boost [0, max_boost] for this impulse.

        Parameters
        ----------
        impulse:
            Any object with a ``payload`` dict containing ``content``,
            ``query``, or ``text`` keys.
        """
        if not self._config.sankalpa_attention_steering_enabled:
            return 0.0

        goals = self._fetch_top_goals()
        if not goals:
            return 0.0

        impulse_words = self._impulse_words(impulse)
        if not impulse_words:
            return 0.0

        max_score: float = 0.0
        for goal in goals:
            goal_words = self._goal_words(goal)
            if not goal_words:
                continue
            overlap = len(impulse_words & goal_words) / max(len(goal_words), 1)
            # Weight by goal priority and remaining work (1 - progress)
            priority = float(getattr(goal, "priority", 0.5) or 0.5)
            urgency = 1.0 - float(getattr(goal, "progress", 0.0) or 0.0)
            score = overlap * priority * urgency
            if score > max_score:
                max_score = score

        boost = min(self._max_boost, max_score * self._max_boost * 2.0)
        if boost > 0.02:
            log.debug("goal_steering: boost=%.3f for impulse", boost)
        return round(boost, 4)

    def top_goal_terms(self) -> list[str]:
        """Return a flat list of keyword terms from the top active goals.

        Useful for injecting goal context into Manas prompt variables.
        """
        goals = self._fetch_top_goals()
        terms: list[str] = []
        for goal in goals:
            terms.extend(self._goal_words(goal))
        # Deduplicate, preserve rough frequency order
        seen: set[str] = set()
        result: list[str] = []
        for t in terms:
            if t not in seen:
                seen.add(t)
                result.append(t)
        return result[:40]

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _fetch_top_goals(self) -> list[Any]:
        try:
            goals = self._registry.active_goals() or []
        except Exception as exc:
            log.debug("goal_steering: failed to fetch goals: %s", exc)
            return []

        # Sort by priority × (1 - progress) descending → most urgent first
        def urgency_key(g: Any) -> float:
            p = float(getattr(g, "priority", 0.5) or 0.5)
            prog = float(getattr(g, "progress", 0.0) or 0.0)
            return p * (1.0 - prog)

        return sorted(goals, key=urgency_key, reverse=True)[: self._top_goals]

    @staticmethod
    def _goal_words(goal: Any) -> set[str]:
        """Extract meaningful keywords from a goal."""
        _STOP = {"the", "and", "for", "are", "was", "that", "this", "with", "from", "to", "a"}
        text = str(getattr(goal, "title", "") or "")
        for criterion in getattr(goal, "success_criteria", []) or []:
            text += " " + str(criterion)
        return {w.lower() for w in text.split() if len(w) > 2 and w.lower() not in _STOP}

    @staticmethod
    def _impulse_words(impulse: Any) -> set[str]:
        payload = getattr(impulse, "payload", None) or {}
        if isinstance(payload, dict):
            content = (
                str(payload.get("content") or "")
                + " "
                + str(payload.get("query") or "")
                + " "
                + str(payload.get("text") or "")
            )
        else:
            content = str(payload)
        return {w.lower() for w in content.split() if len(w) > 2}
