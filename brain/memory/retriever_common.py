"""Shared memory retrieval helpers and candidate models."""

from __future__ import annotations

import re
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from brain.memory.models import MemoryContext

# Retrieval mode controls which memory tiers are fetched:
#   profile - static + dynamic long-term memories only (no query; good for session start)
#   query   - semantic + FTS search results only (no profile loading)
#   full    - profile + query results combined (default; richest context)
MemoryRetrievalMode = Literal["profile", "query", "full"]

_GRAPH_EXPANSION_SKIP_LINK_TYPES = frozenset({"contradicts"})
_GRAPH_LINK_WEIGHTS = {
    "extends": 0.70,
    "supports": 0.68,
    "updates": 0.60,
    "supersedes": 0.55,
    "derives": 0.45,
    "synthesized_from": 0.42,
}
_DEFAULT_GRAPH_LINK_WEIGHT = 0.50


def _ensure_collection_dim(
    client: Any,
    collection: Any,
    collection_name: str,
    embedding_backend: Any,
) -> Any:
    """Recreate the collection if its stored dim differs from the active backend.

    Mirrors :class:`brain.state.vector_store.VectorStore._check_and_recreate_if_dim_mismatch`.
    Probes the stored dim by issuing an intentionally wrong 1-dim query and
    parsing Chroma's error. Empty collections are left alone.
    """
    if client is None or collection is None:
        return collection
    try:
        if collection.count() == 0:
            return collection
    except Exception:
        return collection
    stored_dim: int | None = None
    try:
        collection.query(query_embeddings=[[0.0]], n_results=1)
    except Exception as exc:
        m = re.search(r"dimension of (\d+)", str(exc), re.IGNORECASE)
        if m:
            stored_dim = int(m.group(1))
    if stored_dim is None:
        return collection
    try:
        encoded = embedding_backend.encode(["dim probe"])
        expected_dim = len(encoded[0]) if encoded else None
    except Exception:
        expected_dim = None
    if expected_dim is None or expected_dim == stored_dim:
        return collection
    import logging as _logging

    _logging.getLogger(__name__).warning(
        "MemorySemanticIndex: collection %r has dim %d but provider produces %d. "
        "Recreating - existing rows will need to be re-indexed.",
        collection_name,
        stored_dim,
        expected_dim,
    )
    client.delete_collection(name=collection_name)
    return client.get_or_create_collection(
        name=collection_name,
        metadata={"hnsw:space": "cosine"},
    )


class _TurnCache:
    """Lightweight LRU cache keyed by normalized turn text.

    Avoids redundant vector/FTS lookups when the same question is asked
    repeatedly within a single agent tool-call loop.
    """

    def __init__(self, maxsize: int = 100) -> None:
        self._cache: OrderedDict[str, MemoryContext] = OrderedDict()
        self._maxsize = maxsize

    @staticmethod
    def make_key(session_id: str, mode: MemoryRetrievalMode, query: str) -> str:
        normalized = " ".join(query.strip().split())
        return f"{session_id}:{mode}:{normalized}"

    def get(self, key: str):
        if key not in self._cache:
            return None
        self._cache.move_to_end(key)
        return self._cache[key]

    def set(self, key: str, value) -> None:
        if key in self._cache:
            self._cache.move_to_end(key)
        else:
            if len(self._cache) >= self._maxsize:
                self._cache.popitem(last=False)
        self._cache[key] = value

    def invalidate_session(self, session_id: str) -> None:
        """Drop all cache entries for a session (call on new user turn)."""
        stale = [k for k in self._cache if k.startswith(f"{session_id}:")]
        for k in stale:
            del self._cache[k]


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def _estimate_tokens(text: str) -> int:
    words = max(1, len(text.split()))
    return int(words * 1.35)


@dataclass(frozen=True)
class SemanticCandidate:
    memory_id: str
    score: float
    metadata: dict[str, Any]


@dataclass(frozen=True)
class SourceEvidenceSemanticCandidate:
    evidence_id: str
    score: float
    metadata: dict[str, Any]
