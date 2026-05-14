from __future__ import annotations

from types import SimpleNamespace

from brain.autotune.self_improvement_rewards import build_self_improvement_reward


def test_self_improvement_reward_supports_gate_cleared_promotion() -> None:
    reward = build_self_improvement_reward(
        result=SimpleNamespace(cognitive_outcome={"outcome": "success"}),
        run={
            "runs": 1,
            "promoted": 1,
            "reverted": 0,
            "failed": 0,
            "promotion_gates": [{"allowed": True, "reasons": []}],
            "run_evidence": [{"complexity_penalty": 0.2}],
            "target_plan": {"source_candidate_ids": ["bc-1"]},
        },
        scientific_evidence={"promotion_ready": True, "primary_delta": 0.4},
    )

    assert reward["schema_version"] == 1
    assert reward["overall_reward"] == 0.98
    assert reward["interpretation"] == "supported"
    assert sum(weight for weight in reward["weights"].values() if weight > 0) == 1.0
    assert reward["components"]["task_reward"] == 1.0
    assert reward["components"]["quality_gate_reward"] == 1.0
    assert reward["components"]["antahkarana_reward"] == 1.0
    assert reward["components"]["pressure_reduction_reward"] == 1.0
    assert reward["components"]["complexity_penalty"] == 0.2


def test_self_improvement_reward_penalizes_failed_or_blocked_runs() -> None:
    reward = build_self_improvement_reward(
        result=SimpleNamespace(cognitive_outcome={"outcome": "failure"}),
        run={
            "status": "error",
            "runs": 2,
            "promoted": 0,
            "reverted": 1,
            "failed": 1,
            "promotion_gates": [{"allowed": False, "reasons": ["Unsafe mutation"]}],
            "run_evidence": [{"blocked_stage": "viveka", "complexity_penalty": 0.7}],
            "target_plan": {"source_candidate_ids": ["bc-1"]},
        },
        scientific_evidence={"promotion_ready": False, "primary_delta": -0.1},
    )

    assert reward["overall_reward"] < 0.0
    assert reward["interpretation"] == "penalized"
    assert reward["components"]["task_reward"] == 0.0
    assert reward["components"]["quality_gate_reward"] == 0.0
    assert reward["components"]["pressure_reduction_reward"] == 0.0
    assert reward["components"]["regression_penalty"] == 1.0
    assert reward["components"]["safety_penalty"] == 1.0
    assert reward["components"]["complexity_penalty"] == 0.7
