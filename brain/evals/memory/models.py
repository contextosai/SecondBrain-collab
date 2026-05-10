"""Contracts for memory benchmark runs."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field


MemorySuite = Literal["synthetic", "locomo", "longmemeval", "beam"]
JudgePolicy = Literal["deterministic", "provider"]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class MemoryConversationTurn(BaseModel):
    turn_id: str
    role: str = "user"
    content: str
    session_id: str = ""
    ts: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    def as_history_line(self) -> str:
        speaker = self.role.strip() or "user"
        if not self.ts:
            return f"{speaker}: {self.content}".strip()
        normalized_ts = _normalize_timestamp(self.ts)
        return f"{speaker} [time: {normalized_ts}]: {self.content}".strip()


class MemoryBenchmarkCase(BaseModel):
    case_id: str
    suite: MemorySuite = "synthetic"
    conversation_id: str = ""
    question: str
    expected_answer: str = ""
    expected_answers: list[str] = Field(default_factory=list)
    ability_type: str = "information_extraction"
    task_type: str = "qa"
    conversation_turns: list[MemoryConversationTurn] = Field(default_factory=list)
    gold_support_ids: list[str] = Field(default_factory=list)
    gold_nuggets: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)

    def answers(self) -> list[str]:
        values = list(self.expected_answers)
        if self.expected_answer:
            values.insert(0, self.expected_answer)
        return [value for value in dict.fromkeys(v.strip() for v in values) if value]

    def history_text(self) -> str:
        return "\n".join(turn.as_history_line() for turn in self.conversation_turns)


def _normalize_timestamp(value: str) -> str:
    return re.sub(r"\s+", " ", value.replace(",", " ")).strip()


class MemoryBenchmarkMetrics(BaseModel):
    cutoff: int = 0
    exact_match: float = 0.0
    f1: float = 0.0
    b1: float = 0.0
    j: float = 0.0
    beam_score: float = 0.0
    precision_at_k: float = 0.0
    recall_at_k: float = 0.0
    f1_at_k: float = 0.0
    mrr: float = 0.0
    ndcg_at_k: float = 0.0
    source_hit_rate: float = 0.0
    retrieval_jaccard: float = 0.0
    full_history_tokens: int = 0
    memory_context_tokens: int = 0
    token_savings: int = 0
    compression_ratio: float = 0.0
    e2e_latency_ms: float = 0.0
    ingest_latency_ms: float = 0.0
    retrieval_latency_ms: float = 0.0
    answer_latency_ms: float = 0.0
    judge_latency_ms: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    full_context_cost_usd: float = 0.0
    memory_turn_cost_usd: float = 0.0
    memory_build_cost_usd: float = 0.0
    break_even_turn: float | None = None
    break_even_status: str = "free"


class MemoryBenchmarkCaseResult(BaseModel):
    case_id: str
    suite: MemorySuite
    ability_type: str
    task_type: str
    question: str
    expected_answers: list[str] = Field(default_factory=list)
    actual_answer: str = ""
    retrieved_ids: list[str] = Field(default_factory=list)
    retrieved_text: str = ""
    metrics: MemoryBenchmarkMetrics = Field(default_factory=MemoryBenchmarkMetrics)
    retrieval_by_k: dict[str, MemoryBenchmarkMetrics] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)


class MemoryBenchmarkRun(BaseModel):
    run_id: str
    suite: str
    status: str = "completed"
    started_at: str = Field(default_factory=utc_now)
    finished_at: str | None = None
    judge_policy: JudgePolicy = "deterministic"
    top_k_cutoffs: list[int] = Field(default_factory=lambda: [10])
    total: int = 0
    passed: int = 0
    failed: int = 0
    metrics: dict[str, Any] = Field(default_factory=dict)
    cases: list[MemoryBenchmarkCaseResult] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class MemoryDatasetAdapter:
    """Base class for public and synthetic memory benchmark adapters."""

    suite: MemorySuite = "synthetic"

    def load(self, path: str, *, max_cases: int | None = None) -> list[MemoryBenchmarkCase]:
        raise NotImplementedError
