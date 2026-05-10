"""Adapters that convert local reminder data into RawCapture."""

from __future__ import annotations

from brain.apple.models import LocalReminder
from brain.ingest.models import RawCapture, SourceType, UserIntent


def capture_from_apple_reminder(
    reminder: LocalReminder,
    *,
    tags: list[str] | None = None,
    project: str | None = None,
) -> RawCapture:
    """Wrap one Apple Reminder in the universal capture envelope."""
    lines = [
        f"# Reminder: {reminder.title}",
        "",
        f"Source Ref: {reminder.stable_ref}",
        f"List: {reminder.list_name or '-'}",
        f"Due At: {reminder.due_at.isoformat() if reminder.due_at else '-'}",
        f"Completed: {'yes' if reminder.completed else 'no'}",
        f"Completed At: {reminder.completed_at.isoformat() if reminder.completed_at else '-'}",
        "",
        "## Notes",
        "",
        (reminder.notes or "").strip(),
    ]
    capture = RawCapture(
        source_type=SourceType.APPLE_REMINDER,
        source_ref=reminder.stable_ref,
        title_hint=reminder.title,
        raw_text="\n".join(lines).strip(),
        tags=_merge_tags(tags, "task", "apple-reminder"),
        project_hint=project,
        user_intent=UserIntent.TASK,
        metadata={
            "apple": {
                "source_kind": "reminder",
                "source_mode": reminder.source_mode,
                "reminder_id": reminder.reminder_id,
                "stable_ref": reminder.stable_ref,
                "list_name": reminder.list_name,
                "due_at": reminder.due_at.isoformat() if reminder.due_at else None,
                "completed": reminder.completed,
                "completed_at": reminder.completed_at.isoformat()
                if reminder.completed_at
                else None,
            }
        },
    )
    capture.compute_checksum()
    return capture


def _merge_tags(tags: list[str] | None, *extra: str) -> list[str]:
    merged = list(tags or [])
    for tag in extra:
        if tag not in merged:
            merged.append(tag)
    return merged
