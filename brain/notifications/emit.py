"""High-level emit helpers for typed notifications.

Call these from anywhere in the codebase — they wrap
:class:`~brain.notifications.store.NotificationStore` so callers don't have
to construct a store themselves.
"""

from __future__ import annotations

from typing import Any

from brain.notifications.models import (
    Notification,
    NotificationRecipientType,
    NotificationSeverity,
)
from brain.notifications.store import NotificationStore


def notify_user(
    type: str,
    *,
    subject: str = "",
    body: str = "",
    severity: NotificationSeverity | str = NotificationSeverity.INFO,
    subject_type: str = "",
    subject_id: str = "",
    metadata: dict[str, Any] | None = None,
    store: NotificationStore | None = None,
) -> Notification:
    """Post a notification to the default operator inbox."""
    return _emit(
        recipient_type=NotificationRecipientType.USER,
        recipient_id="",
        type=type,
        subject=subject,
        body=body,
        severity=severity,
        subject_type=subject_type,
        subject_id=subject_id,
        metadata=metadata,
        store=store,
    )


def notify_agent(
    agent_id: str,
    type: str,
    *,
    subject: str = "",
    body: str = "",
    severity: NotificationSeverity | str = NotificationSeverity.INFO,
    subject_type: str = "",
    subject_id: str = "",
    metadata: dict[str, Any] | None = None,
    store: NotificationStore | None = None,
) -> Notification:
    """Post a notification addressed to a specific agent (by slug)."""
    return _emit(
        recipient_type=NotificationRecipientType.AGENT,
        recipient_id=agent_id,
        type=type,
        subject=subject,
        body=body,
        severity=severity,
        subject_type=subject_type,
        subject_id=subject_id,
        metadata=metadata,
        store=store,
    )


def _emit(
    *,
    recipient_type: NotificationRecipientType,
    recipient_id: str,
    type: str,
    subject: str,
    body: str,
    severity: NotificationSeverity | str,
    subject_type: str,
    subject_id: str,
    metadata: dict[str, Any] | None,
    store: NotificationStore | None,
) -> Notification:
    sev = severity if isinstance(severity, NotificationSeverity) else NotificationSeverity(severity)
    notification = Notification(
        recipient_type=recipient_type,
        recipient_id=recipient_id,
        type=type,
        severity=sev,
        subject=subject,
        body=body,
        subject_type=subject_type,
        subject_id=subject_id,
        metadata=metadata or {},
    )
    active_store = store if store is not None else NotificationStore()
    return active_store.emit(notification)
