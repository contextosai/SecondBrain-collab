"""Environment episode quality replay adapter."""

from __future__ import annotations

from typing import Any

from brain.environments import (
    CounterEnvironment,
    EnvironmentStore,
    get_fixture_environment,
    replay_episode,
)

from .models import QualityReplayCase
from .replay_core import ReplayExecutionRequest, ReplayExecutionResult, not_runnable


class EnvironmentEpisodeReplayAdapter:
    name = "environment_episode"

    def supports(self, request: ReplayExecutionRequest) -> bool:
        return _environment_episode_id(request.replay_case) is not None

    def execute(self, request: ReplayExecutionRequest) -> ReplayExecutionResult:
        result = _execute_environment_replay(
            request.replay_case,
            work_db_path=request.work_db_path,
        )
        return result or not_runnable(
            request.replay_case,
            adapter=self.name,
            reason="not an environment replay target",
        )


def _execute_environment_replay(
    replay_case: QualityReplayCase,
    *,
    work_db_path,
) -> ReplayExecutionResult | None:
    episode_id = _environment_episode_id(replay_case)
    if not episode_id:
        return None
    store = EnvironmentStore(work_db_path)
    episode = store.get_episode(episode_id, include_steps=True)
    if episode is None:
        return ReplayExecutionResult(
            case_id=replay_case.case_id,
            adapter="environment_episode",
            status="not_runnable",
            passed=False,
            runnable=False,
            reason=f"source environment episode not found: {episode_id}",
            expected={"source_episode_id": episode_id},
            actual={},
            metrics={"runnable": 0.0},
        )
    try:
        environment = _environment_for_episode(episode)
        replay = replay_episode(
            episode,
            environment,
            reset_options=_reset_options_for_quality_replay(episode),
        )
    except Exception as exc:  # noqa: BLE001 - replay execution should be captured as evidence  # silent-ok: fail-soft, surface via metric/log elsewhere
        return ReplayExecutionResult(
            case_id=replay_case.case_id,
            adapter="environment_episode",
            status="failed",
            passed=False,
            runnable=True,
            reason=f"environment replay raised: {exc}",
            expected={"source_episode_id": episode_id, "env_id": episode.env_id},
            actual={"error": str(exc)},
            metrics={"runnable": 1.0, "score": 0.0},
        )

    min_score = _environment_min_score(replay_case)
    passed = bool(
        replay.matched
        and replay.replay_status == "completed"
        and float(replay.replay_normalized_reward) >= min_score
    )
    reason = "environment replay passed"
    if not passed:
        if replay.mismatches:
            reason = "environment replay mismatched source episode"
        elif replay.replay_status != "completed":
            reason = f"environment replay ended with status={replay.replay_status}"
        else:
            reason = (
                "environment replay reward below threshold: "
                f"{replay.replay_normalized_reward:.3f} < {min_score:.3f}"
            )
    return ReplayExecutionResult(
        case_id=replay_case.case_id,
        adapter="environment_episode",
        status="passed" if passed else "failed",
        passed=passed,
        runnable=True,
        score=float(replay.replay_normalized_reward),
        reason=reason,
        expected={
            "source_episode_id": episode_id,
            "env_id": episode.env_id,
            "required_status": "completed",
            "min_normalized_reward": min_score,
        },
        actual=replay.model_dump(mode="json"),
        metrics={
            "runnable": 1.0,
            "matched": 1.0 if replay.matched else 0.0,
            "steps_replayed": replay.steps_replayed,
            "original_normalized_reward": replay.original_normalized_reward,
            "replay_normalized_reward": replay.replay_normalized_reward,
        },
        metadata={
            "source_episode_id": episode_id,
            "env_id": episode.env_id,
            "task_id": episode.task.task_id if episode.task else None,
        },
    )


def _environment_for_episode(episode: Any) -> Any:
    if episode.env_id == "counter" and episode.status == "truncated" and episode.steps:
        return CounterEnvironment(max_steps=max(1, len(episode.steps)))
    return get_fixture_environment(episode.env_id)


def _reset_options_for_quality_replay(episode: Any) -> dict[str, Any] | None:
    if episode.env_id != "counter" or episode.initial_observation is None:
        return None
    payload = episode.initial_observation.payload
    return {
        "start": int(payload.get("count", 0)),
        "target": int(payload.get("target", 3)),
    }


def _environment_episode_id(replay_case: QualityReplayCase) -> str | None:
    if not replay_case.target_suite.startswith("internal_replay:environment_"):
        return None
    source_metadata = replay_case.metadata.get("source_metadata")
    if not isinstance(source_metadata, dict):
        source_metadata = {}
    for payload in (replay_case.metadata, source_metadata):
        for key in (
            "latest_failed_episode_id",
            "latest_episode_id",
            "source_episode_id",
            "episode_id",
        ):
            value = str(payload.get(key) or "").strip()
            if value:
                return value
    return None


def _environment_min_score(replay_case: QualityReplayCase) -> float:
    source_metadata = replay_case.metadata.get("source_metadata")
    values: list[Any] = [replay_case.metadata.get("score_threshold")]
    if isinstance(source_metadata, dict):
        values.append(source_metadata.get("score_threshold"))
    for value in values:
        try:
            score = float(value)
        except (TypeError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
            continue
        return max(0.0, min(1.0, score))
    return 1.0
