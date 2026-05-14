from __future__ import annotations

import json

from brain.environments import Action, CounterEnvironment, EnvironmentStore
from brain.environments.export import export_episode, openenv_rollout_payload, steps_jsonl_payload


def _stored_counter_episode(tmp_path, *, target: int = 1):
    store = EnvironmentStore(tmp_path / "state")
    env = CounterEnvironment()
    initial = env.reset(options={"target": target})
    episode = store.start_episode(
        env_id=env.env_id,
        initial_observation=initial,
        task=env.spec.default_task,
    )
    for _ in range(target):
        action = Action(type="increment")
        result = env.step(action)
        store.record_step(episode_id=str(episode.episode_id), action=action, result=result)
    loaded = store.get_episode(str(episode.episode_id))
    assert loaded is not None
    return loaded


def test_openenv_rollout_payload_is_step_shaped(tmp_path) -> None:
    episode = _stored_counter_episode(tmp_path)

    payload = openenv_rollout_payload(episode)

    assert payload["schema_version"] == "secondbrain.openenv_rollout.v1"
    assert payload["env_id"] == "counter"
    assert payload["initial_observation"]["type"] == "counter"
    assert payload["steps"][0]["action"]["type"] == "increment"
    assert payload["steps"][0]["terminated"] is True
    assert payload["score"]["normalized"] == 1.0


def test_steps_jsonl_payload_has_one_transition_per_step(tmp_path) -> None:
    episode = _stored_counter_episode(tmp_path, target=2)

    rows = steps_jsonl_payload(episode)

    assert len(rows) == 2
    assert rows[0]["schema_version"] == "secondbrain.environment_step.v1"
    assert rows[0]["status"] == "running"
    assert rows[0]["step_status"] == "running"
    assert rows[0]["episode_status"] == "completed"
    assert rows[0]["done"] is False
    assert rows[1]["status"] == "completed"
    assert rows[1]["done"] is True
    assert rows[1]["reward"]["normalized"] == 1.0


def test_export_episode_serializes_jsonl_and_json(tmp_path) -> None:
    episode = _stored_counter_episode(tmp_path)

    rollout = json.loads(export_episode(episode, format="openenv-json"))
    lines = export_episode(episode, format="steps-jsonl").splitlines()

    assert rollout["episode_id"] == episode.episode_id
    assert len(lines) == 1
    assert json.loads(lines[0])["episode_id"] == episode.episode_id
