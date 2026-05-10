"""Memory retrieval evaluator for autotune lanes."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from brain.autotune.evaluators.base import BaseEvaluator
from brain.autotune.schemas import BenchmarkCase, EvaluationCaseDetail, EvaluationResult, LaneSpec
from brain.evals.memory import MemoryBenchmarkRunner, load_cases
from brain.evals.memory.models import MemoryBenchmarkCase, MemoryConversationTurn


class MemoryRetrievalEvaluator(BaseEvaluator):
    """Evaluate memory retrieval with offline synthetic/public-shape fixtures."""

    fixture_stem = "memory_retrieval"

    def evaluate(
        self,
        *,
        spec: LaneSpec,
        workspace_root: Path,
        run_id: str,
        pack: str = "core",
        benchmark_cases: list[BenchmarkCase] | None = None,
    ) -> EvaluationResult:
        fixture = self._fixture_path(workspace_root, pack)
        cases = load_cases("synthetic", fixture)
        cases.extend(self._from_benchmark_cases(benchmark_cases or []))
        expected_supports = {
            case.case_id: {_safe_benchmark_id(item) for item in case.gold_support_ids}
            for case in cases
        }
        run = MemoryBenchmarkRunner(
            cases=cases,
            suite="synthetic",
            top_k_cutoffs=[10],
            judge_policy="deterministic",
            cost_model="gpt-4.1-mini",
            token_budget=10000,
        ).run()
        retrieval = run.metrics.get("retrieval_by_k", {}).get("10", {})
        primary = float(retrieval.get("f1_at_k", 0.0) or 0.0)
        details = [
            EvaluationCaseDetail(
                case_id=result.case_id,
                query=result.question,
                score=result.metrics.f1_at_k,
                latency_ms=result.metrics.e2e_latency_ms,
                top_results=result.retrieved_ids[:10],
                relevant_hits=[
                    item
                    for item in result.retrieved_ids[:10]
                    if item in expected_supports.get(result.case_id, set())
                ],
                output_text=result.actual_answer,
                metadata={
                    "benchmark_style": _benchmark_style(result.metadata),
                    "ability_type": result.ability_type,
                    "j": result.metrics.j,
                    "retrieval_jaccard": result.metrics.retrieval_jaccard,
                    "compression_ratio": result.metrics.compression_ratio,
                    "cost_usd": result.metrics.cost_usd,
                    "token_savings": result.metrics.token_savings,
                },
            )
            for result in run.cases
        ]
        efficiency = run.metrics.get("efficiency", {})
        cost_usd = float(efficiency.get("cost_usd", 0.0) or 0.0)
        full_context_cost = float(efficiency.get("full_context_cost_usd", 0.0) or 0.0)
        memory_turn_cost = float(efficiency.get("memory_turn_cost_usd", 0.0) or 0.0)
        return EvaluationResult(
            primary_metric_name="f1_at_10",
            primary_metric_value=round(primary, 6),
            guard_metrics={
                "p95_latency_ms": float(run.metrics.get("p95_latency_ms", 0.0) or 0.0),
                "error_rate": round(run.failed / max(run.total, 1), 6),
                "e2e_latency_ms": float(efficiency.get("e2e_latency_ms", 0.0) or 0.0),
                "retrieval_latency_ms": float(efficiency.get("retrieval_latency_ms", 0.0) or 0.0),
                "compression_ratio": float(efficiency.get("compression_ratio", 0.0) or 0.0),
                "token_savings": float(efficiency.get("token_savings", 0.0) or 0.0),
                "cost_usd": cost_usd,
                "full_context_cost_usd": full_context_cost,
                "memory_turn_cost_usd": memory_turn_cost,
                "cost_savings_usd": round(full_context_cost - memory_turn_cost, 8),
                "throughput_cases_per_sec": float(
                    run.metrics.get("throughput_cases_per_sec", 0.0) or 0.0
                ),
                "throughput_tokens_per_sec": float(
                    run.metrics.get("throughput_tokens_per_sec", 0.0) or 0.0
                ),
            },
            metadata={
                "cases": run.total,
                "pack": pack,
                "fixture": str(fixture),
                "benchmark_style_counts": _style_counts(cases),
                "memory_benchmark": run.metrics,
            },
            case_details=details,
        )

    def _fixture_path(self, workspace_root: Path, pack: str) -> Path:
        fixture_dir = workspace_root / "brain" / "autotune" / "fixtures"
        path = fixture_dir / f"{self.fixture_stem}.{pack}.json"
        if path.exists():
            return path
        if pack == "smoke":
            smoke = fixture_dir / f"{self.fixture_stem}.smoke.json"
            if smoke.exists():
                return smoke
        raise FileNotFoundError(f"Memory retrieval fixture not found for pack: {pack}")

    @staticmethod
    def _from_benchmark_cases(cases: list[BenchmarkCase]) -> list[MemoryBenchmarkCase]:
        out: list[MemoryBenchmarkCase] = []
        for case in cases:
            answer = case.expected_outputs[0] if case.expected_outputs else ""
            turn_id = case.expected_refs[0] if case.expected_refs else f"{case.case_id}_turn"
            out.append(
                MemoryBenchmarkCase(
                    case_id=case.case_id,
                    suite="synthetic",
                    conversation_id=case.case_id,
                    question=case.query,
                    expected_answer=answer,
                    ability_type="derived",
                    conversation_turns=[
                        MemoryConversationTurn(
                            turn_id=turn_id,
                            role="user",
                            content=f"{case.query} {answer}".strip(),
                        )
                    ],
                    gold_support_ids=[turn_id],
                    gold_nuggets=[answer] if answer else [],
                    metadata={"source": case.source, "origin": case.origin},
                )
            )
        return out


def _safe_benchmark_id(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_:-]+", "_", str(value).strip())
    return f"bench_{cleaned}" if not cleaned.startswith("bench_") else cleaned


def _benchmark_style(metadata: dict[str, Any]) -> str:
    value = (
        metadata.get("benchmark_style")
        or metadata.get("style")
        or metadata.get("source_suite")
        or metadata.get("scale_bucket")
        or "synthetic"
    )
    return str(value).strip().lower() or "synthetic"


def _style_counts(cases: list[MemoryBenchmarkCase]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for case in cases:
        style = _benchmark_style(case.metadata)
        counts[style] = counts.get(style, 0) + 1
    return dict(sorted(counts.items()))
