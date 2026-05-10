"""Self-improvement planner — diagnose system weaknesses and surface improvement targets.

Reads four signal sources:
  1. karma_ledger regrets   → high-regret action_types → lane candidates
  2. autotune_runs history  → lanes with high failure rates or zero gain
  3. grounded_trajectories  → task families with low reward scores
  4. sankalpa_goals         → active goals with low progress

Returns a ranked list of ImprovementTarget objects that the
SelfImprovementOrchestrator can act on.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


# ---------------------------------------------------------------------------
# Domain → Lane mapping  (extend as more lanes are registered)
# ---------------------------------------------------------------------------

_KARMA_DOMAIN_TO_LANE: dict[str, str] = {
    "autotune_run": "repl_prompt",
    "autotune_mutation": "repl_prompt",
    "data_query": "vault_retrieval",
    "ask": "vault_retrieval",
    "ingest": "vault_retrieval",
    "retrieve": "vault_retrieval",
    "meeting_extract": "repl_prompt",
    "meeting_followup": "repl_prompt",
    "research_summarize": "vault_retrieval",
}

_GROUNDED_FAMILY_TO_LANE: dict[str, str] = {
    "entity_search": "vault_retrieval",
    "cross_doc_synthesis": "vault_retrieval",
    "long_doc_extraction": "vault_retrieval",
    "exhaustive_retrieval": "vault_retrieval",
    "procedural_reasoning": "repl_prompt",
}


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass
class ImprovementTarget:
    """A ranked candidate for an autotune improvement run."""

    lane: str
    signal_type: str  # "karma_regret" | "autotune_failures" | "grounded_score" | "sankalpa_gap"
    domain: str  # human-readable domain / label
    priority: float  # 0.0–1.0 (higher = more urgent)
    rationale: str
    suggested_mutation: str  # "prompt" | "config" | "retrieval"
    evidence: dict[str, Any] = field(default_factory=dict)
    related_goal_id: str | None = None


# ---------------------------------------------------------------------------
# Planner
# ---------------------------------------------------------------------------


class SelfImprovementPlanner:
    """Scan all signal sources and return ranked ImprovementTarget list."""

    def __init__(
        self,
        *,
        antahkarana_db: Path | str | None = None,
        autotune_store: Any = None,  # brain.autotune.store.AutotuneStore
        grounded_db: Path | str | None = None,
        min_regret_count: int = 2,
        low_score_threshold: float = 0.5,
        low_progress_threshold: float = 0.3,
        low_gain_threshold: float = 0.005,
        high_failure_rate: float = 0.4,
    ) -> None:
        self._antahkarana_db = str(antahkarana_db) if antahkarana_db else None
        self._store = autotune_store
        self._grounded_db = str(grounded_db) if grounded_db else None
        self._min_regret_count = min_regret_count
        self._low_score_threshold = low_score_threshold
        self._low_progress_threshold = low_progress_threshold
        self._low_gain_threshold = low_gain_threshold
        self._high_failure_rate = high_failure_rate

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    def scan(self) -> list[ImprovementTarget]:
        """Return all improvement targets, highest-priority first."""
        targets: list[ImprovementTarget] = []
        targets.extend(self._scan_karma_regrets())
        targets.extend(self._scan_autotune_failures())
        targets.extend(self._scan_grounded_scores())
        targets.extend(self._scan_sankalpa_gaps())
        return self._prioritize(targets)

    # ------------------------------------------------------------------
    # Signal scanners
    # ------------------------------------------------------------------

    def _scan_karma_regrets(self) -> list[ImprovementTarget]:
        if not self._antahkarana_db:
            return []
        try:
            with sqlite3.connect(self._antahkarana_db) as conn:
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    """SELECT action_type, COUNT(*) as cnt, AVG(confidence) as avg_conf
                       FROM karma_ledger
                       WHERE regret = 1 AND (purified IS NULL OR purified = 0)
                       GROUP BY action_type
                       ORDER BY cnt DESC
                       LIMIT 20"""
                ).fetchall()
        except (sqlite3.OperationalError, sqlite3.DatabaseError):
            return []

        targets = []
        for row in rows:
            if row["cnt"] < self._min_regret_count:
                continue
            action_type = row["action_type"] or "unknown"
            lane = _KARMA_DOMAIN_TO_LANE.get(action_type, "repl_prompt")
            priority = min(0.9, 0.3 + (row["cnt"] / 10.0) * 0.6)
            targets.append(
                ImprovementTarget(
                    lane=lane,
                    signal_type="karma_regret",
                    domain=action_type,
                    priority=priority,
                    rationale=(
                        f"{row['cnt']} unpurified regrets for action_type={action_type!r} "
                        f"(avg_conf={row['avg_conf']:.2f})"
                    ),
                    suggested_mutation="prompt",
                    evidence={"regret_count": row["cnt"], "avg_confidence": row["avg_conf"]},
                )
            )
        return targets

    def _scan_autotune_failures(self) -> list[ImprovementTarget]:
        if self._store is None:
            return []
        try:
            runs = self._store.list_runs(limit=200)
        except Exception:
            return []

        by_lane: dict[str, dict[str, int]] = defaultdict(
            lambda: {"total": 0, "failed": 0, "kept": 0}
        )
        gains: dict[str, list[float]] = defaultdict(list)
        for run in runs:
            lane = run.lane
            by_lane[lane]["total"] += 1
            if getattr(run, "status", None) in {"failed", "timeout"}:
                by_lane[lane]["failed"] += 1
            if getattr(run, "status", None) == "kept":
                by_lane[lane]["kept"] += 1
            g = getattr(run, "effective_primary_gain", None)
            if g is not None:
                gains[lane].append(float(g))

        targets = []
        for lane, counts in by_lane.items():
            total = counts["total"]
            if total < 3:
                continue
            failure_rate = counts["failed"] / total
            avg_gain = sum(gains[lane]) / len(gains[lane]) if gains[lane] else 0.0

            if failure_rate >= self._high_failure_rate:
                priority = min(0.85, 0.4 + failure_rate * 0.5)
                targets.append(
                    ImprovementTarget(
                        lane=lane,
                        signal_type="autotune_failures",
                        domain=lane,
                        priority=priority,
                        rationale=(
                            f"Lane {lane!r}: failure_rate={failure_rate:.0%} over {total} runs"
                        ),
                        suggested_mutation="config",
                        evidence={
                            "total_runs": total,
                            "failed": counts["failed"],
                            "failure_rate": round(failure_rate, 4),
                            "avg_gain": round(avg_gain, 6),
                        },
                    )
                )
            elif avg_gain < self._low_gain_threshold and counts["kept"] > 0:
                targets.append(
                    ImprovementTarget(
                        lane=lane,
                        signal_type="autotune_failures",
                        domain=lane,
                        priority=0.35,
                        rationale=(
                            f"Lane {lane!r}: avg_gain={avg_gain:.6f} below threshold "
                            f"({self._low_gain_threshold:.3f}) — plateau detected"
                        ),
                        suggested_mutation="prompt",
                        evidence={
                            "total_runs": total,
                            "avg_gain": round(avg_gain, 6),
                            "kept": counts["kept"],
                        },
                    )
                )
        return targets

    def _scan_grounded_scores(self) -> list[ImprovementTarget]:
        if not self._grounded_db:
            return []
        try:
            with sqlite3.connect(self._grounded_db) as conn:
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    """SELECT task_family, AVG(score) as avg_score, COUNT(*) as cnt
                       FROM grounded_trajectories
                       GROUP BY task_family
                       ORDER BY avg_score ASC
                       LIMIT 20"""
                ).fetchall()
        except (sqlite3.OperationalError, sqlite3.DatabaseError):
            return []

        targets = []
        for row in rows:
            if row["cnt"] < 2:
                continue
            avg_score = row["avg_score"] or 0.0
            if avg_score >= self._low_score_threshold:
                continue
            family = row["task_family"] or "unknown"
            lane = _GROUNDED_FAMILY_TO_LANE.get(family, "vault_retrieval")
            priority = min(0.8, 0.2 + (1.0 - avg_score) * 0.7)
            targets.append(
                ImprovementTarget(
                    lane=lane,
                    signal_type="grounded_score",
                    domain=family,
                    priority=priority,
                    rationale=(
                        f"Task family {family!r}: avg_score={avg_score:.3f} below "
                        f"threshold ({self._low_score_threshold}) over {row['cnt']} trajectories"
                    ),
                    suggested_mutation="retrieval",
                    evidence={
                        "task_family": family,
                        "avg_score": round(avg_score, 4),
                        "trajectory_count": row["cnt"],
                    },
                )
            )
        return targets

    def _scan_sankalpa_gaps(self) -> list[ImprovementTarget]:
        if not self._antahkarana_db:
            return []
        try:
            with sqlite3.connect(self._antahkarana_db) as conn:
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    """SELECT id, title, progress, priority
                       FROM sankalpa_goals
                       WHERE status = 'active'
                       ORDER BY priority DESC
                       LIMIT 20"""
                ).fetchall()
        except (sqlite3.OperationalError, sqlite3.DatabaseError):
            return []

        targets = []
        for row in rows:
            progress = row["progress"] or 0.0
            if progress >= self._low_progress_threshold:
                continue
            # Map goal title keywords to lane
            title = (row["title"] or "").lower()
            lane = "repl_prompt"
            if any(k in title for k in ("retrieval", "search", "vault", "ingest", "recall")):
                lane = "vault_retrieval"
            goal_priority = row["priority"] or 0.5
            priority = min(0.75, 0.2 + goal_priority * 0.5 + (1.0 - progress) * 0.2)
            targets.append(
                ImprovementTarget(
                    lane=lane,
                    signal_type="sankalpa_gap",
                    domain=row["title"] or "unknown goal",
                    priority=priority,
                    rationale=(
                        f"Active goal {row['title']!r}: progress={progress:.0%} "
                        f"(goal_priority={goal_priority:.2f})"
                    ),
                    suggested_mutation="prompt",
                    evidence={
                        "goal_id": row["id"],
                        "progress": round(progress, 4),
                        "goal_priority": goal_priority,
                    },
                    related_goal_id=row["id"],
                )
            )
        return targets

    # ------------------------------------------------------------------
    # Prioritisation
    # ------------------------------------------------------------------

    @staticmethod
    def _prioritize(targets: list[ImprovementTarget]) -> list[ImprovementTarget]:
        """Sort by priority descending, deduplicate per (lane, signal_type)."""
        seen: set[tuple[str, str]] = set()
        result: list[ImprovementTarget] = []
        for t in sorted(targets, key=lambda x: x.priority, reverse=True):
            key = (t.lane, t.signal_type)
            if key not in seen:
                seen.add(key)
                result.append(t)
        return result
