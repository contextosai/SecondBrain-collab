"""Chroma vector backend (legacy / back-compat).

Kept for migration paths and users with existing ``state/chroma`` directories.
New installations default to LanceDB. Adapter preserves the existing
embedding-dim guard logic from ``retriever_common._ensure_collection_dim``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

from .base import BackendUnavailableError, ExportRow, QueryResult

try:
    import chromadb
    from chromadb.config import Settings as ChromaSettings
except Exception:  # pragma: no cover
    chromadb = None  # type: ignore[assignment]
    ChromaSettings = None  # type: ignore[assignment]


class ChromaVectorBackend:
    name = "chroma"

    def __init__(self, persist_dir: Path, collection_name: str):
        if chromadb is None:
            raise BackendUnavailableError(
                "chromadb is not installed. Install with: pip install 'secondbrain-os[chroma]'"
            )
        self.persist_dir = Path(persist_dir)
        self.persist_dir.mkdir(parents=True, exist_ok=True)
        self.collection_name = collection_name
        self.client = chromadb.PersistentClient(
            path=str(self.persist_dir),
            settings=ChromaSettings(anonymized_telemetry=False),
        )
        self.collection = self.client.get_or_create_collection(
            name=self.collection_name,
            metadata={"hnsw:space": "cosine"},
        )

    def upsert(
        self,
        *,
        ids: list[str],
        embeddings: list[list[float]],
        documents: list[str],
        metadatas: list[dict[str, Any]],
    ) -> None:
        self.collection.upsert(
            ids=ids,
            embeddings=embeddings,
            documents=documents,
            metadatas=metadatas,
        )

    def delete(self, *, ids: list[str]) -> None:
        try:
            self.collection.delete(ids=ids)
        except Exception:
            pass

    def query(
        self,
        *,
        query_embedding: list[float],
        top_k: int,
        where: dict[str, Any] | None = None,
    ) -> QueryResult:
        try:
            results = self.collection.query(
                query_embeddings=[query_embedding],
                n_results=max(1, int(top_k)),
                where=where or None,
                include=["metadatas", "distances", "documents"],
            )
        except Exception:
            return QueryResult(ids=[], distances=[], metadatas=[], documents=[])

        def _row(field: str) -> list[Any]:
            value = results.get(field)
            if value is None or len(value) == 0:
                return []
            return list(value[0])

        ids = _row("ids")
        distances = _row("distances")
        metadatas = _row("metadatas")
        documents = _row("documents")
        return QueryResult(
            ids=[str(i) for i in ids],
            distances=[float(d) for d in distances],
            metadatas=[dict(m) if m is not None else {} for m in metadatas],
            documents=[str(d) if d is not None else "" for d in documents],
        )

    def count(self) -> int:
        try:
            return int(self.collection.count())
        except Exception:
            return 0

    def export_all(self) -> Iterable[ExportRow]:
        try:
            data = self.collection.get(include=["embeddings", "documents", "metadatas"])
        except Exception:
            return
        # Chroma >=1.x returns numpy arrays; use explicit None checks instead of
        # truthy fallbacks, which raise on ambiguous numpy truth values.
        ids = data.get("ids")
        if ids is None:
            return
        embeddings = data.get("embeddings")
        documents = data.get("documents")
        metadatas = data.get("metadatas")
        for i, mid in enumerate(ids):
            embed = []
            if embeddings is not None and i < len(embeddings):
                embed = [float(x) for x in list(embeddings[i])]
            doc = ""
            if documents is not None and i < len(documents) and documents[i] is not None:
                doc = str(documents[i])
            meta: dict[str, Any] = {}
            if metadatas is not None and i < len(metadatas) and metadatas[i] is not None:
                meta = dict(metadatas[i])
            yield ExportRow(id=str(mid), embedding=embed, document=doc, metadata=meta)

    def reset(self) -> None:
        try:
            self.client.delete_collection(name=self.collection_name)
        except Exception:
            pass
        self.collection = self.client.get_or_create_collection(
            name=self.collection_name,
            metadata={"hnsw:space": "cosine"},
        )

    def close(self) -> None:
        client = getattr(self, "client", None)
        if client is None:
            return
        try:
            close = getattr(client, "close", None)
            if callable(close):
                close()
                return
            system = getattr(client, "_system", None)
            stop = getattr(system, "stop", None)
            if callable(stop):
                stop()
        finally:
            self.client = None  # type: ignore[assignment]
            self.collection = None  # type: ignore[assignment]
