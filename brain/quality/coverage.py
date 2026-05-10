"""Coverage matrix for the quality control plane."""

from __future__ import annotations

from .models import QualityCoverageRow


QUALITY_COVERAGE_MATRIX: tuple[QualityCoverageRow, ...] = (
    QualityCoverageRow(
        surface="chat",
        route_or_lane="repl_prompt",
        source_of_truth="runtime decision traces + prompt judge events + improvement runs",
        deterministic_checks=["improvement synthetic guards"],
        judge_checks=[
            "response_relevance",
            "response_completeness",
            "response_clarity",
            "response_faithfulness",
            "conversation_quality_session",
        ],
        scenario_checks=["conversation session improvement replay"],
        release_gate_inputs=["trace health", "judge aggregates", "improvement guard regressions"],
    ),
    QualityCoverageRow(
        surface="retrieval",
        route_or_lane="vault_retrieval",
        source_of_truth="runtime traces + grounded trajectories + autotune retrieval lane",
        deterministic_checks=[
            "golden SQL/artifact checks where retrieval feeds structured answers"
        ],
        judge_checks=[
            "retrieval_quality",
            "response_relevance",
            "response_completeness",
            "response_clarity",
            "response_faithfulness",
        ],
        scenario_checks=["grounded reasoning task families", "autotune benchmark packs"],
        release_gate_inputs=["trace health", "grounded suite status", "retrieval judge aggregates"],
    ),
    QualityCoverageRow(
        surface="memory_retrieval",
        route_or_lane="memory_retrieval",
        source_of_truth="memory benchmark eval runs + memory_retrieval autotune lane",
        deterministic_checks=["synthetic memory benchmark fixtures"],
        judge_checks=["optional memory benchmark LLM-as-a-judge"],
        scenario_checks=["LoCoMo, LongMemEval, and BEAM-shaped memory benchmark cases"],
        release_gate_inputs=["memory benchmark suite status", "latency and cost guards"],
    ),
    QualityCoverageRow(
        surface="data",
        route_or_lane="sql_data_agent",
        source_of_truth="eval_runs + runtime traces",
        deterministic_checks=["golden SQL and artifact eval harness"],
        judge_checks=[
            "response_relevance",
            "response_completeness",
            "response_clarity",
            "response_faithfulness",
        ],
        scenario_checks=["workflow or artifact regression replays"],
        release_gate_inputs=["trace health", "golden eval suite status"],
    ),
    QualityCoverageRow(
        surface="autotune",
        route_or_lane="autotune",
        source_of_truth="autotune_runs + benchmark packs + confirmation results",
        deterministic_checks=["confirmation results", "benchmark pack regression checks"],
        judge_checks=["autotune judge summaries"],
        scenario_checks=["autotune packs", "self-improvement regression candidates"],
        release_gate_inputs=["trace health", "autotune pack health", "confirmation regressions"],
    ),
)


def coverage_rows() -> list[QualityCoverageRow]:
    rows: list[QualityCoverageRow] = []
    for row in QUALITY_COVERAGE_MATRIX:
        row_copy = row.model_copy(deep=True)
        row_copy.coverage_gap = not (row_copy.deterministic_checks or row_copy.scenario_checks)
        rows.append(row_copy)
    return rows
