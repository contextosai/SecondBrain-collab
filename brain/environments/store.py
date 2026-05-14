"""SQLite persistence for environment episodes and steps."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import BaseModel

from brain.db.migrator import run_migrations
from brain.db.topology import StateDatabase, domain_migrations_dir, resolve_db_path
from brain.environments.models import (
    Action,
    EnvironmentState,
    EpisodeRecord,
    Observation,
    StepRecord,
    StepResult,
    TaskSpec,
)
from brain.state.db import get_connection


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _default_episode_id() -> str:
    return f"env_{uuid4().hex[:12]}"


def _dump_model(model: BaseModel | None) -> str:
    if model is None:
        return "{}"
    return json.dumps(
        model.model_dump(
            mode="json",
            by_alias=True,
            exclude_computed_fields=True,
        ),
        ensure_ascii=True,
        sort_keys=True,
    )


def _dump_payload(payload: dict[str, Any] | None) -> str:
    return json.dumps(payload or {}, ensure_ascii=True, sort_keys=True)


def _parse_json(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    return json.loads(raw)


def _parse_datetime(raw: str | None) -> datetime | None:
    if not raw:
        return None
    return datetime.fromisoformat(raw)


class EnvironmentStore:
    """Read/write environment episode records in work.db."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = resolve_db_path(db_path, StateDatabase.WORK)
        run_migrations(self.db_path, migrations_dir=domain_migrations_dir(StateDatabase.WORK))

    def start_episode(
        self,
        *,
        env_id: str,
        initial_observation: Observation,
        task: TaskSpec | None = None,
        episode_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> EpisodeRecord:
        episode_id = episode_id or initial_observation.state.episode_id or _default_episode_id()
        now = _utc_now()
        record = EpisodeRecord(
            env_id=env_id,
            episode_id=episode_id,
            status="running",
            task=task,
            initial_observation=initial_observation,
            final_state=initial_observation.state,
            metadata=dict(metadata or {}),
            created_at=now,
            updated_at=now,
        )
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO environment_episodes (
                    episode_id, env_id, task_id, task_json, initial_observation_json,
                    final_state_json, status, total_reward, normalized_reward,
                    steps_count, metadata_json, created_at, updated_at, finished_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.episode_id,
                    record.env_id,
                    record.task.task_id if record.task else None,
                    _dump_model(record.task),
                    _dump_model(record.initial_observation),
                    _dump_model(record.final_state),
                    record.status,
                    record.total_reward,
                    record.normalized_reward,
                    0,
                    _dump_payload(record.metadata),
                    record.created_at.isoformat(),
                    record.updated_at.isoformat(),
                    None,
                ),
            )
        return record

    def record_step(
        self,
        *,
        episode_id: str,
        action: Action,
        result: StepResult,
    ) -> StepRecord:
        record = StepRecord.from_result(action, result)
        status = "running"
        finished_at: str | None = None
        if result.terminated:
            status = "completed"
            finished_at = _utc_now().isoformat()
        elif result.truncated:
            status = "truncated"
            finished_at = _utc_now().isoformat()
        with get_connection(self.db_path) as conn:
            exists = conn.execute(
                "SELECT 1 FROM environment_episodes WHERE episode_id = ? LIMIT 1",
                (episode_id,),
            ).fetchone()
            if exists is None:
                raise KeyError(f"Unknown environment episode: {episode_id}")
            conn.execute(
                """
                INSERT INTO environment_steps (
                    episode_id, step_index, action_json, observation_json, reward_json,
                    terminated, truncated, terminal_reason, info_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    episode_id,
                    record.step_index,
                    _dump_model(record.action),
                    _dump_model(record.observation),
                    _dump_model(record.reward),
                    1 if record.terminated else 0,
                    1 if record.truncated else 0,
                    record.terminal_reason,
                    _dump_payload(record.info),
                    record.created_at.isoformat(),
                ),
            )
            conn.execute(
                """
                UPDATE environment_episodes
                SET final_state_json = ?,
                    status = ?,
                    total_reward = ?,
                    normalized_reward = ?,
                    steps_count = (
                        SELECT COUNT(*) FROM environment_steps WHERE episode_id = ?
                    ),
                    updated_at = ?,
                    finished_at = COALESCE(?, finished_at)
                WHERE episode_id = ?
                """,
                (
                    _dump_model(result.observation.state),
                    status,
                    result.reward.total,
                    result.reward.normalized,
                    episode_id,
                    _utc_now().isoformat(),
                    finished_at,
                    episode_id,
                ),
            )
        return record

    def get_episode(self, episode_id: str, *, include_steps: bool = True) -> EpisodeRecord | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM environment_episodes WHERE episode_id = ? LIMIT 1",
                (episode_id,),
            ).fetchone()
            if row is None:
                return None
            steps = []
            if include_steps:
                step_rows = conn.execute(
                    """
                    SELECT * FROM environment_steps
                    WHERE episode_id = ?
                    ORDER BY step_index ASC
                    """,
                    (episode_id,),
                ).fetchall()
                steps = [_row_to_step_record(step_row) for step_row in step_rows]
        return _row_to_episode(row, steps=steps)

    def list_episodes(
        self,
        *,
        env_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
    ) -> list[EpisodeRecord]:
        query = "SELECT * FROM environment_episodes"
        clauses: list[str] = []
        params: list[Any] = []
        if env_id:
            clauses.append("env_id = ?")
            params.append(env_id)
        if status:
            clauses.append("status = ?")
            params.append(status)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY updated_at DESC LIMIT ?"
        params.append(max(1, int(limit)))
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(query, tuple(params)).fetchall()
        return [_row_to_episode(row, steps=[]) for row in rows]


def _row_to_step_record(row: sqlite3.Row) -> StepRecord:
    return StepRecord(
        step_index=int(row["step_index"]),
        action=Action.model_validate(_parse_json(row["action_json"], {})),
        observation=Observation.model_validate(_parse_json(row["observation_json"], {})),
        reward=_parse_json(row["reward_json"], {}),
        terminated=bool(row["terminated"]),
        truncated=bool(row["truncated"]),
        terminal_reason=row["terminal_reason"],
        info=_parse_json(row["info_json"], {}),
        created_at=_parse_datetime(row["created_at"]) or _utc_now(),
    )


def _row_to_episode(row: sqlite3.Row, *, steps: list[StepRecord]) -> EpisodeRecord:
    task_payload = _parse_json(row["task_json"], {})
    initial_payload = _parse_json(row["initial_observation_json"], {})
    final_payload = _parse_json(row["final_state_json"], {})
    return EpisodeRecord(
        env_id=str(row["env_id"]),
        episode_id=str(row["episode_id"]),
        status=str(row["status"]),
        task=TaskSpec.model_validate(task_payload) if task_payload else None,
        initial_observation=(
            Observation.model_validate(initial_payload) if initial_payload else None
        ),
        steps=steps,
        final_state=EnvironmentState.model_validate(final_payload) if final_payload else None,
        total_reward=float(row["total_reward"] or 0.0),
        normalized_reward=float(row["normalized_reward"] or 0.0),
        metadata=_parse_json(row["metadata_json"], {}),
        created_at=_parse_datetime(row["created_at"]) or _utc_now(),
        updated_at=_parse_datetime(row["updated_at"]) or _utc_now(),
        finished_at=_parse_datetime(row["finished_at"]),
    )


__all__ = ["EnvironmentStore"]
