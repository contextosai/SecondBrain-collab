"""Replay bridge — connect grounded reasoning scores to autotune idea seeding.

Low-scoring grounded trajectories represent measurable capability gaps.
This module:
  1. Queries grounded_trajectories for task families with low avg reward score.
  2. Maps each weak family to the corresponding autotune lane.
  3. Generates a concrete mutation hypothesis for that lane.
  4. Injects the hypothesis as an IdeaRecord into IdeaMemory so the next
     autotune run can target the exact weakness.

No LLM calls — all hypothesis generation is heuristic / template-driven
for determinism and low overhead.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Mapping: grounded task_family → (autotune lane, mutation strategy hint)
# ---------------------------------------------------------------------------

_FAMILY_TO_LANE: dict[str, tuple[str, str]] = {
    "entity_search": ("vault_retrieval", "retrieval"),
    "cross_doc_synthesis": ("vault_retrieval", "retrieval"),
    "long_doc_extraction": ("vault_retrieval", "retrieval"),
    "exhaustive_retrieval": ("vault_retrieval", "retrieval"),
    "procedural_reasoning": ("repl_prompt", "prompt"),
}

_DEFAULT_LANE = "vault_retrieval"
_DEFAULT_MUTATION = "retrieval"

# ---------------------------------------------------------------------------
# Hypothesis templates per mutation strategy
# ---------------------------------------------------------------------------

_HYPOTHESIS_TEMPLATES: dict[str, str] = {
    "retrieval": (
        "Retrieval quality for task family '{family}' is low (avg_score={score:.3f}). "
        "Hypothesis: widening the top-k window or adjusting the similarity threshold "
        "will surface more relevant chunks and improve answer coverage."
    ),
    "prompt": (
        "Reasoning quality for task family '{family}' is low (avg_score={score:.3f}). "
        "Hypothesis: adding explicit chain-of-thought structure and step-back prompting "
        "to the system prompt will improve step quality and final answer accuracy."
    ),
}

_EFFECT_TEMPLATES: dict[str, str] = {
    "retrieval": "Improve avg_score for '{family}' from {score:.3f} toward 0.7+ within 3 autotune runs.",  # noqa: E501
    "prompt": "Improve avg_score for '{family}' from {score:.3f} toward 0.65+ within 3 autotune runs.",  # noqa: E501
}


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass
class WeakFamily:
    family: str
    avg_score: float
    trajectory_count: int
    lane: str
    mutation_strategy: str


# ---------------------------------------------------------------------------
# ReplayBridge
# ---------------------------------------------------------------------------


class ReplayBridge:
    """Seed autotune ideas from low-scoring grounded trajectories."""

    def __init__(
        self,
        grounded_db: Path | str,
        *,
        score_threshold: float = 0.5,
        min_trajectories: int = 2,
    ) -> None:
        self._grounded_db = str(grounded_db)
        self._score_threshold = score_threshold
        self._min_trajectories = min_trajectories

    # ------------------------------------------------------------------
    # Query
    # ------------------------------------------------------------------

    def get_weak_families(self) -> list[WeakFamily]:
        """Return task families with avg_score below the threshold."""
        try:
            with sqlite3.connect(self._grounded_db) as conn:
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    """SELECT task_family, AVG(score) as avg_score, COUNT(*) as cnt
                       FROM grounded_trajectories
                       GROUP BY task_family
                       HAVING cnt >= ? AND avg_score < ?
                       ORDER BY avg_score ASC
                       LIMIT 20""",
                    (self._min_trajectories, self._score_threshold),
                ).fetchall()
        except (sqlite3.OperationalError, sqlite3.DatabaseError) as exc:
            log.warning("replay_bridge: could not query grounded_trajectories: %s", exc)
            return []

        result = []
        for row in rows:
            family = row["task_family"] or "unknown"
            lane, mutation = _FAMILY_TO_LANE.get(family, (_DEFAULT_LANE, _DEFAULT_MUTATION))
            result.append(
                WeakFamily(
                    family=family,
                    avg_score=row["avg_score"],
                    trajectory_count=row["cnt"],
                    lane=lane,
                    mutation_strategy=mutation,
                )
            )
        return result

    # ------------------------------------------------------------------
    # Idea generation
    # ------------------------------------------------------------------

    def make_hypothesis(self, weak: WeakFamily) -> dict[str, Any]:
        """Return kwargs for IdeaMemory.add() targeting this weak family."""
        strategy = weak.mutation_strategy
        hypothesis = _HYPOTHESIS_TEMPLATES.get(strategy, _HYPOTHESIS_TEMPLATES["retrieval"]).format(
            family=weak.family, score=weak.avg_score
        )
        expected_effect = _EFFECT_TEMPLATES.get(strategy, "").format(
            family=weak.family, score=weak.avg_score
        )
        return {
            "lane": weak.lane,
            "source": "derived",
            "title": f"Fix low grounded score for {weak.family}",
            "hypothesis": hypothesis,
            "expected_effect": expected_effect,
            "mutation_strategy": strategy,
            "target_files": [],  # evaluator will determine target files
            "tags": ["grounded", "replay", "replay_bridge", weak.family, weak.lane],
            "priority": min(0.95, 0.3 + (1.0 - weak.avg_score) * 0.8),
        }

    # ------------------------------------------------------------------
    # Seed ideas into IdeaMemory
    # ------------------------------------------------------------------

    def seed_ideas(self, idea_memory: Any) -> list[Any]:
        """Generate ideas for all weak families and add them to IdeaMemory.

        Returns the list of created IdeaRecord objects.
        """
        weak_families = self.get_weak_families()
        if not weak_families:
            log.debug(
                "replay_bridge: no weak families found below threshold %.2f", self._score_threshold
            )
            return []

        created = []
        for weak in weak_families:
            kwargs = self.make_hypothesis(weak)
            try:
                idea = idea_memory.add(**kwargs)
                created.append(idea)
                log.info(
                    "replay_bridge: seeded idea '%s' for lane=%s (score=%.3f)",
                    idea.title,
                    weak.lane,
                    weak.avg_score,
                )
            except Exception as exc:
                log.warning("replay_bridge: failed to seed idea for %s: %s", weak.family, exc)
        return created
