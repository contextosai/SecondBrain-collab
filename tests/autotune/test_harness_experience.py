from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from brain.autotune.experience import HarnessExperienceStore
from brain.autotune.schemas import (
    CandidateRun,
    EvaluationCaseDetail,
    EvaluationResult,
    MutationProposal,
)


def test_harness_experience_store_writes_queryable_artifacts(temp_dir) -> None:
    workspace = temp_dir / "workspace"
    source_file = workspace / "brain" / "prompts" / "demo.yaml"
    source_file.parent.mkdir(parents=True)
    source_file.write_text("text: original\n", encoding="utf-8")

    run = CandidateRun(
        run_id="repl_prompt-1",
        lane="repl_prompt",
        started_at=datetime.now(timezone.utc),
        finished_at=datetime.now(timezone.utc),
        status="kept",
        parent_commit="abc123",
        candidate_commit="def456",
        primary_metric_name="quality",
        primary_metric_value=0.84,
        guard_metrics={"p95_latency_ms": 123.0},
        idea_summary="tighten local grounding rule",
        files_touched=["brain/prompts/demo.yaml"],
        lines_added=2,
        duration_sec=1.5,
        baseline_primary_value=0.8,
        effective_primary_gain=0.03,
        diff_text="diff --git a/brain/prompts/demo.yaml b/brain/prompts/demo.yaml\n",
        metadata={"mutation_strategy": "prompt_section_edit", "effective_pack": "core"},
    )
    evaluation = EvaluationResult(
        primary_metric_name="quality",
        primary_metric_value=0.84,
        guard_metrics={"p95_latency_ms": 123.0},
        case_details=[
            EvaluationCaseDetail(
                case_id="case-1",
                query="use local context",
                score=0.5,
                output_text="used local context",
                tools_used=["local_search"],
                metadata={
                    "expected_result": "deferred",
                    "observed_result": "completed",
                    "observed_layers": ["manas", "buddhi"],
                    "observed_outcomes": {"manas": "accepted", "buddhi": "accepted"},
                    "expected_layers": ["manas"],
                    "expected_outcomes": {"manas": "deferred"},
                    "forbidden_hits": ["buddhi"],
                    "checks": {"result_state": False, "forbidden_layers": False},
                    "impressions": [
                        {
                            "layer": "manas",
                            "outcome": "accepted",
                            "confidence": 0.6,
                            "residue": {"salience": 0.6, "threshold": 0.25},
                        },
                        {
                            "layer": "buddhi",
                            "outcome": "accepted",
                            "confidence": 0.5,
                            "residue": {"decision": "direct_answer"},
                        },
                    ],
                },
            )
        ],
    )
    proposal = MutationProposal(
        strategy="prompt_section_edit",
        summary="tighten local grounding rule",
        files=["brain/prompts/demo.yaml"],
    )

    store = HarnessExperienceStore(temp_dir / "artifacts" / "autotune")
    record = store.write_candidate(
        run=run,
        primary_direction="max",
        workspace_root=workspace,
        candidate_eval=evaluation,
        proposal=proposal,
        mutation_context={"recent_failure_types": ["retrieval_miss"], "ctx": object()},
    )

    assert record.case_trace_count == 1
    assert record.trace_summary_file is not None
    assert "overprocessed:buddhi" in record.failure_patterns
    assert record.layer_outcome_counts["manas"]["accepted"] == 1
    assert record.source_files[0].sha256
    assert (temp_dir / "artifacts" / "autotune" / "lanes" / "repl_prompt").exists()
    assert record.context_file is not None
    context_payload = json.loads(Path(record.context_file).read_text())
    assert "ctx" not in context_payload

    loaded = store.get_record(lane="repl_prompt", run_id="repl_prompt-1")
    assert loaded is not None
    assert loaded.score_file and loaded.proposal_file and loaded.diff_file
    assert loaded.trace_summary_file
    assert store.search_records(lane="repl_prompt", query="grounding")[0].run_id == run.run_id

    context = store.build_proposer_context(lane="repl_prompt", primary_direction="max")
    assert context["total_records"] == 1
    assert context["frontier"][0]["run_id"] == run.run_id


def test_harness_experience_frontier_prefers_quality_and_lower_cost(temp_dir) -> None:
    store = HarnessExperienceStore(temp_dir / "artifacts")

    for run_id, metric, duration in [
        ("slow-good", 0.9, 10.0),
        ("fast-good", 0.9, 3.0),
        ("worse", 0.8, 1.0),
    ]:
        store.write_candidate(
            run=CandidateRun(
                run_id=run_id,
                lane="repl_prompt",
                status="kept",
                parent_commit="abc123",
                candidate_commit=f"commit-{run_id}",
                primary_metric_name="quality",
                primary_metric_value=metric,
                guard_metrics={},
                idea_summary=run_id,
                duration_sec=duration,
            ),
            primary_direction="max",
        )

    frontier = store.pareto_frontier(lane="repl_prompt", primary_direction="max")
    assert [item.run_id for item in frontier] == ["fast-good", "worse"]
