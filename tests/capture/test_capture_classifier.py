"""Tests for the heuristic content classifier."""

from brain.ingest.classifier import classify_capture
from brain.ingest.models import NoteType, RawCapture, SourceType, UserIntent


def _cap(text: str, intent: UserIntent = UserIntent.UNKNOWN) -> RawCapture:
    return RawCapture(source_type=SourceType.CLI_TEXT, raw_text=text, user_intent=intent)


class TestExplicitIntent:
    def test_meeting_intent(self):
        assert classify_capture(_cap("anything", UserIntent.MEETING)) == NoteType.MEETING

    def test_decision_intent(self):
        assert classify_capture(_cap("anything", UserIntent.DECISION)) == NoteType.DECISION

    def test_task_intent(self):
        assert classify_capture(_cap("anything", UserIntent.TASK)) == NoteType.TASK

    def test_note_intent(self):
        assert classify_capture(_cap("anything", UserIntent.NOTE)) == NoteType.NOTE


class TestHeuristics:
    def test_meeting_transcript(self):
        text = """Alice: Let's review the agenda for today's meeting.
Bob: I have updates on the sprint.
10:30 AM - Started discussion on migration.
"""
        assert classify_capture(_cap(text)) == NoteType.MEETING

    def test_decision_text(self):
        text = "After discussion, we decided to use PostgreSQL for the new service."
        assert classify_capture(_cap(text)) == NoteType.DECISION

    def test_task_text(self):
        text = "TODO: Fix the ingestion pipeline before release."
        assert classify_capture(_cap(text)) == NoteType.TASK

    def test_checkbox_task(self):
        text = "- [ ] Review PR\n- [x] Write tests\n- [ ] Deploy to staging"
        assert classify_capture(_cap(text)) == NoteType.TASK

    def test_url_heavy_reference(self):
        text = "https://example.com/api https://docs.example.com/guide"
        assert classify_capture(_cap(text)) == NoteType.REFERENCE

    def test_short_text_idea(self):
        text = "What if we added a streaming ingestion mode?"
        assert classify_capture(_cap(text)) == NoteType.IDEA

    def test_long_text_note(self):
        text = "This is a longer piece of text that describes " * 20 + "something important."
        assert classify_capture(_cap(text)) == NoteType.NOTE

    def test_empty_text(self):
        assert classify_capture(_cap("")) == NoteType.NOTE
