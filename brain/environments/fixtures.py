"""Deterministic fixture environments for tests and local harnesses."""

from __future__ import annotations

from typing import Any

from brain.environments.base import BaseEnvironment
from brain.environments.models import (
    Action,
    EnvironmentSpec,
    EnvironmentState,
    Observation,
    StepResult,
    TaskSpec,
)
from brain.environments.rewards import CompositeReward, PredicateReward, RewardContext
from brain.environments.workspace_env import WORKSPACE_SPEC, WorkspaceEnvironment


COUNTER_SPEC = EnvironmentSpec(
    env_id="counter",
    name="Deterministic Counter",
    version="0.1.0",
    description="Reach the target count by applying structured counter actions.",
    action_types=["increment", "decrement", "noop", "set"],
    observation_types=["counter"],
    max_steps=5,
    default_task=TaskSpec(
        task_id="counter.reach_target",
        goal="Reach or exceed the target count.",
        success_conditions=["count >= target"],
        max_steps=5,
        initial_values={"count": 0, "target": 3},
    ),
    metadata={"fixture": True, "deterministic": True},
)


class CounterEnvironment(BaseEnvironment):
    """Small deterministic counter environment used as the first fixture slice."""

    def __init__(self, *, start: int = 0, target: int = 3, max_steps: int = 5):
        spec = COUNTER_SPEC.model_copy(update={"max_steps": max_steps})
        super().__init__(spec)
        self._default_start = start
        self._default_target = target
        self._count = start
        self._target = target
        self._reward = CompositeReward(
            [
                PredicateReward(
                    name="target_reached",
                    predicate=lambda context: bool(
                        context.state and context.state.values.get("count", 0) >= self._target
                    ),
                    reward=1.0,
                    penalty=0.0,
                    success_reason="count reached target",
                    failure_reason="target not reached",
                )
            ]
        )

    def _reset(
        self,
        *,
        seed: int | None,
        options: dict[str, Any],
        episode_id: str,
    ) -> Observation:
        del seed
        self._count = int(options.get("start", self._default_start))
        self._target = int(options.get("target", self._default_target))
        state = self._make_state(episode_id=episode_id, step_index=0)
        return Observation(
            type="counter",
            state=state,
            payload={"count": self._count, "target": self._target},
            message="reset",
        )

    def _step(self, action: Action) -> StepResult:
        previous = self.last_observation
        current_state = self.state()
        self._apply_action(action)
        next_index = current_state.step_index + 1
        terminated = self._count >= self._target
        truncated = bool(
            self.spec.max_steps and next_index >= self.spec.max_steps and not terminated
        )
        terminal_reason = None
        if terminated:
            terminal_reason = "target_reached"
        elif truncated:
            terminal_reason = "max_steps"

        state = self._make_state(
            episode_id=current_state.episode_id,
            step_index=next_index,
            terminated=terminated,
            truncated=truncated,
            terminal_reason=terminal_reason,
        )
        observation = Observation(
            type="counter",
            state=state,
            payload={
                "count": self._count,
                "target": self._target,
                "last_action": action.action_type,
            },
            message="target reached" if terminated else "counter updated",
        )
        info = {"target": self._target, "count": self._count}
        reward = self._reward.score(
            RewardContext(
                action=action,
                observation=observation,
                previous_observation=previous,
                state=state,
                info=info,
            )
        )
        return self.build_step_result(observation, reward=reward, info=info)

    def _apply_action(self, action: Action) -> None:
        if action.action_type == "increment":
            self._count += int(action.payload.get("amount", 1))
            return
        if action.action_type == "decrement":
            self._count -= int(action.payload.get("amount", 1))
            return
        if action.action_type == "noop":
            return
        if action.action_type == "set":
            if "value" not in action.payload:
                raise ValueError("set action requires payload.value")
            self._count = int(action.payload["value"])
            return
        raise ValueError(f"unsupported counter action: {action.action_type}")

    def _make_state(
        self,
        *,
        episode_id: str | None,
        step_index: int,
        terminated: bool = False,
        truncated: bool = False,
        terminal_reason: str | None = None,
    ) -> EnvironmentState:
        return EnvironmentState(
            env_id=self.env_id,
            episode_id=episode_id,
            step_index=step_index,
            values={"count": self._count, "target": self._target},
            terminated=terminated,
            truncated=truncated,
            terminal_reason=terminal_reason,
        )


def list_fixture_specs() -> list[EnvironmentSpec]:
    return [COUNTER_SPEC, WORKSPACE_SPEC]


def get_fixture_environment(env_id: str = "counter") -> BaseEnvironment:
    if env_id == "counter":
        return CounterEnvironment()
    if env_id == "workspace":
        return WorkspaceEnvironment()
    raise ValueError(f"unknown fixture environment: {env_id}")
