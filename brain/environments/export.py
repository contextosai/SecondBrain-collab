"""Export helpers for persisted environment episodes."""

from __future__ import annotations

import json
from typing import Literal

from brain.environments.models import EpisodeRecord, StepRecord

EnvironmentExportFormat = Literal["episode", "steps-jsonl", "openenv-json"]


def episode_payload(episode: EpisodeRecord) -> dict:
    """Return the native persisted episode envelope."""
    return episode.model_dump(mode="json", by_alias=True)


def step_payload(episode: EpisodeRecord, step: StepRecord) -> dict:
    """Return one trainer-friendly transition row."""
    step_status = _step_status(step)
    return {
        "schema_version": "secondbrain.environment_step.v1",
        "episode_id": episode.episode_id,
        "env_id": episode.env_id,
        "task_id": episode.task.task_id if episode.task else None,
        "status": step_status,
        "step_status": step_status,
        "episode_status": episode.status,
        "step_index": step.step_index,
        "action": step.action.model_dump(mode="json", by_alias=True),
        "observation": step.observation.model_dump(mode="json", by_alias=True),
        "reward": step.reward.model_dump(mode="json", by_alias=True),
        "terminated": step.terminated,
        "truncated": step.truncated,
        "done": step.done,
        "terminal_reason": step.terminal_reason,
        "info": dict(step.info),
        "created_at": step.created_at.isoformat(),
    }


def steps_jsonl_payload(episode: EpisodeRecord) -> list[dict]:
    """Return one JSON-serializable row per recorded environment step."""
    return [step_payload(episode, step) for step in episode.steps]


def _step_status(step: StepRecord) -> str:
    if step.terminated:
        return "completed"
    if step.truncated:
        return "truncated"
    return "running"


def openenv_rollout_payload(episode: EpisodeRecord) -> dict:
    """Return an OpenEnv-shaped rollout without requiring the OpenEnv package."""
    return {
        "schema_version": "secondbrain.openenv_rollout.v1",
        "episode_id": episode.episode_id,
        "env_id": episode.env_id,
        "task": episode.task.model_dump(mode="json", by_alias=True) if episode.task else None,
        "status": episode.status,
        "initial_observation": episode.initial_observation.model_dump(mode="json", by_alias=True)
        if episode.initial_observation
        else None,
        "steps": [
            {
                "action": step.action.model_dump(mode="json", by_alias=True),
                "observation": step.observation.model_dump(mode="json", by_alias=True),
                "reward": step.reward.model_dump(mode="json", by_alias=True),
                "terminated": step.terminated,
                "truncated": step.truncated,
                "info": dict(step.info),
            }
            for step in episode.steps
        ],
        "final_state": episode.final_state.model_dump(mode="json", by_alias=True)
        if episode.final_state
        else None,
        "score": {
            "total": episode.total_reward,
            "normalized": episode.normalized_reward,
        },
        "metadata": dict(episode.metadata),
        "created_at": episode.created_at.isoformat(),
        "updated_at": episode.updated_at.isoformat(),
        "finished_at": episode.finished_at.isoformat() if episode.finished_at else None,
    }


def export_episode(episode: EpisodeRecord, *, format: EnvironmentExportFormat) -> str:
    """Serialize an episode in a supported export format."""
    if format == "episode":
        return json.dumps(episode_payload(episode), indent=2, ensure_ascii=True)
    if format == "openenv-json":
        return json.dumps(openenv_rollout_payload(episode), indent=2, ensure_ascii=True)
    if format == "steps-jsonl":
        return "\n".join(
            json.dumps(row, ensure_ascii=True, sort_keys=True)
            for row in steps_jsonl_payload(episode)
        )
    raise ValueError(f"unsupported environment export format: {format}")


__all__ = [
    "EnvironmentExportFormat",
    "episode_payload",
    "export_episode",
    "openenv_rollout_payload",
    "step_payload",
    "steps_jsonl_payload",
]
