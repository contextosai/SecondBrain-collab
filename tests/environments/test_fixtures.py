from __future__ import annotations

import pytest

from brain.environments import Action, EnvironmentTerminatedError, get_fixture_environment


def test_counter_fixture_reaches_target_and_blocks_extra_step() -> None:
    env = get_fixture_environment("counter")
    initial = env.reset(options={"start": 0, "target": 2})

    assert initial.payload["count"] == 0

    first = env.step(Action(type="increment"))
    assert first.done is False
    assert first.reward.normalized == 0.0

    second = env.step(Action(type="increment"))
    assert second.done is True
    assert second.terminated is True
    assert second.terminal_reason == "target_reached"
    assert second.reward.normalized == 1.0

    with pytest.raises(EnvironmentTerminatedError):
        env.step(Action(type="increment"))


def test_counter_fixture_truncates_at_max_steps() -> None:
    env = get_fixture_environment("counter")
    env.spec = env.spec.model_copy(update={"max_steps": 2})
    env.reset(options={"target": 5})

    env.step(Action(type="noop"))
    result = env.step(Action(type="noop"))

    assert result.done is True
    assert result.truncated is True
    assert result.terminal_reason == "max_steps"
