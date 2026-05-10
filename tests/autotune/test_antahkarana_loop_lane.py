from __future__ import annotations

from pathlib import Path

import yaml

from brain.autotune.evaluators.antahkarana import AntahkaranaEvaluator
from brain.autotune.mutation import AntahkaranaTuningMutationStrategy
from brain.autotune.registry import LaneRegistry


def test_antahkarana_loop_lane_is_registered() -> None:
    registry = LaneRegistry()
    spec = registry.get("antahkarana_loop")

    assert spec.kind == "planner"
    assert registry.evaluator_exists(spec.evaluator)


def test_antahkarana_evaluator_records_full_trace_rows() -> None:
    registry = LaneRegistry()
    spec = registry.get("antahkarana_loop")
    result = AntahkaranaEvaluator().evaluate(
        spec=spec,
        workspace_root=Path.cwd(),
        run_id="test-antahkarana-loop",
        pack="smoke",
    )

    assert result.primary_metric_name == "cognitive_loop_score"
    assert result.primary_metric_value > 0
    assert result.guard_metrics["schema_valid"] is True
    trace_rows = result.case_details[0].metadata["trace_rows"]
    assert trace_rows
    assert "payload" in trace_rows[0]
    assert "residue" in trace_rows[0]
    assert result.case_details[0].metadata["impressions"]
    assert result.case_details[0].metadata["trace_summary"]["layers"]
    assert result.metadata["trace_summary"]["layer_outcome_counts"]["manas"]["accepted"] >= 1


def test_antahkarana_tuning_mutation_writes_bounded_overlay(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    tuning_path = workspace / "brain" / "antahkarana" / "tuning.yaml"
    tuning_path.parent.mkdir(parents=True)
    tuning_path.write_text(
        yaml.safe_dump(
            {
                "salience_threshold": 0.25,
                "confidence_threshold": 0.3,
                "max_oscillations": 3,
                "preemption_threshold": 0.85,
                "overload_threshold": 50,
                "salience_weights": {
                    "recency": 0.2,
                    "relevance": 0.25,
                    "novelty": 0.15,
                    "urgency": 0.15,
                    "open_loop": 0.1,
                    "goal_align": 0.15,
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    spec = LaneRegistry().get("antahkarana_loop")
    strategy = AntahkaranaTuningMutationStrategy()

    proposal = strategy.propose_mutation(
        spec=spec,
        workspace_root=workspace,
        attempt_index=0,
        idea="reduce overprocessing latency",
        context={"recent_failure_types": ["overprocessing"]},
    )
    touched = strategy.apply_mutation(proposal=proposal, workspace_root=workspace)

    assert touched == ["brain/antahkarana/tuning.yaml"]
    payload = yaml.safe_load(tuning_path.read_text(encoding="utf-8"))
    assert 0.05 <= payload["salience_threshold"] <= 0.75
    assert 0 <= payload["max_oscillations"] <= 8
    assert round(sum(payload["salience_weights"].values()), 2) == 1.0
