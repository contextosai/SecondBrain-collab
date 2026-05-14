"""Base environment protocol and guardrails."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable
from uuid import uuid4

from brain.environments.models import (
    Action,
    EnvironmentSpec,
    EnvironmentState,
    Observation,
    RewardResult,
    StepResult,
)


class EnvironmentError(RuntimeError):
    """Base class for environment lifecycle errors."""


class EnvironmentNotResetError(EnvironmentError):
    """Raised when an environment is stepped before reset."""


class EnvironmentTerminatedError(EnvironmentError):
    """Raised when an environment is stepped after terminal state."""


@runtime_checkable
class EnvironmentProtocol(Protocol):
    """Minimal synchronous OpenEnv-shaped interface."""

    spec: EnvironmentSpec

    def reset(
        self,
        *,
        seed: int | None = None,
        options: Mapping[str, Any] | None = None,
    ) -> Observation: ...

    def step(self, action: Action | Mapping[str, Any]) -> StepResult: ...

    def state(self) -> EnvironmentState: ...

    def close(self) -> None: ...


class BaseEnvironment(ABC):
    """Shared lifecycle checks for deterministic local environments."""

    def __init__(self, spec: EnvironmentSpec):
        self.spec = spec
        self._episode_counter = 0
        self._has_reset = False
        self._last_observation: Observation | None = None
        self._state = EnvironmentState(env_id=spec.env_id)

    @property
    def env_id(self) -> str:
        return self.spec.env_id

    @property
    def current_step(self) -> int:
        return self._state.step_index

    @property
    def done(self) -> bool:
        return self._state.done

    @property
    def last_observation(self) -> Observation | None:
        return self._last_observation.model_copy(deep=True) if self._last_observation else None

    def reset(
        self,
        *,
        seed: int | None = None,
        options: Mapping[str, Any] | None = None,
    ) -> Observation:
        self._episode_counter += 1
        episode_id = f"{self.env_id}-{uuid4().hex[:12]}"
        observation = self._reset(seed=seed, options=dict(options or {}), episode_id=episode_id)
        self._state = observation.state
        self._last_observation = observation
        self._has_reset = True
        return observation

    def step(self, action: Action | Mapping[str, Any]) -> StepResult:
        if not self._has_reset:
            raise EnvironmentNotResetError("reset() must be called before step()")
        if self.done:
            raise EnvironmentTerminatedError("environment is terminal; call reset() before step()")

        parsed_action = action if isinstance(action, Action) else Action.model_validate(action)
        expected_step = self.current_step + 1
        result = self._step(parsed_action)
        if result.step_index != expected_step:
            raise ValueError(
                f"step result index {result.step_index} did not match expected {expected_step}"
            )
        self._state = result.observation.state
        self._last_observation = result.observation
        return result

    def state(self) -> EnvironmentState:
        return self._state.model_copy(deep=True)

    def close(self) -> None:
        """Release environment resources. Stateless fixtures have nothing to close."""

    def build_step_result(
        self,
        observation: Observation,
        *,
        reward: RewardResult | None = None,
        info: Mapping[str, Any] | None = None,
    ) -> StepResult:
        return StepResult(
            step_index=observation.state.step_index,
            observation=observation,
            reward=reward or RewardResult(),
            terminated=observation.state.terminated,
            truncated=observation.state.truncated,
            terminal_reason=observation.state.terminal_reason,
            info=dict(info or {}),
        )

    @abstractmethod
    def _reset(
        self,
        *,
        seed: int | None,
        options: dict[str, Any],
        episode_id: str,
    ) -> Observation:
        raise NotImplementedError

    @abstractmethod
    def _step(self, action: Action) -> StepResult:
        raise NotImplementedError
