from __future__ import annotations

import pytest

from brain.environments.models import (
    Action,
    EnvironmentState,
    Observation,
    StepResult,
)


def test_action_accepts_openenv_style_type_alias() -> None:
    action = Action(type="increment", payload={"amount": 2}, actor="tester")

    assert action.action_type == "increment"
    assert action.model_dump(mode="json", by_alias=True)["type"] == "increment"


def test_terminal_state_fills_reason() -> None:
    state = EnvironmentState(env_id="counter", step_index=1, terminated=True)

    assert state.done is True
    assert state.terminal_reason == "terminated"


def test_step_result_must_match_observation_state() -> None:
    observation = Observation(
        type="counter",
        state=EnvironmentState(env_id="counter", step_index=1),
    )

    with pytest.raises(ValueError, match="step_index"):
        StepResult(step_index=2, observation=observation)


def test_terminal_flags_are_mutually_exclusive() -> None:
    with pytest.raises(ValueError, match="both terminated and truncated"):
        EnvironmentState(env_id="counter", terminated=True, truncated=True)
