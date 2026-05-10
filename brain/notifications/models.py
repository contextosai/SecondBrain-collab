"""Pydantic models for the typed notification inbox."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field


class NotificationSeverity(str, Enum):
    """Severity ladder borrowed from the managed-agents umbrella doc.

    * ``INFO`` — FYI, low-priority (background-session completed, cron run)
    * ``ATTENTION`` — operator should look (agent flagged a blocker)
    * ``ACTION_REQUIRED`` — operator decision needed (approval, dispute)
    """

    INFO = "info"
    ATTENTION = "attention"
    ACTION_REQUIRED = "action_required"


class NotificationRecipientType(str, Enum):
    """Who receives the notification."""

    USER = "user"
    AGENT = "agent"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _new_id() -> str:
    return f"n_{uuid4().hex[:12]}"


class Notification(BaseModel):
    """A single notification record."""

    notification_id: str = Field(default_factory=_new_id)

    recipient_type: NotificationRecipientType = NotificationRecipientType.USER
    recipient_id: str = Field(
        default="",
        description=(
            "Recipient identifier. Empty string = the default local operator. "
            "For AGENT recipients this is the agent slug."
        ),
    )

    type: str = Field(
        min_length=1,
        description=(
            "Short dotted event type, e.g. 'session.completed', "
            "'decision.emitted', 'autopilot.failed'."
        ),
    )
    severity: NotificationSeverity = NotificationSeverity.INFO
    subject: str = Field(default="", description="Short one-line headline.")
    body: str = Field(default="", description="Optional detail / markdown body.")

    # Optional references back to the object the notification is about
    subject_type: str = Field(default="", description="e.g. 'background_session', 'decision'.")
    subject_id: str = Field(default="")

    read: bool = False
    archived: bool = False

    created_at: str = Field(default_factory=_utc_now)
    read_at: str | None = None
    archived_at: str | None = None

    metadata: dict[str, Any] = Field(default_factory=dict)
