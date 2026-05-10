"""brain.state.vector_store — document chunk vector store."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


class VectorStore:
    """Document-chunk vector store backed by the pluggable index system.

    Wraps ``brain.memory.indexes`` (LanceDB by default) with the legacy
    interface expected by HybridRetriever, IngestService, and friends.
    """

    COLLECTION_NAME = "secondbrain_vault"

    def __init__(
        self,
        persist_dir: Path | str,
        *,
        model_name: str | None = None,
        fallback_model_names: list[str] | None = None,
        embedding_backend: Any | None = None,
    ) -> None:
        self.persist_dir = Path(persist_dir)
        self.persist_dir.mkdir(parents=True, exist_ok=True)

        self._embedding_backend = self._resolve_embedding(
            embedding_backend, model_name, fallback_model_names
        )
        self._model_name: str = getattr(
            self._embedding_backend, "model_name", model_name or "hash"
        )
        self._backend = self._build_backend()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _resolve_embedding(
        self,
        embedding_backend: Any,
        model_name: str | None,
        fallback_model_names: list[str] | None,
    ) -> Any:
        if embedding_backend is not None:
            return embedding_backend
        try:
            from brain.providers.embedding_factory import build_embedding_backend

            return build_embedding_backend(
                model_name=model_name,
                fallback_model_names=fallback_model_names or [],
            )
        except Exception as exc:
            logger.debug("embedding backend init failed: %s", exc)
            from brain.memory.embeddings import EmbeddingBackend

            return EmbeddingBackend(model_name=model_name or "hash")

    def _build_backend(self) -> Any:
        try:
            from brain.memory.indexes import build_backend

            return build_backend(self.persist_dir, self.COLLECTION_NAME)
        except Exception as exc:
            logger.warning("vector backend init failed (%s); using in-memory fallback", exc)
            from brain.memory.indexes.memory_backend import InMemoryVectorBackend

            return InMemoryVectorBackend(self.persist_dir, self.COLLECTION_NAME)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def add_chunks(self, chunks: list[Any]) -> int:
        """Embed and upsert a list of ``Chunk`` objects. Returns count added."""
        if not chunks:
            return 0
        texts = [c.content for c in chunks]
        try:
            embeddings = self._embedding_backend.encode(texts)
        except Exception as exc:
            logger.warning("embedding encode failed: %s", exc)
            return 0

        ids, embs, docs, metas = [], [], [], []
        for chunk, embedding in zip(chunks, embeddings):
            chunk_id = _chunk_id(chunk)
            ids.append(chunk_id)
            embs.append(list(embedding))
            docs.append(chunk.content)
            extra = dict(getattr(chunk, "extra_metadata", {}) or {})
            metas.append(
                {
                    "source_path": str(chunk.source_path),
                    "anchor": _anchor(chunk),
                    "heading": chunk.heading or "",
                    "chunk_index": int(getattr(chunk, "chunk_index", 0)),
                    "doc_title": chunk.doc_title or "",
                    "chunk_hash": _chunk_hash(chunk),
                    "quality_score": float(getattr(chunk, "quality_score", 0.5)),
                    "entities_json": json.dumps(extra.get("entities", [])),
                    **{k: v for k, v in extra.items() if k != "entities"},
                }
            )

        try:
            self._backend.upsert(ids=ids, embeddings=embs, documents=docs, metadatas=metas)
        except Exception as exc:
            logger.warning("vector store upsert failed: %s", exc)
            return 0
        return len(ids)

    def search(self, query: str, top_k: int = 10) -> list[dict[str, Any]]:
        """Return top-k results as dicts with ``content``, ``metadata``, ``score``."""
        if not query.strip():
            return []
        try:
            embeddings = self._embedding_backend.encode([query])
            query_embedding = list(embeddings[0]) if embeddings else []
        except Exception as exc:
            logger.warning("embedding encode failed during search: %s", exc)
            return []

        try:
            result = self._backend.query(
                query_embedding=query_embedding,
                top_k=max(1, int(top_k)),
            )
        except Exception as exc:
            logger.debug("vector search failed: %s", exc)
            return []

        out = []
        for i, doc_id in enumerate(result.ids):
            metadata = dict(result.metadatas[i]) if i < len(result.metadatas) else {}
            distance = result.distances[i] if i < len(result.distances) else 1.0
            document = result.documents[i] if i < len(result.documents) else ""
            out.append(
                {
                    "id": doc_id,
                    "content": document,
                    "metadata": metadata,
                    "score": float(1.0 - distance),
                }
            )
        out.sort(key=lambda r: -r["score"])
        return out[: max(1, int(top_k))]

    def delete_by_path(self, path: str | Path) -> None:
        path_str = str(path)
        try:
            result = self._backend.query(
                query_embedding=[0.0],
                top_k=1000,
                where={"source_path": path_str},
            )
            if result.ids:
                self._backend.delete(ids=list(result.ids))
        except Exception as exc:
            logger.debug("delete_by_path failed for %s: %s", path_str, exc)

    def count(self) -> int:
        try:
            return self._backend.count()
        except Exception:
            return 0

    def degradation_status(self) -> str:
        return "ok"

    def close(self) -> None:
        try:
            self._backend.close()
        except Exception:
            pass


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------

def _chunk_id(chunk: Any) -> str:
    from brain.contracts.envelopes import compute_chunk_hash

    return compute_chunk_hash(str(chunk.source_path), chunk.content)


def _anchor(chunk: Any) -> str:
    heading = chunk.heading or ""
    idx = getattr(chunk, "chunk_index", 0)
    if heading:
        slug = heading.lower().replace(" ", "-")[:40]
        return f"{slug}-{idx}"
    return str(idx)


def _chunk_hash(chunk: Any) -> str:
    try:
        from brain.contracts.envelopes import compute_chunk_hash

        return compute_chunk_hash(str(chunk.source_path), chunk.content)
    except Exception:
        return ""
