"""Durable inbound idempotency cache for gateway message handling."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from brain.state.db import get_connection
from brain.db.topology import StateDatabase, resolve_db_path


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _now_ts() -> float:
    return datetime.now(timezone.utc).timestamp()


class IdempotencyConflictError(RuntimeError):
    """Raised when an idempotency key is reused for a different request payload."""


@dataclass(frozen=True)
class CachedReply:
    text: str
    session_id: str
    agent_id: str
    approval_request_id: str | None
    degraded: bool = False
    degradation_reason: str | None = None
    provider_failures: list[dict[str, str]] | None = None


@dataclass(frozen=True)
class PendingReply:
    dedupe_key: str
    request_fingerprint: str
    expires_at: float


class InboundDedupeStore:
    """SQLite-backed idempotency cache keyed by channel/peer/idempotency token."""

    def __init__(self, db_path: Path, *, ttl_s: int = 24 * 60 * 60, max_rows: int = 20000):
        self.db_path = resolve_db_path(db_path, StateDatabase.RUNTIME)
        self.ttl_s = max(30, int(ttl_s))
        self.max_rows = max(1, int(max_rows))

    @staticmethod
    def dedupe_key(
        *,
        channel: str,
        peer_id: str,
        thread_id: str | None,
        token: str,
    ) -> str:
        payload = {
            "v": 1,
            "channel": str(channel).strip().lower(),
            "peer_id": str(peer_id).strip(),
            "thread_id": str(thread_id or "").strip(),
            "token": str(token).strip(),
        }
        encoded = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        return f"idem:{digest[:48]}"

    @staticmethod
    def request_fingerprint(payload: dict[str, Any]) -> str:
        encoded = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        return f"reqsha:{digest[:48]}"

    def get(
        self,
        *,
        dedupe_key: str,
        request_fingerprint: str,
        now_ts: float | None = None,
    ) -> CachedReply | PendingReply | None:
        effective_now = float(now_ts) if now_ts is not None else _now_ts()
        with get_connection(self.db_path) as conn:
            row = conn.execute(
                """
                SELECT
                    request_fingerprint, response_text, session_id, agent_id,
                    approval_request_id, expires_at, status,
                    degraded, degradation_reason, provider_failures_json
                FROM gateway_inbound_dedupe
                WHERE dedupe_key = ?
                LIMIT 1
                """,
                (dedupe_key,),
            ).fetchone()
            if row is None:
                return None
            if float(row[5] or 0.0) <= effective_now:
                conn.execute(
                    "DELETE FROM gateway_inbound_dedupe WHERE dedupe_key = ?", (dedupe_key,)
                )
                return None
            existing_fingerprint = str(row[0] or "")
            if existing_fingerprint != request_fingerprint:
                raise IdempotencyConflictError(
                    "Idempotency key was already used for a different request."
                )
            conn.execute(
                """
                UPDATE gateway_inbound_dedupe
                SET last_seen_at = ?
                WHERE dedupe_key = ?
                """,
                (_utc_now(), dedupe_key),
            )
            status = str(row[6] or "completed").strip().lower()
            if status == "pending":
                return PendingReply(
                    dedupe_key=dedupe_key,
                    request_fingerprint=request_fingerprint,
                    expires_at=float(row[5] or 0.0),
                )
            try:
                failures = json.loads(str(row[9] or "[]"))
            except json.JSONDecodeError:
                failures = []
            if not isinstance(failures, list):
                failures = []
            return CachedReply(
                text=str(row[1] or ""),
                session_id=str(row[2] or ""),
                agent_id=str(row[3] or ""),
                approval_request_id=str(row[4]) if row[4] is not None else None,
                degraded=bool(row[7]),
                degradation_reason=str(row[8]) if row[8] is not None else None,
                provider_failures=failures,
            )

    def reserve(
        self,
        *,
        dedupe_key: str,
        request_fingerprint: str,
        channel: str,
        peer_id: str,
        thread_id: str | None,
        ttl_s: int | None = None,
    ) -> None:
        now_iso = _utc_now()
        expires_at = _now_ts() + max(30, int(ttl_s if ttl_s is not None else self.ttl_s))
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO gateway_inbound_dedupe (
                    dedupe_key, request_fingerprint, channel, peer_id, thread_id,
                    response_text, session_id, agent_id, approval_request_id,
                    created_at, last_seen_at, expires_at, status
                )
                VALUES (?, ?, ?, ?, ?, '', '', '', NULL, ?, ?, ?, 'pending')
                ON CONFLICT(dedupe_key) DO NOTHING
                """,
                (
                    dedupe_key,
                    request_fingerprint,
                    channel,
                    peer_id,
                    thread_id,
                    now_iso,
                    now_iso,
                    expires_at,
                ),
            )

    def put(
        self,
        *,
        dedupe_key: str,
        request_fingerprint: str,
        channel: str,
        peer_id: str,
        thread_id: str | None,
        text: str,
        session_id: str,
        agent_id: str,
        approval_request_id: str | None,
        degraded: bool = False,
        degradation_reason: str | None = None,
        provider_failures: list[dict[str, str]] | None = None,
        ttl_s: int | None = None,
    ) -> None:
        self.complete(
            dedupe_key=dedupe_key,
            request_fingerprint=request_fingerprint,
            channel=channel,
            peer_id=peer_id,
            thread_id=thread_id,
            text=text,
            session_id=session_id,
            agent_id=agent_id,
            approval_request_id=approval_request_id,
            degraded=degraded,
            degradation_reason=degradation_reason,
            provider_failures=provider_failures,
            ttl_s=ttl_s,
        )

    def complete(
        self,
        *,
        dedupe_key: str,
        request_fingerprint: str,
        channel: str,
        peer_id: str,
        thread_id: str | None,
        text: str,
        session_id: str,
        agent_id: str,
        approval_request_id: str | None,
        degraded: bool = False,
        degradation_reason: str | None = None,
        provider_failures: list[dict[str, str]] | None = None,
        ttl_s: int | None = None,
    ) -> None:
        now_iso = _utc_now()
        expires_at = _now_ts() + max(30, int(ttl_s if ttl_s is not None else self.ttl_s))
        failures_json = json.dumps(provider_failures or [], ensure_ascii=True, sort_keys=True)
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO gateway_inbound_dedupe (
                    dedupe_key, request_fingerprint, channel, peer_id, thread_id,
                    response_text, session_id, agent_id, approval_request_id,
                    created_at, last_seen_at, expires_at, status,
                    degraded, degradation_reason, provider_failures_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'completed', ?, ?, ?)
                ON CONFLICT(dedupe_key) DO UPDATE SET
                    request_fingerprint = excluded.request_fingerprint,
                    channel = excluded.channel,
                    peer_id = excluded.peer_id,
                    thread_id = excluded.thread_id,
                    response_text = excluded.response_text,
                    session_id = excluded.session_id,
                    agent_id = excluded.agent_id,
                    approval_request_id = excluded.approval_request_id,
                    last_seen_at = excluded.last_seen_at,
                    expires_at = excluded.expires_at,
                    status = 'completed',
                    degraded = excluded.degraded,
                    degradation_reason = excluded.degradation_reason,
                    provider_failures_json = excluded.provider_failures_json
                """,
                (
                    dedupe_key,
                    request_fingerprint,
                    channel,
                    peer_id,
                    thread_id,
                    text,
                    session_id,
                    agent_id,
                    approval_request_id,
                    now_iso,
                    now_iso,
                    expires_at,
                    1 if degraded else 0,
                    degradation_reason,
                    failures_json,
                ),
            )

    def prune_expired(self, *, now_ts: float | None = None) -> int:
        effective_now = float(now_ts) if now_ts is not None else _now_ts()
        with get_connection(self.db_path) as conn:
            expired_cursor = conn.execute(
                "DELETE FROM gateway_inbound_dedupe WHERE expires_at <= ?",
                (effective_now,),
            )
            current_row = conn.execute("SELECT COUNT(*) FROM gateway_inbound_dedupe").fetchone()
            current_rows = int(current_row[0]) if current_row is not None else 0
            overflow = max(0, current_rows - self.max_rows)
            trimmed = 0
            if overflow > 0:
                trim_cursor = conn.execute(
                    """
                    DELETE FROM gateway_inbound_dedupe
                    WHERE dedupe_key IN (
                        SELECT dedupe_key
                        FROM gateway_inbound_dedupe
                        ORDER BY last_seen_at ASC
                        LIMIT ?
                    )
                    """,
                    (overflow,),
                )
                trimmed = int(trim_cursor.rowcount or 0)
            return int(expired_cursor.rowcount or 0) + trimmed

    def counts(self, *, now_ts: float | None = None) -> dict[str, int]:
        effective_now = float(now_ts) if now_ts is not None else _now_ts()
        with get_connection(self.db_path) as conn:
            active = conn.execute(
                """
                SELECT COUNT(*)
                FROM gateway_inbound_dedupe
                WHERE expires_at > ?
                """,
                (effective_now,),
            ).fetchone()
            pending = conn.execute(
                """
                SELECT COUNT(*)
                FROM gateway_inbound_dedupe
                WHERE expires_at > ? AND status = 'pending'
                """,
                (effective_now,),
            ).fetchone()
            completed = conn.execute(
                """
                SELECT COUNT(*)
                FROM gateway_inbound_dedupe
                WHERE expires_at > ? AND status = 'completed'
                """,
                (effective_now,),
            ).fetchone()
            expired = conn.execute(
                """
                SELECT COUNT(*)
                FROM gateway_inbound_dedupe
                WHERE expires_at <= ?
                """,
                (effective_now,),
            ).fetchone()
        return {
            "active": int(active[0]) if active is not None else 0,
            "pending": int(pending[0]) if pending is not None else 0,
            "completed": int(completed[0]) if completed is not None else 0,
            "expired": int(expired[0]) if expired is not None else 0,
        }
