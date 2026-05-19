"""Retrieval-backed quality replay adapter."""

from __future__ import annotations

import sqlite3
from typing import Any

from brain.db.topology import StateDatabase, resolve_db_path
from brain.evals.retrieval.runner import GoldenCase, RetrievalEvalRunner
from brain.memory import MemoryStore

from .replay_benchmark_cases import benchmark_case_for_replay
from .replay_core import ReplayExecutionRequest, ReplayExecutionResult, not_runnable


class RetrievalReplayAdapter:
    """Replay retrieval-backed expected references through local memory FTS."""

    name = "retrieval_replay"

    def supports(self, request: ReplayExecutionRequest) -> bool:
        candidate = benchmark_case_for_replay(
            request.replay_case,
            work_db_path=request.work_db_path,
            pack="recent_failures",
        )
        return candidate is not None and bool(candidate.expected_refs)

    def execute(self, request: ReplayExecutionRequest) -> ReplayExecutionResult:
        replay_case = request.replay_case
        candidate = benchmark_case_for_replay(
            replay_case,
            work_db_path=request.work_db_path,
            pack="recent_failures",
        )
        if candidate is None or not candidate.expected_refs:
            return not_runnable(
                replay_case,
                adapter=self.name,
                reason="retrieval replay requires expected_refs",
            )
        memory_db_path = resolve_db_path(request.work_db_path, StateDatabase.MEMORY)
        if not memory_db_path.exists():
            return not_runnable(
                replay_case,
                adapter=self.name,
                reason=f"memory database not found: {memory_db_path}",
                expected={"expected_refs": list(candidate.expected_refs)},
            )
        store = MemoryStore(memory_db_path)

        def search_fn(query: str, top_k: int) -> list[dict[str, Any]]:
            rows: list[dict[str, Any]] = []
            try:
                for item in store.source_evidence_search_fts(query, top_k=top_k):
                    rows.append(
                        {
                            "id": item.evidence_id,
                            "content": item.content,
                            "source_ref": item.source_ref,
                            "anchor": item.anchor,
                            "score": item.score,
                        }
                    )
            except (
                sqlite3.OperationalError
            ):  # silent-ok: fail-soft, surface via metric/log elsewhere
                rows = []
            remaining = max(0, top_k - len(rows))
            if remaining:
                try:
                    for item in store.ltm_search_fts(query, top_k=remaining):
                        rows.append(
                            {
                                "id": item.memory_id,
                                "content": item.content,
                                "source": item.source,
                                "score": item.score,
                            }
                        )
                except (
                    sqlite3.OperationalError
                ):  # silent-ok: fail-soft, surface via metric/log elsewhere
                    pass
            return rows[:top_k]

        golden = GoldenCase(
            query=candidate.query,
            relevant_chunk_ids=list(candidate.expected_refs),
            case_id=replay_case.case_id,
        )
        evaluation = RetrievalEvalRunner(search_fn, top_k=10).evaluate(
            [golden],
            provider_label="memory_fts",
        )
        case_result = evaluation.cases[0] if evaluation.cases else None
        score = float(case_result.recall_at_10 if case_result else 0.0)
        passed = score >= 1.0
        actual_refs = [row.get("id") for row in search_fn(candidate.query, 10) if row.get("id")]
        return ReplayExecutionResult(
            case_id=replay_case.case_id,
            adapter=self.name,
            status="passed" if passed else "failed",
            passed=passed,
            runnable=True,
            score=score,
            reason="retrieval replay passed"
            if passed
            else "retrieval replay did not recover all expected refs",
            expected={
                "query": candidate.query,
                "expected_refs": list(candidate.expected_refs),
            },
            actual={
                "top_refs": actual_refs,
                "scorecard": evaluation.to_summary(),
            },
            metrics={
                "runnable": 1.0,
                "recall@10": score,
                "n_relevant": case_result.n_relevant if case_result else 0,
            },
            metadata={
                "benchmark_case_id": candidate.case_id,
                "benchmark_candidate_id": candidate.source_candidate_id,
                "memory_db_path": str(memory_db_path),
            },
        )
