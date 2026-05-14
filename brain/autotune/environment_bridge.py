"""Environment episode bridge for autotune self-improvement."""

from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

_ENVIRONMENT_TO_LANE: dict[str, tuple[str, str]] = {
    "workspace": ("repl_prompt", "prompt"),
    "counter": ("repl_prompt", "prompt"),
}

_DEFAULT_LANE = "repl_prompt"
_DEFAULT_MUTATION = "prompt"


def environment_lane_for(env_id: str) -> tuple[str, str]:
    """Return the autotune lane and mutation strategy for an environment id."""
    return _ENVIRONMENT_TO_LANE.get(env_id, (_DEFAULT_LANE, _DEFAULT_MUTATION))


@dataclass(frozen=True)
class WeakEnvironmentTask:
    """Aggregated low-scoring environment task signal."""

    env_id: str
    task_id: str
    avg_score: float
    episode_count: int
    completed_count: int
    latest_episode_id: str
    lane: str
    mutation_strategy: str


class EnvironmentReplayBridge:
    """Seed autotune ideas from low-scoring environment episodes."""

    def __init__(
        self,
        environment_db: Path | str,
        *,
        score_threshold: float = 0.75,
        min_episodes: int = 1,
    ) -> None:
        self._environment_db = str(environment_db)
        self._score_threshold = score_threshold
        self._min_episodes = min_episodes

    def get_weak_tasks(self) -> list[WeakEnvironmentTask]:
        """Return environment task groups below the configured score threshold."""
        try:
            with sqlite3.connect(self._environment_db) as conn:
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    """
                    SELECT
                        env_id,
                        COALESCE(task_id, 'default') AS task_id,
                        AVG(COALESCE(normalized_reward, 0.0)) AS avg_score,
                        COUNT(*) AS cnt,
                        SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS completed_count,
                        MAX(episode_id) AS latest_episode_id
                    FROM environment_episodes
                    GROUP BY env_id, COALESCE(task_id, 'default')
                    HAVING COUNT(*) >= ?
                       AND (
                           AVG(COALESCE(normalized_reward, 0.0)) < ?
                           OR SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) < COUNT(*)
                       )
                    ORDER BY avg_score ASC, cnt DESC
                    LIMIT 20
                    """,
                    (self._min_episodes, self._score_threshold),
                ).fetchall()
        except (sqlite3.OperationalError, sqlite3.DatabaseError) as exc:
            log.debug("environment_bridge: could not query environment episodes: %s", exc)
            return []

        weak_tasks: list[WeakEnvironmentTask] = []
        for row in rows:
            env_id = str(row["env_id"] or "unknown")
            lane, mutation = environment_lane_for(env_id)
            weak_tasks.append(
                WeakEnvironmentTask(
                    env_id=env_id,
                    task_id=str(row["task_id"] or "default"),
                    avg_score=float(row["avg_score"] or 0.0),
                    episode_count=int(row["cnt"] or 0),
                    completed_count=int(row["completed_count"] or 0),
                    latest_episode_id=str(row["latest_episode_id"] or ""),
                    lane=lane,
                    mutation_strategy=mutation,
                )
            )
        return weak_tasks

    def make_hypothesis(self, weak: WeakEnvironmentTask) -> dict[str, Any]:
        """Return IdeaMemory.add kwargs for a weak environment task."""
        domain = f"{weak.env_id}:{weak.task_id}"
        completion_rate = weak.completed_count / max(weak.episode_count, 1)
        return {
            "lane": weak.lane,
            "source": "derived",
            "title": f"Improve environment task {domain}",
            "hypothesis": (
                f"Environment task {domain!r} averaged score={weak.avg_score:.3f} "
                f"over {weak.episode_count} episode(s), with completion_rate="
                f"{completion_rate:.0%}. Hypothesis: tightening the agent prompt or "
                "decision policy around structured workspace actions and submit timing "
                "will increase verifier pass rate."
            ),
            "expected_effect": (
                f"Raise environment task {domain!r} above normalized score "
                f"{self._score_threshold:.2f} on future replayed episodes."
            ),
            "mutation_strategy": weak.mutation_strategy,
            "target_files": [],
            "tags": [
                "environment",
                "environment_replay",
                f"env:{weak.env_id}",
                f"task:{weak.task_id}",
                f"episode:{weak.latest_episode_id}",
                weak.lane,
            ],
            "priority": min(0.95, 0.35 + (1.0 - weak.avg_score) * 0.55),
        }

    def seed_ideas(self, idea_memory: Any) -> list[Any]:
        """Create autotune ideas for all weak environment task groups."""
        created = []
        for weak in self.get_weak_tasks():
            if _existing_environment_idea(idea_memory, weak):
                continue
            kwargs = self.make_hypothesis(weak)
            try:
                created.append(idea_memory.add(**kwargs))
            except Exception as exc:  # noqa: BLE001
                log.warning(
                    "environment_bridge: failed to seed idea for %s:%s: %s",
                    weak.env_id,
                    weak.task_id,
                    exc,
                )
        return created

    def make_benchmark_candidate(self, weak: WeakEnvironmentTask) -> Any | None:
        """Return a BenchmarkCandidate for a weak environment task."""
        try:
            from brain.autotune.benchmarks import BenchmarkManager
            from brain.autotune.schemas import BenchmarkCandidate
        except Exception:  # noqa: BLE001
            return None

        context = self._episode_context(weak.latest_episode_id)
        domain = f"{weak.env_id}:{weak.task_id}"
        task_goal = str(context.get("task_goal") or "").strip()
        query = (
            f"Replay environment task {domain}: {task_goal}"
            if task_goal
            else f"Replay environment task {domain}"
        )
        completion_rate = weak.completed_count / max(weak.episode_count, 1)
        failure_reason = (
            f"Environment task {domain!r} averaged normalized_reward={weak.avg_score:.3f} "
            f"with completion_rate={completion_rate:.0%} across {weak.episode_count} episode(s)."
        )
        severity = _severity_for_weak_task(weak)
        dedupe_key = BenchmarkManager._dedupe_key(
            lane=weak.lane,
            query=query,
            expected_refs=[],
        )
        return BenchmarkCandidate(
            candidate_id=f"bc-env-{uuid.uuid4().hex[:10]}",
            lane=weak.lane,
            source="environment_episode",
            source_type="environment_episode",
            source_ref=weak.latest_episode_id,
            query=query,
            user_input=query,
            normalized_input=query.strip().lower(),
            origin="real_failure",
            enrichment_status="partial",
            expected_properties=[],
            observed_output_summary=failure_reason,
            failure_type="incomplete_answer",
            failure_reason=failure_reason,
            metadata={
                "env_id": weak.env_id,
                "task_id": weak.task_id,
                "latest_episode_id": weak.latest_episode_id,
                "avg_score": weak.avg_score,
                "episode_count": weak.episode_count,
                "completed_count": weak.completed_count,
                "score_threshold": self._score_threshold,
                "replay_expected_properties": [
                    "environment_task_completes",
                    f"normalized_reward_at_least_{self._score_threshold:.2f}",
                ],
                **context,
            },
            severity=severity,
            difficulty_score=float(severity),
            review_notes=(
                "Derived from a low-scoring replayable environment task. "
                "Promote after enriching expected output/properties for the lane evaluator."
            ),
            tags=[
                "environment",
                "environment_replay",
                f"env:{weak.env_id}",
                f"task:{weak.task_id}",
                f"episode:{weak.latest_episode_id}",
                weak.lane,
            ],
            status="pending_triage",
            dedupe_key=dedupe_key,
            pack_suggestions=["recent_failures"],
        )

    def seed_benchmark_candidates(self, store: Any) -> list[Any]:
        """Create pending benchmark candidates for weak environment tasks."""
        created = []
        for weak in self.get_weak_tasks():
            candidate = self.make_benchmark_candidate(weak)
            if candidate is None:
                continue
            try:
                existing = store.find_benchmark_candidate_by_dedupe(
                    lane=candidate.lane,
                    dedupe_key=str(candidate.dedupe_key or ""),
                )
                if existing is not None:
                    continue
                created.append(store.save_benchmark_candidate(candidate))
            except Exception as exc:  # noqa: BLE001
                log.warning(
                    "environment_bridge: failed to seed benchmark candidate for %s:%s: %s",
                    weak.env_id,
                    weak.task_id,
                    exc,
                )
        return created

    def _episode_context(self, episode_id: str) -> dict[str, Any]:
        if not episode_id:
            return {}
        try:
            with sqlite3.connect(self._environment_db) as conn:
                conn.row_factory = sqlite3.Row
                row = conn.execute(
                    """
                    SELECT task_json, final_state_json, status, normalized_reward, metadata_json
                    FROM environment_episodes
                    WHERE episode_id = ?
                    LIMIT 1
                    """,
                    (episode_id,),
                ).fetchone()
        except (sqlite3.OperationalError, sqlite3.DatabaseError):
            return {}
        if row is None:
            return {}
        task = _json_object(row["task_json"])
        final_state = _json_object(row["final_state_json"])
        metadata = _json_object(row["metadata_json"])
        return {
            "episode_status": row["status"],
            "episode_normalized_reward": row["normalized_reward"],
            "task_goal": task.get("goal"),
            "success_conditions": task.get("success_conditions", []),
            "terminal_reason": final_state.get("terminal_reason"),
            "environment_metadata": metadata,
        }


def _json_object(raw: Any) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        value = json.loads(str(raw))
    except (TypeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _severity_for_weak_task(weak: WeakEnvironmentTask) -> int:
    completion_rate = weak.completed_count / max(weak.episode_count, 1)
    if completion_rate <= 0 and weak.avg_score < 0.25:
        return 5
    if weak.avg_score < 0.4:
        return 4
    if weak.avg_score < 0.65:
        return 3
    return 2


def _existing_environment_idea(idea_memory: Any, weak: WeakEnvironmentTask) -> bool:
    store = getattr(idea_memory, "store", None)
    list_ideas = getattr(store, "list_ideas", None)
    if list_ideas is None:
        return False
    required_tags = {"environment_replay", f"env:{weak.env_id}", f"task:{weak.task_id}"}
    try:
        ideas = list_ideas(lane=weak.lane, limit=200)
    except Exception:  # noqa: BLE001
        return False
    for idea in ideas:
        tags = set(getattr(idea, "tags", []) or [])
        if required_tags <= tags:
            return True
    return False


__all__ = [
    "EnvironmentReplayBridge",
    "WeakEnvironmentTask",
    "environment_lane_for",
]
