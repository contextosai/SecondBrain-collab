"""Composable reward helpers for environment steps."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from brain.environments.models import (
    Action,
    EnvironmentState,
    Observation,
    RewardComponentResult,
    RewardResult,
)


@dataclass(frozen=True)
class RewardContext:
    action: Action
    observation: Observation
    previous_observation: Observation | None = None
    state: EnvironmentState | None = None
    info: Mapping[str, Any] = field(default_factory=dict)


class RewardComponent(Protocol):
    name: str
    weight: float

    def score(self, context: RewardContext) -> RewardComponentResult | float: ...


@dataclass(frozen=True)
class ConstantReward:
    name: str
    value: float
    weight: float = 1.0
    reason: str = ""

    def score(self, context: RewardContext) -> RewardComponentResult:
        return RewardComponentResult(
            name=self.name,
            value=self.value,
            weight=self.weight,
            reason=self.reason,
        )


@dataclass(frozen=True)
class PredicateReward:
    name: str
    predicate: Callable[[RewardContext], bool]
    reward: float = 1.0
    penalty: float = 0.0
    weight: float = 1.0
    success_reason: str = "predicate matched"
    failure_reason: str = "predicate did not match"

    def score(self, context: RewardContext) -> RewardComponentResult:
        matched = self.predicate(context)
        return RewardComponentResult(
            name=self.name,
            value=self.reward if matched else self.penalty,
            weight=self.weight,
            reason=self.success_reason if matched else self.failure_reason,
            metadata={"matched": matched},
        )


class CompositeReward:
    """Evaluate and aggregate a sequence of reward components."""

    def __init__(self, components: Sequence[RewardComponent]):
        self.components = list(components)

    def score(self, context: RewardContext) -> RewardResult:
        results: list[RewardComponentResult] = []
        for component in self.components:
            raw = component.score(context)
            if isinstance(raw, RewardComponentResult):
                results.append(raw)
                continue
            results.append(
                RewardComponentResult(
                    name=component.name,
                    value=float(raw),
                    weight=component.weight,
                )
            )
        return aggregate_rewards(results)


def aggregate_rewards(components: Iterable[RewardComponentResult]) -> RewardResult:
    component_list = list(components)
    total = sum(component.value * component.weight for component in component_list)
    total_weight = sum(abs(component.weight) for component in component_list)
    normalized = total / total_weight if total_weight else 0.0
    normalized = max(0.0, min(1.0, normalized))
    return RewardResult(
        total=round(total, 4),
        normalized=round(normalized, 4),
        components=component_list,
    )
