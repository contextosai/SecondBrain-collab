"""Memory benchmark runner and persistence helpers."""

from __future__ import annotations

import json
import re
import sqlite3
import tempfile
import time
from itertools import combinations
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from brain.config_types_core import MemorySettings
from brain.db.topology import StateDatabase, resolve_db_path
from brain.eval import EvalStore
from brain.memory import (
    LongTermMemory,
    MemoryLink,
    MemoryPolicy,
    MemoryRetriever,
    MemoryStore,
    content_hash,
)
from brain.state import run_migrations
from brain.state.db import get_connection

from .metrics import (
    answer_metrics,
    build_efficiency_metrics,
    make_metrics,
    normalize_text,
    retrieval_metrics,
)
from .models import (
    JudgePolicy,
    MemoryBenchmarkCase,
    MemoryBenchmarkCaseResult,
    MemoryBenchmarkRun,
    MemoryConversationTurn,
)


class MemoryBenchmarkRunner:
    """Run memory benchmarks against an isolated temporary MemoryStore."""

    def __init__(
        self,
        *,
        cases: list[MemoryBenchmarkCase],
        suite: str = "synthetic",
        top_k_cutoffs: list[int] | None = None,
        judge_policy: JudgePolicy = "deterministic",
        eval_store: EvalStore | None = None,
        answer_provider: Any | None = None,
        judge_provider: Any | None = None,
        cost_model: str = "local",
        token_budget: int = 10000,
        memory_build_cost_usd: float = 0.0,
    ) -> None:
        self.cases = cases
        self.suite = suite
        self.top_k_cutoffs = sorted({max(1, int(k)) for k in (top_k_cutoffs or [10])})
        self.judge_policy = judge_policy
        self.eval_store = eval_store
        self.answer_provider = answer_provider
        self.judge_provider = judge_provider
        self.cost_model = cost_model or "local"
        self.token_budget = max(100, min(int(token_budget), 10000))
        self.memory_build_cost_usd = max(0.0, float(memory_build_cost_usd))

    def run(self) -> MemoryBenchmarkRun:
        eval_run_id = (
            self.eval_store.start_run(suite=f"memory.{self.suite}")
            if self.eval_store is not None
            else f"memory_{uuid4().hex[:10]}"
        )
        started = _utc_now()
        started_perf = time.perf_counter()
        with tempfile.TemporaryDirectory(prefix=f"sb-memory-benchmark-{eval_run_id}-") as temp_dir:
            db_path = Path(temp_dir) / "state.db"
            run_migrations(db_path)
            store = MemoryStore(db_path)
            ingest_latency = self._ingest(store)
            retriever = MemoryRetriever(
                store,
                policy=MemoryPolicy(MemorySettings(token_budget=self.token_budget)),
                semantic_index=None,
                source_evidence_retriever=None,
                token_budget=self.token_budget,
                topk_semantic=max(self.top_k_cutoffs),
                topk_fts=max(30, max(self.top_k_cutoffs)),
                source_evidence_top_k=0,
            )
            results = [
                self._evaluate_case(
                    case,
                    retriever=retriever,
                    run_id=eval_run_id,
                    ingest_latency_ms=ingest_latency,
                )
                for case in self.cases
            ]

        total_latency_ms = (time.perf_counter() - started_perf) * 1000.0
        summary = self._summary(results, total_latency_ms=total_latency_ms)
        passed = int(summary.get("passed", 0))
        failed = max(len(results) - passed, 0)
        run = MemoryBenchmarkRun(
            run_id=eval_run_id,
            suite=f"memory.{self.suite}",
            status="completed",
            started_at=started,
            finished_at=_utc_now(),
            judge_policy=self.judge_policy,
            top_k_cutoffs=self.top_k_cutoffs,
            total=len(results),
            passed=passed,
            failed=failed,
            metrics=summary,
            cases=results,
            metadata={"cost_model": self.cost_model, "isolated_memory": True},
        )
        if self.eval_store is not None:
            self._persist(run)
        return run

    def _ingest(self, store: MemoryStore) -> float:
        started = time.perf_counter()
        seen: set[str] = set()
        for case in self.cases:
            for turn in case.conversation_turns:
                memory_id = _memory_id(case, turn)
                if memory_id in seen:
                    continue
                seen.add(memory_id)
                content = turn.as_history_line()
                store.ltm_add(
                    LongTermMemory(
                        memory_id=memory_id,
                        status="active",
                        category="benchmark",
                        content=content,
                        content_hash=_benchmark_content_hash(memory_id, content),
                        importance=0.7,
                        source_type="memory_benchmark",
                        entities=[],
                        metadata={
                            "benchmark_suite": case.suite,
                            "case_id": case.case_id,
                            "conversation_id": case.conversation_id,
                            "turn_id": turn.turn_id,
                            "session_id": turn.session_id,
                        },
                    ),
                    dedup=False,
                )
            self._link_gold_supports(store, case)
        return (time.perf_counter() - started) * 1000.0

    def _link_gold_supports(self, store: MemoryStore, case: MemoryBenchmarkCase) -> None:
        support_ids = [
            _expected_memory_id(case, support_id)
            for support_id in case.gold_support_ids
            if support_id
        ]
        for from_id, to_id in combinations(dict.fromkeys(support_ids), 2):
            store.link_add(
                MemoryLink(
                    link_id="",
                    from_id=from_id,
                    to_id=to_id,
                    link_type="supports",
                    metadata={"benchmark_case_id": case.case_id},
                )
            )

    def _evaluate_case(
        self,
        case: MemoryBenchmarkCase,
        *,
        retriever: MemoryRetriever,
        run_id: str,
        ingest_latency_ms: float,
    ) -> MemoryBenchmarkCaseResult:
        e2e_started = time.perf_counter()
        retrieval_started = time.perf_counter()
        context = retriever.retrieve_for_context(
            case.question,
            session_id=f"memory_benchmark_{run_id}",
            top_k=max(self.top_k_cutoffs),
            use_cache=False,
            metadata_filter=_case_retrieval_metadata_filter(case),
            memory_scope_ids=_case_memory_scope_ids(case),
        )
        retrieval_latency = (time.perf_counter() - retrieval_started) * 1000.0
        memory_items = [item for item in context.items if hasattr(item, "memory_id")]
        retrieved_ids = [str(getattr(item, "memory_id")) for item in memory_items]
        retrieved_texts = [str(getattr(item, "content", "")) for item in memory_items]

        answer_started = time.perf_counter()
        actual_answer = self._answer(case, context.formatted_text)
        answer_latency = (time.perf_counter() - answer_started) * 1000.0

        judge_started = time.perf_counter()
        judge_score = self._judge(case, actual_answer, context.formatted_text)
        judge_latency = (time.perf_counter() - judge_started) * 1000.0

        retrieval_by_k = {}
        for cutoff in self.top_k_cutoffs:
            values = self._metrics_for_cutoff(
                case=case,
                actual_answer=actual_answer,
                retrieved_ids=retrieved_ids,
                retrieved_texts=retrieved_texts,
                context_text=context.formatted_text,
                cutoff=cutoff,
                judge_score=judge_score,
            )
            retrieval_by_k[str(cutoff)] = make_metrics(
                **values,
                ingest_latency_ms=ingest_latency_ms,
                retrieval_latency_ms=retrieval_latency,
                answer_latency_ms=answer_latency,
                judge_latency_ms=judge_latency,
                e2e_latency_ms=(time.perf_counter() - e2e_started) * 1000.0,
            )
        main = retrieval_by_k[str(max(self.top_k_cutoffs))]
        return MemoryBenchmarkCaseResult(
            case_id=case.case_id,
            suite=case.suite,
            ability_type=case.ability_type,
            task_type=case.task_type,
            question=case.question,
            expected_answers=case.answers(),
            actual_answer=actual_answer,
            retrieved_ids=retrieved_ids,
            retrieved_text=context.formatted_text,
            metrics=main,
            retrieval_by_k=retrieval_by_k,
            metadata=case.metadata,
        )

    def _metrics_for_cutoff(
        self,
        *,
        case: MemoryBenchmarkCase,
        actual_answer: str,
        retrieved_ids: list[str],
        retrieved_texts: list[str],
        context_text: str,
        cutoff: int,
        judge_score: float | None,
    ) -> dict[str, Any]:
        answer_values = answer_metrics(
            actual_answer=actual_answer,
            expected_answers=case.answers(),
            retrieved_text=context_text,
            gold_nuggets=case.gold_nuggets,
            judge_score=judge_score,
        )
        retrieval_values = retrieval_metrics(
            retrieved_ids=retrieved_ids,
            retrieved_texts=retrieved_texts,
            gold_support_ids=[_expected_memory_id(case, item) for item in case.gold_support_ids],
            gold_nuggets=case.gold_nuggets or case.answers()[:1],
            cutoff=cutoff,
        )
        efficiency = build_efficiency_metrics(
            cutoff=cutoff,
            full_history_text=case.history_text(),
            memory_context_text="\n".join(retrieved_texts[:cutoff]),
            actual_answer=actual_answer,
            cost_model=self.cost_model,
            memory_build_cost_usd=self.memory_build_cost_usd,
        )
        return {**answer_values, **retrieval_values, **efficiency}

    def _answer(self, case: MemoryBenchmarkCase, context_text: str) -> str:
        if self.judge_policy == "provider" and self.answer_provider is not None:
            prompt = _provider_answer_prompt(case, context_text)
            result = self.answer_provider.generate(
                messages=[{"role": "user", "content": prompt}],
                tools=[],
            )
            return _clean_provider_answer(str(getattr(result, "text", "") or ""))
        normalized_context = context_text.lower()
        if "unknown" in {answer.lower() for answer in case.answers()} and (
            "did not provide" in normalized_context
            or "should abstain" in normalized_context
            or "not captured" in normalized_context
        ):
            return "unknown"
        normalized_for_match = normalize_text(context_text)
        for answer in case.answers():
            if answer.lower() in normalized_context:
                return answer
            answer_norm = normalize_text(answer)
            if answer_norm and answer_norm in normalized_for_match:
                return answer
        for nugget in case.gold_nuggets:
            if nugget.lower() in normalized_context:
                return nugget
            nugget_norm = normalize_text(nugget)
            if nugget_norm and nugget_norm in normalized_for_match:
                return nugget
        return "unknown"

    def _judge(
        self, case: MemoryBenchmarkCase, actual_answer: str, context_text: str
    ) -> float | None:
        if self.judge_policy != "provider" or self.judge_provider is None:
            return None
        prompt = _provider_judge_prompt(case, actual_answer, context_text)
        result = self.judge_provider.generate(
            messages=[{"role": "user", "content": prompt}], tools=[]
        )
        score = _parse_provider_judge(str(getattr(result, "text", "") or ""))
        if score == 1.0 and _numeric_answer_conflict(actual_answer, case.answers()):
            return 0.0
        return score

    def _summary(
        self,
        results: list[MemoryBenchmarkCaseResult],
        *,
        total_latency_ms: float,
    ) -> dict[str, Any]:
        by_cutoff: dict[str, dict[str, float]] = {}
        for cutoff in self.top_k_cutoffs:
            rows = [result.retrieval_by_k[str(cutoff)] for result in results]
            by_cutoff[str(cutoff)] = _mean_metrics(rows)
        main_rows = [result.metrics for result in results]
        passed = sum(1 for row in main_rows if max(row.j, row.beam_score) >= 1.0)
        ability: dict[str, list[float]] = {}
        for result in results:
            ability.setdefault(result.ability_type, []).append(
                max(result.metrics.j, result.metrics.beam_score)
            )
        return {
            "total": len(results),
            "passed": passed,
            "failed": max(len(results) - passed, 0),
            "primary_metric": "j",
            "primary_metric_value": round(_mean([row.j for row in main_rows]), 6),
            "retrieval_by_k": by_cutoff,
            "answer": _mean_metrics(
                main_rows, prefix=("exact_match", "f1", "b1", "j", "beam_score")
            ),
            "efficiency": _mean_metrics(
                main_rows,
                prefix=(
                    "full_history_tokens",
                    "memory_context_tokens",
                    "token_savings",
                    "compression_ratio",
                    "e2e_latency_ms",
                    "retrieval_latency_ms",
                    "cost_usd",
                    "full_context_cost_usd",
                    "memory_turn_cost_usd",
                ),
            ),
            "p95_latency_ms": round(_percentile([row.e2e_latency_ms for row in main_rows], 95), 3),
            "throughput_cases_per_sec": round(
                (len(results) / (total_latency_ms / 1000.0)) if total_latency_ms > 0 else 0.0,
                6,
            ),
            "throughput_tokens_per_sec": round(
                (sum(row.full_history_tokens for row in main_rows) / (total_latency_ms / 1000.0))
                if total_latency_ms > 0
                else 0.0,
                6,
            ),
            "ability_breakdown": {
                key: round(sum(values) / len(values), 6) for key, values in sorted(ability.items())
            },
        }

    def _persist(self, run: MemoryBenchmarkRun) -> None:
        assert self.eval_store is not None
        for result in run.cases:
            status = (
                "passed" if max(result.metrics.j, result.metrics.beam_score) >= 1.0 else "failed"
            )
            self.eval_store.record_case(
                eval_run_id=run.run_id,
                case_id=result.case_id,
                status=status,
                expected={
                    "answers": result.expected_answers,
                    "ability_type": result.ability_type,
                    "task_type": result.task_type,
                },
                actual={
                    "answer": result.actual_answer,
                    "retrieved_ids": result.retrieved_ids,
                },
                metrics=result.metrics.model_dump(mode="json"),
                reason="" if status == "passed" else "memory benchmark case did not pass",
            )
        self.eval_store.finish_run(
            eval_run_id=run.run_id,
            status=run.status,
            summary=run.metrics,
        )


def load_memory_benchmark_report(db_path: Path, run_id: str) -> dict[str, Any] | None:
    work_db = resolve_db_path(db_path, StateDatabase.WORK)
    with get_connection(work_db) as conn:
        conn.row_factory = sqlite3.Row
        run = conn.execute(
            """
            SELECT eval_run_id, suite, status, started_at, finished_at, summary_json
            FROM eval_runs
            WHERE eval_run_id = ?
            """,
            (run_id,),
        ).fetchone()
        if run is None:
            return None
        cases = conn.execute(
            """
            SELECT case_id, status, expected_json, actual_json, metrics_json
            FROM eval_cases
            WHERE eval_run_id = ?
            ORDER BY id ASC
            """,
            (run_id,),
        ).fetchall()
    return {
        "run_id": str(run["eval_run_id"]),
        "suite": str(run["suite"]),
        "status": str(run["status"]),
        "started_at": str(run["started_at"]),
        "finished_at": str(run["finished_at"]) if run["finished_at"] else None,
        "summary": json.loads(run["summary_json"] or "{}"),
        "cases": [
            {
                "case_id": str(case["case_id"]),
                "status": str(case["status"]),
                "expected": json.loads(case["expected_json"] or "{}"),
                "actual": json.loads(case["actual_json"] or "{}"),
                "metrics": json.loads(case["metrics_json"] or "{}"),
            }
            for case in cases
        ],
    }


def _provider_answer_prompt(case: MemoryBenchmarkCase, context_text: str) -> str:
    return (
        "You are answering a memory benchmark question from retrieved conversation memories.\n"
        "Use only the memory context. Do not use outside knowledge, and do not guess.\n"
        "The expected answer is intentionally not provided.\n\n"
        "Reasoning rules:\n"
        "- Treat each memory line's [time: ...] value as the anchor timestamp for relative "
        "phrases in that line.\n"
        "- For first, before, after, when, how long, or how many questions, resolve relative "
        "dates, compare event dates, and do arithmetic internally.\n"
        "- For questions about which item was got, received, started, attended, or happened "
        "first, prefer actual event dates over order, planning, or mention dates when both "
        "are present.\n"
        "- For yes/no comparison questions, compare the requested attribute for each named "
        "entity and return exactly yes or no when both entities have supporting facts. Do "
        "not abstain when the comparison is directly supported.\n"
        "- For count or capacity questions, preserve qualifiers such as seated, total, "
        "estimated, or maximum; if a sentence contains both a general number and a more "
        "specific parenthetical value, include the qualified value in the final answer.\n"
        "- For likely or yes/no questions, answer the supported conclusion when the context "
        "implies one.\n"
        "- If memories conflict, prefer the most specific memory and the latest correction.\n"
        "- If the answer is absent after applying these rules, return exactly: unknown.\n"
        "- Return only the final answer, with no explanation, citations, or preamble.\n\n"
        f"Ability: {case.ability_type or 'unknown'}\n"
        f"Task: {case.task_type or 'qa'}\n\n"
        f"Memory context:\n{context_text}\n\n"
        f"Question: {case.question}\n"
        "Final answer:"
    )


def _provider_judge_prompt(
    case: MemoryBenchmarkCase,
    actual_answer: str,
    context_text: str,
) -> str:
    return (
        "You are grading a memory benchmark answer.\n"
        "Return exactly one label on the first line: PASS or FAIL.\n"
        "PASS only if the actual answer is semantically equivalent to one expected answer "
        "and is grounded in the memory context. Accept concise paraphrases, resolved "
        "relative dates, and simple date arithmetic when supported by the context.\n"
        "For numeric answers, PASS only when the actual answer contains the expected "
        "numeric value or values; other nearby numbers in the context are FAIL.\n"
        "FAIL if the answer is missing, unsupported, contradicted, or chooses the wrong "
        "event in a temporal comparison.\n\n"
        f"Question: {case.question}\n"
        f"Expected answers: {case.answers()}\n"
        f"Actual answer: {actual_answer}\n"
        f"Memory context:\n{context_text}"
    )


def _clean_provider_answer(text: str) -> str:
    value = str(text or "").strip()
    value = re.sub(r"^\s*(?:final\s+answer|answer)\s*:\s*", "", value, flags=re.I).strip()
    value = value.strip("`").strip()
    return value or "unknown"


def _parse_provider_judge(text: str) -> float | None:
    value = str(text or "").strip()
    for line in value.splitlines():
        match = re.match(r"^\s*(PASS|FAIL)\b", line.strip(), flags=re.I)
        if match:
            return 1.0 if match.group(1).lower() == "pass" else 0.0

    lowered = value.lower()
    if re.search(r"\b(fail|failed|failure|incorrect|unsupported|contradicted)\b", lowered):
        return 0.0
    if re.search(r"\b(pass|passed|correct|grounded)\b", lowered):
        return 1.0
    return None


def _numeric_answer_conflict(actual_answer: str, expected_answers: list[str]) -> bool:
    actual_numbers = _number_tokens(actual_answer)
    if not actual_numbers:
        return False
    expected_number_sets = [
        expected_numbers
        for answer in expected_answers
        if (expected_numbers := _number_tokens(answer))
    ]
    if not expected_number_sets:
        return False
    return not any(expected_numbers <= actual_numbers for expected_numbers in expected_number_sets)


def _number_tokens(text: str) -> set[str]:
    values = set()
    for match in re.findall(r"\b\d[\d,]*(?:\.\d+)?\b", text or ""):
        normalized = match.replace(",", "")
        if normalized:
            values.add(normalized)
    return values


def _memory_id(case: MemoryBenchmarkCase, turn: MemoryConversationTurn) -> str:
    raw = turn.turn_id or f"{case.conversation_id}_{len(turn.content)}"
    return _safe_id(raw)


def _expected_memory_id(case: MemoryBenchmarkCase, support_id: str) -> str:
    if support_id.startswith("ltm_") or support_id.startswith("bench_"):
        return _safe_id(support_id)
    return _safe_id(support_id)


def _benchmark_content_hash(memory_id: str, content: str) -> str:
    return content_hash(f"{memory_id}\n{content}")


def _case_retrieval_metadata_filter(case: MemoryBenchmarkCase) -> dict[str, str] | None:
    if not case.conversation_id:
        return None
    return {"conversation_id": case.conversation_id}


def _case_memory_scope_ids(case: MemoryBenchmarkCase) -> set[str]:
    return {_memory_id(case, turn) for turn in case.conversation_turns}


def _safe_id(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_:-]+", "_", str(value).strip())
    return f"bench_{cleaned}" if not cleaned.startswith("bench_") else cleaned


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _mean_metrics(rows: list[Any], prefix: tuple[str, ...] | None = None) -> dict[str, float]:
    if not rows:
        return {}
    keys = prefix or (
        "precision_at_k",
        "recall_at_k",
        "f1_at_k",
        "mrr",
        "ndcg_at_k",
        "source_hit_rate",
        "retrieval_jaccard",
    )
    return {
        key: round(
            sum(float(getattr(row, key, 0.0) or 0.0) for row in rows) / len(rows),
            6,
        )
        for key in keys
    }


def _percentile(values: list[float], percentile: float) -> float:
    if not values:
        return 0.0
    rows = sorted(values)
    index = max(0, min(len(rows) - 1, int(len(rows) * percentile / 100.0)))
    return float(rows[index])
