"""Operations dashboard aggregator endpoint.

Single ``/api/ops/snapshot`` endpoint the realtime Operations page hits
once on mount and re-fetches whenever the WS layer signals an
event-type the page subscribes to. Aggregates daemon status,
worker stats, task-queue depth, recent background sessions, recent
notifications, and recent decisions into a single payload so the UI
doesn't fan out to 6 endpoints on every refresh.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Query, Request

from brain.background_sessions.store import BackgroundSessionStore
from brain.daemon.heartbeat import Heartbeat
from brain.daemon.task_queue import LocalTaskQueue
from brain.decisions.store import RuntimeDecisionStore
from brain.notifications.store import NotificationStore
from brain.serve.auth import require_auth
from brain.serve.services import ServeServices

logger = logging.getLogger(__name__)


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter()

    @router.get("/api/ops/snapshot")
    def ops_snapshot(
        request: Request,
        sessions_limit: int = Query(20, ge=1, le=200),
        notifications_limit: int = Query(20, ge=1, le=200),
        decisions_limit: int = Query(20, ge=1, le=200),
    ) -> dict[str, Any]:
        require_auth(request, auth_token)

        return {
            "daemon": _daemon_snapshot(),
            "task_queue": _task_queue_snapshot(),
            "background_sessions": _background_sessions_snapshot(services, limit=sessions_limit),
            "notifications": _notifications_snapshot(limit=notifications_limit),
            "decisions": _decisions_snapshot(services, limit=decisions_limit),
        }

    return router


# ---------------------------------------------------------------------------
# section builders — each catches its own exceptions so a busted subsystem
# doesn't blank the entire dashboard
# ---------------------------------------------------------------------------


def _daemon_snapshot() -> dict[str, Any]:
    try:
        state = Heartbeat().read_state()
        return state.to_dict()
    except Exception:  # noqa: BLE001
        logger.exception("ops snapshot: daemon section failed")
        return {"runtime_status": "not_started", "error": "daemon snapshot unavailable"}


def _task_queue_snapshot() -> dict[str, Any]:
    try:
        queue = LocalTaskQueue()
        return {"counts": queue.counts()}
    except Exception:  # noqa: BLE001
        logger.exception("ops snapshot: task queue section failed")
        return {"counts": {}, "error": "task queue snapshot unavailable"}


def _background_sessions_snapshot(services: ServeServices, *, limit: int) -> dict[str, Any]:
    try:
        store = BackgroundSessionStore(services.settings.paths.db_path)
        rows = store.list(limit=limit)
        return {
            "count": len(rows),
            "items": [
                {
                    "session_id": r.session_id,
                    "engine": r.engine,
                    "runner_kind": r.runner_kind,
                    "status": r.status,
                    "title": r.title,
                    "goal": r.goal[:200] if r.goal else "",
                    "created_at": r.created_at,
                    "updated_at": r.updated_at,
                    "started_at": r.started_at,
                    "ended_at": r.ended_at,
                    "last_error": r.last_error,
                }
                for r in rows
            ],
        }
    except Exception:  # noqa: BLE001
        logger.exception("ops snapshot: background sessions section failed")
        return {"count": 0, "items": [], "error": "snapshot unavailable"}


def _notifications_snapshot(*, limit: int) -> dict[str, Any]:
    try:
        store = NotificationStore()
        recent = store.list(limit=limit)
        return {
            "counts": store.counts(),
            "items": [
                {
                    "notification_id": n.notification_id,
                    "recipient_type": n.recipient_type.value,
                    "recipient_id": n.recipient_id,
                    "type": n.type,
                    "severity": n.severity.value,
                    "subject": n.subject,
                    "body": n.body[:600] if n.body else "",
                    "subject_type": n.subject_type,
                    "subject_id": n.subject_id,
                    "read": n.read,
                    "archived": n.archived,
                    "created_at": n.created_at,
                }
                for n in recent
            ],
        }
    except Exception:  # noqa: BLE001
        logger.exception("ops snapshot: notifications section failed")
        return {"counts": {}, "items": [], "error": "snapshot unavailable"}


def _decisions_snapshot(services: ServeServices, *, limit: int) -> dict[str, Any]:
    try:
        # Use the same DB path the runtime decision store writes to.
        store = RuntimeDecisionStore(services.settings.paths.db_path)
        rows = store.query(limit=limit)
        # Counts by actor for the header chip.
        by_actor = store.count_by_actor()
        return {
            "by_actor": by_actor,
            "items": rows,
        }
    except Exception:  # noqa: BLE001
        logger.exception("ops snapshot: decisions section failed")
        return {"by_actor": [], "items": [], "error": "snapshot unavailable"}
