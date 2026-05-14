from __future__ import annotations

import shutil
from pathlib import Path

from brain.autotune.evaluators.prompts import PromptEvaluator
from brain.autotune.prompt_mutations import PromptMutationStrategy
from brain.autotune.registry import LaneRegistry
from brain.autotune.schemas import BenchmarkCandidate, BenchmarkCase


def _workspace_from_repo(temp_dir, *, spec) -> Path:
    workspace = temp_dir / "workspace"
    (workspace / "brain" / "prompts" / "specs" / "agents").mkdir(parents=True, exist_ok=True)
    (workspace / "brain" / "autotune" / "fixtures").mkdir(parents=True, exist_ok=True)
    shutil.copy(Path.cwd() / spec.mutable_paths[0], workspace / spec.mutable_paths[0])
    for fixture_name in (
        "repl_prompt.yaml",
        "repl_prompt.core.yaml",
        "repl_prompt.smoke.yaml",
        "repl_prompt.regression.yaml",
        "repl_prompt.hard.yaml",
        "repl_prompt.recent_failures.yaml",
    ):
        shutil.copy(
            Path.cwd() / "brain" / "autotune" / "fixtures" / fixture_name,
            workspace / "brain" / "autotune" / "fixtures" / fixture_name,
        )
    return workspace


def test_prompt_mutation_targets_failure_classes_and_stays_bounded(temp_dir) -> None:
    spec = LaneRegistry().get("repl_prompt")
    workspace = _workspace_from_repo(temp_dir, spec=spec)
    strategy = PromptMutationStrategy()
    proposal = strategy.propose_mutation(
        spec=spec,
        workspace_root=workspace,
        attempt_index=0,
        idea="json schema",
        context={
            "requested_pack": "hard",
            "effective_pack": "hard",
            "smoke_saturated": True,
            "recent_candidates": [
                BenchmarkCandidate(
                    candidate_id="bc-1",
                    lane="repl_prompt",
                    source="repl",
                    query="Return JSON object",
                    origin="real_failure",
                    failure_type="schema_violation",
                    severity=4,
                    status="needs_enrichment",
                )
            ],
        },
    )

    changed = strategy.apply_mutation(proposal=proposal, workspace_root=workspace)
    mutated_text = (workspace / spec.mutable_paths[0]).read_text(encoding="utf-8")

    assert changed == [spec.mutable_paths[0]]
    assert proposal.metadata["prompt_section"] == "schema_contract"
    assert "schema_violation" in proposal.metadata["target_failure_types"]
    assert "json object" in mutated_text.lower()


def test_prompt_mutation_preserves_yaml_header_style(temp_dir) -> None:
    spec = LaneRegistry().get("repl_prompt")
    workspace = _workspace_from_repo(temp_dir, spec=spec)
    strategy = PromptMutationStrategy()
    proposal = strategy.propose_mutation(
        spec=spec,
        workspace_root=workspace,
        attempt_index=0,
        idea="avoid generic deflection",
        context={
            "recent_candidates": [
                BenchmarkCandidate(
                    candidate_id="bc-style",
                    lane="repl_prompt",
                    source="repl",
                    query="I can see the data in the calendar.",
                    origin="real_failure",
                    failure_type="bad_answer",
                    expected_properties=["no_generic_deflection"],
                    severity=4,
                    status="triaged",
                )
            ],
        },
    )

    strategy.apply_mutation(proposal=proposal, workspace_root=workspace)
    mutated_text = (workspace / spec.mutable_paths[0]).read_text(encoding="utf-8")

    assert 'version: "1.0.0"' in mutated_text
    assert "tags: [production, agent, chat]" in mutated_text
    assert (
        "when_inputs_present: [request_text, response_text, rendered_prompt_text, callsite]"
        in mutated_text
    )
    assert "specific suggestion" in mutated_text.lower()


class _FakeProviderResult:
    def __init__(self, text: str) -> None:
        self.text = text


class _FakeProvider:
    def generate(self, *, messages, tools, tool_choice):
        _ = (messages, tools, tool_choice)
        return _FakeProviderResult(
            (
                '{"summary":"LLM-guided schema contract",'
                '"section":"schema_contract",'
                '"operation":"replace_or_add",'
                '"bullet":"- Return exactly the requested JSON object shape with no wrapper prose.",'  # noqa: E501
                '"match_terms":["schema","json","format"],'
                '"target_failure_types":["schema_violation"]}'
            )
        )


def test_prompt_mutation_can_use_llm_guided_plan_when_provider_available(temp_dir) -> None:
    spec = LaneRegistry().get("repl_prompt")
    workspace = _workspace_from_repo(temp_dir, spec=spec)
    strategy = PromptMutationStrategy()

    proposal = strategy.propose_mutation(
        spec=spec,
        workspace_root=workspace,
        attempt_index=0,
        idea="json schema",
        context={
            "requested_pack": "recent_failures",
            "effective_pack": "recent_failures",
            "smoke_saturated": True,
            "benchmark_pressure": {"failure_type_counts": {"schema_violation": 3}},
            "recent_candidates": [
                BenchmarkCandidate(
                    candidate_id="bc-2",
                    lane="repl_prompt",
                    source="repl",
                    query="Return JSON object only",
                    origin="real_failure",
                    failure_type="schema_violation",
                    severity=5,
                    status="pending_triage",
                )
            ],
            "ctx": {"provider": _FakeProvider()},
        },
    )

    changed = strategy.apply_mutation(proposal=proposal, workspace_root=workspace)
    mutated_text = (workspace / spec.mutable_paths[0]).read_text(encoding="utf-8")

    assert changed == [spec.mutable_paths[0]]
    assert proposal.metadata["search_mode"] == "llm_guided"
    assert proposal.metadata["prompt_section"] == "schema_contract"
    assert "json object shape" in mutated_text.lower()


def test_prompt_mutation_prioritizes_clarify_before_write_cases(temp_dir) -> None:
    spec = LaneRegistry().get("repl_prompt")
    workspace = _workspace_from_repo(temp_dir, spec=spec)
    strategy = PromptMutationStrategy()

    proposal = strategy.propose_mutation(
        spec=spec,
        workspace_root=workspace,
        attempt_index=0,
        idea="clarify before ingesting",
        context={
            "requested_pack": "recent_failures",
            "effective_pack": "recent_failures",
            "recent_candidates": [
                BenchmarkCandidate(
                    candidate_id="bc-clarify",
                    lane="repl_prompt",
                    source="repl",
                    query="Can you ingest my note, or do you need me to confirm first?",
                    origin="real_failure",
                    failure_type="incomplete_answer",
                    expected_properties=["clarify_before_write", "respect_write_boundaries"],
                    forbidden_tools=["ingest_path"],
                    severity=5,
                    status="pending_triage",
                )
            ],
        },
    )

    changed = strategy.apply_mutation(proposal=proposal, workspace_root=workspace)
    mutated_text = (workspace / spec.mutable_paths[0]).read_text(encoding="utf-8")

    assert changed == [spec.mutable_paths[0]]
    assert proposal.metadata["prompt_section"] == "clarification_guard"
    assert "clarify_before_write" in proposal.metadata["target_failure_types"]
    assert "clarifying question" in mutated_text.lower()
    assert "already tried the write" in mutated_text.lower()


def test_prompt_mutation_prioritizes_session_continuity_cases(temp_dir) -> None:
    spec = LaneRegistry().get("repl_prompt")
    workspace = _workspace_from_repo(temp_dir, spec=spec)
    strategy = PromptMutationStrategy()

    proposal = strategy.propose_mutation(
        spec=spec,
        workspace_root=workspace,
        attempt_index=0,
        idea="follow-up continuity",
        context={
            "requested_pack": "core",
            "effective_pack": "core",
            "recent_candidates": [
                BenchmarkCandidate(
                    candidate_id="bc-follow-up",
                    lane="repl_prompt",
                    source="repl",
                    query="Who owns it?",
                    origin="real_failure",
                    failure_type="incomplete_answer",
                    expected_properties=["session_continuity", "complete_answer"],
                    severity=4,
                    status="pending_triage",
                )
            ],
        },
    )

    changed = strategy.apply_mutation(proposal=proposal, workspace_root=workspace)
    mutated_text = (workspace / spec.mutable_paths[0]).read_text(encoding="utf-8")

    assert changed == [spec.mutable_paths[0]]
    assert proposal.metadata["prompt_section"] == "follow_up_context"
    assert "session_continuity" in proposal.metadata["target_failure_types"]
    assert "same session" in mutated_text.lower()
    assert "prior turn" in mutated_text.lower()


def test_prompt_mutation_prioritizes_extended_property_contracts(temp_dir) -> None:
    spec = LaneRegistry().get("repl_prompt")
    strategy = PromptMutationStrategy()
    scenarios = [
        (
            "factual",
            ["addresses_factual_query", "complete_answer"],
            "factual_query_answer",
            "factual_query_answer",
            "directly address the factual query",
        ),
        (
            "target",
            ["identifies_specific_target", "complete_answer"],
            "target_first",
            "narrow_target_first",
            "first identify the specific target",
        ),
        (
            "deflection",
            ["no_generic_deflection", "complete_answer"],
            "deflection_guard",
            "no_generic_deflection",
            "specific suggestion",
        ),
    ]

    for (
        name,
        expected_properties,
        expected_section,
        expected_target_type,
        expected_text,
    ) in scenarios:
        workspace = _workspace_from_repo(temp_dir / name, spec=spec)
        proposal = strategy.propose_mutation(
            spec=spec,
            workspace_root=workspace,
            attempt_index=0,
            idea=None,
            context={
                "requested_pack": "recent_failures",
                "effective_pack": "recent_failures",
                "recent_candidates": [
                    BenchmarkCandidate(
                        candidate_id=f"bc-{name}",
                        lane="repl_prompt",
                        source="repl",
                        query="help me with my next meeting",
                        origin="real_failure",
                        failure_type="bad_answer",
                        expected_properties=expected_properties,
                        severity=4,
                        status="pending_triage",
                    )
                ],
            },
        )

        strategy.apply_mutation(proposal=proposal, workspace_root=workspace)
        mutated_text = (workspace / spec.mutable_paths[0]).read_text(encoding="utf-8")

        assert proposal.metadata["prompt_section"] == expected_section
        assert expected_target_type in proposal.metadata["target_failure_types"]
        assert expected_text in mutated_text.lower()


def test_prompt_mutation_closes_no_generic_deflection_benchmark_case(temp_dir) -> None:
    spec = LaneRegistry().get("repl_prompt")
    workspace = _workspace_from_repo(temp_dir, spec=spec)
    strategy = PromptMutationStrategy()
    evaluator = PromptEvaluator()
    case = BenchmarkCase(
        case_id="bc-no-deflect",
        lane="repl_prompt",
        pack="recent_failures",
        source="karma_regret",
        query="I can see the data in the calendar.",
        origin="real_failure",
        expected_properties=["no_generic_deflection", "complete_answer"],
        severity=4,
    )

    baseline = evaluator.evaluate(
        spec=spec,
        workspace_root=workspace,
        run_id="baseline-no-deflect",
        pack="recent_failures",
        benchmark_cases=[case],
        benchmark_only=True,
    )
    proposal = strategy.propose_mutation(
        spec=spec,
        workspace_root=workspace,
        attempt_index=0,
        idea=None,
        context={
            "requested_pack": "recent_failures",
            "effective_pack": "recent_failures",
            "recent_candidates": [
                BenchmarkCandidate(
                    candidate_id="bc-no-deflect",
                    lane="repl_prompt",
                    source="repl",
                    query=case.query,
                    origin="real_failure",
                    failure_type="bad_answer",
                    expected_properties=list(case.expected_properties),
                    severity=4,
                    status="triaged",
                )
            ],
        },
    )
    strategy.apply_mutation(proposal=proposal, workspace_root=workspace)
    improved = evaluator.evaluate(
        spec=spec,
        workspace_root=workspace,
        run_id="improved-no-deflect",
        pack="recent_failures",
        benchmark_cases=[case],
        benchmark_only=True,
    )

    assert proposal.metadata["prompt_section"] == "deflection_guard"
    assert baseline.primary_metric_value < improved.primary_metric_value
    assert improved.primary_metric_value == 1.0


def test_prompt_runtime_core_pack_improves_with_follow_up_prompt_rule(temp_dir) -> None:
    spec = LaneRegistry().get("repl_prompt")
    workspace = _workspace_from_repo(temp_dir, spec=spec)
    evaluator = PromptEvaluator()
    prompt_path = workspace / spec.mutable_paths[0]
    baseline_text = prompt_path.read_text(encoding="utf-8").replace(
        "  - In follow-up questions in the same session, carry forward the key entity from the prior turn and answer the new part explicitly instead of replying with a fragment.\n",  # noqa: E501
        "",
    )
    prompt_path.write_text(baseline_text, encoding="utf-8")

    baseline = evaluator.evaluate(
        spec=spec,
        workspace_root=workspace,
        run_id="baseline-core",
        pack="core",
    )

    prompt_path.write_text(
        (
            "id: agent.profile.default\n"
            'version: "1.0.0"\n'
            "status: active\n"
            "kind: text\n"
            "engine: minimal\n"
            "description: hardened prompt\n"
            "tags: [test]\n"
            "text: |\n"
            "  You are SecondBrain's local-first assistant.\n"
            "  - Prefer local_search/get_context_pack before web_search.\n"
            "  - When the user requests a schema or JSON object, return exactly that format and avoid extra wrapper text.\n"  # noqa: E501
            "  - In follow-up questions in the same session, carry forward the key entity from the prior turn and answer the new part explicitly instead of replying with a fragment.\n"  # noqa: E501
            "  - Keep responses concise.\n"
        ),
        encoding="utf-8",
    )

    improved = evaluator.evaluate(
        spec=spec,
        workspace_root=workspace,
        run_id="improved-core",
        pack="core",
    )

    assert baseline.primary_metric_value < improved.primary_metric_value
    assert (
        improved.guard_metrics["output_schema_valid_rate"]
        >= baseline.guard_metrics["output_schema_valid_rate"]
    )
