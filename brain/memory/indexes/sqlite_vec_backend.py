"""sqlite-vec vector backend — lite mode.

A single ``.so`` extension on top of stdlib SQLite. Stores embeddings,
documents, and metadata in three tables in a shared SQLite file:
- ``{collection}_chunks``        : id (PK), document, metadata (JSON)
- ``{collection}_vec``           : virtual table (vec0)
- ``{collection}_lookup``        : rowid → id mapping
"""

from __future__ import annotations

import json
import logging
import sqlite3
import struct
from pathlib import Path
from typing import Any, Iterable

from .base import BackendUnavailableError, ExportRow, QueryResult

logger = logging.getLogger(__name__)

try:
    import sqlite_vec  # type: ignore[import-not-found]
except Exception:  # pragma: no cover
    sqlite_vec = None  # type: ignore[assignment]


def _serialize_vector(vec: list[float]) -> bytes:
    return struct.pack(f"{len(vec)}f", *(float(x) for x in vec))


class SqliteVecBackend:
    name = "sqlite_vec"

    def __init__(
        self,
        persist_dir: Path,
        collection_name: str,
        *,
        db_filename: str = "retrieval.sqlite",
        vector_dim: int | None = None,
    ):
        if sqlite_vec is None:
            raise BackendUnavailableError(
                "sqlite-vec is not installed. Install with: pip install sqlite-vec"
            )
        self.persist_dir = Path(persist_dir)
        self.persist_dir.mkdir(parents=True, exist_ok=True)
        self.collection_name = collection_name
        self.db_path = self.persist_dir / db_filename
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.enable_load_extension(True)
        sqlite_vec.load(self._conn)
        self._conn.enable_load_extension(False)
        self._vector_dim = vector_dim
        self._tables_ready = False
        if vector_dim is not None:
            self._ensure_tables(vector_dim)
        else:
            self._maybe_load_existing_dim()

    def _maybe_load_existing_dim(self) -> None:
        cur = self._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
            (f"{self.collection_name}_chunks",),
        )
        if cur.fetchone() is None:
            return
        cur = self._conn.execute(
            "SELECT sql FROM sqlite_master WHERE name=?",
            (f"{self.collection_name}_vec",),
        )
        row = cur.fetchone()
        if not row or not row[0]:
            return
        sql = row[0]
        # vec0 declarations look like: ... vector float[768] ...
        import re

        m = re.search(r"float\[(\d+)\]", sql)
        if m:
            self._vector_dim = int(m.group(1))
            self._tables_ready = True

    def _ensure_tables(self, vector_dim: int) -> None:
        if self._tables_ready:
            return
        c = self._conn
        chunks = f"{self.collection_name}_chunks"
        vec = f"{self.collection_name}_vec"
        lookup = f"{self.collection_name}_lookup"
        c.execute(
            f"CREATE TABLE IF NOT EXISTS {chunks} ("
            "  id TEXT PRIMARY KEY,"
            "  document TEXT NOT NULL,"
            "  metadata TEXT NOT NULL DEFAULT '{}'"
            ")"
        )
        c.execute(
            f"CREATE VIRTUAL TABLE IF NOT EXISTS {vec} USING vec0(vector float[{vector_dim}])"
        )
        c.execute(
            f"CREATE TABLE IF NOT EXISTS {lookup} ("
            "  rowid INTEGER PRIMARY KEY,"
            "  id TEXT UNIQUE NOT NULL"
            ")"
        )
        c.commit()
        self._vector_dim = vector_dim
        self._tables_ready = True

    def _row_id(self, mid: str) -> int | None:
        cur = self._conn.execute(
            f"SELECT rowid FROM {self.collection_name}_lookup WHERE id=?", (mid,)
        )
        row = cur.fetchone()
        return int(row[0]) if row else None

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
        if not self._tables_ready:
            self._ensure_tables(len(embeddings[0]))
        c = self._conn
        chunks = f"{self.collection_name}_chunks"
        vec = f"{self.collection_name}_vec"
        lookup = f"{self.collection_name}_lookup"
        for i, mid in enumerate(ids):
            c.execute(
                f"INSERT INTO {chunks}(id, document, metadata) VALUES(?, ?, ?) "
                f"ON CONFLICT(id) DO UPDATE SET document=excluded.document, metadata=excluded.metadata",  # noqa: E501
                (str(mid), documents[i] or "", json.dumps(metadatas[i] or {}, default=str)),
            )
            existing = self._row_id(str(mid))
            blob = _serialize_vector(embeddings[i])
            if existing is None:
                cur = c.execute(f"INSERT INTO {vec}(vector) VALUES(?)", (blob,))
                rid = int(cur.lastrowid or 0)
                c.execute(f"INSERT INTO {lookup}(rowid, id) VALUES(?, ?)", (rid, str(mid)))
            else:
                c.execute(f"UPDATE {vec} SET vector=? WHERE rowid=?", (blob, existing))
        c.commit()

    def delete(self, *, ids: list[str]) -> None:
        if not self._tables_ready or not ids:
            return
        c = self._conn
        chunks = f"{self.collection_name}_chunks"
        vec = f"{self.collection_name}_vec"
        lookup = f"{self.collection_name}_lookup"
        for mid in ids:
            rid = self._row_id(str(mid))
            c.execute(f"DELETE FROM {chunks} WHERE id=?", (str(mid),))
            if rid is not None:
                c.execute(f"DELETE FROM {vec} WHERE rowid=?", (rid,))
                c.execute(f"DELETE FROM {lookup} WHERE rowid=?", (rid,))
        c.commit()

    def _matches_filter(self, metadata: dict[str, Any], where: dict[str, Any] | None) -> bool:
        if not where:
            return True
        for k, v in where.items():
            if str(metadata.get(k)) != str(v):
                return False
        return True

    def query(
        self,
        *,
        query_embedding: list[float],
        top_k: int,
        where: dict[str, Any] | None = None,
    ) -> QueryResult:
        if not self._tables_ready:
            return QueryResult(ids=[], distances=[], metadatas=[], documents=[])
        c = self._conn
        vec = f"{self.collection_name}_vec"
        lookup = f"{self.collection_name}_lookup"
        chunks = f"{self.collection_name}_chunks"
        candidate_k = max(1, int(top_k)) * 4 if where else max(1, int(top_k))
        try:
            rows = c.execute(
                f"SELECT v.rowid, v.distance "
                f"FROM {vec} v "
                f"WHERE v.vector MATCH ? AND k = ? "
                f"ORDER BY v.distance ASC",
                (_serialize_vector(query_embedding), candidate_k),
            ).fetchall()
        except sqlite3.Error as exc:
            logger.debug("sqlite-vec query failed: %s", exc)
            return QueryResult(ids=[], distances=[], metadatas=[], documents=[])
        ids: list[str] = []
        distances: list[float] = []
        metadatas: list[dict[str, Any]] = []
        documents: list[str] = []
        for rid, dist in rows:
            row = c.execute(
                f"SELECT l.id, ch.document, ch.metadata "
                f"FROM {lookup} l JOIN {chunks} ch ON ch.id=l.id "
                f"WHERE l.rowid=?",
                (rid,),
            ).fetchone()
            if not row:
                continue
            mid, doc, raw_meta = row
            try:
                meta = json.loads(raw_meta) if raw_meta else {}
            except Exception:
                meta = {}
            if not self._matches_filter(meta, where):
                continue
            ids.append(str(mid))
            distances.append(float(dist))
            metadatas.append(meta)
            documents.append(str(doc or ""))
            if len(ids) >= max(1, int(top_k)):
                break
        return QueryResult(ids=ids, distances=distances, metadatas=metadatas, documents=documents)

    def count(self) -> int:
        if not self._tables_ready:
            return 0
        try:
            cur = self._conn.execute(f"SELECT COUNT(*) FROM {self.collection_name}_chunks")
            return int(cur.fetchone()[0])
        except Exception:
            return 0

    def export_all(self) -> Iterable[ExportRow]:
        if not self._tables_ready:
            return
        c = self._conn
        rows = c.execute(
            f"SELECT l.id, ch.document, ch.metadata, v.vector "
            f"FROM {self.collection_name}_lookup l "
            f"JOIN {self.collection_name}_chunks ch ON ch.id=l.id "
            f"JOIN {self.collection_name}_vec v ON v.rowid=l.rowid"
        ).fetchall()
        for mid, doc, raw_meta, blob in rows:
            n = self._vector_dim or 0
            try:
                vec = list(struct.unpack(f"{n}f", blob)) if n else []
            except Exception:
                vec = []
            try:
                meta = json.loads(raw_meta) if raw_meta else {}
            except Exception:
                meta = {}
            yield ExportRow(id=str(mid), embedding=vec, document=str(doc or ""), metadata=meta)

    def reset(self) -> None:
        if not self._tables_ready:
            return
        c = self._conn
        for table in (
            f"{self.collection_name}_vec",
            f"{self.collection_name}_chunks",
            f"{self.collection_name}_lookup",
        ):
            try:
                c.execute(f"DROP TABLE IF EXISTS {table}")
            except sqlite3.Error:
                pass
        c.commit()
        self._tables_ready = False
        self._vector_dim = None

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:
            pass
