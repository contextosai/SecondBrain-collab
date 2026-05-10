"""HTTP read surface for the typed notification inbox.

Paired with the `notification.*` WS events so the UI can fetch the
current list on mount and re-fetch on each push.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from brain.notifications.models import (
    NotificationRecipientType,
    NotificationSeverity,
)
from brain.notifications.store import NotificationStore
from brain.serve.auth import require_auth
from brain.serve.services import ServeServices


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter(prefix="/api/notifications")

    def _store() -> NotificationStore:
        return NotificationStore()

    @router.get("")
    def list_notifications(
        request: Request,
        only_unread: bool = Query(False),
        include_archived: bool = Query(False),
        severity: str | None = Query(None),
        recipient_type: str | None = Query(None),
        recipient_id: str | None = Query(None),
        type: str | None = Query(None),
        limit: int = Query(100, ge=1, le=500),
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        rt = NotificationRecipientType(recipient_type) if recipient_type else None
        sev = NotificationSeverity(severity) if severity else None
        store = _store()
        items = store.list(
            recipient_type=rt,
            recipient_id=recipient_id,
            only_unread=only_unread,
            include_archived=include_archived,
            severity=sev,
            type=type,
            limit=limit,
        )
        return {
            "counts": store.counts(),
            "items": [n.model_dump(mode="json") for n in items],
        }

    @router.post("/{notification_id}/read")
    def mark_read(request: Request, notification_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        ok = _store().mark_read(notification_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Already read or not found")
        return {"ok": True, "notification_id": notification_id}

    @router.post("/read-all")
    def mark_all_read(
        request: Request,
        recipient_type: str | None = Query(None),
        recipient_id: str | None = Query(None),
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        rt = NotificationRecipientType(recipient_type) if recipient_type else None
        count = _store().mark_all_read(
            recipient_type=rt,
            recipient_id=recipient_id,
        )
        return {"ok": True, "updated": count}

    @router.post("/{notification_id}/archive")
    def archive(request: Request, notification_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        ok = _store().archive(notification_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Already archived or not found")
        return {"ok": True, "notification_id": notification_id}

    return router
