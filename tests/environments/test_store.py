from __future__ import annotations

from brain.environments import Action, CounterEnvironment, EnvironmentStore
import pytest


def test_environment_store_round_trips_episode_and_steps(tmp_path) -> None:
    store = EnvironmentStore(tmp_path / "state")
    env = CounterEnvironment(max_steps=3)
    initial = env.reset(options={"target": 2})
    episode = store.start_episode(
        env_id=env.env_id,
        initial_observation=initial,
        task=env.spec.default_task,
        metadata={"source": "test"},
    )

    action = Action(type="increment", payload={"amount": 2})
    result = env.step(action)
    store.record_step(episode_id=str(episode.episode_id), action=action, result=result)

    loaded = store.get_episode(str(episode.episode_id))

    assert loaded is not None
    assert loaded.status == "completed"
    assert loaded.metadata["source"] == "test"
    assert loaded.final_state is not None
    assert loaded.final_state.values["count"] == 2
    assert loaded.normalized_reward == 1.0
    assert len(loaded.steps) == 1
    assert loaded.steps[0].action.action_type == "increment"


def test_environment_store_lists_episode_summaries(tmp_path) -> None:
    store = EnvironmentStore(tmp_path / "state")
    env = CounterEnvironment()
    initial = env.reset()
    episode = store.start_episode(env_id=env.env_id, initial_observation=initial)

    listed = store.list_episodes(env_id="counter")

    assert [item.episode_id for item in listed] == [episode.episode_id]
    assert listed[0].steps == []


def test_environment_store_rejects_unknown_episode_step(tmp_path) -> None:
    store = EnvironmentStore(tmp_path / "state")
    env = CounterEnvironment()
    env.reset()
    action = Action(type="increment")
    result = env.step(action)

    with pytest.raises(KeyError, match="Unknown environment episode"):
        store.record_step(episode_id="missing", action=action, result=result)
