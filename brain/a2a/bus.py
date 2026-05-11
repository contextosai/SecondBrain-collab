"""A2A bus with TTL, retries, and DLQ persistence."""

from __future__ import annotations

import base64
import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic_core import to_jsonable_python

from brain.db.topology import StateDatabase, resolve_db_path
from brain.obs import GLOBAL_METRICS
from brain.state import EventLog
from brain.state.db import get_connection

from .live_events import A2ALiveEventBroker, A2ALiveTaskEvent, get_a2a_live_event_broker
from .models import (
    A2AConsumeBatchResult,
    A2AConsumeResult,
    A2AGetTaskRequest,
    A2AListTaskPushNotificationConfigsResponse,
    A2AListTasksRequest,
    A2AListTasksResponse,
    A2AMessage,
    A2APushNotificationConfig,
    A2AStreamResponse,
    A2ATask,
    A2ATaskArtifactUpdateEvent,
    A2ATaskState,
    A2ATaskStatusUpdateEvent,
)
from .push_delivery import A2APushDeliveryEngine


@dataclass
class A2ABus:
    db_path: Path
    event_log: EventLog | None = None
    max_attempts: int = 3
    push_delivery: A2APushDeliveryEngine | None = None
    live_events: A2ALiveEventBroker | None = None
    push_delivery_inline: bool = False

    def __post_init__(self) -> None:
        self.db_path = resolve_db_path(self.db_path, StateDatabase.RUNTIME)
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        if self.push_delivery is None:
            self.push_delivery = A2APushDeliveryEngine(event_log=self.event_log)
        if self.live_events is None:
            self.live_events = get_a2a_live_event_broker()

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")

    @staticmethod
    def _loads_dict(raw: str | None) -> dict[str, Any]:
        if not raw:
            return {}
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}

    @staticmethod
    def _json_dumps(value: Any) -> str:
        return json.dumps(
            to_jsonable_python(value, bytes_mode="base64"),
            ensure_ascii=True,
        )

    @staticmethod
    def _message_id_from_task_id(task_id: str) -> str:
        if task_id.startswith("task_"):
            return task_id[len("task_") :]
        return task_id

    @classmethod
    def _encode_page_token(cls, *, status_updated_at: str, message_id: str) -> str:
        payload = json.dumps(
            {"status_updated_at": status_updated_at, "message_id": message_id},
            ensure_ascii=True,
            sort_keys=True,
        ).encode("utf-8")
        return base64.urlsafe_b64encode(payload).decode("ascii")

    @classmethod
    def _decode_page_token(cls, token: str) -> tuple[str, str] | None:
        if not token:
            return None
        try:
            raw = base64.urlsafe_b64decode(token.encode("ascii")).decode("utf-8")
            payload = json.loads(raw)
        except Exception:
            raise ValueError("Invalid page token.") from None
        status_updated_at = payload.get("status_updated_at")
        message_id = payload.get("message_id")
        if not isinstance(status_updated_at, str) or not isinstance(message_id, str):
            raise ValueError("Invalid page token.")
        return status_updated_at, message_id

    def _row_to_message(self, row: sqlite3.Row) -> A2AMessage:
        row_status_updated_at = (
            row["status_updated_at"] if "status_updated_at" in row.keys() else None
        )
        return A2AMessage(
            message_id=row["message_id"],
            from_agent=row["from_agent"],
            to_agent=row["to_agent"],
            task=row["task"],
            payload=self._loads_dict(row["payload_json"]),
            correlation_id=row["correlation_id"],
            ttl_seconds=int(row["ttl_seconds"]),
            attempt=int(row["attempt"] or 0),
            status=str(row["status"]),
            created_at=row["created_at"],
            status_updated_at=row_status_updated_at,
        )

    def _row_result(self, row: sqlite3.Row) -> dict[str, Any] | None:
        result = self._loads_dict(row["result_json"])
        return result or None

    @staticmethod
    def _message_history_payload(
        *,
        row: sqlite3.Row,
        current_payload: dict[str, Any],
    ) -> list[dict[str, Any]]:
        history: list[dict[str, Any]] = []
        raw_history = current_payload.get("a2a_history")
        if isinstance(raw_history, list):
            history.extend(item for item in raw_history if isinstance(item, dict))

        current_message = A2AMessage(
            message_id=row["message_id"],
            from_agent=row["from_agent"],
            to_agent=row["to_agent"],
            task=row["task"],
            payload=current_payload,
            correlation_id=row["correlation_id"],
            ttl_seconds=int(row["ttl_seconds"]),
            attempt=int(row["attempt"] or 0),
            status=str(row["status"]),
            created_at=row["created_at"],
            status_updated_at=row["status_updated_at"]
            if "status_updated_at" in row.keys()
            else None,
        ).request_message()
        history.append(current_message.model_dump(by_alias=True, exclude_none=True, mode="json"))
        return history

    def _row_to_task(
        self,
        row: sqlite3.Row,
        *,
        history_length: int | None = None,
        include_artifacts: bool = True,
    ) -> A2ATask:
        task = self._row_to_message(row).to_task(result=self._row_result(row))
        task = task.with_history_limit(history_length)
        if not include_artifacts:
            task = task.without_artifacts()
        return task

    @staticmethod
    def _push_row_to_config(row: sqlite3.Row) -> A2APushNotificationConfig:
        auth_payload = (
            json.loads(row["authentication_json"]) if row["authentication_json"] else None
        )
        metadata = json.loads(row["metadata_json"]) if row["metadata_json"] else {}
        tenant = None
        if isinstance(metadata, dict):
            tenant = metadata.pop("_a2a_tenant", None)
        return A2APushNotificationConfig(
            id=row["id"],
            tenant=str(tenant) if tenant else None,
            taskId=row["task_id"],
            url=row["url"],
            token=row["token"],
            authentication=auth_payload
            if isinstance(auth_payload, dict) and auth_payload
            else None,
            metadata=metadata if isinstance(metadata, dict) else {},
            createdAt=row["created_at"],
            updatedAt=row["updated_at"],
        )

    @staticmethod
    def _local_statuses_for_task_state(state: A2ATaskState | None) -> set[str] | None:
        if state is None:
            return None
        return {
            A2ATaskState.SUBMITTED: {"pending"},
            A2ATaskState.WORKING: {"in_progress"},
            A2ATaskState.COMPLETED: {"acked"},
            A2ATaskState.FAILED: {"failed", "dlq"},
            A2ATaskState.CANCELED: {"canceled"},
            A2ATaskState.INPUT_REQUIRED: {"input_required"},
            A2ATaskState.REJECTED: {"rejected"},
            A2ATaskState.AUTH_REQUIRED: {"auth_required"},
            A2ATaskState.UNSPECIFIED: set(),
        }.get(state, set())

    def publish(
        self,
        *,
        from_agent: str,
        to_agent: str,
        task: str,
        payload: dict[str, Any] | None = None,
        correlation_id: str | None = None,
        ttl_seconds: int = 300,
        message_id: str | None = None,
    ) -> str:
        msg = A2AMessage(
            message_id=message_id or f"a2a_{uuid4().hex[:16]}",
            from_agent=from_agent,
            to_agent=to_agent,
            task=task,
            payload=payload or {},
            correlation_id=correlation_id,
            ttl_seconds=ttl_seconds,
            status_updated_at=self._now_iso(),
        )
        try:
            with get_connection(self.db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO a2a_messages (
                        message_id, from_agent, to_agent, task, payload_json,
                        correlation_id, ttl_seconds, attempt, status, created_at, expires_at,
                        status_updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        msg.message_id,
                        msg.from_agent,
                        msg.to_agent,
                        msg.task,
                        self._json_dumps(msg.payload),
                        msg.correlation_id,
                        msg.ttl_seconds,
                        msg.attempt,
                        msg.status,
                        msg.created_at,
                        msg.expires_at(),
                        msg.effective_status_timestamp,
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"A2A message already exists: {msg.message_id}") from exc
        GLOBAL_METRICS.incr("a2a.publish")
        self._log(
            "a2a.publish", {"to_agent": to_agent, "task": task}, {"message_id": msg.message_id}
        )
        self._publish_live_events(msg.task_id)
        return msg.message_id

    def continue_task(
        self,
        *,
        task_id: str,
        task: str,
        payload: dict[str, Any],
        correlation_id: str | None = None,
        ttl_seconds: int | None = None,
    ) -> A2ATask:
        message_id = self._message_id_from_task_id(task_id)
        now = self._now_iso()
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM a2a_messages WHERE message_id = ?",
                (message_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"Task not found: {task_id}")

            status = str(row["status"])
            if status in {"acked", "failed", "dlq", "canceled", "rejected"}:
                raise ValueError(f"Task is terminal and cannot be continued in status {status!r}.")
            if status == "in_progress":
                raise ValueError(f"Task is already in progress and cannot be continued: {task_id}")

            resolved_correlation_id = correlation_id or row["correlation_id"]
            if row["correlation_id"] and correlation_id and row["correlation_id"] != correlation_id:
                raise ValueError(
                    "Task continuation contextId does not match the existing task context."
                )

            current_payload = self._loads_dict(row["payload_json"])
            next_payload = dict(payload)
            next_payload["a2a_history"] = self._message_history_payload(
                row=row,
                current_payload=current_payload,
            )

            resolved_ttl_seconds = ttl_seconds or int(row["ttl_seconds"])
            expires_at = (
                (datetime.now(timezone.utc) + timedelta(seconds=resolved_ttl_seconds))
                .isoformat(timespec="milliseconds")
                .replace("+00:00", "Z")
            )

            conn.execute(
                """
                UPDATE a2a_messages
                SET task = ?,
                    payload_json = ?,
                    correlation_id = ?,
                    ttl_seconds = ?,
                    attempt = 0,
                    status = 'pending',
                    error_json = NULL,
                    result_json = NULL,
                    acked_at = NULL,
                    expires_at = ?,
                    status_updated_at = ?
                WHERE message_id = ?
                """,
                (
                    task,
                    self._json_dumps(next_payload),
                    resolved_correlation_id,
                    resolved_ttl_seconds,
                    expires_at,
                    now,
                    message_id,
                ),
            )
            updated = conn.execute(
                "SELECT * FROM a2a_messages WHERE message_id = ?",
                (message_id,),
            ).fetchone()
        assert updated is not None
        GLOBAL_METRICS.incr("a2a.continue_task")
        self._log("a2a.continue_task", {"task_id": task_id}, {"status": "pending"})
        task_snapshot = self._row_to_task(updated, history_length=None, include_artifacts=True)
        self._publish_live_events(task_snapshot.id)
        self._deliver_push_notifications(task_snapshot.id)
        return task_snapshot

    def claim_message(self, message_id: str) -> A2AConsumeResult:
        now = self._now_iso()
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT *
                FROM a2a_messages
                WHERE message_id = ?
                  AND status = 'pending'
                  AND expires_at > ?
                LIMIT 1
                """,
                (message_id, now),
            ).fetchone()
            if row is None:
                existing = conn.execute(
                    "SELECT * FROM a2a_messages WHERE message_id = ? LIMIT 1",
                    (message_id,),
                ).fetchone()
                if existing is None:
                    return A2AConsumeResult(message=None, reason="not_found")
                if str(existing["status"]) != "pending":
                    return A2AConsumeResult(message=None, reason="not_pending")
                return A2AConsumeResult(message=None, reason="expired")

            attempt = int(row["attempt"] or 0) + 1
            cursor = conn.execute(
                """
                UPDATE a2a_messages
                SET status='in_progress', attempt=?, status_updated_at=?
                WHERE message_id=? AND status='pending' AND expires_at > ?
                """,
                (attempt, now, message_id, now),
            )
            if (cursor.rowcount or 0) <= 0:
                return A2AConsumeResult(message=None, reason="not_pending")

        row_dict = dict(row)
        row_dict["attempt"] = attempt
        row_dict["status"] = "in_progress"
        row_dict["status_updated_at"] = now
        msg = A2AMessage(
            message_id=row_dict["message_id"],
            from_agent=row_dict["from_agent"],
            to_agent=row_dict["to_agent"],
            task=row_dict["task"],
            payload=self._loads_dict(row_dict["payload_json"]),
            correlation_id=row_dict["correlation_id"],
            ttl_seconds=int(row_dict["ttl_seconds"]),
            attempt=int(row_dict["attempt"]),
            status="in_progress",
            created_at=row_dict["created_at"],
            status_updated_at=now,
        )
        GLOBAL_METRICS.incr("a2a.claim")
        self._log("a2a.claim", {"message_id": message_id}, {"status": "in_progress"})
        self._publish_live_events(msg.task_id)
        self._deliver_push_notifications(msg.task_id)
        return A2AConsumeResult(message=msg, reason="ok")

    def consume(self, *, to_agent: str) -> A2AConsumeResult:
        now = self._now_iso()
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT *
                FROM a2a_messages
                WHERE to_agent = ?
                  AND status = 'pending'
                  AND expires_at > ?
                ORDER BY created_at ASC
                LIMIT 1
                """,
                (to_agent, now),
            ).fetchone()
            if row is None:
                return A2AConsumeResult(message=None, reason="empty")

            message_id = row["message_id"]
            attempt = int(row["attempt"] or 0) + 1
            cursor = conn.execute(
                """
                UPDATE a2a_messages
                SET status='in_progress', attempt=?, status_updated_at=?
                WHERE message_id=? AND status='pending' AND expires_at > ?
                """,
                (attempt, now, message_id, now),
            )
            if (cursor.rowcount or 0) <= 0:
                return A2AConsumeResult(message=None, reason="empty")
        row_dict = dict(row)
        row_dict["attempt"] = attempt
        row_dict["status"] = "in_progress"
        row_dict["status_updated_at"] = now
        msg = A2AMessage(
            message_id=row_dict["message_id"],
            from_agent=row_dict["from_agent"],
            to_agent=row_dict["to_agent"],
            task=row_dict["task"],
            payload=self._loads_dict(row_dict["payload_json"]),
            correlation_id=row_dict["correlation_id"],
            ttl_seconds=int(row_dict["ttl_seconds"]),
            attempt=int(row_dict["attempt"]),
            status="in_progress",
            created_at=row_dict["created_at"],
            status_updated_at=now,
        )
        GLOBAL_METRICS.incr("a2a.consume")
        self._log("a2a.consume", {"to_agent": to_agent}, {"message_id": msg.message_id})
        self._publish_live_events(msg.task_id)
        self._deliver_push_notifications(msg.task_id)
        return A2AConsumeResult(message=msg, reason="ok")

    def consume_batch(
        self,
        *,
        to_agent: str,
        batch_size: int = 10,
    ) -> A2AConsumeBatchResult:
        if batch_size < 1:
            raise ValueError("batch_size must be >= 1")
        now = self._now_iso()
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT *
                FROM a2a_messages
                WHERE to_agent = ?
                  AND status = 'pending'
                  AND expires_at > ?
                ORDER BY created_at ASC
                LIMIT ?
                """,
                (to_agent, now, batch_size),
            ).fetchall()
            if not rows:
                return A2AConsumeBatchResult(messages=[], reason="empty")

            claimed: list[A2AMessage] = []
            for row in rows:
                message_id = row["message_id"]
                attempt = int(row["attempt"] or 0) + 1
                cursor = conn.execute(
                    """
                    UPDATE a2a_messages
                    SET status='in_progress', attempt=?, status_updated_at=?
                    WHERE message_id=? AND status='pending' AND expires_at > ?
                    """,
                    (attempt, now, message_id, now),
                )
                if (cursor.rowcount or 0) <= 0:
                    continue
                claimed.append(
                    A2AMessage(
                        message_id=row["message_id"],
                        from_agent=row["from_agent"],
                        to_agent=row["to_agent"],
                        task=row["task"],
                        payload=self._loads_dict(row["payload_json"]),
                        correlation_id=row["correlation_id"],
                        ttl_seconds=int(row["ttl_seconds"]),
                        attempt=attempt,
                        status="in_progress",
                        created_at=row["created_at"],
                        status_updated_at=now,
                    )
                )

        if not claimed:
            return A2AConsumeBatchResult(messages=[], reason="empty")

        GLOBAL_METRICS.incr("a2a.consume_batch")
        GLOBAL_METRICS.incr("a2a.consume_batch.messages", len(claimed))
        self._log(
            "a2a.consume_batch",
            {"to_agent": to_agent, "batch_size": batch_size},
            {"claimed": len(claimed), "message_ids": [m.message_id for m in claimed]},
        )
        for msg in claimed:
            self._publish_live_events(msg.task_id)
            self._deliver_push_notifications(msg.task_id)
        return A2AConsumeBatchResult(messages=claimed, reason="ok")

    def consume_long_poll(
        self,
        *,
        to_agent: str,
        max_wait_ms: int = 5_000,
        poll_interval_ms: int = 50,
    ) -> A2AConsumeResult:
        if max_wait_ms < 0:
            raise ValueError("max_wait_ms must be >= 0")
        if poll_interval_ms < 1:
            raise ValueError("poll_interval_ms must be >= 1")
        deadline = time.monotonic() + (max_wait_ms / 1000.0)
        interval_s = poll_interval_ms / 1000.0
        while True:
            result = self.consume(to_agent=to_agent)
            if result.message is not None:
                return result
            if time.monotonic() >= deadline:
                return result
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return result
            time.sleep(min(interval_s, remaining))

    def ack(self, *, message_id: str, result: dict[str, Any] | None = None) -> bool:
        now = self._now_iso()
        with get_connection(self.db_path) as conn:
            cursor = conn.execute(
                """
                UPDATE a2a_messages
                SET status='acked', result_json=?, acked_at=?, status_updated_at=?
                WHERE message_id=?
                  AND status IN ('pending', 'in_progress', 'input_required', 'auth_required')
                """,
                (self._json_dumps(result or {}), now, now, message_id),
            )
            ok = (cursor.rowcount or 0) > 0
        if ok:
            GLOBAL_METRICS.incr("a2a.ack")
            self._log("a2a.ack", {"message_id": message_id}, result or {})
            self._publish_live_events(f"task_{message_id}")
            self._deliver_push_notifications(f"task_{message_id}")
        return ok

    def nack(self, *, message_id: str, error: str) -> bool:
        moved_to_dlq = False
        now = self._now_iso()
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM a2a_messages WHERE message_id = ?",
                (message_id,),
            ).fetchone()
            if row is None:
                return False
            status = str(row["status"])
            if status not in {"pending", "in_progress", "input_required", "auth_required"}:
                return False

            attempt = int(row["attempt"] or 0)
            failed_attempt = attempt if status == "in_progress" and attempt > 0 else attempt + 1
            payload_json = row["payload_json"] or "{}"
            error_json = self._json_dumps({"error": error})
            if failed_attempt >= self.max_attempts:
                cursor = conn.execute(
                    """
                    UPDATE a2a_messages
                    SET status='dlq', attempt=?, error_json=?, status_updated_at=?
                    WHERE message_id=?
                      AND status IN ('pending', 'in_progress', 'input_required', 'auth_required')
                    """,
                    (failed_attempt, error_json, now, message_id),
                )
                if (cursor.rowcount or 0) <= 0:
                    return False
                conn.execute(
                    """
                    INSERT INTO a2a_dlq (
                        message_id, from_agent, to_agent, task, payload_json,
                        correlation_id, attempt, error, moved_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        row["message_id"],
                        row["from_agent"],
                        row["to_agent"],
                        row["task"],
                        payload_json,
                        row["correlation_id"],
                        failed_attempt,
                        error,
                        now,
                    ),
                )
                moved_to_dlq = True
            else:
                cursor = conn.execute(
                    """
                    UPDATE a2a_messages
                    SET status='pending', attempt=?, error_json=?, status_updated_at=?
                    WHERE message_id=?
                      AND status IN ('pending', 'in_progress', 'input_required', 'auth_required')
                    """,
                    (failed_attempt, error_json, now, message_id),
                )
                if (cursor.rowcount or 0) <= 0:
                    return False
        if moved_to_dlq:
            GLOBAL_METRICS.incr("a2a.dlq")
            self._log("a2a.dlq", {"message_id": message_id}, {"error": error})
            self._publish_live_events(f"task_{message_id}")
            self._deliver_push_notifications(f"task_{message_id}")
            return True

        GLOBAL_METRICS.incr("a2a.nack")
        self._log("a2a.nack", {"message_id": message_id}, {"error": error})
        self._publish_live_events(f"task_{message_id}")
        self._deliver_push_notifications(f"task_{message_id}")
        return True

    def dlq_items(self, limit: int = 100) -> list[dict[str, Any]]:
        if limit < 1:
            raise ValueError("limit must be >= 1")
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM a2a_dlq ORDER BY moved_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def replay_dlq(
        self,
        *,
        dlq_id: int | None = None,
        message_id: str | None = None,
        from_agent: str | None = None,
        task: str | None = None,
        moved_since: str | None = None,
        moved_before: str | None = None,
        limit: int = 1,
        to_agent: str | None = None,
        ttl_seconds: int = 300,
        delete_after_replay: bool = False,
        dry_run: bool = False,
    ) -> list[dict[str, Any]]:
        if dlq_id is not None and message_id is not None:
            raise ValueError("Use either dlq_id or message_id, not both.")
        if limit < 1:
            raise ValueError("limit must be >= 1")

        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            if dlq_id is not None:
                rows = conn.execute(
                    """
                    SELECT * FROM a2a_dlq
                    WHERE id = ?
                      AND (? IS NULL OR from_agent = ?)
                      AND (? IS NULL OR task = ?)
                      AND (? IS NULL OR moved_at >= ?)
                      AND (? IS NULL OR moved_at <= ?)
                    ORDER BY moved_at DESC
                    """,
                    (
                        dlq_id,
                        from_agent,
                        from_agent,
                        task,
                        task,
                        moved_since,
                        moved_since,
                        moved_before,
                        moved_before,
                    ),
                ).fetchall()
            elif message_id is not None:
                rows = conn.execute(
                    """
                    SELECT * FROM a2a_dlq
                    WHERE message_id = ?
                      AND (? IS NULL OR from_agent = ?)
                      AND (? IS NULL OR task = ?)
                      AND (? IS NULL OR moved_at >= ?)
                      AND (? IS NULL OR moved_at <= ?)
                    ORDER BY moved_at DESC
                    LIMIT ?
                    """,
                    (
                        message_id,
                        from_agent,
                        from_agent,
                        task,
                        task,
                        moved_since,
                        moved_since,
                        moved_before,
                        moved_before,
                        limit,
                    ),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM a2a_dlq
                    WHERE (? IS NULL OR from_agent = ?)
                      AND (? IS NULL OR task = ?)
                      AND (? IS NULL OR moved_at >= ?)
                      AND (? IS NULL OR moved_at <= ?)
                    ORDER BY moved_at DESC
                    LIMIT ?
                    """,
                    (
                        from_agent,
                        from_agent,
                        task,
                        task,
                        moved_since,
                        moved_since,
                        moved_before,
                        moved_before,
                        limit,
                    ),
                ).fetchall()

        replayed: list[dict[str, Any]] = []
        replayed_ids: list[int] = []
        for row in rows:
            payload_obj: dict[str, Any] = {}
            raw_payload = row["payload_json"] or "{}"
            try:
                parsed_payload = json.loads(raw_payload)
            except json.JSONDecodeError:
                parsed_payload = {}
            if isinstance(parsed_payload, dict):
                payload_obj = parsed_payload

            target_agent = to_agent or str(row["to_agent"])
            source_message_id = str(row["message_id"])
            if dry_run:
                replayed.append(
                    {
                        "dlq_id": int(row["id"]),
                        "source_message_id": source_message_id,
                        "replayed_message_id": None,
                        "to_agent": target_agent,
                        "dry_run": True,
                    }
                )
                continue

            new_message_id = self.publish(
                from_agent=str(row["from_agent"]),
                to_agent=target_agent,
                task=str(row["task"]),
                payload=payload_obj,
                correlation_id=(
                    str(row["correlation_id"]) if row["correlation_id"] is not None else None
                ),
                ttl_seconds=ttl_seconds,
            )
            replayed.append(
                {
                    "dlq_id": int(row["id"]),
                    "source_message_id": source_message_id,
                    "replayed_message_id": new_message_id,
                    "to_agent": target_agent,
                }
            )
            replayed_ids.append(int(row["id"]))

        if not dry_run and delete_after_replay and replayed_ids:
            with get_connection(self.db_path) as conn:
                conn.executemany(
                    "DELETE FROM a2a_dlq WHERE id = ?",
                    [(row_id,) for row_id in replayed_ids],
                )

        if replayed:
            GLOBAL_METRICS.incr("a2a.replay_dlq")
            self._log(
                "a2a.replay_dlq",
                {
                    "dlq_id": dlq_id,
                    "message_id": message_id,
                    "from_agent": from_agent,
                    "task": task,
                    "moved_since": moved_since,
                    "moved_before": moved_before,
                    "limit": limit,
                    "to_agent": to_agent,
                    "delete_after_replay": delete_after_replay,
                    "dry_run": dry_run,
                },
                {"count": len(replayed), "replayed": replayed},
            )
        return replayed

    def get_task(
        self, request: A2AGetTaskRequest | str, history_length: int | None = None
    ) -> A2ATask:
        if isinstance(request, str):
            task_id = request
            resolved_history_length = history_length
        else:
            task_id = request.id
            resolved_history_length = request.history_length
        message_id = self._message_id_from_task_id(task_id)
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM a2a_messages WHERE message_id = ?",
                (message_id,),
            ).fetchone()
        if row is None:
            raise ValueError(f"Task not found: {task_id}")
        return self._row_to_task(
            row, history_length=resolved_history_length, include_artifacts=True
        )

    def list_tasks(
        self, request: A2AListTasksRequest | None = None, **kwargs: Any
    ) -> A2AListTasksResponse:
        req = request or A2AListTasksRequest(**kwargs)
        cursor = self._decode_page_token(req.page_token)
        sql_filters = [
            "(? IS NULL OR correlation_id = ?)",
            "(? IS NULL OR status_updated_at >= ?)",
        ]
        params: list[Any] = [
            req.context_id,
            req.context_id,
            req.status_timestamp_after,
            req.status_timestamp_after,
        ]
        if cursor is not None:
            sql_filters.append(
                "(status_updated_at < ? OR (status_updated_at = ? AND message_id < ?))"
            )
            params.extend([cursor[0], cursor[0], cursor[1]])

        where_clause = " AND ".join(sql_filters)
        allowed_statuses = self._local_statuses_for_task_state(req.status)
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT *
                FROM a2a_messages
                WHERE {where_clause}
                ORDER BY status_updated_at DESC, message_id DESC
                """,
                params,
            ).fetchall()
        if allowed_statuses is not None:
            rows = [row for row in rows if str(row["status"]) in allowed_statuses]
        total_size = len(rows)
        page_rows = rows[: req.page_size]
        tasks = [
            self._row_to_task(
                row,
                history_length=req.history_length,
                include_artifacts=req.include_artifacts,
            )
            for row in page_rows
        ]
        next_page_token = ""
        if total_size > req.page_size and page_rows:
            last = page_rows[-1]
            next_page_token = self._encode_page_token(
                status_updated_at=str(last["status_updated_at"]),
                message_id=str(last["message_id"]),
            )
        return A2AListTasksResponse(
            tasks=tasks,
            nextPageToken=next_page_token,
            pageSize=req.page_size,
            totalSize=total_size,
        )

    def cancel_task(self, task_id: str, metadata: dict[str, Any] | None = None) -> A2ATask:
        message_id = self._message_id_from_task_id(task_id)
        now = self._now_iso()
        error_payload: dict[str, Any] = {"error": "canceled"}
        if metadata:
            error_payload["metadata"] = metadata
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM a2a_messages WHERE message_id = ?",
                (message_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"Task not found: {task_id}")
            status = str(row["status"])
            if status in {"acked", "failed", "dlq", "canceled", "rejected"}:
                raise ValueError(f"Task is not cancelable in status {status!r}.")
            conn.execute(
                """
                UPDATE a2a_messages
                SET status='canceled', error_json=?, status_updated_at=?
                WHERE message_id=?
                """,
                (self._json_dumps(error_payload), now, message_id),
            )
            updated = conn.execute(
                "SELECT * FROM a2a_messages WHERE message_id = ?",
                (message_id,),
            ).fetchone()
        assert updated is not None
        task = self._row_to_task(updated, history_length=None, include_artifacts=True)
        self._log("a2a.cancel_task", {"task_id": task_id}, {"status": "canceled"})
        self._publish_live_events(task.id)
        self._deliver_push_notifications(task.id)
        return task

    def subscribe_to_task(self, task_id: str) -> list[A2AStreamResponse]:
        task = self.get_task(task_id)
        if task.status.state in {
            A2ATaskState.COMPLETED,
            A2ATaskState.FAILED,
            A2ATaskState.CANCELED,
            A2ATaskState.REJECTED,
        }:
            raise ValueError(f"Task is terminal and cannot be subscribed: {task_id}")
        stream: list[A2AStreamResponse] = [A2AStreamResponse(task=task)]
        stream.append(
            A2AStreamResponse(
                statusUpdate=A2ATaskStatusUpdateEvent(
                    taskId=task.id,
                    contextId=str(task.context_id or ""),
                    status=task.status,
                    metadata=task.metadata,
                )
            )
        )
        return stream

    def list_task_events(
        self,
        task_id: str,
        *,
        after_sequence: int | None = None,
        limit: int | None = None,
    ) -> list[A2ALiveTaskEvent]:
        message_id = self._message_id_from_task_id(task_id)
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            exists = conn.execute(
                "SELECT 1 FROM a2a_messages WHERE message_id = ?",
                (message_id,),
            ).fetchone()
            if exists is None:
                raise ValueError(f"Unknown task: {task_id}")
            params: list[Any] = [task_id]
            clauses = ["task_id = ?"]
            if after_sequence is not None:
                clauses.append("sequence > ?")
                params.append(int(after_sequence))
            sql = (
                "SELECT sequence, payload_json FROM a2a_task_events "
                f"WHERE {' AND '.join(clauses)} ORDER BY sequence ASC"
            )
            if limit is not None:
                sql += " LIMIT ?"
                params.append(int(limit))
            rows = conn.execute(sql, tuple(params)).fetchall()
        return [
            A2ALiveTaskEvent(
                sequence=int(row["sequence"]),
                payload=json.loads(str(row["payload_json"])),
            )
            for row in rows
        ]

    def create_push_notification_config(
        self,
        *,
        task_id: str,
        url: str,
        config_id: str | None = None,
        token: str | None = None,
        authentication: dict[str, Any] | None = None,
        tenant: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> A2APushNotificationConfig:
        _ = self.get_task(task_id)
        stored_metadata = dict(metadata or {})
        if tenant:
            stored_metadata["_a2a_tenant"] = tenant
        config = A2APushNotificationConfig(
            id=config_id or f"push_{uuid4().hex[:16]}",
            tenant=tenant,
            taskId=task_id,
            url=url,
            token=token,
            authentication=authentication,
            metadata=stored_metadata,
        )
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO a2a_push_notification_configs (
                    id, task_id, url, token, authentication_json, metadata_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,  # noqa: E501
                (
                    config.id,
                    config.task_id,
                    config.url,
                    config.token,
                    self._json_dumps(
                        config.authentication.model_dump(by_alias=True, mode="json")
                        if config.authentication
                        else {},
                    ),
                    self._json_dumps(config.metadata),
                    config.created_at,
                    config.updated_at,
                ),
            )
        self._log("a2a.push_config.create", {"task_id": task_id, "url": url}, {"id": config.id})
        return config

    def get_push_notification_config(
        self, *, task_id: str, config_id: str
    ) -> A2APushNotificationConfig | None:
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT *
                FROM a2a_push_notification_configs
                WHERE task_id = ? AND id = ?
                """,
                (task_id, config_id),
            ).fetchone()
        if row is None:
            return None
        return self._push_row_to_config(row)

    def list_push_notification_configs(
        self,
        *,
        task_id: str,
        page_size: int = 50,
        page_token: str = "",
    ) -> A2AListTaskPushNotificationConfigsResponse:
        if page_size < 1 or page_size > 100:
            raise ValueError("page_size must be between 1 and 100")
        cursor = self._decode_page_token(page_token)
        params: list[Any] = [task_id]
        where_extra = ""
        if cursor is not None:
            where_extra = " AND (updated_at < ? OR (updated_at = ? AND id < ?))"
            params.extend([cursor[0], cursor[0], cursor[1]])
        with get_connection(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            total_size = int(
                conn.execute(
                    "SELECT COUNT(*) FROM a2a_push_notification_configs WHERE task_id = ?",
                    (task_id,),
                ).fetchone()[0]
            )
            rows = conn.execute(
                f"""
                SELECT *
                FROM a2a_push_notification_configs
                WHERE task_id = ?{where_extra}
                ORDER BY updated_at DESC, id DESC
                LIMIT ?
                """,
                [*params, page_size + 1],
            ).fetchall()
        page_rows = rows[:page_size]
        configs = [self._push_row_to_config(row) for row in page_rows]
        next_page_token = ""
        if len(rows) > page_size and page_rows:
            last = page_rows[-1]
            next_page_token = self._encode_page_token(
                status_updated_at=str(last["updated_at"]),
                message_id=str(last["id"]),
            )
        return A2AListTaskPushNotificationConfigsResponse(
            configs=configs,
            nextPageToken=next_page_token,
            pageSize=page_size,
            totalSize=total_size,
        )

    def delete_push_notification_config(self, *, task_id: str, config_id: str) -> bool:
        with get_connection(self.db_path) as conn:
            cursor = conn.execute(
                """
                DELETE FROM a2a_push_notification_configs
                WHERE task_id = ? AND id = ?
                """,
                (task_id, config_id),
            )
            ok = (cursor.rowcount or 0) > 0
        if ok:
            self._log("a2a.push_config.delete", {"task_id": task_id}, {"id": config_id})
        return ok

    def build_task_stream(self, task_id: str) -> list[A2AStreamResponse]:
        task = self.get_task(task_id)
        stream: list[A2AStreamResponse] = [A2AStreamResponse(task=task)]
        stream.append(
            A2AStreamResponse(
                statusUpdate=A2ATaskStatusUpdateEvent(
                    taskId=task.id,
                    contextId=str(task.context_id or ""),
                    status=task.status,
                    metadata=task.metadata,
                )
            )
        )
        for artifact in task.artifacts or []:
            stream.append(
                A2AStreamResponse(
                    artifactUpdate=A2ATaskArtifactUpdateEvent(
                        taskId=task.id,
                        contextId=str(task.context_id or ""),
                        artifact=artifact,
                        append=False,
                        lastChunk=True,
                        metadata=task.metadata,
                    )
                )
            )
        return stream

    def _log(self, event_type: str, inputs: dict[str, Any], outputs: dict[str, Any]) -> None:
        if self.event_log is None:
            return
        self.event_log.log_event(
            event_type=event_type,
            actor="a2a_bus",
            inputs=inputs,
            outputs=outputs,
            status="completed",
            latency_ms=0,
        )

    def _deliver_push_notifications(self, task_id: str) -> None:
        if self.push_delivery is None:
            return
        try:
            configs = self.list_push_notification_configs(task_id=task_id, page_size=100).configs
        except Exception:
            return
        if not configs:
            return
        try:
            task = self.get_task(task_id)
            events = self.build_task_stream(task_id)
        except Exception:
            return

        def _deliver() -> None:
            try:
                self.push_delivery.deliver(task=task, configs=configs, events=events)
            except Exception:
                return

        if self.push_delivery_inline:
            _deliver()
            return

        thread = threading.Thread(
            target=_deliver,
            name=f"a2a-push-delivery-{task_id[:24]}",
            daemon=True,
        )
        thread.start()

    def _publish_live_events(self, task_id: str) -> None:
        if self.live_events is None:
            return
        try:
            events = self._record_task_events(task_id)
            self.live_events.publish(task_id, events)
        except Exception:
            return

    def _record_task_events(self, task_id: str) -> list[A2ALiveTaskEvent]:
        payloads = [
            event.model_dump(by_alias=True, exclude_none=True, mode="json")
            for event in self.build_task_stream(task_id)
        ]
        created_at = self._now_iso()
        recorded: list[A2ALiveTaskEvent] = []
        with get_connection(self.db_path) as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(sequence), 0) FROM a2a_task_events WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            next_sequence = int(row[0] or 0) + 1 if row is not None else 1
            for payload in payloads:
                event_type = "message"
                if "task" in payload:
                    event_type = "task"
                elif "statusUpdate" in payload:
                    event_type = "status_update"
                elif "artifactUpdate" in payload:
                    event_type = "artifact_update"
                conn.execute(
                    """
                    INSERT INTO a2a_task_events (
                        task_id, sequence, event_type, payload_json, created_at
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        task_id,
                        next_sequence,
                        event_type,
                        self._json_dumps(payload),
                        created_at,
                    ),
                )
                recorded.append(A2ALiveTaskEvent(sequence=next_sequence, payload=payload))
                next_sequence += 1
        return recorded
