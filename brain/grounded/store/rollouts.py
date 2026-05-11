"""Rollout / trajectory store — SQLite + JSONL persistence."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from brain.grounded.harness.trajectory import Trajectory

_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS grounded_trajectories (
    trajectory_id TEXT PRIMARY KEY,
    prompt TEXT NOT NULL,
    corpus_id TEXT NOT NULL DEFAULT 'default',
    task_family TEXT NOT NULL DEFAULT '',
    model_id TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT '',
    strategy_id TEXT NOT NULL DEFAULT 'default',
    final_answer TEXT NOT NULL DEFAULT '',
    termination_reason TEXT NOT NULL DEFAULT '',
    score REAL NOT NULL DEFAULT 0.0,
    step_count INTEGER NOT NULL DEFAULT 0,
    search_count INTEGER NOT NULL DEFAULT 0,
    total_input_tokens INTEGER NOT NULL DEFAULT 0,
    total_output_tokens INTEGER NOT NULL DEFAULT 0,
    total_retrieval_tokens INTEGER NOT NULL DEFAULT 0,
    started_at REAL NOT NULL DEFAULT 0,
    finished_at REAL NOT NULL DEFAULT 0,
    payload_json TEXT NOT NULL DEFAULT '{}'
)
"""


class RolloutStore:
    """Persist and query grounded reasoning trajectories."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(str(self.db_path)) as conn:
            conn.execute(_CREATE_TABLE)

    def save(self, trajectory: Trajectory, score: float = 0.0) -> None:
        payload = trajectory.model_dump(mode="json")
        with sqlite3.connect(str(self.db_path)) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO grounded_trajectories (
                    trajectory_id, prompt, corpus_id, task_family, model_id,
                    provider, strategy_id, final_answer, termination_reason,
                    score, step_count, search_count,
                    total_input_tokens, total_output_tokens, total_retrieval_tokens,
                    started_at, finished_at, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    trajectory.trajectory_id,
                    trajectory.prompt,
                    trajectory.corpus_id,
                    trajectory.task_family,
                    trajectory.model_id,
                    trajectory.provider,
                    trajectory.strategy_id,
                    trajectory.final_answer,
                    trajectory.termination_reason,
                    score,
                    len(trajectory.steps),
                    trajectory.search_count(),
                    trajectory.total_input_tokens,
                    trajectory.total_output_tokens,
                    trajectory.total_retrieval_tokens,
                    trajectory.started_at,
                    trajectory.finished_at,
                    json.dumps(payload, ensure_ascii=True),
                ),
            )

    def load(self, trajectory_id: str) -> Trajectory | None:
        with sqlite3.connect(str(self.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT payload_json FROM grounded_trajectories WHERE trajectory_id = ?",
                (trajectory_id,),
            ).fetchone()
        if row is None:
            return None
        return Trajectory.model_validate(json.loads(row["payload_json"]))

    def list_trajectories(
        self,
        *,
        task_family: str = "",
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        with sqlite3.connect(str(self.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            if task_family:
                rows = conn.execute(
                    "SELECT trajectory_id, prompt, task_family, score, termination_reason, step_count, search_count "  # noqa: E501
                    "FROM grounded_trajectories WHERE task_family = ? ORDER BY started_at DESC LIMIT ? OFFSET ?",  # noqa: E501
                    (task_family, limit, offset),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT trajectory_id, prompt, task_family, score, termination_reason, step_count, search_count "  # noqa: E501
                    "FROM grounded_trajectories ORDER BY started_at DESC LIMIT ? OFFSET ?",
                    (limit, offset),
                ).fetchall()
        return [dict(r) for r in rows]

    def count(self, task_family: str = "") -> int:
        with sqlite3.connect(str(self.db_path)) as conn:
            if task_family:
                row = conn.execute(
                    "SELECT COUNT(*) FROM grounded_trajectories WHERE task_family = ?",
                    (task_family,),
                ).fetchone()
            else:
                row = conn.execute("SELECT COUNT(*) FROM grounded_trajectories").fetchone()
        return row[0] if row else 0
