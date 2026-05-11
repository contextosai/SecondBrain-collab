"""Tests for vault markdown writer."""

import frontmatter

from brain.ingest.models import NormalizedNote, NoteType
from brain.ingest.vault_writer import _build_filename, _slugify, write_note_to_vault


class TestSlugify:
    def test_basic(self):
        assert _slugify("Hello World") == "hello-world"

    def test_special_chars(self):
        assert _slugify("What's up? #test!") == "whats-up-test"

    def test_max_length(self):
        slug = _slugify("a" * 100)
        assert len(slug) <= 50

    def test_empty(self):
        assert _slugify("") == ""


class TestBuildFilename:
    def test_format(self):
        note = NormalizedNote(
            note_type=NoteType.NOTE,
            title="Test Title",
            body_markdown="body",
            source_capture_id="cap_123",
        )
        fn = _build_filename(note)
        assert fn.endswith(".md")
        assert "test-title" in fn
        # Date prefix
        assert fn[:4].isdigit()


class TestWriteNote:
    def test_write_note(self, tmp_path):
        note = NormalizedNote(
            note_type=NoteType.NOTE,
            title="My Test Note",
            body_markdown="Some content here.",
            source_capture_id="cap_abc",
            tags=["test", "demo"],
            topics=["ingestion"],
        )
        path = write_note_to_vault(note, tmp_path)
        assert path.exists()
        assert path.parent.name == "00_inbox"
        assert note.vault_path is not None

        # Parse frontmatter
        post = frontmatter.load(str(path))
        assert post.metadata["note_type"] == "note"
        assert post.metadata["source_capture_id"] == "cap_abc"
        assert "test" in post.metadata["tags"]

    def test_write_meeting_note(self, tmp_path):
        note = NormalizedNote(
            note_type=NoteType.MEETING,
            title="Sprint Review",
            body_markdown="Alice: Let's discuss...",
            source_capture_id="cap_def",
            people=["Alice", "Bob"],
            decisions=["Approved migration"],
            action_items=["Alice: prepare PR"],
            open_questions=["What about backward compat?"],
        )
        path = write_note_to_vault(note, tmp_path)
        assert path.exists()
        assert path.parent.name == "04_meetings"

        post = frontmatter.load(str(path))
        assert post.metadata["note_type"] == "meeting"
        assert "Alice" in post.metadata["people"]
        assert "decisions" in post.metadata
        assert "action_items" in post.metadata
        assert "open_questions" in post.metadata

    def test_write_decision_note(self, tmp_path):
        note = NormalizedNote(
            note_type=NoteType.DECISION,
            title="Schema Choice",
            body_markdown="We decided to use PostgreSQL.",
            source_capture_id="cap_ghi",
        )
        path = write_note_to_vault(note, tmp_path)
        assert path.parent.name == "03_decisions"

    def test_write_task_note(self, tmp_path):
        note = NormalizedNote(
            note_type=NoteType.TASK,
            title="Prepare follow-up",
            body_markdown="- [ ] Prepare follow-up",
            source_capture_id="cap_task",
        )
        path = write_note_to_vault(note, tmp_path)
        assert path.parent.name == "02_tasks"

    def test_subdir_override(self, tmp_path):
        note = NormalizedNote(
            note_type=NoteType.NOTE,
            title="Custom Dir",
            body_markdown="content",
            source_capture_id="cap_jkl",
        )
        path = write_note_to_vault(note, tmp_path, subdir_override="custom")
        assert path.parent.name == "custom"

    def test_body_contains_title(self, tmp_path):
        note = NormalizedNote(
            note_type=NoteType.NOTE,
            title="Title Here",
            body_markdown="Body content.",
            source_capture_id="cap_mno",
        )
        path = write_note_to_vault(note, tmp_path)
        content = path.read_text()
        assert "# Title Here" in content
        assert "Body content." in content

    def test_meeting_body_has_sections(self, tmp_path):
        note = NormalizedNote(
            note_type=NoteType.MEETING,
            title="Meeting",
            summary="Brief summary.",
            body_markdown="Transcript text.",
            source_capture_id="cap_pqr",
            decisions=["Decision 1"],
            action_items=["Action 1"],
            open_questions=["Question 1"],
        )
        path = write_note_to_vault(note, tmp_path)
        content = path.read_text()
        assert "## Summary" in content
        assert "## Notes" in content
        assert "## Decisions" in content
        assert "## Action Items" in content
        assert "## Open Questions" in content

    def test_related_note_ids_and_confidence_in_frontmatter(self, tmp_path):
        note = NormalizedNote(
            note_type=NoteType.DECISION,
            title="Schema Choice",
            body_markdown="Use PostgreSQL.",
            source_capture_id="cap_linked",
            related_note_ids=["note_parent"],
            confidence=0.91,
        )
        path = write_note_to_vault(note, tmp_path)
        post = frontmatter.load(str(path))
        assert post.metadata["related_note_ids"] == ["note_parent"]
        assert post.metadata["confidence"] == 0.91
