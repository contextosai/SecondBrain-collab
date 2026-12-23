"""SQLite persistence for RawCapture envelopes."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from brain.db.topology import StateDatabase, resolve_db_path
from brain.state.db import get_connection

from .models import (
    CaptureStatus,
    PromotionState,
    RawCapture,
    RoutingDecision,
    SourceType,
    UserIntent,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class CaptureStore:
    """CRUD store for capture envelopes backed by SQLite."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = resolve_db_path(db_path, StateDatabase.KNOWLEDGE)

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------

    def _conn(self):
        return get_connection(self.db_path, wal_mode=True)

    @staticmethod
    def _row_to_capture(row: dict[str, Any]) -> RawCapture:
        return RawCapture(
            capture_id=row["capture_id"],
            captured_at=datetime.fromisoformat(row["captured_at"]),
            source_type=SourceType(row["source_type"]),
            source_ref=row.get("source_ref"),
            title_hint=row.get("title_hint"),
            raw_text=row.get("raw_text"),
            checksum=row.get("checksum"),
            user_intent=UserIntent(row.get("user_intent", "unknown")),
            tags=json.loads(row.get("tags_json") or "[]"),
            project_hint=row.get("project_hint"),
            people_hint=json.loads(row.get("people_json") or "[]"),
            metadata=json.loads(row.get("metadata_json") or "{}"),
            status=CaptureStatus(row.get("status", "received")),
            failure_reason=row.get("failure_reason"),
            routing_decision=RoutingDecision(row.get("routing_decision", "raw_only")),
            promotion_state=PromotionState(row.get("promotion_state", "none")),
            utility_score=float(row.get("utility_score") or 0.0),
            trust_score=float(row.get("trust_score") or 0.0),
            durability_score=float(row.get("durability_score") or 0.0),
            novelty_score=float(row.get("novelty_score") or 0.0),
            routing_reasons=json.loads(row.get("routing_reasons_json") or "[]"),
        )

    # ------------------------------------------------------------------
    # write
    # ------------------------------------------------------------------

    def save(self, capture: RawCapture) -> None:
        """Persist a raw capture. Idempotent on capture_id."""
        now = _now_iso()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO captures (
                    capture_id, captured_at, source_type, source_ref,
                    title_hint, raw_text, checksum, user_intent,
                    tags_json, project_hint, people_json, metadata_json,
                    status, failure_reason, note_id, vault_path,
                    routing_decision, promotion_state, utility_score, trust_score,
                    durability_score, novelty_score, routing_reasons_json,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    capture.capture_id,
                    capture.captured_at.isoformat(),
                    capture.source_type.value,
                    capture.source_ref,
                    capture.title_hint,
                    capture.raw_text,
                    capture.checksum,
                    capture.user_intent.value,
                    json.dumps(capture.tags),
                    capture.project_hint,
                    json.dumps(capture.people_hint),
                    json.dumps(capture.metadata),
                    capture.status.value,
                    capture.failure_reason,
                    None,  # note_id
                    None,  # vault_path
                    capture.routing_decision.value,
                    capture.promotion_state.value,
                    float(capture.utility_score),
                    float(capture.trust_score),
                    float(capture.durability_score),
                    float(capture.novelty_score),
                    json.dumps(capture.routing_reasons),
                    now,
                    now,
                ),
            )
            conn.commit()

    def update_status(
        self,
        capture_id: str,
        status: CaptureStatus,
        *,
        note_id: str | None = None,
        vault_path: str | None = None,
        failure_reason: str | None = None,
        routing_decision: RoutingDecision | None = None,
        promotion_state: PromotionState | None = None,
        utility_score: float | None = None,
        trust_score: float | None = None,
        durability_score: float | None = None,
        novelty_score: float | None = None,
        routing_reasons: list[str] | None = None,
    ) -> None:
        """Update capture processing status."""
        now = _now_iso()
        with self._conn() as conn:
            conn.execute(
                """
                UPDATE captures
                SET status = ?, note_id = COALESCE(?, note_id),
                    vault_path = COALESCE(?, vault_path),
                    failure_reason = COALESCE(?, failure_reason),
                    routing_decision = COALESCE(?, routing_decision),
                    promotion_state = COALESCE(?, promotion_state),
                    utility_score = COALESCE(?, utility_score),
                    trust_score = COALESCE(?, trust_score),
                    durability_score = COALESCE(?, durability_score),
                    novelty_score = COALESCE(?, novelty_score),
                    routing_reasons_json = COALESCE(?, routing_reasons_json),
                    updated_at = ?
                WHERE capture_id = ?
                """,
                (
                    status.value,
                    note_id,
                    vault_path,
                    failure_reason,
                    routing_decision.value if routing_decision is not None else None,
                    promotion_state.value if promotion_state is not None else None,
                    utility_score,
                    trust_score,
                    durability_score,
                    novelty_score,
                    json.dumps(routing_reasons) if routing_reasons is not None else None,
                    now,
                    capture_id,
                ),
            )
            conn.commit()

    # ------------------------------------------------------------------
    # read
    # ------------------------------------------------------------------

    def get(self, capture_id: str) -> RawCapture | None:
        with self._conn() as conn:
            conn.row_factory = _dict_factory
            row = conn.execute(
                "SELECT * FROM captures WHERE capture_id = ?", (capture_id,)
            ).fetchone()
        return self._row_to_capture(row) if row else None

    def find_by_checksum(
        self,
        checksum: str,
        *,
        exclude_capture_id: str | None = None,
    ) -> RawCapture | None:
        """Find a capture in use with the same content checksum."""
        params: list[str] = [checksum, CaptureStatus.FAILED.value, CaptureStatus.REPLACED.value]
        extra_predicate = ""
        if exclude_capture_id is not None:
            extra_predicate = " AND capture_id != ?"
            params.append(exclude_capture_id)
        with self._conn() as conn:
            conn.row_factory = _dict_factory
            row = conn.execute(
                f"SELECT * FROM captures WHERE checksum = ? AND status NOT IN (?, ?){extra_predicate} ORDER BY captured_at DESC LIMIT 1",  # noqa: E501
                tuple(params),
            ).fetchone()
        return self._row_to_capture(row) if row else None

    def recent(self, limit: int = 20) -> list[RawCapture]:
        with self._conn() as conn:
            conn.row_factory = _dict_factory
            rows = conn.execute(
                "SELECT * FROM captures ORDER BY captured_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._row_to_capture(r) for r in rows]

    def by_status(self, status: CaptureStatus) -> list[RawCapture]:
        with self._conn() as conn:
            conn.row_factory = _dict_factory
            rows = conn.execute(
                "SELECT * FROM captures WHERE status = ? ORDER BY captured_at DESC",
                (status.value,),
            ).fetchall()
        return [self._row_to_capture(r) for r in rows]

    def by_statuses(self, statuses: list[CaptureStatus]) -> list[RawCapture]:
        """List captures that match any of the provided statuses."""
        if not statuses:
            return []
        placeholders = ", ".join("?" for _ in statuses)
        with self._conn() as conn:
            conn.row_factory = _dict_factory
            rows = conn.execute(
                f"SELECT * FROM captures WHERE status IN ({placeholders}) ORDER BY captured_at DESC",  # noqa: E501
                tuple(status.value for status in statuses),
            ).fetchall()
        return [self._row_to_capture(r) for r in rows]

    def status_counts(self) -> dict[str, int]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) as cnt FROM captures GROUP BY status"
            ).fetchall()
        return {row[0]: row[1] for row in rows}


def _dict_factory(cursor, row):
    return {col[0]: row[idx] for idx, col in enumerate(cursor.description)}
