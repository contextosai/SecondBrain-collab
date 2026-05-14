"""Self-improvement planner — diagnose system weaknesses and surface improvement targets.

Reads seven signal sources:
  1. karma_ledger regrets   → high-regret action_types → lane candidates
  2. autotune_runs history  → lanes with high failure rates or zero gain
  3. grounded_trajectories  → task families with low reward scores
  4. environment_episodes   → low-score replayable task episodes
  5. sankalpa_goals         → active goals with low progress
  6. self_improvement_cycles → lanes where the loop itself is stalling
  7. benchmark candidates   → real-failure fixture backlog by lane

Returns a ranked list of ImprovementTarget objects that the
SelfImprovementOrchestrator can act on.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from brain.autotune.benchmark_pressure import scan_benchmark_pressure
from brain.autotune.environment_bridge import environment_lane_for

# ---------------------------------------------------------------------------
# Domain → Lane mapping  (extend as more lanes are registered)
# ---------------------------------------------------------------------------

_KARMA_DOMAIN_TO_LANE: dict[str, str] = {
    "autotune_run": "repl_prompt",
    "autotune_self_improvement_cycle": "repl_prompt",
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
    # karma_regret | autotune_failures | grounded_score | environment_score | sankalpa_gap | cycle_stall | benchmark_pressure
    signal_type: str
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
        environment_db: Path | str | None = None,
        min_regret_count: int = 2,
        low_score_threshold: float = 0.5,
        low_progress_threshold: float = 0.3,
        low_gain_threshold: float = 0.005,
        high_failure_rate: float = 0.4,
        min_stalled_cycles: int = 2,
    ) -> None:
        self._antahkarana_db = str(antahkarana_db) if antahkarana_db else None
        self._store = autotune_store
        self._grounded_db = str(grounded_db) if grounded_db else None
        self._environment_db = str(environment_db) if environment_db else None
        self._min_regret_count = min_regret_count
        self._low_score_threshold = low_score_threshold
        self._low_progress_threshold = low_progress_threshold
        self._low_gain_threshold = low_gain_threshold
        self._high_failure_rate = high_failure_rate
        self._min_stalled_cycles = min_stalled_cycles

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    def scan(self) -> list[ImprovementTarget]:
        """Return all improvement targets, highest-priority first."""
        targets: list[ImprovementTarget] = []
        targets.extend(self._scan_karma_regrets())
        targets.extend(self._scan_autotune_failures())
        targets.extend(self._scan_grounded_scores())
        targets.extend(self._scan_environment_scores())
        targets.extend(self._scan_sankalpa_gaps())
        targets.extend(self._scan_cycle_stalls())
        targets.extend(ImprovementTarget(**item) for item in scan_benchmark_pressure(self._store))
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

    def _scan_environment_scores(self) -> list[ImprovementTarget]:
        if not self._environment_db:
            return []
        try:
            with sqlite3.connect(self._environment_db) as conn:
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    """SELECT
                           env_id,
                           COALESCE(task_id, 'default') AS task_id,
                           AVG(COALESCE(normalized_reward, 0.0)) AS avg_score,
                           COUNT(*) AS cnt,
                           SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END)
                               AS completed_count,
                           MAX(
                               CASE
                                   WHEN status != 'completed'
                                     OR COALESCE(normalized_reward, 0.0) < ?
                                   THEN episode_id ELSE NULL
                               END
                           ) AS latest_episode_id
                       FROM environment_episodes
                       GROUP BY env_id, COALESCE(task_id, 'default')
                       HAVING COUNT(*) >= 1
                          AND (
                              AVG(COALESCE(normalized_reward, 0.0)) < ?
                              OR SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) < COUNT(*)
                          )
                       ORDER BY avg_score ASC, cnt DESC
                       LIMIT 20""",
                    (self._low_score_threshold, self._low_score_threshold),
                ).fetchall()
        except (sqlite3.OperationalError, sqlite3.DatabaseError):
            return []

        targets = []
        for row in rows:
            env_id = row["env_id"] or "unknown"
            task_id = row["task_id"] or "default"
            avg_score = row["avg_score"] or 0.0
            lane, mutation = environment_lane_for(str(env_id))
            completion_rate = (row["completed_count"] or 0) / max(row["cnt"] or 0, 1)
            priority = min(0.85, 0.25 + (1.0 - avg_score) * 0.65)
            targets.append(
                ImprovementTarget(
                    lane=lane,
                    signal_type="environment_score",
                    domain=f"{env_id}:{task_id}",
                    priority=priority,
                    rationale=(
                        f"Environment task {env_id!r}/{task_id!r}: avg_score={avg_score:.3f} "
                        f"and completion_rate={completion_rate:.0%} over {row['cnt']} episode(s)"
                    ),
                    suggested_mutation=mutation,
                    evidence={
                        "env_id": env_id,
                        "task_id": task_id,
                        "avg_score": round(avg_score, 4),
                        "episode_count": row["cnt"],
                        "completed_count": row["completed_count"] or 0,
                        "latest_episode_id": row["latest_episode_id"],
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

    def _scan_cycle_stalls(self) -> list[ImprovementTarget]:
        if self._store is None or not hasattr(self._store, "list_self_improvement_cycles"):
            return []
        try:
            cycles = self._store.list_self_improvement_cycles(limit=50)
        except Exception:
            return []

        by_lane: dict[str, dict[str, Any]] = defaultdict(
            lambda: {
                "total": 0,
                "stalled": 0,
                "promoted": 0,
                "cycle_ids": [],
                "statuses": [],
                "signal_types": set(),
            }
        )
        for cycle in cycles:
            if cycle.get("dry_run"):
                continue
            lanes = _cycle_lanes(cycle)
            if not lanes:
                continue
            stalled = _cycle_is_stalled(cycle)
            promoted = _cycle_promoted_count(cycle)
            for lane in lanes:
                bucket = by_lane[lane]
                bucket["total"] += 1
                bucket["promoted"] += promoted
                bucket["cycle_ids"].append(str(cycle.get("cycle_id") or ""))
                bucket["statuses"].append(str(cycle.get("status") or "unknown"))
                bucket["signal_types"].update(_cycle_signal_types(cycle))
                if stalled:
                    bucket["stalled"] += 1

        targets = []
        for lane, bucket in by_lane.items():
            stalled_count = int(bucket["stalled"])
            total = int(bucket["total"])
            if stalled_count < self._min_stalled_cycles:
                continue
            stall_rate = stalled_count / max(total, 1)
            signal_types = sorted(bucket["signal_types"])
            priority = min(0.88, 0.45 + stall_rate * 0.3 + min(stalled_count, 5) * 0.04)
            targets.append(
                ImprovementTarget(
                    lane=lane,
                    signal_type="cycle_stall",
                    domain=lane,
                    priority=priority,
                    rationale=(
                        f"Self-improvement lane {lane!r}: {stalled_count}/{total} recent "
                        "cycle(s) produced no promotion or ended with errors"
                    ),
                    suggested_mutation="prompt",
                    evidence={
                        "cycle_count": total,
                        "stalled_cycles": stalled_count,
                        "stall_rate": round(stall_rate, 4),
                        "promoted_runs": int(bucket["promoted"]),
                        "recent_cycle_ids": [item for item in bucket["cycle_ids"][:5] if item],
                        "recent_statuses": bucket["statuses"][:5],
                        "source_signal_types": signal_types,
                    },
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


def _cycle_lanes(cycle: dict[str, Any]) -> list[str]:
    lanes: list[str] = []
    for target in cycle.get("targets") or []:
        if isinstance(target, dict):
            lane = str(target.get("lane") or "").strip()
            if lane:
                lanes.append(lane)
    for run in cycle.get("runs_executed") or []:
        if isinstance(run, dict):
            lane = str(run.get("lane") or "").strip()
            if lane:
                lanes.append(lane)
    return sorted(dict.fromkeys(lanes))


def _cycle_signal_types(cycle: dict[str, Any]) -> set[str]:
    signal_types: set[str] = set()
    for target in cycle.get("targets") or []:
        if isinstance(target, dict):
            signal_type = str(target.get("signal_type") or "").strip()
            if signal_type:
                signal_types.add(signal_type)
    return signal_types


def _cycle_promoted_count(cycle: dict[str, Any]) -> int:
    promoted = 0
    for run in cycle.get("runs_executed") or []:
        if not isinstance(run, dict):
            continue
        promoted += int(run.get("promoted") or 0)
        if run.get("status") == "improved" and not run.get("promoted"):
            promoted += 1
    return promoted


def _cycle_is_stalled(cycle: dict[str, Any]) -> bool:
    status = str(cycle.get("status") or "unknown")
    if status in {
        "failed",
        "error",
        "completed_with_errors",
        "partial",
        "no_effect",
        "invalid",
        "blocked",
    }:
        return True
    errors = cycle.get("errors") or []
    if errors:
        return True
    result = cycle.get("result") if isinstance(cycle.get("result"), dict) else {}
    cognitive = result.get("cognitive_outcome") if isinstance(result, dict) else {}
    if isinstance(cognitive, dict) and cognitive.get("outcome") in {
        "failure",
        "partial",
        "no_runs",
    }:
        return True
    runs = [run for run in cycle.get("runs_executed") or [] if isinstance(run, dict)]
    if not runs:
        return bool(cycle.get("targets_found"))
    return _cycle_promoted_count(cycle) == 0
