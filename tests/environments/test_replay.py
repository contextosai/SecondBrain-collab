from __future__ import annotations

from brain.environments import (
    Action,
    CounterEnvironment,
    EnvironmentStore,
    WorkspaceEnvironment,
    replay_episode,
    replay_reset_options,
)
from brain.runtime import InMemorySessionEnv


def _stored_counter_episode(tmp_path, *, target: int = 2):
    store = EnvironmentStore(tmp_path / "state")
    env = CounterEnvironment()
    initial = env.reset(options={"target": target})
    task = env.spec.default_task.model_copy(update={"initial_values": {"target": target}})
    episode = store.start_episode(
        env_id=env.env_id,
        initial_observation=initial,
        task=task,
        metadata={"reset_options": {"target": target}},
    )
    for _ in range(target):
        action = Action(type="increment")
        result = env.step(action)
        store.record_step(episode_id=str(episode.episode_id), action=action, result=result)
    loaded = store.get_episode(str(episode.episode_id))
    assert loaded is not None
    return loaded


def test_replay_counter_episode_matches_stored_trajectory(tmp_path) -> None:
    episode = _stored_counter_episode(tmp_path, target=2)

    result = replay_episode(
        episode, CounterEnvironment(), reset_options=replay_reset_options(episode)
    )

    assert result.schema_version == "secondbrain.environment_replay.v1"
    assert result.matched is True
    assert result.steps_replayed == 2
    assert result.replay_status == "completed"
    assert result.replay_normalized_reward == 1.0
    assert result.mismatches == []


def test_replay_reports_mismatch_when_reset_options_differ(tmp_path) -> None:
    episode = _stored_counter_episode(tmp_path, target=1)

    result = replay_episode(episode, CounterEnvironment(), reset_options={"target": 2})

    assert result.matched is False
    assert result.replay_status == "running"
    assert "status mismatch: original=completed replay=running" in result.mismatches
    assert "final state mismatch" in result.mismatches


def test_replay_workspace_episode_uses_stable_state_signature(tmp_path) -> None:
    store = EnvironmentStore(tmp_path / "state")
    env = WorkspaceEnvironment(env=InMemorySessionEnv(), expected_text="done")
    reset_options = {"target_path": "answer.txt", "expected_text": "done"}
    initial = env.reset(options=reset_options)
    task = env.spec.default_task.model_copy(update={"initial_values": reset_options})
    episode = store.start_episode(
        env_id=env.env_id,
        initial_observation=initial,
        task=task,
        metadata={"reset_options": reset_options},
    )
    for action in [
        Action(type="write_file", payload={"path": "answer.txt", "content": "done"}),
        Action(type="submit"),
    ]:
        result = env.step(action)
        store.record_step(episode_id=str(episode.episode_id), action=action, result=result)
    loaded = store.get_episode(str(episode.episode_id))
    assert loaded is not None

    replay = replay_episode(loaded, WorkspaceEnvironment(env=InMemorySessionEnv()))

    assert replay.matched is True
    assert replay.steps_replayed == 2
    assert replay.replay_status == "completed"
