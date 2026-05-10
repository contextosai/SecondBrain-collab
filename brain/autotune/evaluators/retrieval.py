"""Deterministic retrieval evaluator for bounded autotune lanes."""

from __future__ import annotations

import math
import tempfile
import time
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from brain.autotune.evaluators.base import BaseEvaluator
from brain.autotune.schemas import BenchmarkCase, EvaluationCaseDetail, EvaluationResult, LaneSpec
from brain.ingest.chunker import Chunk
from brain.retrieve import HybridRetriever
from brain.retrieve.profile import load_retrieval_profile
from brain.state import VectorStore


class RetrievalFixtureCase(BaseModel):
    id: str
    query: str
    relevant: dict[str, int] = Field(default_factory=dict)


class RetrievalFixture(BaseModel):
    name: str
    metric: str = "ndcg_at_5"
    top_k: int = 5
    cases: list[RetrievalFixtureCase] = Field(default_factory=list)


class RetrievalEvaluator(BaseEvaluator):
    """Evaluate retrieval quality over a fixed local corpus."""

    fixture_filename = "vault_retrieval.yaml"
    corpus_dirname = "vault_retrieval_corpus"

    def evaluate(
        self,
        *,
        spec: LaneSpec,
        workspace_root: Path,
        run_id: str,
        pack: str = "core",
        benchmark_cases: list[BenchmarkCase] | None = None,
    ) -> EvaluationResult:
        fixture = self._load_fixture(
            workspace_root, pack=pack, benchmark_cases=benchmark_cases or []
        )
        corpus_dir = workspace_root / "brain" / "autotune" / "fixtures" / self.corpus_dirname
        profile = load_retrieval_profile(
            workspace_root / "brain" / "retrieve" / "profile.yaml",
            default_top_k=5,
            default_vector_weight=0.7,
        )

        with tempfile.TemporaryDirectory(
            prefix=f"sb-autotune-retrieval-{run_id}-", dir="/tmp"
        ) as temp_dir:
            vector_store = VectorStore(persist_dir=Path(temp_dir) / "vector")
            vector_store.clear_all()
            vector_store.add_chunks(self._build_chunks(corpus_dir))

            retriever = HybridRetriever(
                vector_store,
                corpus_dir,
                default_top_k=profile.top_k,
                default_vector_weight=profile.vector_weight,
            )

            details: list[EvaluationCaseDetail] = []
            scores: list[float] = []
            latencies_ms: list[float] = []
            errors = 0

            for case in fixture.cases:
                started = time.perf_counter()
                try:
                    results = retriever.search(case.query)
                    latency_ms = (time.perf_counter() - started) * 1000.0
                    top_results = [Path(row.source_path).name for row in results[: fixture.top_k]]
                    score = _ndcg_at_k(results=top_results, relevant=case.relevant, k=fixture.top_k)
                    details.append(
                        EvaluationCaseDetail(
                            case_id=case.id,
                            query=case.query,
                            score=score,
                            latency_ms=latency_ms,
                            top_results=top_results,
                            relevant_hits=[
                                name for name in case.relevant if name in set(top_results)
                            ],
                        )
                    )
                    scores.append(score)
                    latencies_ms.append(latency_ms)
                except Exception as exc:  # noqa: BLE001
                    errors += 1
                    latency_ms = (time.perf_counter() - started) * 1000.0
                    latencies_ms.append(latency_ms)
                    details.append(
                        EvaluationCaseDetail(
                            case_id=case.id,
                            query=case.query,
                            latency_ms=latency_ms,
                            error=str(exc),
                        )
                    )
            primary = sum(scores) / len(fixture.cases) if fixture.cases else 0.0
            return EvaluationResult(
                primary_metric_name=fixture.metric,
                primary_metric_value=round(primary, 6),
                guard_metrics={
                    "p95_latency_ms": round(_percentile(latencies_ms, 95.0), 3),
                    "error_rate": round(errors / max(len(fixture.cases), 1), 6),
                },
                metadata={
                    "cases": len(fixture.cases),
                    "pack": pack,
                    "retrieval_profile": profile.model_dump(mode="json"),
                    "case_details": [detail.model_dump(mode="json") for detail in details],
                },
                case_details=details,
            )

    def _load_fixture(
        self,
        workspace_root: Path,
        *,
        pack: str,
        benchmark_cases: list[BenchmarkCase],
    ) -> RetrievalFixture:
        fixture_path = (
            workspace_root / "brain" / "autotune" / "fixtures" / f"vault_retrieval.{pack}.yaml"
        )
        if not fixture_path.exists():
            fixture_path = (
                workspace_root / "brain" / "autotune" / "fixtures" / self.fixture_filename
            )
        payload = yaml.safe_load(fixture_path.read_text(encoding="utf-8")) or {}
        fixture = RetrievalFixture.model_validate(payload)
        extra_cases = [
            RetrievalFixtureCase(
                id=case.case_id,
                query=case.query,
                relevant={item: 1 for item in case.expected_refs},
            )
            for case in benchmark_cases
        ]
        return fixture.model_copy(update={"cases": fixture.cases + extra_cases})

    @staticmethod
    def _build_chunks(corpus_dir: Path) -> list[Chunk]:
        chunks: list[Chunk] = []
        for index, path in enumerate(sorted(corpus_dir.glob("*.md"))):
            chunks.append(
                Chunk(
                    content=path.read_text(encoding="utf-8"),
                    source_path=path,
                    chunk_index=index,
                    doc_title=path.stem,
                )
            )
        return chunks


def _dcg(values: list[int]) -> float:
    total = 0.0
    for rank, value in enumerate(values, start=1):
        total += (2**value - 1) / math.log2(rank + 1)
    return total


def _ndcg_at_k(*, results: list[str], relevant: dict[str, int], k: int) -> float:
    observed = [int(relevant.get(item, 0)) for item in results[:k]]
    ideal = sorted((int(score) for score in relevant.values()), reverse=True)[:k]
    if not ideal:
        return 0.0
    denom = _dcg(ideal)
    if denom <= 0:
        return 0.0
    return min(_dcg(observed) / denom, 1.0)


def _percentile(values: list[float], percentile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil((percentile / 100.0) * len(ordered)) - 1))
    return ordered[index]
