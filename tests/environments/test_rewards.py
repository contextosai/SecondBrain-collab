from __future__ import annotations

from brain.environments.models import Action, EnvironmentState, Observation, RewardComponentResult
from brain.environments.rewards import (
    CompositeReward,
    ConstantReward,
    PredicateReward,
    RewardContext,
    aggregate_rewards,
)


def test_aggregate_rewards_normalizes_by_weight() -> None:
    reward = aggregate_rewards(
        [
            RewardComponentResult(name="a", value=1.0, weight=2.0),
            RewardComponentResult(name="b", value=0.0, weight=1.0),
        ]
    )

    assert reward.total == 2.0
    assert reward.normalized == 0.6667


def test_composite_reward_records_predicate_metadata() -> None:
    state = EnvironmentState(env_id="counter", values={"count": 3, "target": 3})
    observation = Observation(type="counter", state=state)
    context = RewardContext(
        action=Action(type="increment"),
        observation=observation,
        state=state,
    )
    reward = CompositeReward(
        [
            ConstantReward(name="base", value=0.25),
            PredicateReward(
                name="target",
                predicate=lambda ctx: (
                    ctx.state.values["count"] >= ctx.state.values["target"] if ctx.state else False
                ),
            ),
        ]
    ).score(context)

    assert reward.total == 1.25
    assert reward.components[1].metadata["matched"] is True
