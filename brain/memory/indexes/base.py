"""Vector backend Protocol and uniform result/export shapes.

The Protocol is intentionally minimal: SB's hybrid retrieval (RRF, BM25,
adaptive scoring) lives upstream in ``brain/memory/retriever_*.py``, so
backends only need to handle vector store + filter + delete + count + export.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Protocol, runtime_checkable


@dataclass(frozen=True)
class QueryResult:
    """Uniform shape returned by every backend's ``query()``.

    ``distances`` are cosine distances in ``[0, 2]`` where lower = better,
    matching Chroma's convention. The ``MemorySemanticIndex`` shim converts
    them to ``score = 1 - distance`` for caller-facing scoring.
    """

    ids: list[str]
    distances: list[float]
    metadatas: list[dict[str, Any]]
    documents: list[str]


@dataclass(frozen=True)
class ExportRow:
    """One row yielded by ``export_all()`` during backend → backend migration."""

    id: str
    embedding: list[float]
    document: str
    metadata: dict[str, Any]


@runtime_checkable
class VectorBackend(Protocol):
    """Pluggable vector store backend interface."""

    name: str

    def upsert(
        self,
        *,
        ids: list[str],
        embeddings: list[list[float]],
        documents: list[str],
        metadatas: list[dict[str, Any]],
    ) -> None: ...

    def delete(self, *, ids: list[str]) -> None: ...

    def query(
        self,
        *,
        query_embedding: list[float],
        top_k: int,
        where: dict[str, Any] | None = None,
    ) -> QueryResult: ...

    def count(self) -> int: ...

    def export_all(self) -> Iterable[ExportRow]: ...

    def reset(self) -> None:
        """Drop the collection; create a fresh empty one."""

    def close(self) -> None: ...


class BackendUnavailableError(RuntimeError):
    """Raised when a requested backend's optional dependency is not installed."""


def cosine_distance(a: list[float], b: list[float]) -> float:
    """Cosine distance in [0, 2] — uniform across backends that need it client-side."""
    if not a or not b or len(a) != len(b):
        return 1.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na == 0.0 or nb == 0.0:
        return 1.0
    sim = dot / ((na**0.5) * (nb**0.5))
    return max(0.0, 1.0 - sim)
