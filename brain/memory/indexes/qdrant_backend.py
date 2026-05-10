"""Qdrant vector backend — power / server mode.

Supports two modes:
- ``local``  — embedded mode via ``QdrantClient(path=...)``; persistent local file
- ``server`` — remote daemon via ``QdrantClient(url=..., api_key=...)``

Resolved from settings/env: ``SB_QDRANT_URL`` (server) or ``SB_QDRANT_PATH`` (local).
Falls back to ``persist_dir/qdrant`` when neither is set.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Iterable

from .base import BackendUnavailableError, ExportRow, QueryResult

logger = logging.getLogger(__name__)

try:
    from qdrant_client import QdrantClient  # type: ignore[import-not-found]
    from qdrant_client.http import models as qmodels  # type: ignore[import-not-found]
except Exception:  # pragma: no cover
    QdrantClient = None  # type: ignore[assignment]
    qmodels = None  # type: ignore[assignment]


class QdrantVectorBackend:
    name = "qdrant"

    def __init__(
        self,
        persist_dir: Path,
        collection_name: str,
        *,
        vector_dim: int | None = None,
        url: str | None = None,
        api_key: str | None = None,
    ):
        if QdrantClient is None or qmodels is None:
            raise BackendUnavailableError(
                "qdrant-client is not installed. Install with: pip install qdrant-client"
            )
        self.persist_dir = Path(persist_dir)
        self.persist_dir.mkdir(parents=True, exist_ok=True)
        self.collection_name = collection_name

        url = url or os.getenv("SB_QDRANT_URL")
        api_key = api_key or os.getenv("SB_QDRANT_API_KEY")
        if url:
            self.client = QdrantClient(url=url, api_key=api_key)
            self._mode = "server"
        else:
            local_path = os.getenv("SB_QDRANT_PATH") or str(self.persist_dir / "qdrant")
            self.client = QdrantClient(path=local_path)
            self._mode = "local"
        self._vector_dim = vector_dim
        self._collection_ready = self._collection_exists()
        if vector_dim is not None and not self._collection_ready:
            self._ensure_collection(vector_dim)

    def _collection_exists(self) -> bool:
        try:
            existing = {c.name for c in self.client.get_collections().collections}
            return self.collection_name in existing
        except Exception:
            return False

    def _ensure_collection(self, vector_dim: int) -> None:
        if self._collection_ready:
            return
        self.client.recreate_collection(
            collection_name=self.collection_name,
            vectors_config=qmodels.VectorParams(size=vector_dim, distance=qmodels.Distance.COSINE),
        )
        self._vector_dim = vector_dim
        self._collection_ready = True

    def _filter(self, where: dict[str, Any] | None) -> Any | None:
        if not where:
            return None
        must = [
            qmodels.FieldCondition(key=str(k), match=qmodels.MatchValue(value=v))
            for k, v in where.items()
        ]
        return qmodels.Filter(must=must)

    def upsert(
        self,
        *,
        ids: list[str],
        embeddings: list[list[float]],
        documents: list[str],
        metadatas: list[dict[str, Any]],
    ) -> None:
        if not ids:
            return
        if not self._collection_ready:
            self._ensure_collection(len(embeddings[0]))
        points = []
        for i, mid in enumerate(ids):
            payload = dict(metadatas[i] or {})
            payload["__document__"] = documents[i] or ""
            payload["__sb_id__"] = str(mid)
            points.append(
                qmodels.PointStruct(
                    id=_point_id(mid),
                    vector=[float(x) for x in embeddings[i]],
                    payload=payload,
                )
            )
        self.client.upsert(collection_name=self.collection_name, points=points)

    def delete(self, *, ids: list[str]) -> None:
        if not self._collection_ready or not ids:
            return
        point_ids = [_point_id(mid) for mid in ids]
        try:
            self.client.delete(
                collection_name=self.collection_name,
                points_selector=qmodels.PointIdsList(points=point_ids),
            )
        except Exception as exc:
            logger.debug("qdrant delete failed: %s", exc)

    def query(
        self,
        *,
        query_embedding: list[float],
        top_k: int,
        where: dict[str, Any] | None = None,
    ) -> QueryResult:
        if not self._collection_ready:
            return QueryResult(ids=[], distances=[], metadatas=[], documents=[])
        try:
            response = self.client.query_points(
                collection_name=self.collection_name,
                query=list(query_embedding),
                limit=max(1, int(top_k)),
                query_filter=self._filter(where),
                with_payload=True,
            )
            hits = response.points if hasattr(response, "points") else response
        except Exception as exc:
            logger.debug("qdrant query failed: %s", exc)
            return QueryResult(ids=[], distances=[], metadatas=[], documents=[])
        ids: list[str] = []
        distances: list[float] = []
        metadatas: list[dict[str, Any]] = []
        documents: list[str] = []
        for h in hits:
            payload = dict(h.payload or {})
            ids.append(str(payload.pop("__sb_id__", h.id)))
            documents.append(str(payload.pop("__document__", "") or ""))
            metadatas.append(payload)
            distances.append(float(1.0 - (h.score or 0.0)))
        return QueryResult(ids=ids, distances=distances, metadatas=metadatas, documents=documents)

    def count(self) -> int:
        if not self._collection_ready:
            return 0
        try:
            res = self.client.count(collection_name=self.collection_name, exact=True)
            return int(res.count)
        except Exception:
            return 0

    def export_all(self) -> Iterable[ExportRow]:
        if not self._collection_ready:
            return
        offset = None
        while True:
            try:
                points, offset = self.client.scroll(
                    collection_name=self.collection_name,
                    limit=512,
                    with_payload=True,
                    with_vectors=True,
                    offset=offset,
                )
            except Exception as exc:
                logger.debug("qdrant scroll failed: %s", exc)
                return
            for p in points:
                payload = dict(p.payload or {})
                mid = str(payload.pop("__sb_id__", p.id))
                doc = str(payload.pop("__document__", "") or "")
                vec = list(p.vector or [])
                yield ExportRow(
                    id=mid, embedding=[float(x) for x in vec], document=doc, metadata=payload
                )
            if offset is None:
                break

    def reset(self) -> None:
        try:
            self.client.delete_collection(collection_name=self.collection_name)
        except Exception:
            pass
        self._collection_ready = False
        self._vector_dim = None

    def close(self) -> None:
        try:
            self.client.close()
        except Exception:
            pass


def _point_id(s: str) -> Any:
    """Resolve an SB id to a Qdrant point id.

    Qdrant point ids must be unsigned ints or UUID strings. We pass UUID strings
    through as-is, and stable-hash anything else to a 64-bit positive int. The
    original string id is also stored in payload['__sb_id__'] for round-trip.
    """
    val = str(s)
    if len(val) == 36 and val.count("-") == 4:
        return val
    import hashlib

    h = hashlib.sha1(val.encode("utf-8")).digest()
    return int.from_bytes(h[:8], "big") & 0x7FFFFFFFFFFFFFFF
