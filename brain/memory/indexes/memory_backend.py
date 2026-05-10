"""Pure-Python in-memory vector backend.

Always available. Used:
- as the test backend
- as the safety fallback when a configured backend's deps aren't installed
- for ephemeral / process-lifetime indexes (no persistence)
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

from .base import ExportRow, QueryResult, cosine_distance


class InMemoryVectorBackend:
    name = "memory"

    def __init__(self, persist_dir: Path | None = None, collection_name: str = "memories"):
        self.persist_dir = Path(persist_dir) if persist_dir else None
        self.collection_name = collection_name
        self._rows: dict[str, dict[str, Any]] = {}

    def upsert(
        self,
        *,
        ids: list[str],
        embeddings: list[list[float]],
        documents: list[str],
        metadatas: list[dict[str, Any]],
    ) -> None:
        for i, mid in enumerate(ids):
            self._rows[mid] = {
                "embedding": list(embeddings[i]),
                "document": documents[i],
                "metadata": dict(metadatas[i] or {}),
            }

    def delete(self, *, ids: list[str]) -> None:
        for mid in ids:
            self._rows.pop(mid, None)

    def query(
        self,
        *,
        query_embedding: list[float],
        top_k: int,
        where: dict[str, Any] | None = None,
    ) -> QueryResult:
        scored: list[tuple[str, float, dict[str, Any], str]] = []
        for mid, row in self._rows.items():
            metadata = row["metadata"]
            if where:
                skip = False
                for k, v in where.items():
                    if str(metadata.get(k)) != str(v):
                        skip = True
                        break
                if skip:
                    continue
            distance = cosine_distance(query_embedding, row["embedding"])
            scored.append((mid, distance, metadata, row["document"]))
        scored.sort(key=lambda t: t[1])
        scored = scored[: max(1, int(top_k))]
        return QueryResult(
            ids=[s[0] for s in scored],
            distances=[s[1] for s in scored],
            metadatas=[dict(s[2]) for s in scored],
            documents=[s[3] for s in scored],
        )

    def count(self) -> int:
        return len(self._rows)

    def export_all(self) -> Iterable[ExportRow]:
        for mid, row in self._rows.items():
            yield ExportRow(
                id=mid,
                embedding=list(row["embedding"]),
                document=row["document"],
                metadata=dict(row["metadata"]),
            )

    def reset(self) -> None:
        self._rows.clear()

    def close(self) -> None:
        return None
