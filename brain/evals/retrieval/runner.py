"""Retrieval eval harness — recall@k, nDCG@k, MRR over JSONL goldens."""

from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable


@dataclass
class GoldenCase:
    query: str
    relevant_chunk_ids: list[str] = field(default_factory=list)
    relevant_substrings: list[str] = field(default_factory=list)
    case_id: str = ""

    def matches(self, *, chunk_id: str, content: str) -> bool:
        if self.relevant_chunk_ids and chunk_id in self.relevant_chunk_ids:
            return True
        if self.relevant_substrings:
            lc = content.lower()
            for needle in self.relevant_substrings:
                if needle.strip().lower() in lc:
                    return True
        return False


@dataclass
class _CaseResult:
    case_id: str
    query: str
    n_relevant: int
    recall_at_5: float
    recall_at_10: float
    precision_at_5: float
    precision_at_10: float
    ndcg_at_10: float
    mrr: float
    latency_ms: float


@dataclass
class RetrievalEvalResult:
    cases: list[_CaseResult]
    provider_label: str = ""

    @property
    def n_cases(self) -> int:
        return len(self.cases)

    def _avg(self, attr: str) -> float:
        if not self.cases:
            return 0.0
        return sum(getattr(c, attr) for c in self.cases) / len(self.cases)

    def to_summary(self) -> dict[str, float | int | str]:
        latencies = sorted(c.latency_ms for c in self.cases)

        def pct(p: float) -> float:
            if not latencies:
                return 0.0
            k = min(len(latencies) - 1, int(round((p / 100.0) * (len(latencies) - 1))))
            return latencies[k]

        return {
            "provider": self.provider_label,
            "n_cases": self.n_cases,
            "recall@5": round(self._avg("recall_at_5"), 4),
            "recall@10": round(self._avg("recall_at_10"), 4),
            "precision@5": round(self._avg("precision_at_5"), 4),
            "precision@10": round(self._avg("precision_at_10"), 4),
            "ndcg@10": round(self._avg("ndcg_at_10"), 4),
            "mrr": round(self._avg("mrr"), 4),
            "latency_ms_avg": round(self._avg("latency_ms"), 1),
            "latency_ms_p50": round(pct(50), 1),
            "latency_ms_p95": round(pct(95), 1),
        }

    def to_memory_api_scorecard(self) -> dict[str, float | int | str]:
        """Memory API v1 scorecard — the public quality numbers.

        Pairs retrieval quality (recall, precision, nDCG, MRR) with the
        latency profile that callers depend on. Memory API adoption decisions
        rest on these published numbers, so the names are stable.
        """
        s = self.to_summary()
        return {
            "provider": s["provider"],
            "n_cases": s["n_cases"],
            "citation_recall@10": s["recall@10"],
            "citation_precision@10": s["precision@10"],
            "ndcg@10": s["ndcg@10"],
            "mrr": s["mrr"],
            "p50_ms": s["latency_ms_p50"],
            "p95_ms": s["latency_ms_p95"],
        }


def _load_jsonl(path: Path) -> list[GoldenCase]:
    cases: list[GoldenCase] = []
    if not path.exists():
        return cases
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines()):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        obj = json.loads(line)
        cases.append(
            GoldenCase(
                query=str(obj["query"]),
                relevant_chunk_ids=list(obj.get("relevant_chunk_ids") or []),
                relevant_substrings=list(obj.get("relevant_substrings") or []),
                case_id=str(obj.get("id") or f"{path.stem}#{i}"),
            )
        )
    return cases


def _ndcg_at_k(relevances: list[int], k: int) -> float:
    """Binary-relevance nDCG@k (gain ∈ {0, 1})."""
    if not relevances:
        return 0.0
    rels = relevances[:k]
    dcg = sum(rel / math.log2(idx + 2) for idx, rel in enumerate(rels))
    ideal = sum(1.0 / math.log2(idx + 2) for idx in range(min(sum(relevances), k)))
    return dcg / ideal if ideal > 0 else 0.0


def _mrr(relevances: list[int]) -> float:
    for idx, rel in enumerate(relevances):
        if rel:
            return 1.0 / (idx + 1)
    return 0.0


SearchFn = Callable[[str, int], list[dict]]
"""Signature: ``(query, top_k) -> [{id, content, ...}, ...]``."""


class RetrievalEvalRunner:
    """Run a list of goldens against a search function.

    The search function abstracts whether you're benchmarking the document
    VectorStore, the MemorySemanticIndex, the full HybridRetriever, or any
    custom pipeline — the harness only needs query → ranked list of
    ``{id, content}`` dicts.
    """

    def __init__(self, search_fn: SearchFn, *, top_k: int = 10) -> None:
        self.search_fn = search_fn
        self.top_k = top_k

    @classmethod
    def from_jsonl(
        cls, search_fn: SearchFn, path: Path | str, *, top_k: int = 10
    ) -> tuple["RetrievalEvalRunner", list[GoldenCase]]:
        runner = cls(search_fn, top_k=top_k)
        cases = _load_jsonl(Path(path))
        return runner, cases

    def evaluate(
        self,
        cases: Iterable[GoldenCase],
        *,
        provider_label: str = "",
    ) -> RetrievalEvalResult:
        per_case: list[_CaseResult] = []
        for case in cases:
            t0 = time.monotonic()
            try:
                results = self.search_fn(case.query, self.top_k)
            except Exception:
                results = []
            latency = (time.monotonic() - t0) * 1000.0

            relevances: list[int] = []
            for r in results[: self.top_k]:
                rid = str(r.get("id") or r.get("chunk_id") or "")
                content = str(r.get("content") or r.get("document") or "")
                relevances.append(1 if case.matches(chunk_id=rid, content=content) else 0)

            # Recall denominator: when chunk_ids are provided, use that
            # count; otherwise treat substring goldens as presence-only
            # (denom=1, any hit = full recall).
            denom = max(1, len(case.relevant_chunk_ids))
            recall_at_5 = min(1.0, sum(relevances[:5]) / denom)
            recall_at_10 = min(1.0, sum(relevances[:10]) / denom)

            # Precision: of the k results returned, what fraction are relevant.
            # When fewer than k results come back, divide by the actual count
            # (not k) so we don't penalize a fully-precise short result list.
            n5 = max(1, min(5, len(relevances)))
            n10 = max(1, min(10, len(relevances)))
            precision_at_5 = sum(relevances[:5]) / n5
            precision_at_10 = sum(relevances[:10]) / n10

            per_case.append(
                _CaseResult(
                    case_id=case.case_id,
                    query=case.query,
                    n_relevant=sum(relevances),
                    recall_at_5=recall_at_5,
                    recall_at_10=recall_at_10,
                    precision_at_5=precision_at_5,
                    precision_at_10=precision_at_10,
                    ndcg_at_10=_ndcg_at_k(relevances, 10),
                    mrr=_mrr(relevances),
                    latency_ms=latency,
                )
            )
        return RetrievalEvalResult(cases=per_case, provider_label=provider_label)
