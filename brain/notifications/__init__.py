"""Typed notifications — the SB equivalent of a managed-agents platform inbox.

Distinct from :mod:`brain.inbox_state` (which is the gmail/calendar inbox
view). This package holds first-party SB notifications: background-session
completions, decision outcomes, autopilot run results, and any other
agent-emitted signals that want to surface in an operator feed.

Polymorphic on ``recipient_type`` (``user`` or ``agent``) so the same pipe
works for "tell me when my scheduled agent finishes" and "tell the travel
agent that a follow-on issue was filed."
"""

from brain.notifications.emit import notify_agent, notify_user
from brain.notifications.models import (
    Notification,
    NotificationRecipientType,
    NotificationSeverity,
)
from brain.notifications.store import NotificationStore

__all__ = [
    "Notification",
    "NotificationRecipientType",
    "NotificationSeverity",
    "NotificationStore",
    "notify_user",
    "notify_agent",
]
