from __future__ import annotations

from brain.kernel.tooling.registry import get_default_registry


def test_kernel_registry_includes_apple_tools(test_env) -> None:
    _ = test_env
    registry = get_default_registry()
    assert registry.get("apple.health") is not None
    assert registry.get("apple.mailboxes") is not None
    assert registry.get("apple.mail_get") is not None
    assert registry.get("apple.mail_search") is not None
    assert registry.get("apple.calendar_events") is not None
    assert registry.get("apple.calendar_get") is not None
    assert registry.get("apple.calendar_next") is not None
    assert registry.get("apple.event_attendees") is not None
    assert registry.get("apple.reminders") is not None
    assert registry.get("apple.reminder_get") is not None
    assert registry.get("apple.day_summary") is not None
    assert registry.get("apple.next_meeting_unread_mail") is not None
    assert registry.get("apple.recent_attendee_mail") is not None
