"""Core environment contracts for deterministic local environments."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator, model_validator


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _clean_string(value: str, field_name: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} must not be empty")
    return cleaned


def _clean_unique_strings(values: list[str]) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for value in values:
        item = str(value).strip()
        if not item or item in seen:
            continue
        cleaned.append(item)
        seen.add(item)
    return cleaned


def _finite(value: float, field_name: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{field_name} must be finite")
    return number


class EnvironmentBaseModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
        str_strip_whitespace=True,
        validate_assignment=True,
    )


class EnvironmentState(EnvironmentBaseModel):
    """Serializable snapshot of an environment's state."""

    env_id: str = Field(..., min_length=1)
    episode_id: str | None = None
    step_index: int = Field(default=0, ge=0)
    values: dict[str, Any] = Field(default_factory=dict)
    terminated: bool = False
    truncated: bool = False
    terminal_reason: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @computed_field(return_type=bool)
    @property
    def done(self) -> bool:
        return self.terminated or self.truncated

    @field_validator("env_id")
    @classmethod
    def _validate_env_id(cls, value: str) -> str:
        return _clean_string(value, "env_id")

    @field_validator("terminal_reason")
    @classmethod
    def _validate_terminal_reason(cls, value: str | None) -> str | None:
        return _clean_string(value, "terminal_reason") if value is not None else None

    @model_validator(mode="after")
    def _validate_terminal_state(self) -> "EnvironmentState":
        if self.terminated and self.truncated:
            raise ValueError("EnvironmentState cannot be both terminated and truncated")
        if self.done and not self.terminal_reason:
            self.terminal_reason = "terminated" if self.terminated else "truncated"
        if not self.done and self.terminal_reason:
            raise ValueError("terminal_reason requires terminated or truncated state")
        return self


class TaskSpec(EnvironmentBaseModel):
    """Task-level goal metadata for an environment episode."""

    task_id: str = Field(..., min_length=1)
    goal: str = Field(..., min_length=1)
    success_conditions: list[str] = Field(default_factory=list)
    max_steps: int | None = Field(default=None, ge=1)
    initial_values: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("task_id")
    @classmethod
    def _validate_task_id(cls, value: str) -> str:
        return _clean_string(value, "task_id")

    @field_validator("goal")
    @classmethod
    def _validate_goal(cls, value: str) -> str:
        return _clean_string(value, "goal")

    @field_validator("success_conditions")
    @classmethod
    def _validate_success_conditions(cls, value: list[str]) -> list[str]:
        return _clean_unique_strings(value)


class EnvironmentSpec(EnvironmentBaseModel):
    """Static description of a supported environment."""

    env_id: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1)
    version: str = Field(default="0.1.0", min_length=1)
    description: str = ""
    action_types: list[str] = Field(default_factory=list)
    observation_types: list[str] = Field(default_factory=list)
    max_steps: int | None = Field(default=None, ge=1)
    default_task: TaskSpec | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("env_id")
    @classmethod
    def _validate_env_id(cls, value: str) -> str:
        return _clean_string(value, "env_id")

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return _clean_string(value, "name")

    @field_validator("version")
    @classmethod
    def _validate_version(cls, value: str) -> str:
        return _clean_string(value, "version")

    @field_validator("action_types", "observation_types")
    @classmethod
    def _validate_type_lists(cls, value: list[str]) -> list[str]:
        return _clean_unique_strings(value)


class Action(EnvironmentBaseModel):
    """Structured action submitted to an environment."""

    action_type: str = Field(..., alias="type", min_length=1)
    payload: dict[str, Any] = Field(default_factory=dict)
    actor: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("action_type")
    @classmethod
    def _validate_action_type(cls, value: str) -> str:
        return _clean_string(value, "type")

    @field_validator("actor")
    @classmethod
    def _validate_actor(cls, value: str | None) -> str | None:
        return _clean_string(value, "actor") if value is not None else None


class VerifierSpec(EnvironmentBaseModel):
    """Declarative verifier used by task environments at submit time."""

    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
        str_strip_whitespace=False,
        validate_assignment=True,
    )

    verifier_type: str = Field(..., alias="type", min_length=1)
    name: str | None = None
    path: str | None = None
    expected_text: str | None = None
    substring: str | None = None
    pattern: str | None = None
    weight: float = Field(default=1.0, ge=0.0)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("verifier_type")
    @classmethod
    def _validate_verifier_type(cls, value: str) -> str:
        return _clean_string(value, "type")

    @field_validator("name", "path", "substring", "pattern")
    @classmethod
    def _validate_optional_strings(cls, value: str | None) -> str | None:
        return _clean_string(value, "verifier field") if value is not None else None

    @field_validator("expected_text")
    @classmethod
    def _validate_expected_text(cls, value: str | None) -> str | None:
        return str(value) if value is not None else None

    @field_validator("weight")
    @classmethod
    def _validate_weight(cls, value: float) -> float:
        return _finite(value, "weight")

    @model_validator(mode="after")
    def _validate_shape(self) -> "VerifierSpec":
        supported_types = {
            "file_exists",
            "file_equals",
            "file_contains",
            "file_matches_regex",
        }
        if self.verifier_type not in supported_types:
            raise ValueError("verifier type must be one of: " + ", ".join(sorted(supported_types)))
        if not self.path:
            raise ValueError(f"{self.verifier_type} verifier requires path")
        if self.verifier_type == "file_equals" and self.expected_text is None:
            raise ValueError("file_equals verifier requires expected_text")
        if self.verifier_type == "file_contains" and self.substring is None:
            raise ValueError("file_contains verifier requires substring")
        if self.verifier_type == "file_matches_regex" and self.pattern is None:
            raise ValueError("file_matches_regex verifier requires pattern")
        return self


class Observation(EnvironmentBaseModel):
    """Structured observation returned by reset and step calls."""

    observation_type: str = Field(default="state", alias="type", min_length=1)
    state: EnvironmentState
    payload: dict[str, Any] = Field(default_factory=dict)
    message: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)

    @computed_field(return_type=bool)
    @property
    def done(self) -> bool:
        return self.state.done

    @field_validator("observation_type")
    @classmethod
    def _validate_observation_type(cls, value: str) -> str:
        return _clean_string(value, "type")


class RewardComponentResult(EnvironmentBaseModel):
    """One named reward signal before aggregation."""

    name: str = Field(..., min_length=1)
    value: float = 0.0
    weight: float = Field(default=1.0, ge=0.0)
    reason: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)

    @computed_field(return_type=float)
    @property
    def weighted_value(self) -> float:
        return round(self.value * self.weight, 4)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return _clean_string(value, "name")

    @field_validator("value")
    @classmethod
    def _validate_value(cls, value: float) -> float:
        return _finite(value, "value")

    @field_validator("weight")
    @classmethod
    def _validate_weight(cls, value: float) -> float:
        return _finite(value, "weight")


class RewardResult(EnvironmentBaseModel):
    """Aggregated reward for a step."""

    total: float = 0.0
    normalized: float = Field(default=0.0, ge=0.0, le=1.0)
    components: list[RewardComponentResult] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("total")
    @classmethod
    def _validate_total(cls, value: float) -> float:
        return _finite(value, "total")

    @field_validator("normalized")
    @classmethod
    def _validate_normalized(cls, value: float) -> float:
        return _finite(value, "normalized")


class StepResult(EnvironmentBaseModel):
    """Result of applying one action."""

    step_index: int = Field(ge=0)
    observation: Observation
    reward: RewardResult = Field(default_factory=RewardResult)
    terminated: bool = False
    truncated: bool = False
    terminal_reason: str | None = None
    info: dict[str, Any] = Field(default_factory=dict)

    @computed_field(return_type=bool)
    @property
    def done(self) -> bool:
        return self.terminated or self.truncated

    @field_validator("terminal_reason")
    @classmethod
    def _validate_terminal_reason(cls, value: str | None) -> str | None:
        return _clean_string(value, "terminal_reason") if value is not None else None

    @model_validator(mode="after")
    def _validate_terminal_flags(self) -> "StepResult":
        if self.terminated and self.truncated:
            raise ValueError("StepResult cannot be both terminated and truncated")
        if self.step_index != self.observation.state.step_index:
            raise ValueError("step_index must match observation.state.step_index")
        if self.terminated != self.observation.state.terminated:
            raise ValueError("terminated must match observation.state.terminated")
        if self.truncated != self.observation.state.truncated:
            raise ValueError("truncated must match observation.state.truncated")
        if self.done and not self.terminal_reason:
            self.terminal_reason = self.observation.state.terminal_reason or (
                "terminated" if self.terminated else "truncated"
            )
        if not self.done and self.terminal_reason:
            raise ValueError("terminal_reason requires terminated or truncated result")
        return self


class StepRecord(EnvironmentBaseModel):
    """Persistable record for one environment step."""

    step_index: int = Field(ge=0)
    action: Action
    observation: Observation
    reward: RewardResult = Field(default_factory=RewardResult)
    terminated: bool = False
    truncated: bool = False
    terminal_reason: str | None = None
    info: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=_utc_now)

    @computed_field(return_type=bool)
    @property
    def done(self) -> bool:
        return self.terminated or self.truncated

    @classmethod
    def from_result(cls, action: Action, result: StepResult) -> "StepRecord":
        return cls(
            step_index=result.step_index,
            action=action,
            observation=result.observation,
            reward=result.reward,
            terminated=result.terminated,
            truncated=result.truncated,
            terminal_reason=result.terminal_reason,
            info=dict(result.info),
        )


class EpisodeRecord(EnvironmentBaseModel):
    """Persistable episode record assembled from reset and step calls."""

    env_id: str = Field(..., min_length=1)
    episode_id: str | None = None
    status: str = "running"
    task: TaskSpec | None = None
    initial_observation: Observation | None = None
    steps: list[StepRecord] = Field(default_factory=list)
    final_state: EnvironmentState | None = None
    total_reward: float = 0.0
    normalized_reward: float = Field(default=0.0, ge=0.0, le=1.0)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=_utc_now)
    updated_at: datetime = Field(default_factory=_utc_now)
    finished_at: datetime | None = None

    @computed_field(return_type=bool)
    @property
    def done(self) -> bool:
        return bool(self.final_state and self.final_state.done)

    @field_validator("env_id")
    @classmethod
    def _validate_env_id(cls, value: str) -> str:
        return _clean_string(value, "env_id")

    @field_validator("status")
    @classmethod
    def _validate_status(cls, value: str) -> str:
        return _clean_string(value, "status")

    @field_validator("total_reward")
    @classmethod
    def _validate_total_reward(cls, value: float) -> float:
        return _finite(value, "total_reward")

    @field_validator("normalized_reward")
    @classmethod
    def _validate_normalized_reward(cls, value: float) -> float:
        return _finite(value, "normalized_reward")
