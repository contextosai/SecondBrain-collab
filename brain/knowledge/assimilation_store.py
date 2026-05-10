"""SQLite store for the knowledge assimilation lifecycle."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from brain.db.topology import StateDatabase, resolve_db_path
from brain.state.db import get_connection

from .maturity import score_knowledge_maturity
from .schemas import (
    ImplementationType,
    KnowledgeMaturity,
    KnowledgeSource,
    MananRecord,
    NididhyasanRecord,
    ShravanRecord,
    SourceAuthority,
)


class KnowledgeAssimilationStore:
    """CRUD store for Shravan, Manan, and Nididhyasan records."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)

    def _conn(self):
        return get_connection(self.db_path, wal_mode=True)

    def save_shravan(self, record: ShravanRecord) -> ShravanRecord:
        if record.capture_id:
            existing = self.get_shravan(record.capture_id)
            if existing is not None:
                record.shravan_id = existing.shravan_id
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO knowledge_shravan_records (
                    shravan_id, capture_id, source_type, source_title, source_authority,
                    source_lineage, source_ref, trust_score, freshness_score, relevance_score,
                    raw_content, initial_summary, why_it_matters, open_questions_json,
                    metadata_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
                ON CONFLICT(shravan_id) DO UPDATE SET
                    capture_id=excluded.capture_id,
                    source_type=excluded.source_type,
                    source_title=excluded.source_title,
                    source_authority=excluded.source_authority,
                    source_lineage=excluded.source_lineage,
                    source_ref=excluded.source_ref,
                    trust_score=excluded.trust_score,
                    freshness_score=excluded.freshness_score,
                    relevance_score=excluded.relevance_score,
                    raw_content=excluded.raw_content,
                    initial_summary=excluded.initial_summary,
                    why_it_matters=excluded.why_it_matters,
                    open_questions_json=excluded.open_questions_json,
                    metadata_json=excluded.metadata_json,
                    updated_at=excluded.updated_at
                """,
                (
                    record.shravan_id,
                    record.capture_id,
                    record.source.type,
                    record.source.title,
                    record.source.authority_level.value,
                    record.source.lineage,
                    record.source.source_ref,
                    float(record.source.trust_score),
                    float(record.source.freshness_score),
                    float(record.source.relevance_score),
                    record.raw_content,
                    record.initial_summary,
                    record.why_it_matters,
                    json.dumps(record.open_questions),
                    json.dumps(record.metadata),
                ),
            )
        return self.get_shravan(record.shravan_id) or record

    def save_manan(self, record: MananRecord) -> MananRecord:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO knowledge_manan_records (
                    manan_id, shravan_id, core_claims_json, questions_json,
                    counterpoints_json, connections_json, resolved_understanding,
                    principles_json, metadata_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
                ON CONFLICT(manan_id) DO UPDATE SET
                    shravan_id=excluded.shravan_id,
                    core_claims_json=excluded.core_claims_json,
                    questions_json=excluded.questions_json,
                    counterpoints_json=excluded.counterpoints_json,
                    connections_json=excluded.connections_json,
                    resolved_understanding=excluded.resolved_understanding,
                    principles_json=excluded.principles_json,
                    metadata_json=excluded.metadata_json,
                    updated_at=excluded.updated_at
                """,
                (
                    record.manan_id,
                    record.linked_shravan_id,
                    json.dumps(record.core_claims),
                    json.dumps(record.questions),
                    json.dumps(record.counterpoints),
                    json.dumps(record.connections),
                    record.resolved_understanding,
                    json.dumps(record.principles),
                    json.dumps(record.metadata),
                ),
            )
        return self.get_manan(record.manan_id) or record

    def save_nididhyasan(self, record: NididhyasanRecord) -> NididhyasanRecord:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO knowledge_nididhyasan_records (
                    nididhyasan_id, manan_id, implementation_type, action_json,
                    practice_loop_json, memory_upgrade_json, metadata_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, datetime('now'))
                ON CONFLICT(nididhyasan_id) DO UPDATE SET
                    manan_id=excluded.manan_id,
                    implementation_type=excluded.implementation_type,
                    action_json=excluded.action_json,
                    practice_loop_json=excluded.practice_loop_json,
                    memory_upgrade_json=excluded.memory_upgrade_json,
                    metadata_json=excluded.metadata_json,
                    updated_at=excluded.updated_at
                """,
                (
                    record.nididhyasan_id,
                    record.linked_manan_id,
                    record.implementation_type.value,
                    json.dumps(record.action),
                    json.dumps(record.practice_loop),
                    json.dumps(record.memory_upgrade),
                    json.dumps(record.metadata),
                ),
            )
        return self.get_nididhyasan(record.nididhyasan_id) or record

    def get_shravan(self, id_or_capture_id: str) -> ShravanRecord | None:
        with self._conn() as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT * FROM knowledge_shravan_records
                WHERE shravan_id = ? OR capture_id = ?
                LIMIT 1
                """,
                (id_or_capture_id, id_or_capture_id),
            ).fetchone()
        return _row_to_shravan(row) if row else None

    def get_manan(self, manan_id: str) -> MananRecord | None:
        with self._conn() as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM knowledge_manan_records WHERE manan_id = ? LIMIT 1",
                (manan_id,),
            ).fetchone()
        return _row_to_manan(row) if row else None

    def get_nididhyasan(self, nididhyasan_id: str) -> NididhyasanRecord | None:
        with self._conn() as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT * FROM knowledge_nididhyasan_records
                WHERE nididhyasan_id = ? LIMIT 1
                """,
                (nididhyasan_id,),
            ).fetchone()
        return _row_to_nididhyasan(row) if row else None

    def latest_manan_for_shravan(self, shravan_id: str) -> MananRecord | None:
        with self._conn() as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT * FROM knowledge_manan_records
                WHERE shravan_id = ?
                ORDER BY created_at DESC, manan_id DESC
                LIMIT 1
                """,
                (shravan_id,),
            ).fetchone()
        return _row_to_manan(row) if row else None

    def latest_nididhyasan_for_manan(self, manan_id: str) -> NididhyasanRecord | None:
        with self._conn() as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT * FROM knowledge_nididhyasan_records
                WHERE manan_id = ?
                ORDER BY created_at DESC, nididhyasan_id DESC
                LIMIT 1
                """,
                (manan_id,),
            ).fetchone()
        return _row_to_nididhyasan(row) if row else None

    def list_shravan(self, *, limit: int = 50) -> list[ShravanRecord]:
        with self._conn() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT * FROM knowledge_shravan_records
                ORDER BY created_at DESC, shravan_id DESC
                LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()
        return [_row_to_shravan(row) for row in rows]

    def list_manan(self, *, limit: int = 50) -> list[MananRecord]:
        with self._conn() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT * FROM knowledge_manan_records
                ORDER BY created_at DESC, manan_id DESC
                LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()
        return [_row_to_manan(row) for row in rows]

    def list_nididhyasan(self, *, limit: int = 50) -> list[NididhyasanRecord]:
        with self._conn() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT * FROM knowledge_nididhyasan_records
                ORDER BY created_at DESC, nididhyasan_id DESC
                LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()
        return [_row_to_nididhyasan(row) for row in rows]

    def maturity_for_shravan(self, shravan_id: str) -> KnowledgeMaturity | None:
        shravan = self.get_shravan(shravan_id)
        if shravan is None:
            return None
        manan = self.latest_manan_for_shravan(shravan.shravan_id)
        nididhyasan = self.latest_nididhyasan_for_manan(manan.manan_id) if manan else None
        return score_knowledge_maturity(shravan, manan, nididhyasan)

    def status_summary(self) -> dict[str, Any]:
        shravan = self.list_shravan(limit=500)
        manan = self.list_manan(limit=500)
        nididhyasan = self.list_nididhyasan(limit=500)
        manan_by_shravan = {item.linked_shravan_id for item in manan}
        nididhyasan_by_manan = {item.linked_manan_id for item in nididhyasan}
        mature_states: dict[str, int] = {}
        for record in shravan:
            maturity = self.maturity_for_shravan(record.shravan_id)
            if maturity is None:
                continue
            mature_states[maturity.overall_state] = mature_states.get(maturity.overall_state, 0) + 1
        return {
            "counts": {
                "shravan": len(shravan),
                "manan": len(manan),
                "nididhyasan": len(nididhyasan),
            },
            "needs_manan": [
                item.shravan_id for item in shravan if item.shravan_id not in manan_by_shravan
            ],
            "needs_nididhyasan": [
                item.manan_id for item in manan if item.manan_id not in nididhyasan_by_manan
            ],
            "maturity_states": mature_states,
        }


def _loads(value: Any, default: Any) -> Any:
    if value is None:
        return default
    try:
        return json.loads(str(value))
    except json.JSONDecodeError:
        return default


def _row_to_shravan(row: sqlite3.Row) -> ShravanRecord:
    return ShravanRecord(
        shravan_id=str(row["shravan_id"]),
        capture_id=row["capture_id"],
        source=KnowledgeSource(
            type=str(row["source_type"]),
            title=str(row["source_title"]),
            authority_level=SourceAuthority(str(row["source_authority"] or "unknown")),
            lineage=row["source_lineage"],
            source_ref=row["source_ref"],
            trust_score=float(row["trust_score"] or 0.0),
            freshness_score=float(row["freshness_score"] or 0.5),
            relevance_score=float(row["relevance_score"] or 0.5),
        ),
        raw_content=str(row["raw_content"] or ""),
        initial_summary=str(row["initial_summary"] or ""),
        why_it_matters=str(row["why_it_matters"] or ""),
        open_questions=[str(item) for item in _loads(row["open_questions_json"], [])],
        metadata=dict(_loads(row["metadata_json"], {})),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _row_to_manan(row: sqlite3.Row) -> MananRecord:
    return MananRecord(
        manan_id=str(row["manan_id"]),
        linked_shravan_id=str(row["shravan_id"]),
        core_claims=[str(item) for item in _loads(row["core_claims_json"], [])],
        questions=[str(item) for item in _loads(row["questions_json"], [])],
        counterpoints=[str(item) for item in _loads(row["counterpoints_json"], [])],
        connections=[str(item) for item in _loads(row["connections_json"], [])],
        resolved_understanding=str(row["resolved_understanding"] or ""),
        principles=[str(item) for item in _loads(row["principles_json"], [])],
        metadata=dict(_loads(row["metadata_json"], {})),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _row_to_nididhyasan(row: sqlite3.Row) -> NididhyasanRecord:
    return NididhyasanRecord(
        nididhyasan_id=str(row["nididhyasan_id"]),
        linked_manan_id=str(row["manan_id"]),
        implementation_type=ImplementationType(str(row["implementation_type"])),
        action=dict(_loads(row["action_json"], {})),
        practice_loop=dict(_loads(row["practice_loop_json"], {})),
        memory_upgrade=dict(_loads(row["memory_upgrade_json"], {})),
        metadata=dict(_loads(row["metadata_json"], {})),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


__all__ = ["KnowledgeAssimilationStore"]
