"""SQLite-backed store for cross-session insights."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from brain.db.topology import StateDatabase, resolve_db_path
from brain.intelligence.models import Insight
from brain.memory.store import content_hash
from brain.state.db import get_connection
from brain.state.event_log import EventLog


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_dumps(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=True)


def _json_loads_list(payload: Any) -> list[Any]:
    if not isinstance(payload, str) or not payload:
        return []
    try:
        data = json.loads(payload)
    except json.JSONDecodeError:
        return []
    if isinstance(data, list):
        return data
    return []


def _json_loads_dict(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, str) or not payload:
        return {}
    try:
        data = json.loads(payload)
    except json.JSONDecodeError:
        return {}
    if isinstance(data, dict):
        return data
    return {}


def _insight_from_row(row: sqlite3.Row) -> Insight:
    return Insight(
        insight_id=str(row["insight_id"]),
        status=str(row["status"]),
        insight_type=str(row["insight_type"]),
        title=str(row["title"]),
        content=str(row["content"]),
        content_hash=str(row["content_hash"]),
        importance=float(row["importance"]),
        source_episode_ids=[str(v) for v in _json_loads_list(row["source_episode_ids_json"])],
        source_memory_ids=[str(v) for v in _json_loads_list(row["source_memory_ids_json"])],
        entities=[str(v) for v in _json_loads_list(row["entities_json"])],
        metadata=_json_loads_dict(row["metadata_json"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


_SELECT_COLS = """
    insight_id, status, insight_type, title, content, content_hash,
    importance, source_episode_ids_json, source_memory_ids_json,
    entities_json, metadata_json, created_at, updated_at
"""

_SELECT_COLS_I = """
    i.insight_id, i.status, i.insight_type, i.title, i.content, i.content_hash,
    i.importance, i.source_episode_ids_json, i.source_memory_ids_json,
    i.entities_json, i.metadata_json, i.created_at, i.updated_at
"""


class InsightStore:
    """CRUD operations for the insights table."""

    def __init__(
        self,
        db_path: Path,
        *,
        event_log: EventLog | None = None,
    ):
        self.db_path = resolve_db_path(db_path, StateDatabase.MEMORY)
        self.event_log = event_log

    def add(self, insight: Insight, *, dedup: bool = True) -> Insight:
        now = _utc_now()
        insight_id = insight.insight_id or f"ins_{uuid4().hex}"
        normalized_hash = insight.content_hash or content_hash(insight.content)

        if dedup:
            existing = self._get_by_hash(normalized_hash)
            if existing is not None:
                return existing

        try:
            with get_connection(self.db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO insights (
                        insight_id, status, insight_type, title, content, content_hash,
                        importance, source_episode_ids_json, source_memory_ids_json,
                        entities_json, metadata_json, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        insight_id,
                        insight.status,
                        insight.insight_type,
                        insight.title,
                        insight.content,
                        normalized_hash,
                        float(insight.importance),
                        _json_dumps(insight.source_episode_ids),
                        _json_dumps(insight.source_memory_ids),
                        _json_dumps(insight.entities),
                        _json_dumps(insight.metadata),
                        insight.created_at or now,
                        now,
                    ),
                )
        except sqlite3.IntegrityError as exc:
            if dedup:
                existing = self._get_by_hash(normalized_hash)
                if existing is not None:
                    return existing
            raise RuntimeError(f"Insert failed for insight {insight_id}: {exc}") from exc

        stored = self.get(insight_id)
        if stored is None:
            raise RuntimeError("Failed to add insight")
        self._audit("add", insight_id=stored.insight_id, before=None, after=stored.to_dict())
        return stored

    def get(self, insight_id: str) -> Insight | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                f"SELECT {_SELECT_COLS} FROM insights WHERE insight_id = ? LIMIT 1",
                (insight_id,),
            ).fetchone()
        if row is None:
            return None
        return _insight_from_row(row)

    def _get_by_hash(self, hash_value: str) -> Insight | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                f"SELECT {_SELECT_COLS} FROM insights WHERE content_hash = ? LIMIT 1",
                (hash_value,),
            ).fetchone()
        if row is None:
            return None
        return _insight_from_row(row)

    def list(
        self,
        *,
        status: str | None = None,
        insight_type: str | None = None,
        limit: int = 200,
    ) -> list[Insight]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if insight_type:
            clauses.append("insight_type = ?")
            params.append(insight_type)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, int(limit)))

        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT {_SELECT_COLS}
                FROM insights
                {where}
                ORDER BY importance DESC, updated_at DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [_insight_from_row(row) for row in rows]

    def search(
        self,
        query: str,
        *,
        status: str | None = "active",
        limit: int = 20,
    ) -> list[Insight]:
        """Search insights by query using SQLite FTS, ranked by textual relevance.

        Falls back to regular listing when query has no usable terms or when
        FTS query parsing fails.
        """
        terms = self._tokenize_query(query)
        if not terms:
            return self.list(status=status, limit=limit)

        match_expr = " OR ".join(terms)
        clauses: list[str] = ["insights_fts MATCH ?"]
        params: list[Any] = [match_expr]
        if status:
            clauses.append("i.status = ?")
            params.append(status)
        where = " AND ".join(clauses)
        params.append(max(1, int(limit)))

        try:
            with get_connection(self.db_path) as conn:
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    f"""
                    SELECT {_SELECT_COLS_I}
                    FROM insights AS i
                    JOIN insights_fts ON insights_fts.insight_id = i.insight_id
                    WHERE {where}
                    ORDER BY bm25(insights_fts), i.importance DESC, i.updated_at DESC
                    LIMIT ?
                    """,
                    tuple(params),
                ).fetchall()
        except sqlite3.OperationalError:
            return self.list(status=status, limit=limit)
        return [_insight_from_row(row) for row in rows]

    def edit(self, insight_id: str, **patch: Any) -> Insight:
        current = self.get(insight_id)
        if current is None:
            raise ValueError(f"Insight not found: {insight_id}")

        allowed = {
            "status",
            "insight_type",
            "title",
            "content",
            "importance",
            "source_episode_ids",
            "source_memory_ids",
            "entities",
            "metadata",
        }
        updates = {k: v for k, v in patch.items() if k in allowed}
        if not updates:
            return current

        sets: list[str] = []
        params: list[Any] = []
        now = _utc_now()

        if "content" in updates:
            sets.append("content = ?")
            params.append(str(updates["content"]))
            sets.append("content_hash = ?")
            params.append(content_hash(str(updates["content"])))

        for col in ("status", "insight_type", "title", "importance"):
            if col in updates:
                sets.append(f"{col} = ?")
                params.append(updates[col])

        for json_field in ("source_episode_ids", "source_memory_ids", "entities", "metadata"):
            if json_field in updates:
                col_name = f"{json_field}_json"
                sets.append(f"{col_name} = ?")
                value = updates[json_field]
                params.append(
                    _json_dumps(list(value) if isinstance(value, (list, set)) else dict(value))
                )

        sets.append("updated_at = ?")
        params.append(now)
        params.append(insight_id)

        with get_connection(self.db_path) as conn:
            conn.execute(
                f"UPDATE insights SET {', '.join(sets)} WHERE insight_id = ?",
                tuple(params),
            )

        updated = self.get(insight_id)
        if updated is None:
            raise RuntimeError("Failed to update insight")
        self._audit(
            "edit", insight_id=insight_id, before=current.to_dict(), after=updated.to_dict()
        )
        return updated

    def promote_to_ltm(self, insight_id: str, memory_store: Any) -> str:
        """Promote an insight to a long-term memory entry. Returns the new memory_id."""
        from brain.memory.models import LongTermMemory

        insight = self.get(insight_id)
        if insight is None:
            raise ValueError(f"Insight not found: {insight_id}")

        ltm = memory_store.ltm_add(
            LongTermMemory(
                memory_id="",
                status="active",
                category="insight",
                content=f"{insight.title}: {insight.content}",
                content_hash=content_hash(f"{insight.title}: {insight.content}"),
                importance=insight.importance,
                source_type="system_derived",
                source_episode_ids=insight.source_episode_ids,
                entities=insight.entities,
                metadata={
                    "promoted_from_insight": insight.insight_id,
                    "insight_type": insight.insight_type,
                },
            ),
            dedup=True,
        )

        merged_meta = dict(insight.metadata)
        merged_meta["promoted_to_ltm"] = ltm.memory_id
        self.edit(insight_id, metadata=merged_meta)

        return ltm.memory_id

    def _audit(
        self,
        action: str,
        *,
        insight_id: str,
        before: dict[str, Any] | None,
        after: dict[str, Any] | None,
    ) -> None:
        if self.event_log is None:
            return
        self.event_log.log_event(
            event_type="insight_mutation",
            actor="system",
            inputs={"action": action, "insight_id": insight_id},
            outputs={"before": before, "after": after},
            status="completed",
            trace_id=f"insight:{action}:{insight_id}",
            metadata={"source": "InsightStore"},
        )

    @staticmethod
    def _tokenize_query(query: str) -> list[str]:
        if not query:
            return []
        return [token for token in re.findall(r"[a-zA-Z0-9_]{2,}", query.lower())[:20]]
