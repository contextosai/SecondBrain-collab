"""SQLite-backed memory ledger store."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from brain.db.topology import StateDatabase, resolve_db_path
from brain.memory.evidence import make_source_evidence_id
from brain.memory.filters import compile_filter
from brain.memory.governance import normalize_memory_metadata
from brain.memory.models import (
    Episode,
    EpisodicEvent,
    LongTermMemory,
    MemoryLink,
    MemorySearchResult,
    SourceEvidenceSearchResult,
    SourceEvidenceUnit,
    WorkingMemoryItem,
    compute_trust_score,
    infer_situation_index,
    should_retire_for_corrections,
    ttl_for_domain,
)
from brain.memory.scoring import adaptive_lexical_score
from brain.state.db import get_connection
from brain.state.event_log import EventLog


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_dumps(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=True)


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


def _metadata_filter_sql(
    metadata_filter: dict[str, Any] | None,
    *,
    column: str = "metadata_json",
) -> tuple[list[str], list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    for raw_key, value in sorted((metadata_filter or {}).items()):
        key = str(raw_key)
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise ValueError(f"metadata filter key is not supported: {key!r}")
        path = f"$.{key}"
        if value is None:
            clauses.append(f"json_type({column}, ?) IS NULL")
            params.append(path)
        else:
            clauses.append(f"CAST(json_extract({column}, ?) AS TEXT) = ?")
            params.extend([path, str(value)])
    return clauses, params


def _normalize_content(content: str) -> str:
    return " ".join(content.strip().lower().split())


def _normalize_subject(value: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()
    return re.sub(r"\s+", " ", cleaned)


def content_hash(content: str) -> str:
    return hashlib.sha256(_normalize_content(content).encode("utf-8")).hexdigest()


def _build_fts_match_query(query: str) -> str:
    raw = query.strip()
    if not raw:
        return raw
    tokens = re.findall(r"[a-zA-Z0-9_]{2,}", raw.lower())
    if not tokens:
        return raw
    terms = [f"{token}*" for token in tokens[:16]]
    return " OR ".join(terms)


def _record_hash(payload: dict[str, Any] | None) -> str | None:
    if payload is None:
        return None
    encoded = json.dumps(payload, ensure_ascii=True, sort_keys=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _wm_from_row(row: sqlite3.Row) -> WorkingMemoryItem:
    return WorkingMemoryItem(
        session_id=str(row["session_id"]),
        memory_type=str(row["memory_type"]),
        key=str(row["key"]),
        content=str(row["content"]),
        confidence=float(row["confidence"]),
        metadata=_json_loads_dict(row["metadata_json"]),
        turn_id=row["turn_id"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        expires_at=row["expires_at"],
    )


def _ep_from_row(row: sqlite3.Row) -> Episode:
    return Episode(
        episode_id=str(row["episode_id"]),
        episode_type=str(row["episode_type"]),
        session_id=row["session_id"],
        trace_id=row["trace_id"],
        title=row["title"],
        summary=row["summary"],
        started_at=row["started_at"],
        ended_at=row["ended_at"],
        metadata=_json_loads_dict(row["metadata_json"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _ee_from_row(row: sqlite3.Row) -> EpisodicEvent:
    keys = row.keys() if hasattr(row, "keys") else []
    access_count = int(row["access_count"]) if "access_count" in keys else 0
    last_accessed_at = row["last_accessed_at"] if "last_accessed_at" in keys else None
    return EpisodicEvent(
        event_id=str(row["event_id"]),
        episode_id=str(row["episode_id"]),
        ts=str(row["ts"]),
        seq_no=int(row["seq_no"]),
        event_type=str(row["event_type"]),
        actor=str(row["actor"]),
        summary=str(row["summary"]),
        detail=_json_loads_dict(row["detail_json"]),
        entities=[str(v) for v in _json_loads_list(row["entities_json"])],
        session_id=row["session_id"],
        trace_id=row["trace_id"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        access_count=access_count,
        last_accessed_at=last_accessed_at,
    )


# Canonical column list for all LTM SELECT queries — update here when schema changes.
_LTM_SELECT_COLS = """
    memory_id, status, category, content, content_hash,
    importance, access_count, helpful_count, unhelpful_count, pinned, source_type,
    source_episode_ids_json, entities_json, metadata_json, situation_index_json,
    created_at, updated_at, last_accessed_at,
    is_static, is_forgotten, forget_after, forget_reason,
    parent_memory_id, root_memory_id, is_latest
"""


def _ltm_from_row(row: sqlite3.Row) -> LongTermMemory:
    keys = row.keys() if hasattr(row, "keys") else []
    return LongTermMemory(
        memory_id=str(row["memory_id"]),
        status=str(row["status"]),
        category=str(row["category"]),
        content=str(row["content"]),
        content_hash=str(row["content_hash"]),
        importance=float(row["importance"]),
        access_count=int(row["access_count"]),
        # Feedback counters added in migration 008 — fall back gracefully on older DBs
        helpful_count=int(row["helpful_count"] or 0) if "helpful_count" in keys else 0,
        unhelpful_count=int(row["unhelpful_count"] or 0) if "unhelpful_count" in keys else 0,
        pinned=bool(int(row["pinned"])),
        source_type=str(row["source_type"]),
        source_episode_ids=[str(v) for v in _json_loads_list(row["source_episode_ids_json"])],
        entities=[str(v) for v in _json_loads_list(row["entities_json"])],
        metadata=_json_loads_dict(row["metadata_json"]),
        # situation_index added in migration 009 — graceful fallback on older DBs
        situation_index={
            str(k): str(v) for k, v in _json_loads_dict(row["situation_index_json"]).items()
        }
        if "situation_index_json" in keys
        else {},
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        last_accessed_at=row["last_accessed_at"],
        # Lifecycle fields added in migration 046 — fall back gracefully on older DBs
        is_static=bool(int(row["is_static"] or 0)) if "is_static" in keys else False,
        is_forgotten=bool(int(row["is_forgotten"] or 0)) if "is_forgotten" in keys else False,
        forget_after=row["forget_after"] if "forget_after" in keys else None,
        forget_reason=row["forget_reason"] if "forget_reason" in keys else None,
        parent_memory_id=row["parent_memory_id"] if "parent_memory_id" in keys else None,
        root_memory_id=row["root_memory_id"] if "root_memory_id" in keys else None,
        is_latest=bool(int(row["is_latest"] if row["is_latest"] is not None else 1))
        if "is_latest" in keys
        else True,
    )


def _link_from_row(row: sqlite3.Row) -> MemoryLink:
    return MemoryLink(
        link_id=str(row["link_id"]),
        from_id=str(row["from_id"]),
        to_id=str(row["to_id"]),
        link_type=str(row["link_type"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        metadata=_json_loads_dict(row["metadata_json"]),
    )


_SOURCE_EVIDENCE_COLS = (
    "evidence_id",
    "source_type",
    "source_ref",
    "anchor",
    "content",
    "content_hash",
    "chunk_index",
    "chunk_count",
    "session_id",
    "trace_id",
    "artifact_id",
    "capture_id",
    "event_id",
    "role",
    "entities_json",
    "metadata_json",
    "created_at",
    "updated_at",
    "source_created_at",
)
_SOURCE_EVIDENCE_SELECT_COLS = ", ".join(_SOURCE_EVIDENCE_COLS)
_SOURCE_EVIDENCE_SELECT_COLS_ALIASED = ", ".join(f"e.{column}" for column in _SOURCE_EVIDENCE_COLS)


def _evidence_from_row(row: sqlite3.Row) -> SourceEvidenceUnit:
    return SourceEvidenceUnit(
        evidence_id=str(row["evidence_id"]),
        source_type=str(row["source_type"]),
        source_ref=str(row["source_ref"]),
        anchor=str(row["anchor"] or ""),
        content=str(row["content"]),
        content_hash=str(row["content_hash"]),
        chunk_index=int(row["chunk_index"] or 0),
        chunk_count=int(row["chunk_count"] or 1),
        session_id=row["session_id"],
        trace_id=row["trace_id"],
        artifact_id=row["artifact_id"],
        capture_id=row["capture_id"],
        event_id=row["event_id"],
        role=row["role"],
        entities=[str(v) for v in _json_loads_list(row["entities_json"])],
        metadata=_json_loads_dict(row["metadata_json"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        source_created_at=row["source_created_at"],
    )


# Unlike a memory the user forgot, one withdrawn for this reason may come back.
FORGET_SOURCE_CHANGED = "source file changed"


class MemoryStore:
    """Read/write memory records stored in SQLite."""

    def __init__(
        self,
        db_path: Path,
        *,
        event_log: EventLog | None = None,
        semantic_index: Any | None = None,
        source_evidence_index: Any | None = None,
    ):
        self.db_path = resolve_db_path(db_path, StateDatabase.MEMORY)
        self.event_log = event_log
        self.semantic_index = semantic_index
        self.source_evidence_index = source_evidence_index
        self._ensure_fts_update_trigger_scope()

    def _ensure_fts_update_trigger_scope(self) -> None:
        # Access bookkeeping should not churn FTS rows. Keep the FTS trigger
        # scoped to content/category/status mutations only.
        with get_connection(self.db_path) as conn:
            row = conn.execute(
                """
                SELECT 1
                FROM sqlite_master
                WHERE type = 'table' AND name = 'long_term_memories'
                LIMIT 1
                """
            ).fetchone()
            if row is None:
                return
            conn.execute("DROP TRIGGER IF EXISTS ltm_fts_update")
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS ltm_fts_update
                AFTER UPDATE OF content, category, status ON long_term_memories BEGIN
                    DELETE FROM ltm_fts WHERE memory_id = old.memory_id;
                    INSERT INTO ltm_fts(content, memory_id, category, status)
                    VALUES (new.content, new.memory_id, new.category, new.status);
                END;
                """
            )
            row = conn.execute(
                """
                SELECT 1
                FROM sqlite_master
                WHERE type = 'table' AND name = 'source_evidence_units'
                LIMIT 1
                """
            ).fetchone()
            if row is None:
                return
            conn.execute("DROP TRIGGER IF EXISTS source_evidence_fts_update")
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS source_evidence_fts_update
                AFTER UPDATE OF content, source_type, source_ref, anchor ON source_evidence_units BEGIN
                    DELETE FROM source_evidence_fts WHERE evidence_id = old.evidence_id;
                    INSERT INTO source_evidence_fts(content, evidence_id, source_type, source_ref, anchor)
                    VALUES (new.content, new.evidence_id, new.source_type, new.source_ref, new.anchor);
                END;
                """  # noqa: E501
            )

    # ------------------------------------------------------------------
    # working memory
    # ------------------------------------------------------------------
    def wm_upsert(self, item: WorkingMemoryItem) -> WorkingMemoryItem:
        now = _utc_now()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO working_memory (
                    session_id, memory_type, key, content, confidence,
                    metadata_json, turn_id, created_at, updated_at, expires_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id, memory_type, key) DO UPDATE SET
                    content = excluded.content,
                    confidence = excluded.confidence,
                    metadata_json = excluded.metadata_json,
                    turn_id = excluded.turn_id,
                    updated_at = excluded.updated_at,
                    expires_at = excluded.expires_at
                """,
                (
                    item.session_id,
                    item.memory_type,
                    item.key,
                    item.content,
                    float(item.confidence),
                    _json_dumps(item.metadata),
                    item.turn_id,
                    item.created_at or now,
                    now,
                    item.expires_at,
                ),
            )
        row = self._wm_get(item.session_id, item.memory_type, item.key)
        if row is None:
            raise RuntimeError("Failed to upsert working memory item")
        return row

    def _wm_get(self, session_id: str, memory_type: str, key: str) -> WorkingMemoryItem | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT session_id, memory_type, key, content, confidence,
                       metadata_json, turn_id, created_at, updated_at, expires_at
                FROM working_memory
                WHERE session_id = ? AND memory_type = ? AND key = ?
                LIMIT 1
                """,
                (session_id, memory_type, key),
            ).fetchone()
        if row is None:
            return None
        return _wm_from_row(row)

    def wm_list(self, session_id: str) -> list[WorkingMemoryItem]:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT session_id, memory_type, key, content, confidence,
                       metadata_json, turn_id, created_at, updated_at, expires_at
                FROM working_memory
                WHERE session_id = ?
                ORDER BY updated_at DESC, memory_type ASC, key ASC
                """,
                (session_id,),
            ).fetchall()
        return [_wm_from_row(row) for row in rows]

    def wm_list_all(self, limit: int = 50000) -> list[WorkingMemoryItem]:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT session_id, memory_type, key, content, confidence,
                       metadata_json, turn_id, created_at, updated_at, expires_at
                FROM working_memory
                ORDER BY updated_at DESC, session_id ASC, memory_type ASC, key ASC
                LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()
        return [_wm_from_row(row) for row in rows]

    def wm_delete(self, session_id: str, memory_type: str, key: str) -> None:
        with get_connection(self.db_path) as conn:
            conn.execute(
                "DELETE FROM working_memory WHERE session_id = ? AND memory_type = ? AND key = ?",
                (session_id, memory_type, key),
            )

    def wm_clear_session(self, session_id: str) -> int:
        with get_connection(self.db_path) as conn:
            cursor = conn.execute(
                "DELETE FROM working_memory WHERE session_id = ?",
                (session_id,),
            )
            return int(cursor.rowcount or 0)

    # ------------------------------------------------------------------
    # episodes + events
    # ------------------------------------------------------------------
    def ep_create(self, episode: Episode) -> Episode:
        now = _utc_now()
        episode_id = episode.episode_id or f"ep_{uuid4().hex}"
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO episodes (
                    episode_id, episode_type, session_id, trace_id, title, summary,
                    started_at, ended_at, metadata_json, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(episode_id) DO UPDATE SET
                    episode_type = excluded.episode_type,
                    session_id = excluded.session_id,
                    trace_id = excluded.trace_id,
                    title = excluded.title,
                    summary = excluded.summary,
                    started_at = excluded.started_at,
                    ended_at = excluded.ended_at,
                    metadata_json = excluded.metadata_json,
                    updated_at = excluded.updated_at
                """,
                (
                    episode_id,
                    episode.episode_type,
                    episode.session_id,
                    episode.trace_id,
                    episode.title,
                    episode.summary,
                    episode.started_at or now,
                    episode.ended_at,
                    _json_dumps(episode.metadata),
                    episode.created_at or now,
                    now,
                ),
            )
        stored = self.ep_get(episode_id)
        if stored is None:
            raise RuntimeError("Failed to persist episode")
        return stored

    def get_or_create_session_episode(
        self, session_id: str, trace_id: str | None = None
    ) -> Episode:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT episode_id, episode_type, session_id, trace_id, title, summary,
                       started_at, ended_at, metadata_json, created_at, updated_at
                FROM episodes
                WHERE session_id = ? AND episode_type = 'session'
                ORDER BY started_at DESC
                LIMIT 1
                """,
                (session_id,),
            ).fetchone()
        if row is not None:
            return _ep_from_row(row)

        created = self.ep_create(
            Episode(
                episode_id=f"ep_{uuid4().hex}",
                episode_type="session",
                session_id=session_id,
                trace_id=trace_id,
                title=f"Session {session_id}",
            )
        )
        return created

    def ep_get(self, episode_id: str) -> Episode | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT episode_id, episode_type, session_id, trace_id, title, summary,
                       started_at, ended_at, metadata_json, created_at, updated_at
                FROM episodes
                WHERE episode_id = ?
                LIMIT 1
                """,
                (episode_id,),
            ).fetchone()
        if row is None:
            return None
        return _ep_from_row(row)

    def ep_list(
        self,
        session_id: str | None = None,
        since: str | None = None,
        until: str | None = None,
        limit: int = 200,
    ) -> list[Episode]:
        clauses: list[str] = []
        params: list[Any] = []
        if session_id:
            clauses.append("session_id = ?")
            params.append(session_id)
        if since:
            clauses.append("started_at >= ?")
            params.append(since)
        if until:
            clauses.append("started_at <= ?")
            params.append(until)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, int(limit)))

        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT episode_id, episode_type, session_id, trace_id, title, summary,
                       started_at, ended_at, metadata_json, created_at, updated_at
                FROM episodes
                {where}
                ORDER BY started_at DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [_ep_from_row(row) for row in rows]

    def ee_append(self, event: EpisodicEvent) -> EpisodicEvent:
        now = _utc_now()
        event_id = event.event_id or f"ee_{uuid4().hex}"
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            seq_no = int(event.seq_no)
            if seq_no <= 0:
                row = conn.execute(
                    "SELECT COALESCE(MAX(seq_no), 0) AS max_seq FROM episodic_events WHERE episode_id = ?",  # noqa: E501
                    (event.episode_id,),
                ).fetchone()
                seq_no = int(row["max_seq"] or 0) + 1

            conn.execute(
                """
                INSERT INTO episodic_events (
                    event_id, episode_id, ts, seq_no, event_type, actor, summary,
                    detail_json, entities_json, session_id, trace_id, created_at, updated_at,
                    access_count, last_accessed_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    event.episode_id,
                    event.ts or now,
                    seq_no,
                    event.event_type,
                    event.actor,
                    event.summary,
                    _json_dumps(event.detail),
                    _json_dumps(event.entities),
                    event.session_id,
                    event.trace_id,
                    event.created_at or now,
                    event.updated_at or now,
                    0,
                    None,
                ),
            )

        stored = self.ee_get(event_id)
        if stored is None:
            raise RuntimeError("Failed to append episodic event")
        return stored

    def ee_get(self, event_id: str) -> EpisodicEvent | None:
        """Fetch a single episodic event.

        Note: this is a *pure read* — it does NOT increment ``access_count``
        or ``last_accessed_at``. Callers that want the access signal must
        call :meth:`ee_touch_access` explicitly. Silent side-effects on read
        are a frequent source of subtle bugs in promotion / decay logic, so
        the access bump is intentionally explicit.
        """
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT event_id, episode_id, ts, seq_no, event_type, actor, summary,
                       detail_json, entities_json, session_id, trace_id, created_at, updated_at,
                       access_count, last_accessed_at
                FROM episodic_events
                WHERE event_id = ?
                LIMIT 1
                """,
                (event_id,),
            ).fetchone()
        if row is None:
            return None
        return _ee_from_row(row)

    def ee_list(self, episode_id: str, limit: int = 500) -> list[EpisodicEvent]:
        """List events for an episode.

        Pure read — does NOT touch ``access_count``. See :meth:`ee_get`.
        """
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT event_id, episode_id, ts, seq_no, event_type, actor, summary,
                       detail_json, entities_json, session_id, trace_id, created_at, updated_at,
                       access_count, last_accessed_at
                FROM episodic_events
                WHERE episode_id = ?
                ORDER BY seq_no ASC
                LIMIT ?
                """,
                (episode_id, max(1, int(limit))),
            ).fetchall()
        return [_ee_from_row(row) for row in rows]

    def ee_list_all(self, limit: int = 50000) -> list[EpisodicEvent]:
        """List all episodic events (pure read; does NOT touch access_count)."""
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT event_id, episode_id, ts, seq_no, event_type, actor, summary,
                       detail_json, entities_json, session_id, trace_id, created_at, updated_at,
                       access_count, last_accessed_at
                FROM episodic_events
                ORDER BY ts DESC, seq_no DESC
                LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()
        return [_ee_from_row(row) for row in rows]

    def ee_touch_access(self, event_ids: list[str]) -> None:
        """Bulk-increment ``access_count`` and stamp ``last_accessed_at``.

        Callers must invoke this explicitly when they treat an episodic
        event as a referenced/used artifact (e.g. retrieval results, citation
        in a synthesised answer). Missing ids are silently ignored — the
        UPDATE simply matches no rows.

        Mirrors :meth:`ltm_touch_access` to keep the access-counter pattern
        symmetric across the durable and episodic tiers.
        """
        if not event_ids:
            return
        now = _utc_now()
        with get_connection(self.db_path) as conn:
            for event_id in event_ids:
                conn.execute(
                    """
                    UPDATE episodic_events
                    SET access_count = access_count + 1,
                        last_accessed_at = ?
                    WHERE event_id = ?
                    """,
                    (now, event_id),
                )

    # ------------------------------------------------------------------
    # long-term memory
    # ------------------------------------------------------------------
    def ltm_add(self, mem: LongTermMemory, *, dedup: bool = True) -> LongTermMemory:
        now = _utc_now()
        memory_id = mem.memory_id or f"ltm_{uuid4().hex}"
        normalized_hash = mem.content_hash or content_hash(mem.content)

        if dedup:
            existing = self._ltm_get_by_hash(normalized_hash)
            if existing is not None:
                if existing.is_forgotten and existing.forget_reason == FORGET_SOURCE_CHANGED:
                    # It was withdrawn because no note said it any more. Now one does.
                    return self.ltm_edit(existing.memory_id, is_forgotten=False, forget_reason=None)
                return existing

        # Populate a deterministic baseline situation_index when the caller did
        # not supply one, so new memories become situation-aware automatically.
        situation_index = dict(mem.situation_index) or infer_situation_index(
            category=mem.category, entities=mem.entities, content=mem.content
        )
        # Domain-specific freshness: volatile domains (incident, break_glass, …)
        # auto-expire so stale state cannot dominate recall. Only fills
        # forget_after when the caller left it unset and the domain has a TTL.
        forget_after = mem.forget_after
        if forget_after is None:
            ttl = ttl_for_domain(situation_index.get("domain") or mem.category)
            if ttl is not None:
                forget_after = (datetime.now(timezone.utc) + timedelta(seconds=ttl)).isoformat()
        mem = replace(
            mem,
            memory_id=memory_id,
            content_hash=normalized_hash,
            situation_index=situation_index,
            forget_after=forget_after,
        )
        metadata = normalize_memory_metadata(mem)

        try:
            with get_connection(self.db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO long_term_memories (
                        memory_id, status, category, content, content_hash,
                        importance, access_count, helpful_count, unhelpful_count,
                        pinned, source_type,
                        source_episode_ids_json, entities_json, metadata_json,
                        situation_index_json,
                        created_at, updated_at, last_accessed_at,
                        is_static, is_forgotten, forget_after, forget_reason,
                        parent_memory_id, root_memory_id, is_latest
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        memory_id,
                        mem.status,
                        mem.category,
                        mem.content,
                        normalized_hash,
                        float(mem.importance),
                        int(mem.access_count),
                        int(mem.helpful_count),
                        int(mem.unhelpful_count),
                        1 if mem.pinned else 0,
                        mem.source_type,
                        _json_dumps(mem.source_episode_ids),
                        _json_dumps(mem.entities),
                        _json_dumps(metadata),
                        _json_dumps(mem.situation_index),
                        mem.created_at or now,
                        now,
                        mem.last_accessed_at,
                        1 if mem.is_static else 0,
                        1 if mem.is_forgotten else 0,
                        mem.forget_after,
                        mem.forget_reason,
                        mem.parent_memory_id,
                        mem.root_memory_id,
                        1 if mem.is_latest else 0,
                    ),
                )
        except sqlite3.IntegrityError as exc:
            if dedup and "content_hash" in str(exc).lower():
                existing = self._ltm_get_by_hash(normalized_hash)
                if existing is not None:
                    return existing
            raise

        stored = self.ltm_get(memory_id)
        if stored is None:
            raise RuntimeError("Failed to add long-term memory")
        self._apply_preference_contradictions(stored)
        self._semantic_upsert(stored)
        self._audit_mutation("add", memory_id=stored.memory_id, before=None, after=stored.to_dict())
        return stored

    def _ltm_get_by_hash(self, value: str) -> LongTermMemory | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                f"SELECT {_LTM_SELECT_COLS} FROM long_term_memories WHERE content_hash = ? LIMIT 1",
                (value,),
            ).fetchone()
        if row is None:
            return None
        return _ltm_from_row(row)

    def ltm_get(self, memory_id: str) -> LongTermMemory | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                f"SELECT {_LTM_SELECT_COLS} FROM long_term_memories WHERE memory_id = ? LIMIT 1",
                (memory_id,),
            ).fetchone()
        if row is None:
            return None
        return _ltm_from_row(row)

    def ltm_get_many(
        self, memory_ids: list[str] | set[str] | tuple[str, ...]
    ) -> list[LongTermMemory]:
        ids = [str(memory_id) for memory_id in dict.fromkeys(memory_ids) if str(memory_id)]
        if not ids:
            return []

        found: dict[str, LongTermMemory] = {}
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            for start in range(0, len(ids), 500):
                chunk = ids[start : start + 500]
                placeholders = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"""
                    SELECT {_LTM_SELECT_COLS}
                    FROM long_term_memories
                    WHERE memory_id IN ({placeholders})
                    """,
                    tuple(chunk),
                ).fetchall()
                for row in rows:
                    mem = _ltm_from_row(row)
                    found[mem.memory_id] = mem
        return [found[memory_id] for memory_id in ids if memory_id in found]

    def ltm_list(
        self,
        category: str | None = None,
        status: str | None = None,
        sort: str = "importance",
        limit: int = 200,
        *,
        filter: dict[str, Any] | None = None,
        metadata_filter: dict[str, Any] | None = None,
    ) -> list[LongTermMemory]:
        clauses: list[str] = []
        params: list[Any] = []
        if category:
            clauses.append("category = ?")
            params.append(category)
        if status:
            clauses.append("status = ?")
            params.append(status)

        compiled = compile_filter(filter)
        if not compiled.is_empty():
            clauses.append(compiled.sql)
            params.extend(compiled.params)

        metadata_clauses, metadata_params = _metadata_filter_sql(metadata_filter)
        clauses.extend(metadata_clauses)
        params.extend(metadata_params)

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        order_by = "importance DESC, updated_at DESC"
        if sort == "recency":
            order_by = "COALESCE(last_accessed_at, updated_at, created_at) DESC, importance DESC"
        elif sort == "created":
            order_by = "created_at DESC"
        elif sort == "updated":
            order_by = "updated_at DESC"

        params.append(max(1, int(limit)))
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"SELECT {_LTM_SELECT_COLS} FROM long_term_memories {where} ORDER BY {order_by} LIMIT ?",  # noqa: E501
                tuple(params),
            ).fetchall()
        return [_ltm_from_row(row) for row in rows]

    def ltm_edit(self, memory_id: str, _action: str = "edit", **patch: Any) -> LongTermMemory:
        current = self.ltm_get(memory_id)
        if current is None:
            raise ValueError(f"Long-term memory not found: {memory_id}")

        allowed = {
            "status",
            "category",
            "content",
            "importance",
            "access_count",
            "helpful_count",
            "unhelpful_count",
            "pinned",
            "source_type",
            "source_episode_ids",
            "entities",
            "metadata",
            "situation_index",
            "last_accessed_at",
            "is_static",
            "is_forgotten",
            "forget_after",
            "forget_reason",
            "parent_memory_id",
            "root_memory_id",
            "is_latest",
        }
        updates = {k: v for k, v in patch.items() if k in allowed}
        if not updates:
            return current

        next_mem = current
        if "content" in updates:
            next_mem = replace(next_mem, content=str(updates["content"]))
            updates["content_hash"] = content_hash(next_mem.content)

        sets: list[str] = []
        params: list[Any] = []
        now = _utc_now()

        scalar_fields = [
            "status",
            "category",
            "content",
            "content_hash",
            "importance",
            "access_count",
            "helpful_count",
            "unhelpful_count",
            "source_type",
            "last_accessed_at",
            "forget_after",
            "forget_reason",
            "parent_memory_id",
            "root_memory_id",
        ]
        for field in scalar_fields:
            if field not in updates:
                continue
            sets.append(f"{field} = ?")
            params.append(updates[field])

        for bool_field in ("pinned", "is_static", "is_forgotten", "is_latest"):
            if bool_field in updates:
                sets.append(f"{bool_field} = ?")
                params.append(1 if bool(updates[bool_field]) else 0)
        if "source_episode_ids" in updates:
            sets.append("source_episode_ids_json = ?")
            params.append(_json_dumps(list(updates["source_episode_ids"])))
        if "entities" in updates:
            sets.append("entities_json = ?")
            params.append(_json_dumps(list(updates["entities"])))
        if "metadata" in updates:
            sets.append("metadata_json = ?")
            params.append(_json_dumps(dict(updates["metadata"])))
        if "situation_index" in updates:
            sets.append("situation_index_json = ?")
            params.append(
                _json_dumps({str(k): str(v) for k, v in dict(updates["situation_index"]).items()})
            )

        sets.append("updated_at = ?")
        params.append(now)
        params.append(memory_id)

        with get_connection(self.db_path) as conn:
            conn.execute(
                f"UPDATE long_term_memories SET {', '.join(sets)} WHERE memory_id = ?",
                tuple(params),
            )

        updated = self.ltm_get(memory_id)
        if updated is None:
            raise RuntimeError("Failed to update long-term memory")
        self._apply_preference_contradictions(updated)
        self._semantic_upsert(updated)
        self._audit_mutation(
            _action,
            memory_id=memory_id,
            before=current.to_dict(),
            after=updated.to_dict(),
        )
        return updated

    def ltm_delete(self, memory_id: str) -> None:
        current = self.ltm_get(memory_id)
        if current is None:
            raise ValueError(f"Long-term memory not found: {memory_id}")

        with get_connection(self.db_path) as conn:
            conn.execute("DELETE FROM long_term_memories WHERE memory_id = ?", (memory_id,))
            conn.execute(
                "DELETE FROM memory_links WHERE from_id = ? OR to_id = ?", (memory_id, memory_id)
            )

        self._semantic_delete(memory_id)
        self._audit_mutation(
            "delete",
            memory_id=memory_id,
            before=current.to_dict(),
            after=None,
        )

    def ltm_pin(self, memory_id: str, pinned: bool) -> LongTermMemory:
        action = "pin" if pinned else "unpin"
        return self.ltm_edit(memory_id, _action=action, pinned=bool(pinned))

    def ltm_reinforce(self, memory_id: str, amount: float = 0.05) -> LongTermMemory:
        current = self.ltm_get(memory_id)
        if current is None:
            raise ValueError(f"Long-term memory not found: {memory_id}")
        updated_importance = min(1.0, max(0.0, current.importance + float(amount)))
        return self.ltm_edit(memory_id, _action="reinforce", importance=updated_importance)

    def ltm_record_feedback(
        self, memory_id: str, *, helpful: bool, count: int = 1
    ) -> LongTermMemory:
        """Record helpful/unhelpful feedback on a memory, closing the trust loop.

        Increments ``helpful_count`` or ``unhelpful_count`` by ``count`` (>=1).
        The derived ``trust_score`` (see :func:`compute_trust_score`) then shifts
        the memory's rank in future retrievals. Mutation is audited like any edit.
        """
        current = self.ltm_get(memory_id)
        if current is None:
            raise ValueError(f"Long-term memory not found: {memory_id}")
        step = max(1, int(count))
        if helpful:
            patch = {"helpful_count": int(current.helpful_count) + step}
            action = "feedback_helpful"
        else:
            patch = {"unhelpful_count": int(current.unhelpful_count) + step}
            action = "feedback_unhelpful"
        updated = self.ltm_edit(memory_id, _action=action, **patch)

        # Correction-driven retirement: a corrected vote that pushes a memory past
        # the conservative trust floor makes it recall-ineligible (reversible,
        # audited) rather than leaving harmful-but-slightly-downranked memory live.
        if not helpful and should_retire_for_corrections(
            status=updated.status,
            pinned=updated.pinned,
            is_static=updated.is_static,
            helpful_count=updated.helpful_count,
            unhelpful_count=updated.unhelpful_count,
        ):
            return self._ltm_retire_for_corrections(updated)
        return updated

    def _ltm_retire_for_corrections(self, mem: LongTermMemory) -> LongTermMemory:
        """Deprecate a memory that accumulated disqualifying corrections.

        Uses the reversible ``deprecated`` lifecycle state (revive via
        :meth:`ltm_approve`) and stamps structured retirement provenance so the
        action is distinguishable from a manual deprecation and shows up in audits.
        """
        metadata = dict(mem.metadata)
        metadata["auto_retired"] = True
        metadata["retirement_trigger"] = "corrections"
        metadata["retired_at"] = _utc_now()
        metadata["retirement_reason"] = (
            f"auto-retired: trust {mem.trust_score:.2f} after "
            f"{mem.unhelpful_count} corrections / {mem.helpful_count} confirmations"
        )
        return self.ltm_edit(
            mem.memory_id,
            _action="auto_retire_corrections",
            status="deprecated",
            metadata=metadata,
        )

    def health_report(self) -> dict[str, Any]:
        """Store-level recall-health snapshot — the article's monitoring signals.

        Aggregates the durable memory store into the metrics the ContextOS article
        wants monitored: trust, stale reads, open contradictions, plus situation
        coverage and retirement/expiry hygiene. Computed over the *recallable*
        (live, active) set; reversible/retired memories are reported separately.
        Deterministic, read-only, no hot-path cost (operator-invoked).
        """
        now = datetime.now(timezone.utc)

        def _expired(forget_after: str | None) -> bool:
            if not forget_after:
                return False
            try:
                expiry = datetime.fromisoformat(str(forget_after).replace("Z", "+00:00"))
            except ValueError:
                return False
            if expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=timezone.utc)
            return now >= expiry

        live: list[LongTermMemory] = []
        forgotten = 0
        stale_uncleaned = 0
        for mem in self.ltm_list(status="active", limit=1_000_000):
            if mem.is_forgotten:
                forgotten += 1
                continue
            if _expired(mem.forget_after):
                stale_uncleaned += 1  # past TTL but not yet swept (filtered at read)
                continue
            live.append(mem)

        deprecated = self.ltm_list(status="deprecated", limit=1_000_000)
        auto_retired = sum(1 for m in deprecated if m.metadata.get("auto_retired"))
        pending = len(self.ltm_list(status="pending", limit=1_000_000))

        n = len(live)
        trusts = [compute_trust_score(m.helpful_count, m.unhelpful_count) for m in live]
        low_trust = sum(1 for t in trusts if t < 0.5)
        situated = sum(1 for m in live if m.situation_index)
        pinned = sum(1 for m in live if m.pinned)
        static = sum(1 for m in live if m.is_static)

        live_ids = {m.memory_id for m in live}
        contradicted: set[str] = set()
        for link in self.link_list(link_type="contradicts"):
            if link.from_id in live_ids:
                contradicted.add(link.from_id)
            if link.to_id in live_ids:
                contradicted.add(link.to_id)

        def _rate(numerator: int) -> float:
            return round(numerator / n, 6) if n else 0.0

        return {
            "active": n,
            "pending": pending,
            "deprecated": len(deprecated),
            "auto_retired": auto_retired,
            "forgotten": forgotten,
            "stale_uncleaned": stale_uncleaned,
            "pinned": pinned,
            "static": static,
            "mean_trust": round(sum(trusts) / n, 6) if n else 0.0,
            "low_trust": low_trust,
            "stale_read_rate": _rate(low_trust),
            "open_contradictions": len(contradicted),
            "contradiction_rate": _rate(len(contradicted)),
            "situated": situated,
            "situation_coverage": _rate(situated),
        }

    def ltm_deprecate(self, memory_id: str, reason: str) -> LongTermMemory:
        current = self.ltm_get(memory_id)
        if current is None:
            raise ValueError(f"Long-term memory not found: {memory_id}")
        merged_metadata = dict(current.metadata)
        merged_metadata["deprecation_reason"] = reason
        merged_metadata["deprecated_at"] = _utc_now()
        return self.ltm_edit(
            memory_id, _action="deprecate", status="deprecated", metadata=merged_metadata
        )

    def ltm_approve(self, memory_id: str) -> LongTermMemory:
        return self.ltm_edit(memory_id, _action="approve", status="active")

    def ltm_forget(
        self,
        memory_id: str,
        *,
        reason: str = "",
        superseded_by: str | None = None,
    ) -> LongTermMemory:
        """Soft-delete: mark a memory as forgotten without destroying the audit trail.

        If superseded_by is given, the forgotten memory's is_latest flag is cleared
        and the new memory's parent_memory_id is expected to point back to this one.
        """
        patch: dict[str, Any] = {
            "is_forgotten": True,
            "forget_reason": reason or None,
        }
        if superseded_by is not None:
            patch["is_latest"] = False
        return self.ltm_edit(memory_id, _action="forget", **patch)

    def ltm_from_capture(self, capture_id: str) -> list[LongTermMemory]:
        """Return the memories first learned from a capture, forgotten ones included."""
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"SELECT {_LTM_SELECT_COLS} FROM long_term_memories "
                "WHERE json_extract(metadata_json, '$.capture_id') = ?",
                (capture_id,),
            ).fetchall()
        return [_ltm_from_row(row) for row in rows]

    def ltm_forget_by_content(
        self,
        content: str,
        *,
        reason: str = "",
        similarity_threshold: float = 0.85,
    ) -> LongTermMemory | None:
        """Soft-delete by content string.

        Tries exact hash match first. Falls back to semantic search with
        similarity_threshold (default 0.85) to avoid false-positive deletions.
        Returns the forgotten memory or None if no confident match was found.
        """
        # 1. Exact match via content hash
        normalized = content_hash(content)
        exact = self._ltm_get_by_hash(normalized)
        if exact is not None:
            return self.ltm_forget(exact.memory_id, reason=reason)

        # 2. Semantic fallback — only act if score exceeds threshold
        if self.semantic_index is not None:
            candidates = self.semantic_index.search(content, top_k=5)
            best = next(
                (c for c in candidates if c.score >= similarity_threshold),
                None,
            )
            if best is not None:
                mem = self.ltm_get(best.memory_id)
                if mem is not None:
                    return self.ltm_forget(mem.memory_id, reason=reason)

        return None

    def ltm_supersede(
        self,
        old_memory_id: str,
        new_content: str,
        *,
        category: str | None = None,
        importance: float | None = None,
        reason: str = "",
    ) -> LongTermMemory:
        """Replace a memory with a new version, preserving the version chain.

        The old memory is soft-deleted (is_latest=False), and the new memory's
        parent_memory_id points back to it.  root_memory_id propagates from the
        old memory so the full chain remains traceable.
        """
        old = self.ltm_get(old_memory_id)
        if old is None:
            raise ValueError(f"Long-term memory not found: {old_memory_id}")

        # Soft-delete the old version
        self.ltm_forget(old_memory_id, reason=reason or "superseded", superseded_by="pending")

        root_id = old.root_memory_id or old.memory_id
        new_mem = LongTermMemory(
            memory_id=f"ltm_{uuid4().hex}",
            status=old.status,
            category=category or old.category,
            content=new_content,
            content_hash=content_hash(new_content),
            importance=importance if importance is not None else old.importance,
            pinned=old.pinned,
            source_type=old.source_type,
            is_static=old.is_static,
            parent_memory_id=old_memory_id,
            root_memory_id=root_id,
            is_latest=True,
        )
        created = self.ltm_add(new_mem, dedup=False)
        # Back-fill superseded_by on the old record now that we have the new ID
        self.ltm_edit(old_memory_id, _action="forget", is_latest=False)
        return created

    def ltm_existing_hashes(self, hashes: list[str]) -> set[str]:
        """Return the subset of ``hashes`` that are already in the store.

        Lets ingest pipelines skip the expensive embedding call for chunks
        that have not changed since the last index pass. SQLite has a hard
        limit on bound parameters per query, so we batch in 500s.

        Memories withdrawn with an edited note are left out, so that ``ltm_add``
        gets to bring them back when a note says the same again.
        """
        if not hashes:
            return set()
        unique = list({h for h in hashes if h})
        if not unique:
            return set()
        found: set[str] = set()
        with get_connection(self.db_path) as conn:
            for start in range(0, len(unique), 500):
                batch = unique[start : start + 500]
                placeholders = ",".join(["?"] * len(batch))
                rows = conn.execute(
                    f"SELECT content_hash FROM long_term_memories "
                    f"WHERE content_hash IN ({placeholders}) "
                    "AND NOT (is_forgotten = 1 AND forget_reason IS ?)",
                    (*batch, FORGET_SOURCE_CHANGED),
                ).fetchall()
                found.update(str(row[0]) for row in rows if row[0])
        return found

    def ltm_touch_access(self, memory_ids: list[str]) -> None:
        if not memory_ids:
            return
        now = _utc_now()
        with get_connection(self.db_path) as conn:
            for memory_id in memory_ids:
                conn.execute(
                    """
                    UPDATE long_term_memories
                    SET access_count = access_count + 1,
                        last_accessed_at = ?
                    WHERE memory_id = ?
                    """,
                    (now, memory_id),
                )

    def ltm_search_fts(
        self,
        query: str,
        top_k: int,
        category: str | None = None,
        status: str | None = None,
        metadata_filter: dict[str, Any] | None = None,
        memory_ids: list[str] | set[str] | tuple[str, ...] | None = None,
    ) -> list[MemorySearchResult]:
        if not query.strip():
            return []

        match_query = _build_fts_match_query(query)
        clauses = ["ltm_fts MATCH ?"]
        params: list[Any] = [match_query]
        scoped_ids = [str(memory_id) for memory_id in dict.fromkeys(memory_ids or [])]
        if category:
            clauses.append("l.category = ?")
            params.append(category)
        if status:
            clauses.append("l.status = ?")
            params.append(status)
        if scoped_ids:
            placeholders = ",".join("?" for _ in scoped_ids)
            clauses.append(f"l.memory_id IN ({placeholders})")
            params.extend(scoped_ids)
        metadata_clauses, metadata_params = _metadata_filter_sql(
            metadata_filter,
            column="l.metadata_json",
        )
        clauses.extend(metadata_clauses)
        params.extend(metadata_params)
        where = " AND ".join(clauses)
        params.append(max(1, int(top_k)))

        sql = f"""
            SELECT l.memory_id, l.content, l.category, l.status, bm25(ltm_fts) AS rank
            FROM ltm_fts
            JOIN long_term_memories AS l ON l.memory_id = ltm_fts.memory_id
            WHERE {where}
            ORDER BY rank ASC, l.memory_id ASC
            LIMIT ?
        """

        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            try:
                rows = conn.execute(sql, tuple(params)).fetchall()
            except sqlite3.OperationalError:
                # Fallback when MATCH query parsing fails on malformed input.
                fallback_clauses = ["content LIKE ?"]
                fallback_params: list[Any] = [f"%{query.strip()}%"]
                if category:
                    fallback_clauses.append("category = ?")
                    fallback_params.append(category)
                if status:
                    fallback_clauses.append("status = ?")
                    fallback_params.append(status)
                if scoped_ids:
                    placeholders = ",".join("?" for _ in scoped_ids)
                    fallback_clauses.append(f"memory_id IN ({placeholders})")
                    fallback_params.extend(scoped_ids)
                fallback_metadata_clauses, fallback_metadata_params = _metadata_filter_sql(
                    metadata_filter,
                    column="metadata_json",
                )
                fallback_clauses.extend(fallback_metadata_clauses)
                fallback_params.extend(fallback_metadata_params)
                fallback_params.append(max(1, int(top_k)))
                fallback_sql = """
                    SELECT memory_id, content, category, status
                    FROM long_term_memories
                    WHERE {where}
                    ORDER BY updated_at DESC
                    LIMIT ?
                """.format(where=" AND ".join(fallback_clauses))
                rows = conn.execute(fallback_sql, tuple(fallback_params)).fetchall()
                return [
                    MemorySearchResult(
                        memory_id=str(row["memory_id"]),
                        score=0.4,
                        source="fts_fallback",
                        content=str(row["content"]),
                        category=str(row["category"]),
                        status=str(row["status"]),
                        reason="fallback LIKE match",
                    )
                    for row in rows
                ]

        results: list[MemorySearchResult] = []
        for row in rows:
            rank = float(row["rank"]) if row["rank"] is not None else 1.0
            # SQLite FTS5 bm25() returns negative values (lower = better match);
            # take the magnitude and feed it through a query-length-adaptive
            # sigmoid so short keyword queries and long sentence queries land
            # in the same comparable [0, 1] band.
            score = adaptive_lexical_score(abs(rank), query)
            results.append(
                MemorySearchResult(
                    memory_id=str(row["memory_id"]),
                    score=score,
                    source="fts",
                    content=str(row["content"]),
                    category=str(row["category"]),
                    status=str(row["status"]),
                    reason="fts bm25",
                )
            )
        return results

    # ------------------------------------------------------------------
    # source evidence
    # ------------------------------------------------------------------
    def source_evidence_upsert(
        self,
        unit: SourceEvidenceUnit,
        *,
        dedup: bool = True,
    ) -> SourceEvidenceUnit:
        content = unit.content.strip()
        if not content:
            raise ValueError("Source evidence content cannot be empty")
        now = _utc_now()
        normalized_hash = unit.content_hash or content_hash(content)
        chunk_index = max(0, int(unit.chunk_index))
        evidence_id = unit.evidence_id or make_source_evidence_id(
            unit.source_ref,
            chunk_index,
            normalized_hash,
        )

        if dedup:
            existing = self._source_evidence_get_by_source_hash(
                unit.source_ref,
                chunk_index,
                normalized_hash,
            )
            if existing is not None:
                return existing

        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO source_evidence_units (
                    evidence_id, source_type, source_ref, anchor, content, content_hash,
                    chunk_index, chunk_count, session_id, trace_id, artifact_id, capture_id,
                    event_id, role, entities_json, metadata_json, created_at, updated_at,
                    source_created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(evidence_id) DO UPDATE SET
                    source_type = excluded.source_type,
                    source_ref = excluded.source_ref,
                    anchor = excluded.anchor,
                    content = excluded.content,
                    content_hash = excluded.content_hash,
                    chunk_index = excluded.chunk_index,
                    chunk_count = excluded.chunk_count,
                    session_id = excluded.session_id,
                    trace_id = excluded.trace_id,
                    artifact_id = excluded.artifact_id,
                    capture_id = excluded.capture_id,
                    event_id = excluded.event_id,
                    role = excluded.role,
                    entities_json = excluded.entities_json,
                    metadata_json = excluded.metadata_json,
                    updated_at = excluded.updated_at,
                    source_created_at = excluded.source_created_at
                """,
                (
                    evidence_id,
                    unit.source_type,
                    unit.source_ref,
                    unit.anchor,
                    content,
                    normalized_hash,
                    chunk_index,
                    max(1, int(unit.chunk_count)),
                    unit.session_id,
                    unit.trace_id,
                    unit.artifact_id,
                    unit.capture_id,
                    unit.event_id,
                    unit.role,
                    _json_dumps(unit.entities),
                    _json_dumps(unit.metadata),
                    unit.created_at or now,
                    now,
                    unit.source_created_at,
                ),
            )

        stored = self.source_evidence_get(evidence_id)
        if stored is None:
            raise RuntimeError("Failed to upsert source evidence")
        self._source_evidence_semantic_upsert(stored)
        return stored

    def source_evidence_delete_capture(self, capture_id: str) -> None:
        """Delete the excerpts kept from a capture. The capture itself keeps the text."""
        with get_connection(self.db_path) as conn:
            rows = conn.execute(
                "SELECT evidence_id FROM source_evidence_units WHERE capture_id = ?", (capture_id,)
            ).fetchall()
            conn.execute("DELETE FROM source_evidence_units WHERE capture_id = ?", (capture_id,))
        if self.source_evidence_index is not None:
            for row in rows:
                self.source_evidence_index.delete(row[0])

    def _source_evidence_get_by_source_hash(
        self,
        source_ref: str,
        chunk_index: int,
        value: str,
    ) -> SourceEvidenceUnit | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                f"""
                SELECT {_SOURCE_EVIDENCE_SELECT_COLS}
                FROM source_evidence_units
                WHERE source_ref = ? AND chunk_index = ? AND content_hash = ?
                LIMIT 1
                """,
                (source_ref, int(chunk_index), value),
            ).fetchone()
        if row is None:
            return None
        return _evidence_from_row(row)

    def source_evidence_get(self, evidence_id: str) -> SourceEvidenceUnit | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                f"""
                SELECT {_SOURCE_EVIDENCE_SELECT_COLS}
                FROM source_evidence_units
                WHERE evidence_id = ?
                LIMIT 1
                """,
                (evidence_id,),
            ).fetchone()
        if row is None:
            return None
        return _evidence_from_row(row)

    def source_evidence_list(
        self,
        *,
        source_ref: str | None = None,
        source_type: str | None = None,
        session_id: str | None = None,
        limit: int = 200,
    ) -> list[SourceEvidenceUnit]:
        clauses: list[str] = []
        params: list[Any] = []
        if source_ref:
            clauses.append("source_ref = ?")
            params.append(source_ref)
        if source_type:
            clauses.append("source_type = ?")
            params.append(source_type)
        if session_id:
            clauses.append("session_id = ?")
            params.append(session_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        order_by = (
            "chunk_index ASC, evidence_id ASC"
            if source_ref
            else "updated_at DESC, source_ref ASC, chunk_index ASC"
        )
        params.append(max(1, int(limit)))
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT {_SOURCE_EVIDENCE_SELECT_COLS}
                FROM source_evidence_units
                {where}
                ORDER BY {order_by}
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [_evidence_from_row(row) for row in rows]

    def source_evidence_existing_hashes(
        self,
        hashes: list[str],
        *,
        source_ref: str | None = None,
    ) -> set[str]:
        if not hashes:
            return set()
        unique = list({h for h in hashes if h})
        if not unique:
            return set()
        found: set[str] = set()
        with get_connection(self.db_path) as conn:
            for start in range(0, len(unique), 500):
                batch = unique[start : start + 500]
                placeholders = ",".join(["?"] * len(batch))
                params: list[Any] = list(batch)
                source_clause = ""
                if source_ref:
                    source_clause = " AND source_ref = ?"
                    params.append(source_ref)
                rows = conn.execute(
                    f"""
                    SELECT content_hash
                    FROM source_evidence_units
                    WHERE content_hash IN ({placeholders}){source_clause}
                    """,
                    tuple(params),
                ).fetchall()
                found.update(str(row[0]) for row in rows if row[0])
        return found

    def source_evidence_search_fts(
        self,
        query: str,
        top_k: int,
        *,
        source_type: str | None = None,
        source_ref: str | None = None,
    ) -> list[SourceEvidenceSearchResult]:
        if not query.strip():
            return []

        match_query = _build_fts_match_query(query)
        clauses = ["source_evidence_fts MATCH ?"]
        params: list[Any] = [match_query]
        if source_type:
            clauses.append("e.source_type = ?")
            params.append(source_type)
        if source_ref:
            clauses.append("e.source_ref = ?")
            params.append(source_ref)
        where = " AND ".join(clauses)
        params.append(max(1, int(top_k)))

        sql = f"""
            SELECT {_SOURCE_EVIDENCE_SELECT_COLS_ALIASED},
                   bm25(source_evidence_fts) AS rank
            FROM source_evidence_fts
            JOIN source_evidence_units AS e ON e.evidence_id = source_evidence_fts.evidence_id
            WHERE {where}
            ORDER BY rank ASC, e.evidence_id ASC
            LIMIT ?
        """

        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            try:
                rows = conn.execute(sql, tuple(params)).fetchall()
            except sqlite3.OperationalError:
                fallback_clauses = ["content LIKE ?"]
                fallback_params: list[Any] = [f"%{query.strip()}%"]
                if source_type:
                    fallback_clauses.append("source_type = ?")
                    fallback_params.append(source_type)
                if source_ref:
                    fallback_clauses.append("source_ref = ?")
                    fallback_params.append(source_ref)
                fallback_params.append(max(1, int(top_k)))
                rows = conn.execute(
                    f"""
                    SELECT {_SOURCE_EVIDENCE_SELECT_COLS}
                    FROM source_evidence_units
                    WHERE {" AND ".join(fallback_clauses)}
                    ORDER BY updated_at DESC
                    LIMIT ?
                    """,
                    tuple(fallback_params),
                ).fetchall()
                return [
                    SourceEvidenceSearchResult(
                        evidence_id=str(row["evidence_id"]),
                        source_ref=str(row["source_ref"]),
                        anchor=str(row["anchor"] or ""),
                        score=0.4,
                        match_type="fts_fallback",
                        neighbor_span=(int(row["chunk_index"] or 0), int(row["chunk_index"] or 0)),
                        why_used="fallback LIKE match",
                        content=str(row["content"]),
                        source_type=str(row["source_type"]),
                        chunk_index=int(row["chunk_index"] or 0),
                        entities=[str(v) for v in _json_loads_list(row["entities_json"])],
                        metadata=_json_loads_dict(row["metadata_json"]),
                    )
                    for row in rows
                ]

        results: list[SourceEvidenceSearchResult] = []
        for row in rows:
            rank = float(row["rank"]) if row["rank"] is not None else 1.0
            score = adaptive_lexical_score(abs(rank), query)
            chunk_index = int(row["chunk_index"] or 0)
            results.append(
                SourceEvidenceSearchResult(
                    evidence_id=str(row["evidence_id"]),
                    source_ref=str(row["source_ref"]),
                    anchor=str(row["anchor"] or ""),
                    score=score,
                    match_type="fts",
                    neighbor_span=(chunk_index, chunk_index),
                    why_used="keyword match",
                    content=str(row["content"]),
                    source_type=str(row["source_type"]),
                    chunk_index=chunk_index,
                    entities=[str(v) for v in _json_loads_list(row["entities_json"])],
                    metadata=_json_loads_dict(row["metadata_json"]),
                )
            )
        return results

    def source_evidence_neighbors(
        self,
        unit: SourceEvidenceUnit,
        *,
        radius: int = 1,
    ) -> list[SourceEvidenceUnit]:
        radius = max(0, int(radius))
        start = max(0, unit.chunk_index - radius)
        end = unit.chunk_index + radius
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT {_SOURCE_EVIDENCE_SELECT_COLS}
                FROM source_evidence_units
                WHERE source_ref = ? AND chunk_index BETWEEN ? AND ?
                ORDER BY chunk_index ASC, evidence_id ASC
                """,
                (unit.source_ref, start, end),
            ).fetchall()
        return [_evidence_from_row(row) for row in rows]

    def source_evidence_rebuild_fts(self) -> int:
        with get_connection(self.db_path) as conn:
            conn.execute("DELETE FROM source_evidence_fts")
            conn.execute(
                """
                INSERT INTO source_evidence_fts(content, evidence_id, source_type, source_ref, anchor)
                SELECT content, evidence_id, source_type, source_ref, anchor
                FROM source_evidence_units
                """  # noqa: E501
            )
            count = int(
                conn.execute("SELECT COUNT(*) FROM source_evidence_units").fetchone()[0] or 0
            )
        return count

    def source_evidence_stats(self) -> dict[str, Any]:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            type_rows = conn.execute(
                """
                SELECT source_type, COUNT(*) AS count
                FROM source_evidence_units
                GROUP BY source_type
                ORDER BY source_type ASC
                """
            ).fetchall()
            total = int(
                conn.execute("SELECT COUNT(*) FROM source_evidence_units").fetchone()[0] or 0
            )
            source_count = int(
                conn.execute(
                    "SELECT COUNT(DISTINCT source_ref) FROM source_evidence_units"
                ).fetchone()[0]
                or 0
            )
            latest = conn.execute("SELECT MAX(updated_at) FROM source_evidence_units").fetchone()[0]
        return {
            "source_evidence_total": total,
            "source_evidence_source_count": source_count,
            "source_evidence_by_type": {
                str(row["source_type"]): int(row["count"]) for row in type_rows
            },
            "source_evidence_latest_updated_at": latest,
        }

    # ------------------------------------------------------------------
    # links
    # ------------------------------------------------------------------
    def link_add(self, link: MemoryLink) -> MemoryLink:
        now = _utc_now()
        link_id = link.link_id or f"ml_{uuid4().hex}"
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO memory_links (link_id, from_id, to_id, link_type, created_at, updated_at, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(from_id, to_id, link_type) DO UPDATE SET
                    metadata_json = excluded.metadata_json,
                    updated_at = excluded.updated_at
                """,  # noqa: E501
                (
                    link_id,
                    link.from_id,
                    link.to_id,
                    link.link_type,
                    link.created_at or now,
                    link.updated_at or now,
                    _json_dumps(link.metadata),
                ),
            )

        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT link_id, from_id, to_id, link_type, created_at, updated_at, metadata_json
                FROM memory_links
                WHERE from_id = ? AND to_id = ? AND link_type = ?
                LIMIT 1
                """,
                (link.from_id, link.to_id, link.link_type),
            ).fetchone()
        if row is None:
            raise RuntimeError("Failed to persist memory link")
        return _link_from_row(row)

    def link_list(
        self,
        from_id: str | None = None,
        to_id: str | None = None,
        link_type: str | None = None,
    ) -> list[MemoryLink]:
        clauses: list[str] = []
        params: list[Any] = []
        if from_id:
            clauses.append("from_id = ?")
            params.append(from_id)
        if to_id:
            clauses.append("to_id = ?")
            params.append(to_id)
        if link_type:
            clauses.append("link_type = ?")
            params.append(link_type)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT link_id, from_id, to_id, link_type, created_at, updated_at, metadata_json
                FROM memory_links
                {where}
                ORDER BY created_at DESC
                """,
                tuple(params),
            ).fetchall()
        return [_link_from_row(row) for row in rows]

    def link_list_for_seeds(
        self,
        seed_ids: list[str],
        *,
        skip_link_types: frozenset[str] | None = None,
    ) -> list[MemoryLink]:
        """Return all links touching any of seed_ids in two IN-clause queries.

        Prefer this over calling link_list per seed to avoid O(N) round-trips.
        """
        if not seed_ids:
            return []
        id_ph = ",".join("?" * len(seed_ids))
        params: list[Any] = list(seed_ids) + list(seed_ids)
        skip_clause = ""
        if skip_link_types:
            type_ph = ",".join("?" * len(skip_link_types))
            skip_clause = f" AND link_type NOT IN ({type_ph})"
            params.extend(sorted(skip_link_types))
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT link_id, from_id, to_id, link_type, created_at, updated_at, metadata_json
                FROM memory_links
                WHERE (from_id IN ({id_ph}) OR to_id IN ({id_ph})){skip_clause}
                ORDER BY created_at DESC
                """,
                tuple(params),
            ).fetchall()
        return [_link_from_row(row) for row in rows]

    # ------------------------------------------------------------------
    # stats
    # ------------------------------------------------------------------
    def stats(self) -> dict[str, Any]:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            status_rows = conn.execute(
                "SELECT status, COUNT(*) AS count FROM long_term_memories GROUP BY status"
            ).fetchall()
            category_rows = conn.execute(
                "SELECT category, COUNT(*) AS count FROM long_term_memories GROUP BY category"
            ).fetchall()
            pinned_count = int(
                conn.execute("SELECT COUNT(*) FROM long_term_memories WHERE pinned = 1").fetchone()[
                    0
                ]
                or 0
            )
            avg_importance = float(
                conn.execute(
                    "SELECT COALESCE(AVG(importance), 0) FROM long_term_memories"
                ).fetchone()[0]
                or 0.0
            )
            wm_count = int(conn.execute("SELECT COUNT(*) FROM working_memory").fetchone()[0] or 0)
            ep_count = int(conn.execute("SELECT COUNT(*) FROM episodes").fetchone()[0] or 0)
            ee_count = int(conn.execute("SELECT COUNT(*) FROM episodic_events").fetchone()[0] or 0)

        payload = {
            "wm_count": wm_count,
            "episode_count": ep_count,
            "episodic_event_count": ee_count,
            "ltm_total": sum(int(row["count"]) for row in status_rows),
            "ltm_by_status": {str(row["status"]): int(row["count"]) for row in status_rows},
            "ltm_by_category": {str(row["category"]): int(row["count"]) for row in category_rows},
            "pinned_count": pinned_count,
            "avg_importance": round(avg_importance, 4),
        }
        payload.update(self.source_evidence_stats())
        return payload

    # ------------------------------------------------------------------
    # internal side effects
    # ------------------------------------------------------------------
    def _audit_mutation(
        self,
        action: str,
        *,
        memory_id: str,
        before: dict[str, Any] | None,
        after: dict[str, Any] | None,
    ) -> None:
        if self.event_log is None:
            return
        before_hash = _record_hash(before)
        after_hash = _record_hash(after)
        self.event_log.log_event(
            event_type="memory_mutation",
            actor="system",
            inputs={
                "action": action,
                "memory_id": memory_id,
                "before_hash": before_hash,
                "after_hash": after_hash,
            },
            outputs={
                "before": before,
                "after": after,
            },
            status="completed",
            trace_id=f"memory:{action}:{memory_id}",
            metadata={
                "source": "MemoryStore",
            },
        )

    def _semantic_upsert(self, mem: LongTermMemory) -> None:
        if self.semantic_index is None:
            return
        try:
            self.semantic_index.upsert(mem)
        except Exception:
            return

    def _semantic_delete(self, memory_id: str) -> None:
        if self.semantic_index is None:
            return
        try:
            self.semantic_index.delete(memory_id)
        except Exception:
            return

    def _source_evidence_semantic_upsert(self, unit: SourceEvidenceUnit) -> None:
        if self.source_evidence_index is None:
            return
        try:
            self.source_evidence_index.upsert(unit)
        except Exception:
            return

    def ltm_audit_merge(
        self,
        *,
        canonical_before: LongTermMemory,
        other_before: LongTermMemory,
        canonical_after: LongTermMemory,
        other_after: LongTermMemory | None,
    ) -> None:
        self._audit_mutation(
            "merge",
            memory_id=canonical_after.memory_id,
            before={
                "canonical": canonical_before.to_dict(),
                "other": other_before.to_dict(),
            },
            after={
                "canonical": canonical_after.to_dict(),
                "other": other_after.to_dict()
                if other_after is not None
                else {"memory_id": other_before.memory_id},
            },
        )

    def _preference_signal(self, content: str) -> tuple[str, str] | None:
        text = content.strip().lower()
        if ":" not in text:
            return None
        label, raw_subject = text.split(":", 1)
        label = label.strip()
        subject = _normalize_subject(raw_subject)
        if not subject:
            return None
        if label in {"prefers", "always_use"}:
            return ("positive", subject)
        if label in {"avoid", "dislikes"}:
            return ("negative", subject)
        return None

    def _apply_preference_contradictions(self, mem: LongTermMemory) -> None:
        if mem.category != "preference" or mem.status != "active":
            return
        incoming = self._preference_signal(mem.content)
        if incoming is None:
            return
        incoming_polarity, incoming_subject = incoming
        if mem.source_type != "user_stated":
            return

        candidates = self.ltm_list(
            category="preference", status="active", sort="updated", limit=50000
        )
        for existing in candidates:
            if existing.memory_id == mem.memory_id:
                continue
            parsed = self._preference_signal(existing.content)
            if parsed is None:
                continue
            polarity, subject = parsed
            if subject != incoming_subject or polarity == incoming_polarity:
                continue

            self.link_add(
                MemoryLink(
                    link_id="",
                    from_id=mem.memory_id,
                    to_id=existing.memory_id,
                    link_type="contradicts",
                    metadata={"reason": "opposing preference signal"},
                )
            )
            self.ltm_deprecate(existing.memory_id, reason=f"Contradicted by {mem.memory_id}")
