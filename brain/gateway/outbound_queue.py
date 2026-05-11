"""Durable outbound queue for gateway channel deliveries."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from brain.db.topology import StateDatabase, resolve_db_path
from brain.security import redact_text
from brain.state.db import get_connection


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _ts_now() -> float:
    return datetime.now(timezone.utc).timestamp()


BACKOFF_S: tuple[float, ...] = (5.0, 25.0, 120.0, 600.0, 1800.0)


@dataclass(frozen=True)
class OutboundDelivery:
    queue_id: str
    channel: str
    peer_id: str
    thread_id: str | None
    text_payload: str
    session_id: str
    agent_id: str
    heartbeat_id: str | None
    status: str
    attempts: int
    next_attempt_at: float
    last_error: str | None
    created_at: str
    updated_at: str
    delivered_at: str | None


class OutboundDeliveryQueue:
    """SQLite-backed write-ahead queue for outbound sends."""

    def __init__(self, db_path: Path):
        self.db_path = resolve_db_path(db_path, StateDatabase.RUNTIME)

    def enqueue(
        self,
        *,
        channel: str,
        peer_id: str,
        thread_id: str | None,
        text_payload: str,
        session_id: str,
        agent_id: str,
        heartbeat_id: str | None,
        next_attempt_at: float | None = None,
    ) -> str:
        queue_id = f"odq_{uuid4().hex[:20]}"
        now_iso = _utc_now()
        due_at = float(next_attempt_at) if next_attempt_at is not None else _ts_now()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO gateway_outbound_queue (
                    queue_id, channel, peer_id, thread_id, text_payload,
                    session_id, agent_id, heartbeat_id,
                    status, attempts, next_attempt_at, last_error,
                    created_at, updated_at, delivered_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', 0, ?, NULL, ?, ?, NULL)
                """,
                (
                    queue_id,
                    channel,
                    peer_id,
                    thread_id,
                    text_payload,
                    session_id,
                    agent_id,
                    heartbeat_id,
                    due_at,
                    now_iso,
                    now_iso,
                ),
            )
        return queue_id

    @staticmethod
    def _row_to_delivery(row: Any) -> OutboundDelivery:
        return OutboundDelivery(
            queue_id=str(row[0]),
            channel=str(row[1]),
            peer_id=str(row[2]),
            thread_id=str(row[3]) if row[3] is not None else None,
            text_payload=str(row[4]),
            session_id=str(row[5]),
            agent_id=str(row[6]),
            heartbeat_id=str(row[7]) if row[7] is not None else None,
            status=str(row[8]),
            attempts=int(row[9] or 0),
            next_attempt_at=float(row[10] or 0.0),
            last_error=str(row[11]) if row[11] is not None else None,
            created_at=str(row[12]),
            updated_at=str(row[13]),
            delivered_at=str(row[14]) if row[14] is not None else None,
        )

    def mark_attempt(self, queue_id: str) -> int | None:
        now_iso = _utc_now()
        with get_connection(self.db_path) as conn:
            cursor = conn.execute(
                """
                UPDATE gateway_outbound_queue
                SET status = 'sending',
                    attempts = attempts + 1,
                    updated_at = ?
                WHERE queue_id = ? AND status = 'pending'
                """,
                (now_iso, queue_id),
            )
            if int(cursor.rowcount or 0) != 1:
                row = conn.execute(
                    """
                    SELECT status, attempts
                    FROM gateway_outbound_queue
                    WHERE queue_id = ?
                    LIMIT 1
                    """,
                    (queue_id,),
                ).fetchone()
                if row is None or str(row[0]) != "pending":
                    return None
            row = conn.execute(
                """
                SELECT attempts
                FROM gateway_outbound_queue
                WHERE queue_id = ?
                LIMIT 1
                """,
                (queue_id,),
            ).fetchone()
        return int(row[0]) if row is not None else None

    def mark_delivered(self, queue_id: str) -> None:
        now_iso = _utc_now()
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                UPDATE gateway_outbound_queue
                SET status = 'delivered',
                    delivered_at = ?,
                    updated_at = ?,
                    last_error = NULL
                WHERE queue_id = ?
                """,
                (now_iso, now_iso, queue_id),
            )

    def mark_retry(self, queue_id: str, *, attempts: int, error: str) -> None:
        now_iso = _utc_now()
        backoff = BACKOFF_S[min(max(attempts - 1, 0), len(BACKOFF_S) - 1)]
        next_attempt_at = _ts_now() + backoff
        safe_error = redact_text(str(error))[:2000]
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                UPDATE gateway_outbound_queue
                SET status = 'pending',
                    next_attempt_at = ?,
                    updated_at = ?,
                    last_error = ?
                WHERE queue_id = ?
                """,
                (next_attempt_at, now_iso, safe_error, queue_id),
            )

    def mark_failed(self, queue_id: str, *, error: str) -> None:
        now_iso = _utc_now()
        safe_error = redact_text(str(error))[:2000]
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                UPDATE gateway_outbound_queue
                SET status = 'failed',
                    updated_at = ?,
                    last_error = ?
                WHERE queue_id = ?
                """,
                (now_iso, safe_error, queue_id),
            )

    def due_pending(
        self, *, now_ts: float | None = None, limit: int = 100
    ) -> list[OutboundDelivery]:
        effective_now = float(now_ts) if now_ts is not None else _ts_now()
        with get_connection(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT
                    queue_id, channel, peer_id, thread_id, text_payload,
                    session_id, agent_id, heartbeat_id,
                    status, attempts, next_attempt_at, last_error,
                    created_at, updated_at, delivered_at
                FROM gateway_outbound_queue
                WHERE status = 'pending' AND next_attempt_at <= ?
                ORDER BY created_at ASC
                LIMIT ?
                """,
                (effective_now, max(1, int(limit))),
            ).fetchall()
        return [self._row_to_delivery(row) for row in rows]

    def claim_due_pending(
        self, *, now_ts: float | None = None, limit: int = 100
    ) -> list[OutboundDelivery]:
        effective_now = float(now_ts) if now_ts is not None else _ts_now()
        now_iso = _utc_now()
        claimed: list[OutboundDelivery] = []
        with get_connection(self.db_path) as conn:
            queue_ids = conn.execute(
                """
                SELECT queue_id
                FROM gateway_outbound_queue
                WHERE status = 'pending' AND next_attempt_at <= ?
                ORDER BY created_at ASC
                LIMIT ?
                """,
                (effective_now, max(1, int(limit))),
            ).fetchall()
            for row in queue_ids:
                queue_id = str(row[0])
                cursor = conn.execute(
                    """
                    UPDATE gateway_outbound_queue
                    SET status = 'sending',
                        attempts = attempts + 1,
                        updated_at = ?
                    WHERE queue_id = ? AND status = 'pending' AND next_attempt_at <= ?
                    """,
                    (now_iso, queue_id, effective_now),
                )
                if int(cursor.rowcount or 0) != 1:
                    continue
                claimed_row = conn.execute(
                    """
                    SELECT
                        queue_id, channel, peer_id, thread_id, text_payload,
                        session_id, agent_id, heartbeat_id,
                        status, attempts, next_attempt_at, last_error,
                        created_at, updated_at, delivered_at
                    FROM gateway_outbound_queue
                    WHERE queue_id = ?
                    LIMIT 1
                    """,
                    (queue_id,),
                ).fetchone()
                if claimed_row is not None:
                    claimed.append(self._row_to_delivery(claimed_row))
        return claimed

    def get(self, queue_id: str) -> OutboundDelivery | None:
        with get_connection(self.db_path) as conn:
            row = conn.execute(
                """
                SELECT
                    queue_id, channel, peer_id, thread_id, text_payload,
                    session_id, agent_id, heartbeat_id,
                    status, attempts, next_attempt_at, last_error,
                    created_at, updated_at, delivered_at
                FROM gateway_outbound_queue
                WHERE queue_id = ?
                LIMIT 1
                """,
                (queue_id,),
            ).fetchone()
        if row is None:
            return None
        return self._row_to_delivery(row)

    def counts(self, *, stale_after_s: int = 300) -> dict[str, int]:
        effective_now = _ts_now()
        cutoff_iso = (
            datetime.now(timezone.utc) - timedelta(seconds=max(1, int(stale_after_s)))
        ).isoformat()
        with get_connection(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT status, COUNT(*)
                FROM gateway_outbound_queue
                GROUP BY status
                """
            ).fetchall()
            oldest_pending = conn.execute(
                """
                SELECT MIN(next_attempt_at)
                FROM gateway_outbound_queue
                WHERE status = 'pending'
                """
            ).fetchone()
            stale_sending = conn.execute(
                """
                SELECT COUNT(*)
                FROM gateway_outbound_queue
                WHERE status = 'sending' AND updated_at <= ?
                """,
                (cutoff_iso,),
            ).fetchone()
        out: dict[str, int] = {}
        for status, count in rows:
            out[str(status)] = int(count)
        oldest_pending_ts = (
            float(oldest_pending[0]) if oldest_pending and oldest_pending[0] else 0.0
        )
        out["oldest_pending_age_s"] = (
            int(max(0.0, effective_now - oldest_pending_ts)) if oldest_pending_ts > 0 else 0
        )
        out["stale_sending"] = int(stale_sending[0]) if stale_sending is not None else 0
        return out

    def list_deliveries(
        self, *, status: str | None = None, limit: int = 100
    ) -> list[OutboundDelivery]:
        safe_limit = max(1, min(1000, int(limit)))
        normalized_status = str(status or "").strip().lower()
        with get_connection(self.db_path) as conn:
            if normalized_status:
                rows = conn.execute(
                    """
                    SELECT
                        queue_id, channel, peer_id, thread_id, text_payload,
                        session_id, agent_id, heartbeat_id,
                        status, attempts, next_attempt_at, last_error,
                        created_at, updated_at, delivered_at
                    FROM gateway_outbound_queue
                    WHERE status = ?
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (normalized_status, safe_limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT
                        queue_id, channel, peer_id, thread_id, text_payload,
                        session_id, agent_id, heartbeat_id,
                        status, attempts, next_attempt_at, last_error,
                        created_at, updated_at, delivered_at
                    FROM gateway_outbound_queue
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (safe_limit,),
                ).fetchall()
        return [self._row_to_delivery(row) for row in rows]

    def requeue_failed(
        self,
        *,
        queue_ids: list[str] | None = None,
        reset_attempts: bool = True,
        immediate: bool = True,
    ) -> int:
        now_iso = _utc_now()
        due_ts = _ts_now() if immediate else _ts_now() + BACKOFF_S[0]
        ids = [str(item).strip() for item in (queue_ids or []) if str(item).strip()]
        with get_connection(self.db_path) as conn:
            if ids:
                placeholders = ", ".join("?" for _ in ids)
                if reset_attempts:
                    query = f"""
                        UPDATE gateway_outbound_queue
                        SET status = 'pending',
                            attempts = 0,
                            next_attempt_at = ?,
                            updated_at = ?,
                            last_error = COALESCE(last_error, 'Requeued from failed')
                        WHERE status = 'failed' AND queue_id IN ({placeholders})
                    """
                else:
                    query = f"""
                        UPDATE gateway_outbound_queue
                        SET status = 'pending',
                            next_attempt_at = ?,
                            updated_at = ?,
                            last_error = COALESCE(last_error, 'Requeued from failed')
                        WHERE status = 'failed' AND queue_id IN ({placeholders})
                    """
                cursor = conn.execute(query, (due_ts, now_iso, *ids))
            else:
                if reset_attempts:
                    cursor = conn.execute(
                        """
                        UPDATE gateway_outbound_queue
                        SET status = 'pending',
                            attempts = 0,
                            next_attempt_at = ?,
                            updated_at = ?,
                            last_error = COALESCE(last_error, 'Requeued from failed')
                        WHERE status = 'failed'
                        """,
                        (due_ts, now_iso),
                    )
                else:
                    cursor = conn.execute(
                        """
                        UPDATE gateway_outbound_queue
                        SET status = 'pending',
                            next_attempt_at = ?,
                            updated_at = ?,
                            last_error = COALESCE(last_error, 'Requeued from failed')
                        WHERE status = 'failed'
                        """,
                        (due_ts, now_iso),
                    )
            return int(cursor.rowcount or 0)

    def purge_terminal(self, *, status: str, older_than_s: int) -> int:
        normalized_status = str(status or "").strip().lower()
        if normalized_status not in {"delivered", "failed"}:
            raise ValueError("status must be one of: delivered, failed")
        ttl_seconds = max(1, int(older_than_s))
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=ttl_seconds)
        cutoff_iso = cutoff.isoformat()
        with get_connection(self.db_path) as conn:
            cursor = conn.execute(
                """
                DELETE FROM gateway_outbound_queue
                WHERE status = ? AND updated_at <= ?
                """,
                (normalized_status, cutoff_iso),
            )
            return int(cursor.rowcount or 0)

    def recover_stale_sending(self, *, stale_after_s: int = 300) -> int:
        stale_seconds = max(1, int(stale_after_s))
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=stale_seconds)
        cutoff_iso = cutoff.isoformat()
        now_iso = _utc_now()
        next_attempt_at = _ts_now() + BACKOFF_S[0]
        with get_connection(self.db_path) as conn:
            cursor = conn.execute(
                """
                UPDATE gateway_outbound_queue
                SET status = 'pending',
                    next_attempt_at = ?,
                    updated_at = ?,
                    last_error = COALESCE(last_error, 'Recovered stale sending state')
                WHERE status = 'sending' AND updated_at <= ?
                """,
                (next_attempt_at, now_iso, cutoff_iso),
            )
            return int(cursor.rowcount or 0)

    @staticmethod
    def row_payload(row: OutboundDelivery) -> dict[str, Any]:
        return {
            "queue_id": row.queue_id,
            "channel": row.channel,
            "peer_id": row.peer_id,
            "thread_id": row.thread_id,
            "session_id": row.session_id,
            "agent_id": row.agent_id,
            "heartbeat_id": row.heartbeat_id,
            "attempts": row.attempts,
            "status": row.status,
            "last_error": row.last_error,
        }
