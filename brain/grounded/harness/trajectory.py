"""Trajectory data model — structured rollout capture for grounded reasoning."""

from __future__ import annotations

import time
import uuid
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class StepKind(str, Enum):
    THINK = "think"
    RETRIEVE = "retrieve"
    OBSERVE = "observe"
    COMPRESS = "compress"
    ANSWER = "answer"
    AGGREGATE = "aggregate"


class RetrievalEvent(BaseModel):
    query: str
    corpus_id: str = "default"
    chunk_ids: list[str] = Field(default_factory=list)
    scores: list[float] = Field(default_factory=list)
    source_paths: list[str] = Field(default_factory=list)
    token_estimate: int = 0


class CompressionEvent(BaseModel):
    original_token_count: int = 0
    compressed_token_count: int = 0
    spans_compressed: int = 0
    summary: str = ""


class TrajectoryStep(BaseModel):
    step_index: int = 0
    kind: StepKind
    content: str = ""
    retrieval: RetrievalEvent | None = None
    compression: CompressionEvent | None = None
    timestamp: float = Field(default_factory=time.time)
    metadata: dict[str, Any] = Field(default_factory=dict)


class Citation(BaseModel):
    chunk_id: str
    source_path: str = ""
    text_span: str = ""
    score: float = 0.0


class JudgeOutput(BaseModel):
    judge_name: str
    score: float = 0.0
    detail: dict[str, Any] = Field(default_factory=dict)


class Trajectory(BaseModel):
    trajectory_id: str = Field(default_factory=lambda: f"traj_{uuid.uuid4().hex[:12]}")
    prompt: str = ""
    corpus_id: str = "default"
    task_family: str = ""
    model_id: str = ""
    provider: str = ""
    strategy_id: str = "default"
    steps: list[TrajectoryStep] = Field(default_factory=list)
    final_answer: str = ""
    citations: list[Citation] = Field(default_factory=list)
    judge_outputs: list[JudgeOutput] = Field(default_factory=list)
    termination_reason: str = ""
    started_at: float = Field(default_factory=time.time)
    finished_at: float = 0.0
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    total_retrieval_tokens: int = 0
    metadata: dict[str, Any] = Field(default_factory=dict)

    def add_step(self, kind: StepKind, content: str = "", **kwargs: Any) -> TrajectoryStep:
        step = TrajectoryStep(
            step_index=len(self.steps),
            kind=kind,
            content=content,
            **kwargs,
        )
        self.steps.append(step)
        return step

    def retrieval_events(self) -> list[RetrievalEvent]:
        return [s.retrieval for s in self.steps if s.retrieval is not None]

    def compression_events(self) -> list[CompressionEvent]:
        return [s.compression for s in self.steps if s.compression is not None]

    def search_count(self) -> int:
        return len(self.retrieval_events())

    def unique_chunk_ids(self) -> set[str]:
        ids: set[str] = set()
        for ev in self.retrieval_events():
            ids.update(ev.chunk_ids)
        return ids

    def finalize(self, answer: str, reason: str = "completed") -> None:
        self.final_answer = answer
        self.termination_reason = reason
        self.finished_at = time.time()
