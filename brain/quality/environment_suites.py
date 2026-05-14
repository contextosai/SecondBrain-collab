"""Quality-suite projection for replayable environment episodes."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from brain.autotune.environment_bridge import environment_lane_for

from .models import QualitySuiteSummary

_ENVIRONMENT_PASS_THRESHOLD = 0.75


def _slug(value: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_]+", "_", value.strip())
    return cleaned.strip("_").lower() or "default"


def _coverage_targets(env_id: str) -> list[str]:
    targets = ["environments", f"environment_{_slug(env_id)}"]
    if env_id == "workspace":
        targets.append("chat")
    return targets


def collect_environment_suites(
    *,
    work_db_path: Path,
    limit: int = 200,
    pass_threshold: float = _ENVIRONMENT_PASS_THRESHOLD,
) -> list[QualitySuiteSummary]:
    """Return scenario suite summaries derived from stored environment episodes."""
    try:
        with sqlite3.connect(str(work_db_path)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT
                    env_id,
                    COALESCE(task_id, 'default') AS task_id,
                    COUNT(*) AS total,
                    AVG(COALESCE(normalized_reward, 0.0)) AS avg_score,
                    SUM(
                        CASE
                            WHEN status = 'completed'
                             AND COALESCE(normalized_reward, 0.0) >= ?
                            THEN 1 ELSE 0
                        END
                    ) AS passed,
                    SUM(
                        CASE
                            WHEN status != 'completed'
                              OR COALESCE(normalized_reward, 0.0) < ?
                            THEN 1 ELSE 0
                        END
                    ) AS failed,
                    MAX(COALESCE(finished_at, updated_at, created_at)) AS updated_at,
                    MAX(
                        CASE
                            WHEN status != 'completed'
                              OR COALESCE(normalized_reward, 0.0) < ?
                            THEN episode_id ELSE NULL
                        END
                    ) AS latest_failed_episode_id
                FROM environment_episodes
                GROUP BY env_id, COALESCE(task_id, 'default')
                ORDER BY MAX(COALESCE(finished_at, updated_at, created_at)) DESC
                LIMIT ?
                """,
                (pass_threshold, pass_threshold, pass_threshold, max(1, int(limit))),
            ).fetchall()
    except (sqlite3.OperationalError, sqlite3.DatabaseError):
        return []

    suites: list[QualitySuiteSummary] = []
    for row in rows:
        env_id = str(row["env_id"] or "unknown")
        task_id = str(row["task_id"] or "default")
        total = int(row["total"] or 0)
        passed = int(row["passed"] or 0)
        failed = int(row["failed"] or 0)
        avg_score = float(row["avg_score"] or 0.0)
        route = f"environment_{_slug(env_id)}"
        lane, mutation = environment_lane_for(env_id)
        suite_task = _slug(task_id)
        suites.append(
            QualitySuiteSummary(
                suite_id=f"environment:{env_id}:{task_id}",
                family="scenario",
                suite_name=f"environment_{_slug(env_id)}_{suite_task}",
                status="failed" if failed else "passed" if total else "unknown",
                total=total,
                passed=passed,
                failed=failed,
                avg_score=avg_score,
                coverage_targets=_coverage_targets(env_id),
                updated_at=str(row["updated_at"] or ""),
                metadata={
                    "env_id": env_id,
                    "task_id": task_id,
                    "route": route,
                    "lane": lane,
                    "mutation_strategy": mutation,
                    "pass_threshold": pass_threshold,
                    "latest_failed_episode_id": str(row["latest_failed_episode_id"] or "") or None,
                },
            )
        )
    return suites
