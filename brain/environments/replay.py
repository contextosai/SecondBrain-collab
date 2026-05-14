"""Replay helpers for persisted environment episodes."""

from __future__ import annotations

from typing import Any

from pydantic import Field

from brain.environments.base import EnvironmentProtocol
from brain.environments.models import (
    EnvironmentBaseModel,
    EnvironmentState,
    EpisodeRecord,
    StepRecord,
)


class EnvironmentReplayResult(EnvironmentBaseModel):
    """Result of replaying a persisted episode into a fresh environment."""

    schema_version: str = "secondbrain.environment_replay.v1"
    env_id: str
    source_episode_id: str | None = None
    replay_episode_id: str | None = None
    matched: bool
    steps_replayed: int = 0
    original_status: str
    replay_status: str
    original_total_reward: float = 0.0
    replay_total_reward: float = 0.0
    original_normalized_reward: float = 0.0
    replay_normalized_reward: float = 0.0
    reset_options: dict[str, Any] = Field(default_factory=dict)
    mismatches: list[str] = Field(default_factory=list)
    original_final_state: EnvironmentState | None = None
    replay_final_state: EnvironmentState | None = None


def replay_reset_options(episode: EpisodeRecord) -> dict[str, Any]:
    """Return the best known reset options for a stored episode."""
    metadata_options = episode.metadata.get("reset_options")
    if isinstance(metadata_options, dict):
        return dict(metadata_options)
    if episode.task and episode.task.initial_values:
        return dict(episode.task.initial_values)
    if episode.initial_observation is None:
        return {}

    payload = episode.initial_observation.payload
    if episode.env_id == "counter":
        return {
            "start": int(payload.get("count", 0)),
            "target": int(payload.get("target", 3)),
        }
    if episode.env_id == "workspace":
        options: dict[str, Any] = {}
        if "target_path" in payload:
            options["target_path"] = payload["target_path"]
        return options
    return {}


def replay_episode(
    episode: EpisodeRecord,
    environment: EnvironmentProtocol,
    *,
    reset_options: dict[str, Any] | None = None,
) -> EnvironmentReplayResult:
    """Replay stored actions into a fresh environment and compare outcomes."""
    options = dict(reset_options if reset_options is not None else replay_reset_options(episode))
    initial = environment.reset(options=options)
    replay_steps: list[StepRecord] = []
    mismatches: list[str] = []

    for source_step in episode.steps:
        if environment.state().done:
            mismatches.append(
                f"source step {source_step.step_index} exists after replay became terminal"
            )
            break
        result = environment.step(source_step.action)
        replay_step = StepRecord.from_result(source_step.action, result)
        replay_steps.append(replay_step)
        mismatches.extend(_compare_step(source_step, replay_step))

    replay_state = environment.state()
    replay_status = _state_status(replay_state)
    if len(replay_steps) != len(episode.steps):
        mismatches.append(
            f"step count mismatch: original={len(episode.steps)} replay={len(replay_steps)}"
        )
    if episode.status in {"completed", "truncated"} and replay_status != episode.status:
        mismatches.append(f"status mismatch: original={episode.status} replay={replay_status}")
    if not _same_number(episode.total_reward, _final_total_reward(replay_steps)):
        mismatches.append(
            "total reward mismatch: "
            f"original={episode.total_reward} replay={_final_total_reward(replay_steps)}"
        )
    if not _same_number(episode.normalized_reward, _final_normalized_reward(replay_steps)):
        mismatches.append(
            "normalized reward mismatch: "
            f"original={episode.normalized_reward} replay={_final_normalized_reward(replay_steps)}"
        )
    if episode.final_state is not None and _state_signature(
        episode.final_state
    ) != _state_signature(replay_state):
        mismatches.append("final state mismatch")

    return EnvironmentReplayResult(
        env_id=episode.env_id,
        source_episode_id=episode.episode_id,
        replay_episode_id=initial.state.episode_id,
        matched=not mismatches,
        steps_replayed=len(replay_steps),
        original_status=episode.status,
        replay_status=replay_status,
        original_total_reward=episode.total_reward,
        replay_total_reward=_final_total_reward(replay_steps),
        original_normalized_reward=episode.normalized_reward,
        replay_normalized_reward=_final_normalized_reward(replay_steps),
        reset_options=options,
        mismatches=mismatches,
        original_final_state=episode.final_state,
        replay_final_state=replay_state,
    )


def _compare_step(source: StepRecord, replay: StepRecord) -> list[str]:
    mismatches: list[str] = []
    prefix = f"step {source.step_index}"
    if source.step_index != replay.step_index:
        mismatches.append(f"{prefix} index mismatch: replay={replay.step_index}")
    if source.observation.observation_type != replay.observation.observation_type:
        mismatches.append(f"{prefix} observation type mismatch")
    if source.terminated != replay.terminated:
        mismatches.append(f"{prefix} terminated mismatch")
    if source.truncated != replay.truncated:
        mismatches.append(f"{prefix} truncated mismatch")
    if source.terminal_reason != replay.terminal_reason:
        mismatches.append(
            f"{prefix} terminal reason mismatch: "
            f"original={source.terminal_reason} replay={replay.terminal_reason}"
        )
    if not _same_number(source.reward.total, replay.reward.total):
        mismatches.append(
            f"{prefix} total reward mismatch: "
            f"original={source.reward.total} replay={replay.reward.total}"
        )
    if not _same_number(source.reward.normalized, replay.reward.normalized):
        mismatches.append(
            f"{prefix} normalized reward mismatch: "
            f"original={source.reward.normalized} replay={replay.reward.normalized}"
        )
    if _state_signature(source.observation.state) != _state_signature(replay.observation.state):
        mismatches.append(f"{prefix} state mismatch")
    return mismatches


def _state_status(state: EnvironmentState) -> str:
    if state.terminated:
        return "completed"
    if state.truncated:
        return "truncated"
    return "running"


def _state_signature(state: EnvironmentState) -> dict[str, Any]:
    values = dict(state.values)
    values.pop("root", None)
    values.pop("verifier_count", None)
    return {
        "env_id": state.env_id,
        "step_index": state.step_index,
        "values": values,
        "terminated": state.terminated,
        "truncated": state.truncated,
        "terminal_reason": state.terminal_reason,
    }


def _final_total_reward(steps: list[StepRecord]) -> float:
    return steps[-1].reward.total if steps else 0.0


def _final_normalized_reward(steps: list[StepRecord]) -> float:
    return steps[-1].reward.normalized if steps else 0.0


def _same_number(left: float, right: float) -> bool:
    return round(float(left), 6) == round(float(right), 6)


__all__ = [
    "EnvironmentReplayResult",
    "replay_episode",
    "replay_reset_options",
]
