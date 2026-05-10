"""LanceDB vector backend — default for SecondBrain.

LanceDB is an embedded columnar store with native vector search, optional
full-text search, and SQL filtering. One ``.lance`` directory holds chunks,
embeddings, metadata, and (later) multimodal data in a single table.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Iterable

from .base import BackendUnavailableError, ExportRow, QueryResult

logger = logging.getLogger(__name__)

try:
    import lancedb  # type: ignore[import-not-found]
    import pyarrow as pa  # type: ignore[import-not-found]
except Exception:  # pragma: no cover
    lancedb = None  # type: ignore[assignment]
    pa = None  # type: ignore[assignment]


def _metadata_to_json(meta: dict[str, Any]) -> str:
    """Serialize metadata to a JSON string — LanceDB columns are typed, JSON keeps shape."""
    try:
        return json.dumps(meta or {}, ensure_ascii=False, default=str)
    except Exception:
        return "{}"


def _metadata_from_json(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    try:
        decoded = json.loads(value)
        return decoded if isinstance(decoded, dict) else {}
    except Exception:
        return {}


def _matches_filter(metadata: dict[str, Any], where: dict[str, Any] | None) -> bool:
    if not where:
        return True
    for k, v in where.items():
        if str(metadata.get(k)) != str(v):
            return False
    return True


class LanceDBVectorBackend:
    name = "lancedb"

    def __init__(self, persist_dir: Path, collection_name: str, vector_dim: int | None = None):
        if lancedb is None or pa is None:
            raise BackendUnavailableError(
                "lancedb is not installed. Install with: pip install lancedb pyarrow"
            )
        self.persist_dir = Path(persist_dir)
        self.persist_dir.mkdir(parents=True, exist_ok=True)
        self.collection_name = collection_name
        self.db = lancedb.connect(str(self.persist_dir))
        self._vector_dim = vector_dim
        self._table = None
        if collection_name in self.db.table_names():
            self._table = self.db.open_table(collection_name)
            try:
                schema = self._table.schema
                vec_field = schema.field("vector")
                self._vector_dim = vec_field.type.list_size  # type: ignore[attr-defined]
            except Exception:
                pass

    def _ensure_table(self, vector_dim: int) -> None:
        if self._table is not None:
            return
        schema = pa.schema(
            [
                pa.field("id", pa.string()),
                pa.field("vector", pa.list_(pa.float32(), vector_dim)),
                pa.field("document", pa.string()),
                pa.field("metadata", pa.string()),  # JSON-encoded
            ]
        )
        self._table = self.db.create_table(self.collection_name, schema=schema)
        self._vector_dim = vector_dim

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
        if self._table is None:
            self._ensure_table(len(embeddings[0]))
        rows = [
            {
                "id": str(ids[i]),
                "vector": [float(x) for x in embeddings[i]],
                "document": documents[i] or "",
                "metadata": _metadata_to_json(metadatas[i] or {}),
            }
            for i in range(len(ids))
        ]
        try:
            self._table.merge_insert(
                "id"
            ).when_matched_update_all().when_not_matched_insert_all().execute(rows)
        except Exception:
            try:
                self._table.delete(f"id IN ({','.join(repr(r['id']) for r in rows)})")
            except Exception:
                pass
            self._table.add(rows)

    def delete(self, *, ids: list[str]) -> None:
        if self._table is None or not ids:
            return
        in_clause = ",".join(repr(str(i)) for i in ids)
        try:
            self._table.delete(f"id IN ({in_clause})")
        except Exception:
            pass

    def query(
        self,
        *,
        query_embedding: list[float],
        top_k: int,
        where: dict[str, Any] | None = None,
    ) -> QueryResult:
        if self._table is None:
            return QueryResult(ids=[], distances=[], metadatas=[], documents=[])
        # Oversample candidates and post-filter on metadata client-side. JSON
        # filtering inside DataFusion isn't portable across LanceDB versions;
        # SB's filters are equality-only on a handful of small fields, so the
        # oversample cost is negligible.
        candidate_k = max(1, int(top_k)) * (4 if where else 1)
        try:
            df = self._table.search(query_embedding).limit(candidate_k).to_list()
        except Exception as exc:
            logger.debug("lancedb query failed: %s", exc)
            return QueryResult(ids=[], distances=[], metadatas=[], documents=[])
        ids: list[str] = []
        distances: list[float] = []
        metadatas: list[dict[str, Any]] = []
        documents: list[str] = []
        for r in df:
            meta = _metadata_from_json(r.get("metadata"))
            if not _matches_filter(meta, where):
                continue
            ids.append(str(r.get("id")))
            distances.append(float(r.get("_distance", 1.0)))
            metadatas.append(meta)
            documents.append(str(r.get("document") or ""))
            if len(ids) >= max(1, int(top_k)):
                break
        return QueryResult(ids=ids, distances=distances, metadatas=metadatas, documents=documents)

    def count(self) -> int:
        if self._table is None:
            return 0
        try:
            return int(self._table.count_rows())
        except Exception:
            return 0

    def export_all(self) -> Iterable[ExportRow]:
        if self._table is None:
            return
        try:
            rows = self._table.to_arrow().to_pylist()
        except Exception:
            return
        for r in rows:
            yield ExportRow(
                id=str(r.get("id")),
                embedding=[float(x) for x in (r.get("vector") or [])],
                document=str(r.get("document") or ""),
                metadata=_metadata_from_json(r.get("metadata")),
            )

    def reset(self) -> None:
        try:
            if self._table is not None:
                self.db.drop_table(self.collection_name)
        except Exception:
            pass
        self._table = None
        self._vector_dim = None

    def close(self) -> None:
        self._table = None
