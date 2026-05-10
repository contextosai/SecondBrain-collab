from __future__ import annotations

from brain.chat.resume_picker import _format_row
from brain.chat.session_store import SessionMetadata, SessionOverview


def test_resume_picker_format_row_uses_last_message_preview_before_title():
    overview = SessionOverview(
        metadata=SessionMetadata(
            session_id="resume_picker_1",
            provider="local",
            model="local-echo",
            title="Saved title",
        ),
        last_message_preview="Latest message preview",
    )

    row = _format_row(1, overview, width=120)

    assert "Latest message preview" in row
    assert "Saved title" not in row


def test_resume_picker_format_row_falls_back_to_title_when_preview_missing():
    overview = SessionOverview(
        metadata=SessionMetadata(
            session_id="resume_picker_2",
            provider="local",
            model="local-echo",
            title="Saved title",
        ),
        last_message_preview="",
    )

    row = _format_row(1, overview, width=120)

    assert "Saved title" in row
