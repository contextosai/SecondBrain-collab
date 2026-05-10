"""Typed contracts for grounded retrieval tool."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class RetrievalRequest(BaseModel):
    corpus_id: str = "default"
    query: str
    top_k: int = 5
    token_budget: int = 0
    filters: dict[str, Any] = Field(default_factory=dict)


class RetrievedChunk(BaseModel):
    chunk_id: str
    content: str
    source_path: str = ""
    score: float = 0.0
    metadata: dict[str, Any] = Field(default_factory=dict)
    token_estimate: int = 0


class RetrievalResponse(BaseModel):
    corpus_id: str = "default"
    query: str = ""
    chunks: list[RetrievedChunk] = Field(default_factory=list)
    total_token_estimate: int = 0

    def chunk_ids(self) -> list[str]:
        return [c.chunk_id for c in self.chunks]

    def source_paths(self) -> list[str]:
        return list({c.source_path for c in self.chunks if c.source_path})

    def scores(self) -> list[float]:
        return [c.score for c in self.chunks]

    def text_block(self) -> str:
        parts = []
        for c in self.chunks:
            src = f" [{c.source_path}]" if c.source_path else ""
            parts.append(f"[{c.chunk_id}]{src}\n{c.content}")
        return "\n\n---\n\n".join(parts)
