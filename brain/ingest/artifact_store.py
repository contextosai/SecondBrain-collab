"""SQLite persistence for distilled artifacts and open loop items."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from brain.db.topology import StateDatabase, resolve_db_path
from brain.state.db import get_connection

from .models import DistilledArtifact, DistilledArtifactType, OpenLoopItem, OpenLoopStatus


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class ArtifactStore:
    """CRUD store for distilled artifacts and open loops."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)

    def _conn(self):
        return get_connection(self.db_path, wal_mode=True)

    def add_artifact(self, artifact: DistilledArtifact) -> DistilledArtifact:
        now = _now_iso()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO distilled_artifacts (
                    artifact_id, capture_id, artifact_type, title, body,
                    confidence, utility_score, trust_score, durability_score, novelty_score,
                    entities_json, evidence_refs_json, metadata_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(artifact_id) DO UPDATE SET
                    title = excluded.title,
                    body = excluded.body,
                    confidence = excluded.confidence,
                    utility_score = excluded.utility_score,
                    trust_score = excluded.trust_score,
                    durability_score = excluded.durability_score,
                    novelty_score = excluded.novelty_score,
                    entities_json = excluded.entities_json,
                    evidence_refs_json = excluded.evidence_refs_json,
                    metadata_json = excluded.metadata_json,
                    updated_at = excluded.updated_at
                """,
                (
                    artifact.artifact_id,
                    artifact.capture_id,
                    artifact.artifact_type.value,
                    artifact.title,
                    artifact.body,
                    float(artifact.confidence),
                    float(artifact.utility_score),
                    float(artifact.trust_score),
                    float(artifact.durability_score),
                    float(artifact.novelty_score),
                    json.dumps(artifact.entities),
                    json.dumps(artifact.evidence_refs),
                    json.dumps(artifact.metadata),
                    now,
                    now,
                ),
            )
            conn.commit()
        return artifact

    def list_artifacts(
        self,
        *,
        capture_id: str | None = None,
        artifact_types: list[DistilledArtifactType] | None = None,
        min_utility: float | None = None,
        limit: int = 200,
    ) -> list[DistilledArtifact]:
        clauses: list[str] = []
        params: list[Any] = []
        if capture_id:
            clauses.append("capture_id = ?")
            params.append(capture_id)
        if artifact_types:
            placeholders = ", ".join("?" for _ in artifact_types)
            clauses.append(f"artifact_type IN ({placeholders})")
            params.extend([item.value for item in artifact_types])
        if min_utility is not None:
            clauses.append("utility_score >= ?")
            params.append(float(min_utility))
        params.append(max(1, int(limit)))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._conn() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT artifact_id, capture_id, artifact_type, title, body, confidence,
                       utility_score, trust_score, durability_score, novelty_score,
                       entities_json, evidence_refs_json, metadata_json
                FROM distilled_artifacts
                {where}
                ORDER BY utility_score DESC, confidence DESC, created_at DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [self._row_to_artifact(row) for row in rows]

    def add_open_loop(self, item: OpenLoopItem) -> OpenLoopItem:
        now = _now_iso()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO open_loop_items (
                    open_loop_id, capture_id, artifact_id, title, body, status,
                    owner, due_hint, priority, entities_json, evidence_refs_json,
                    metadata_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(open_loop_id) DO UPDATE SET
                    title = excluded.title,
                    body = excluded.body,
                    status = excluded.status,
                    owner = excluded.owner,
                    due_hint = excluded.due_hint,
                    priority = excluded.priority,
                    entities_json = excluded.entities_json,
                    evidence_refs_json = excluded.evidence_refs_json,
                    metadata_json = excluded.metadata_json,
                    updated_at = excluded.updated_at
                """,
                (
                    item.open_loop_id,
                    item.capture_id,
                    item.artifact_id,
                    item.title,
                    item.body,
                    item.status.value,
                    item.owner,
                    item.due_hint,
                    float(item.priority),
                    json.dumps(item.entities),
                    json.dumps(item.evidence_refs),
                    json.dumps(item.metadata),
                    now,
                    now,
                ),
            )
            conn.commit()
        return item

    def delete_capture(self, capture_id: str) -> None:
        """Drop what was distilled from a capture. The capture itself keeps the text.

        Open loops the user has already dealt with stay as a record.
        """
        with self._conn() as conn:
            conn.execute(
                "DELETE FROM open_loop_items WHERE capture_id = ? AND status = ?",
                (capture_id, OpenLoopStatus.OPEN.value),
            )
            conn.execute("DELETE FROM distilled_artifacts WHERE capture_id = ?", (capture_id,))
            conn.commit()

    def states(self, body: str) -> bool:
        """Whether something distilled from a capture in use says exactly *body*."""
        with self._conn() as conn:
            row = conn.execute(
                "SELECT 1 FROM distilled_artifacts WHERE body = ? LIMIT 1", (body,)
            ).fetchone()
        return row is not None

    def list_open_loops(
        self,
        *,
        status: OpenLoopStatus | None = OpenLoopStatus.OPEN,
        limit: int = 100,
    ) -> list[OpenLoopItem]:
        where = ""
        params: list[Any] = []
        if status is not None:
            where = "WHERE status = ?"
            params.append(status.value)
        params.append(max(1, int(limit)))
        with self._conn() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT open_loop_id, capture_id, artifact_id, title, body, status,
                       owner, due_hint, priority, entities_json, evidence_refs_json, metadata_json
                FROM open_loop_items
                {where}
                ORDER BY priority DESC, updated_at DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        return [self._row_to_open_loop(row) for row in rows]

    @staticmethod
    def _row_to_artifact(row: sqlite3.Row) -> DistilledArtifact:
        return DistilledArtifact(
            artifact_id=str(row["artifact_id"]),
            capture_id=str(row["capture_id"]),
            artifact_type=DistilledArtifactType(str(row["artifact_type"])),
            title=str(row["title"]),
            body=str(row["body"]),
            confidence=float(row["confidence"]),
            utility_score=float(row["utility_score"]),
            trust_score=float(row["trust_score"]),
            durability_score=float(row["durability_score"]),
            novelty_score=float(row["novelty_score"]),
            entities=[str(v) for v in json.loads(row["entities_json"] or "[]")],
            evidence_refs=[str(v) for v in json.loads(row["evidence_refs_json"] or "[]")],
            metadata=json.loads(row["metadata_json"] or "{}"),
        )

    @staticmethod
    def _row_to_open_loop(row: sqlite3.Row) -> OpenLoopItem:
        return OpenLoopItem(
            open_loop_id=str(row["open_loop_id"]),
            capture_id=row["capture_id"],
            artifact_id=row["artifact_id"],
            title=str(row["title"]),
            body=str(row["body"]),
            status=OpenLoopStatus(str(row["status"])),
            owner=row["owner"],
            due_hint=row["due_hint"],
            priority=float(row["priority"]),
            entities=[str(v) for v in json.loads(row["entities_json"] or "[]")],
            evidence_refs=[str(v) for v in json.loads(row["evidence_refs_json"] or "[]")],
            metadata=json.loads(row["metadata_json"] or "{}"),
        )
