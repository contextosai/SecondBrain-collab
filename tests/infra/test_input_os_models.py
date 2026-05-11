"""Tests for Input OS data models (RawCapture, NormalizedNote)."""

from datetime import datetime

from brain.ingest.models import (
    CaptureStatus,
    NormalizedNote,
    NoteType,
    RawCapture,
    SourceType,
    UserIntent,
    compute_text_checksum,
)


class TestRawCapture:
    def test_defaults(self):
        cap = RawCapture(source_type=SourceType.CLI_TEXT)
        assert cap.capture_id.startswith("cap_")
        assert cap.status == CaptureStatus.RECEIVED
        assert cap.user_intent == UserIntent.UNKNOWN
        assert cap.tags == []
        assert cap.people_hint == []
        assert isinstance(cap.captured_at, datetime)

    def test_compute_checksum(self):
        cap = RawCapture(source_type=SourceType.CLI_TEXT, raw_text="hello world")
        result = cap.compute_checksum()
        assert result is not None
        assert cap.checksum == result
        assert cap.checksum == compute_text_checksum("hello world")

    def test_checksum_none_without_text(self):
        cap = RawCapture(source_type=SourceType.FILE)
        result = cap.compute_checksum()
        assert result is None

    def test_all_source_types(self):
        for st in SourceType:
            cap = RawCapture(source_type=st)
            assert cap.source_type == st

    def test_all_user_intents(self):
        for intent in UserIntent:
            cap = RawCapture(source_type=SourceType.CLI_TEXT, user_intent=intent)
            assert cap.user_intent == intent

    def test_metadata_dict(self):
        cap = RawCapture(
            source_type=SourceType.FILE,
            metadata={"key": "value", "nested": {"a": 1}},
        )
        assert cap.metadata["key"] == "value"


class TestNormalizedNote:
    def test_defaults(self):
        note = NormalizedNote(
            note_type=NoteType.NOTE,
            title="Test",
            body_markdown="body",
            source_capture_id="cap_123",
        )
        assert note.note_id.startswith("note_")
        assert note.note_type == NoteType.NOTE
        assert note.decisions == []
        assert note.action_items == []

    def test_meeting_note(self):
        note = NormalizedNote(
            note_type=NoteType.MEETING,
            title="Sprint Review",
            body_markdown="transcript...",
            source_capture_id="cap_456",
            people=["Alice", "Bob"],
            decisions=["Approved schema migration"],
            action_items=["Alice: prepare PR"],
        )
        assert note.note_type == NoteType.MEETING
        assert len(note.people) == 2
        assert len(note.decisions) == 1

    def test_related_note_ids(self):
        note = NormalizedNote(
            note_type=NoteType.DECISION,
            title="Schema Choice",
            body_markdown="body",
            source_capture_id="cap_related",
            related_note_ids=["note_parent"],
        )
        assert note.related_note_ids == ["note_parent"]

    def test_confidence_optional(self):
        note = NormalizedNote(
            note_type=NoteType.NOTE,
            title="Confidence Note",
            body_markdown="body",
            source_capture_id="cap_789",
            confidence=0.87,
        )
        assert note.confidence == 0.87


class TestChecksum:
    def test_deterministic(self):
        a = compute_text_checksum("test")
        b = compute_text_checksum("test")
        assert a == b

    def test_different_text(self):
        a = compute_text_checksum("hello")
        b = compute_text_checksum("world")
        assert a != b
