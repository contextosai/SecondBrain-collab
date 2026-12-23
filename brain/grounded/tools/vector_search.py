"""Vector search tool for grounded reasoning — single retrieval tool contract."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from brain.grounded.retrieval.contracts import (
    RetrievalRequest,
    RetrievalResponse,
    RetrievedChunk,
)

logger = logging.getLogger(__name__)

_CHARS_PER_TOKEN = 4


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // _CHARS_PER_TOKEN)


class GroundedVectorSearch:
    """Deterministic, replayable vector search over a local corpus.

    Wraps the existing VectorStore from brain.state to provide the
    grounded reasoning retrieval contract.
    """

    def __init__(
        self,
        *,
        persist_dir: Path | None = None,
        model_name: str = "all-MiniLM-L6-v2",
        collection_name: str = "secondbrain",
        vector_store: Any = None,
    ):
        self._persist_dir = persist_dir
        self._model_name = model_name
        self._collection_name = collection_name
        self._store: Any = vector_store

    def _get_store(self) -> Any:
        if self._store is None:
            from brain.state import VectorStore

            self._store = VectorStore(
                persist_dir=self._persist_dir,
                model_name=self._model_name,
            )
        return self._store

    def search(self, request: RetrievalRequest) -> RetrievalResponse:
        """Execute a retrieval request and return typed response."""
        store = self._get_store()

        where = dict(request.filters) if request.filters else None
        raw_results = store.search(
            query=request.query,
            top_k=max(request.top_k, 1),
            where=where,
        )

        chunks: list[RetrievedChunk] = []
        total_tokens = 0
        seen_content: set[str] = set()

        for hit in raw_results:
            content = hit.get("content", "")

            # Deduplicate by content to avoid wasting context on
            # the same text indexed under different paths.
            content_key = content.strip()[:200]
            if content_key in seen_content:
                continue
            seen_content.add(content_key)

            tok_est = _estimate_tokens(content)

            if request.token_budget > 0 and total_tokens + tok_est > request.token_budget:
                break

            chunks.append(
                RetrievedChunk(
                    chunk_id=hit.get("id", ""),
                    content=content,
                    source_path=hit.get("metadata", {}).get("source_path", ""),
                    score=float(hit.get("score", 0.0)),
                    metadata=hit.get("metadata", {}),
                    token_estimate=tok_est,
                )
            )
            total_tokens += tok_est

        return RetrievalResponse(
            corpus_id=request.corpus_id,
            query=request.query,
            chunks=chunks,
            total_token_estimate=total_tokens,
        )
