"""Tests for the structure extractor."""

from brain.ingest.extractor import extract_structure


class TestTitleExtraction:
    def test_markdown_heading(self):
        text = "# My Important Note\n\nSome content here."
        result = extract_structure(text)
        assert result.title == "My Important Note"

    def test_first_line_short(self):
        text = "Quick thought about ingestion\nMore details follow."
        result = extract_structure(text)
        assert result.title == "Quick thought about ingestion"

    def test_first_line_long(self):
        text = "A" * 100 + "\nMore content."
        result = extract_structure(text)
        assert len(result.title) <= 80


class TestSummary:
    def test_summary_from_text(self):
        text = "# Title\n\nFirst sentence here. Second sentence. Third sentence."
        result = extract_structure(text)
        assert result.summary is not None
        assert "First sentence" in result.summary

    def test_empty_text(self):
        result = extract_structure("")
        assert result.summary is None


class TestPeopleExtraction:
    def test_speaker_pattern(self):
        text = "Alice: Let's discuss.\nBob: I agree."
        result = extract_structure(text)
        assert "Alice" in result.people
        assert "Bob" in result.people

    def test_mentions(self):
        text = "Need to check with @sanjay about this."
        result = extract_structure(text)
        assert "sanjay" in result.people

    def test_known_people(self):
        text = "Talked to alice about the project."
        result = extract_structure(text, known_people=["Alice"])
        assert "Alice" in result.people

    def test_registry_aliases_resolve_to_canonical_people(self, tmp_path):
        registry = tmp_path / "entities.yaml"
        registry.write_text(
            "people:\n  Sanjay:\n    aliases: ['sg']\nprojects: {}\n",
            encoding="utf-8",
        )
        result = extract_structure(
            "Need SG to review the rollout.",
            entity_registry_path=str(registry),
        )
        assert "Sanjay" in result.people


class TestProjectExtraction:
    def test_known_projects(self):
        text = "Working on SecondBrain ingestion improvements."
        result = extract_structure(text, known_projects=["SecondBrain"])
        assert "SecondBrain" in result.projects

    def test_no_known_projects(self):
        text = "Working on something."
        result = extract_structure(text)
        assert result.projects == []

    def test_registry_aliases_resolve_to_canonical_projects(self, tmp_path):
        registry = tmp_path / "entities.yaml"
        registry.write_text(
            "people: {}\nprojects:\n  SecondBrain:\n    aliases: ['sb', 'second-brain']\n",
            encoding="utf-8",
        )
        result = extract_structure(
            "The sb migration is ready for rollout.",
            entity_registry_path=str(registry),
        )
        assert "SecondBrain" in result.projects


class TestDecisions:
    def test_decision_extraction(self):
        text = (
            "After review, we decided to use the new schema. The team approved the migration plan."
        )
        result = extract_structure(text)
        assert len(result.decisions) >= 1

    def test_no_decisions(self):
        text = "Just a regular note about nothing in particular."
        result = extract_structure(text)
        assert result.decisions == []


class TestActionItems:
    def test_todo_extraction(self):
        text = "TODO: Fix the parser before Friday."
        result = extract_structure(text)
        assert len(result.action_items) >= 1

    def test_will_do_extraction(self):
        text = "Alice will update the documentation by Monday."
        result = extract_structure(text)
        assert len(result.action_items) >= 1


class TestQuestions:
    def test_question_mark(self):
        text = "What embedding model should we use for production?"
        result = extract_structure(text)
        assert len(result.open_questions) >= 1

    def test_tbd(self):
        text = "The deployment timeline is TBD pending review."
        result = extract_structure(text)
        assert len(result.open_questions) >= 1


class TestURLs:
    def test_url_extraction(self):
        text = "See https://example.com/docs and https://api.example.com/v2"
        result = extract_structure(text)
        assert len(result.urls) == 2


class TestTopics:
    def test_topic_extraction(self):
        text = "The ingestion pipeline needs better chunking. Chunking quality affects retrieval. Retrieval is the core feature."  # noqa: E501
        result = extract_structure(text)
        assert len(result.topics) > 0
        # "chunking" or "retrieval" should be top topics
        topic_set = set(result.topics)
        assert "chunking" in topic_set or "retrieval" in topic_set
