"""Meeting-specific capture adapter."""

from __future__ import annotations

from brain.ingest.models import RawCapture, SourceType, UserIntent


def capture_from_meeting(
    text: str,
    *,
    title: str,
    people: list[str] | None = None,
    project: str | None = None,
    date: str | None = None,
    tags: list[str] | None = None,
) -> RawCapture:
    """Create a meeting-typed RawCapture."""
    metadata: dict = {}
    if date:
        metadata["meeting_date"] = date

    cap = RawCapture(
        source_type=SourceType.TRANSCRIPT,
        source_ref="meeting",
        title_hint=title,
        raw_text=text,
        tags=tags or [],
        project_hint=project,
        people_hint=people or [],
        user_intent=UserIntent.MEETING,
        metadata=metadata,
    )
    cap.compute_checksum()
    return cap
