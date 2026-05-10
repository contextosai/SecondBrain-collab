"""Semantic index implementations for memory retrieval.

The ``MemorySemanticIndex`` and ``SourceEvidenceSemanticIndex`` classes own
embedding+search semantics for SecondBrain memories. They delegate the
underlying vector storage to a pluggable :class:`VectorBackend` chosen at
construction time (or via the ``SB_VECTOR_BACKEND`` env / settings).

LanceDB is the default; sqlite-vec, Qdrant, Chroma (legacy), and an
in-memory fallback are all available behind the same interface.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from brain.config import get_settings
from brain.memory.models import LongTermMemory, SourceEvidenceUnit
from brain.providers.embedding_factory import (
    build_embedding_backend as _default_build_embedding_backend,
)

from .indexes import VectorBackend, build_backend
from .indexes.memory_backend import InMemoryVectorBackend
from .retriever_common import (
    SemanticCandidate,
    SourceEvidenceSemanticCandidate,
)

logger = logging.getLogger(__name__)


def _build_embedding_backend(**kwargs: Any) -> Any:
    """Resolve through the legacy retriever-module hook when patched in tests."""
    try:
        from brain.memory import retriever as retriever_module

        factory = getattr(retriever_module, "build_embedding_backend", None)
        if callable(factory):
            return factory(**kwargs)
    except Exception:
        pass
    return _default_build_embedding_backend(**kwargs)


def _resolve_embedding_backend(
    *,
    embedding_backend: Any | None,
    model_name: str | None,
    fallback_model_names: list[str] | None,
    hash_dim: int | None = None,
) -> Any:
    if embedding_backend is not None:
        return embedding_backend
    settings = get_settings()
    resolved_model_name = model_name or settings.retrieval.embedding_model
    resolved_fallbacks = (
        fallback_model_names
        if fallback_model_names is not None
        else list(settings.retrieval.embedding_fallback_models)
    )
    factory_kwargs: dict[str, Any] = {
        "model_name": resolved_model_name,
        "fallback_model_names": resolved_fallbacks,
    }
    if hash_dim is not None:
        factory_kwargs["hash_dim"] = hash_dim
    return _build_embedding_backend(**factory_kwargs)


def _backend_or_fallback(
    persist_dir: Path,
    collection_name: str,
    *,
    backend_override: VectorBackend | str | None,
) -> VectorBackend:
    """Resolve a VectorBackend instance, preserving the legacy in-memory fallback."""
    if isinstance(backend_override, VectorBackend):
        return backend_override
    if isinstance(backend_override, str):
        return build_backend(persist_dir, collection_name, backend=backend_override)
    try:
        return build_backend(persist_dir, collection_name)
    except Exception as exc:  # pragma: no cover
        logger.warning(
            "vector backend init failed (%s); using in-memory fallback for %s",
            exc,
            collection_name,
        )
        return InMemoryVectorBackend(persist_dir, collection_name)


class MemorySemanticIndex:
    """Semantic index for ``LongTermMemory`` rows.

    Delegates vector storage to a pluggable :class:`VectorBackend`. Public API
    (``upsert`` / ``delete`` / ``search`` / ``close``) is unchanged.
    """

    def __init__(
        self,
        persist_dir: Path,
        collection_name: str = "secondbrain_memories",
        *,
        embedding_backend: Any | None = None,
        model_name: str | None = None,
        fallback_model_names: list[str] | None = None,
        backend: VectorBackend | str | None = None,
    ):
        self.persist_dir = Path(persist_dir)
        self.persist_dir.mkdir(parents=True, exist_ok=True)
        self.collection_name = collection_name

        # hash_dim=256 keeps backward compat for collections created before the
        # provider-aware factory existed.
        self.embedding_backend = _resolve_embedding_backend(
            embedding_backend=embedding_backend,
            model_name=model_name,
            fallback_model_names=fallback_model_names,
            hash_dim=256,
        )

        self.backend = _backend_or_fallback(
            self.persist_dir, collection_name, backend_override=backend
        )

    @property
    def client(self) -> Any | None:
        """Back-compat shim — some legacy callers reach for ``.client``."""
        return getattr(self.backend, "client", None)

    @property
    def collection(self) -> Any | None:
        """Back-compat shim — only meaningful for the Chroma backend."""
        return getattr(self.backend, "collection", None)

    def upsert(self, memory: LongTermMemory) -> None:
        embedding = self.embedding_backend.encode([memory.content])[0]
        metadata = {
            "memory_id": memory.memory_id,
            "category": memory.category,
            "status": memory.status,
            "importance": float(memory.importance),
            "pinned": 1 if memory.pinned else 0,
            "entities": ",".join(memory.entities),
            "updated_at": memory.updated_at or "",
            "embedding_mode": self.embedding_backend.mode,
        }
        try:
            self.backend.upsert(
                ids=[memory.memory_id],
                embeddings=[list(embedding)],
                documents=[memory.content],
                metadatas=[metadata],
            )
        except Exception as exc:
            logger.debug("backend upsert failed for %s: %s", memory.memory_id, exc)

    def delete(self, memory_id: str) -> None:
        try:
            self.backend.delete(ids=[memory_id])
        except Exception:
            pass

    def search(
        self,
        query: str,
        *,
        top_k: int,
        category: str | None = None,
        statuses: list[str] | None = None,
    ) -> list[SemanticCandidate]:
        encoded = self.embedding_backend.encode([query])
        if not encoded:
            return []
        query_embedding = list(encoded[0])
        allowed_status = set(statuses or [])
        where: dict[str, Any] | None = {"category": category} if category else None

        try:
            result = self.backend.query(
                query_embedding=query_embedding,
                top_k=max(1, int(top_k)),
                where=where,
            )
        except Exception as exc:
            logger.debug("backend query failed (%s): %s", self.collection_name, exc)
            return []

        out: list[SemanticCandidate] = []
        for i, mid in enumerate(result.ids):
            metadata = result.metadatas[i] if i < len(result.metadatas) else {}
            if allowed_status and str(metadata.get("status")) not in allowed_status:
                continue
            distance = result.distances[i] if i < len(result.distances) else 1.0
            out.append(
                SemanticCandidate(
                    memory_id=str(mid),
                    score=float(1.0 - distance),
                    metadata=dict(metadata),
                )
            )
        out.sort(key=lambda row: (-row.score, row.memory_id))
        return out[: max(1, int(top_k))]

    def close(self) -> None:
        backend = getattr(self, "backend", None)
        if backend is None:
            return
        try:
            backend.close()
        finally:
            self.backend = InMemoryVectorBackend(self.persist_dir, self.collection_name)


class SourceEvidenceSemanticIndex:
    """Semantic index for ``SourceEvidenceUnit`` rows."""

    def __init__(
        self,
        persist_dir: Path,
        collection_name: str = "secondbrain_source_evidence",
        *,
        embedding_backend: Any | None = None,
        model_name: str | None = None,
        fallback_model_names: list[str] | None = None,
        backend: VectorBackend | str | None = None,
    ):
        self.persist_dir = Path(persist_dir)
        self.persist_dir.mkdir(parents=True, exist_ok=True)
        self.collection_name = collection_name

        self.embedding_backend = _resolve_embedding_backend(
            embedding_backend=embedding_backend,
            model_name=model_name,
            fallback_model_names=fallback_model_names,
        )

        self.backend = _backend_or_fallback(
            self.persist_dir, collection_name, backend_override=backend
        )

    @property
    def client(self) -> Any | None:
        return getattr(self.backend, "client", None)

    @property
    def collection(self) -> Any | None:
        return getattr(self.backend, "collection", None)

    def upsert(self, unit: SourceEvidenceUnit) -> None:
        embedding = self.embedding_backend.encode([unit.content])[0]
        metadata = {
            "evidence_id": unit.evidence_id,
            "source_type": unit.source_type,
            "source_ref": unit.source_ref,
            "anchor": unit.anchor,
            "chunk_index": int(unit.chunk_index),
            "entities": ",".join(unit.entities),
            "updated_at": unit.updated_at or "",
            "embedding_mode": self.embedding_backend.mode,
        }
        try:
            self.backend.upsert(
                ids=[unit.evidence_id],
                embeddings=[list(embedding)],
                documents=[unit.content],
                metadatas=[metadata],
            )
        except Exception as exc:
            logger.debug("backend upsert failed for %s: %s", unit.evidence_id, exc)

    def delete(self, evidence_id: str) -> None:
        try:
            self.backend.delete(ids=[evidence_id])
        except Exception:
            pass

    def search(
        self,
        query: str,
        *,
        top_k: int,
        source_type: str | None = None,
        source_ref: str | None = None,
    ) -> list[SourceEvidenceSemanticCandidate]:
        encoded = self.embedding_backend.encode([query])
        if not encoded:
            return []
        query_embedding = list(encoded[0])
        where: dict[str, Any] | None = None
        if source_type:
            where = {"source_type": source_type}

        try:
            result = self.backend.query(
                query_embedding=query_embedding,
                top_k=max(1, int(top_k)),
                where=where,
            )
        except Exception as exc:
            logger.debug("backend query failed (%s): %s", self.collection_name, exc)
            return []

        out: list[SourceEvidenceSemanticCandidate] = []
        for i, eid in enumerate(result.ids):
            metadata = result.metadatas[i] if i < len(result.metadatas) else {}
            if source_ref and str(metadata.get("source_ref")) != source_ref:
                continue
            distance = result.distances[i] if i < len(result.distances) else 1.0
            out.append(
                SourceEvidenceSemanticCandidate(
                    evidence_id=str(eid),
                    score=float(1.0 - distance),
                    metadata=dict(metadata),
                )
            )
        out.sort(key=lambda row: (-row.score, row.evidence_id))
        return out[: max(1, int(top_k))]

    def close(self) -> None:
        backend = getattr(self, "backend", None)
        if backend is None:
            return
        try:
            backend.close()
        finally:
            self.backend = InMemoryVectorBackend(self.persist_dir, self.collection_name)
