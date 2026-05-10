"""Tests for the capture normalization pipeline."""

import frontmatter
import pytest

from brain.ingest.artifact_store import ArtifactStore
from brain.ingest.capture_store import CaptureStore
from brain.ingest.models import CaptureStatus, RawCapture, SourceType, UserIntent
from brain.memory import MemoryStore
from brain.ingest.pipeline import persist_capture, process_capture
from brain.db.migrator import run_migrations


@pytest.fixture
def store(tmp_path):
    db_path = tmp_path / "test.db"
    run_migrations(db_path)
    return CaptureStore(db_path)


@pytest.fixture
def vault(tmp_path):
    v = tmp_path / "vault"
    v.mkdir()
    (v / "00_inbox").mkdir()
    (v / "04_meetings").mkdir()
    (v / "03_decisions").mkdir()
    return v


def _make_capture(text: str = "Test note", intent: UserIntent = UserIntent.NOTE) -> RawCapture:
    cap = RawCapture(
        source_type=SourceType.CLI_TEXT,
        source_ref="cli",
        raw_text=text,
        user_intent=intent,
    )
    cap.compute_checksum()
    return cap


class _RecordingEventLog:
    def __init__(self):
        self.events: list[dict] = []

    def log_event(self, **kwargs):
        self.events.append(kwargs)


class TestPipelineBasic:
    def test_note_through_pipeline(self, store, vault):
        cap = _make_capture("A quick thought about architecture.")
        result = process_capture(cap, capture_store=store, vault_root=vault)
        assert result.status in (CaptureStatus.NORMALIZED, CaptureStatus.INDEXED)
        assert result.note_id is not None
        assert result.vault_path is not None
        # Verify vault file exists
        assert (vault / result.vault_path).exists()
        evidence = MemoryStore(store.db_path).source_evidence_list(
            source_ref=f"capture:{cap.capture_id}",
            limit=10,
        )
        assert evidence
        assert evidence[0].capture_id == cap.capture_id
        assert evidence[0].metadata["note_id"] == result.note_id

    def test_capture_persisted_in_store(self, store, vault):
        cap = _make_capture("Persisted note")
        process_capture(cap, capture_store=store, vault_root=vault)
        loaded = store.get(cap.capture_id)
        assert loaded is not None
        assert loaded.raw_text == "Persisted note"

    def test_meeting_capture(self, store, vault):
        text = """Alice: Let's review the sprint.
Bob: I have the metrics ready.
Alice: Good, let's decide on the timeline."""
        cap = _make_capture(text, intent=UserIntent.MEETING)
        cap.title_hint = "Sprint Review"
        result = process_capture(cap, capture_store=store, vault_root=vault)
        assert result.status in (CaptureStatus.NORMALIZED, CaptureStatus.INDEXED)
        assert result.vault_path is not None
        assert "04_meetings" in result.vault_path

    def test_meeting_capture_fans_out_decisions_and_tasks(self, store, vault):
        text = (
            "Alice: We decided to use PostgreSQL for the new service.\n"
            "Bob: Alice will prepare the migration plan by Friday."
        )
        cap = _make_capture(text, intent=UserIntent.MEETING)
        cap.title_hint = "Architecture Sync"

        result = process_capture(cap, capture_store=store, vault_root=vault)

        assert result.status in (CaptureStatus.NORMALIZED, CaptureStatus.INDEXED)
        assert result.vault_path is not None
        assert result.related_note_ids
        assert result.related_vault_paths

        meeting_post = frontmatter.load(str(vault / result.vault_path))
        assert meeting_post.metadata["note_type"] == "meeting"
        assert meeting_post.metadata["related_note_ids"] == result.related_note_ids

        decision_paths = [
            path for path in result.related_vault_paths if path.startswith("03_decisions/")
        ]
        task_paths = [path for path in result.related_vault_paths if path.startswith("02_tasks/")]
        assert decision_paths
        assert task_paths

        decision_post = frontmatter.load(str(vault / decision_paths[0]))
        assert decision_post.metadata["note_type"] == "decision"
        assert cap.capture_id == decision_post.metadata["source_capture_id"]
        assert result.note_id in decision_post.metadata["related_note_ids"]

        task_post = frontmatter.load(str(vault / task_paths[0]))
        assert task_post.metadata["note_type"] == "task"
        assert result.note_id in task_post.metadata["related_note_ids"]

        artifact_store = ArtifactStore(store.db_path)
        artifacts = artifact_store.list_artifacts(capture_id=cap.capture_id, limit=20)
        open_loops = artifact_store.list_open_loops(limit=20)
        assert artifacts
        assert any(artifact.artifact_type.value == "open_loop" for artifact in artifacts)
        assert open_loops

        memory_store = MemoryStore(store.db_path)
        promoted = memory_store.ltm_list(status="active", limit=20)
        assert any("PostgreSQL" in memory.content for memory in promoted)

    def test_emits_received_event_before_processing(self, store, vault):
        event_log = _RecordingEventLog()
        cap = _make_capture("Evented note", intent=UserIntent.NOTE)
        process_capture(
            cap,
            capture_store=store,
            vault_root=vault,
            event_log=event_log,
        )
        assert event_log.events
        assert event_log.events[0]["event_type"] == "capture.received"
        assert event_log.events[0]["inputs"]["user_intent"] == "note"

    def test_persist_capture_only_queues_work(self, store, vault):
        event_log = _RecordingEventLog()
        cap = _make_capture("Persist-first note", intent=UserIntent.NOTE)

        result = persist_capture(cap, capture_store=store, event_log=event_log)

        assert result.status == CaptureStatus.PERSISTED
        loaded = store.get(cap.capture_id)
        assert loaded is not None
        assert loaded.status == CaptureStatus.PERSISTED
        assert [event["event_type"] for event in event_log.events] == [
            "capture.received",
            "capture.persisted",
        ]

    def test_process_from_persisted_completes_pipeline(self, store, vault):
        cap = _make_capture("Deferred note body", intent=UserIntent.NOTE)
        persist_capture(cap, capture_store=store)

        result = process_capture(
            cap,
            capture_store=store,
            vault_root=vault,
            start_from_persisted=True,
        )

        assert result.status in (CaptureStatus.NORMALIZED, CaptureStatus.INDEXED)
        loaded = store.get(cap.capture_id)
        assert loaded is not None
        assert loaded.status in (CaptureStatus.NORMALIZED, CaptureStatus.INDEXED)
        assert result.vault_path is not None


class TestDedup:
    def test_duplicate_detected(self, store, vault):
        cap1 = _make_capture("Unique thought ABC")
        result1 = process_capture(cap1, capture_store=store, vault_root=vault)
        assert result1.status in (CaptureStatus.NORMALIZED, CaptureStatus.INDEXED)

        cap2 = _make_capture("Unique thought ABC")
        result2 = process_capture(cap2, capture_store=store, vault_root=vault)
        assert result2.status == CaptureStatus.DUPLICATE
        assert result2.duplicate_of == cap1.capture_id

    def test_different_text_not_duplicate(self, store, vault):
        cap1 = _make_capture("First thought")
        process_capture(cap1, capture_store=store, vault_root=vault)

        cap2 = _make_capture("Second thought")
        result2 = process_capture(cap2, capture_store=store, vault_root=vault)
        assert result2.status != CaptureStatus.DUPLICATE


class TestFailure:
    def test_raw_capture_preserved_on_failure(self, store, tmp_path):
        """Even if vault write fails (bad path), capture is still in store."""
        cap = _make_capture("Important note")
        bad_vault = tmp_path / "nonexistent" / "deep" / "path"
        # This should fail at vault write but capture should be persisted
        process_capture(cap, capture_store=store, vault_root=bad_vault)
        # Capture should still be in store
        loaded = store.get(cap.capture_id)
        assert loaded is not None
        assert loaded.raw_text == "Important note"


class TestClassification:
    def test_decision_classification(self, store, vault):
        cap = _make_capture(
            "After discussion, we decided to use PostgreSQL for the new service.",
            intent=UserIntent.UNKNOWN,
        )
        result = process_capture(cap, capture_store=store, vault_root=vault)
        assert result.vault_path is not None
        # Should be classified as decision
        assert "03_decisions" in result.vault_path

    def test_explicit_meeting_intent(self, store, vault):
        cap = _make_capture("Just some text", intent=UserIntent.MEETING)
        result = process_capture(cap, capture_store=store, vault_root=vault)
        assert result.vault_path is not None
        assert "04_meetings" in result.vault_path


class TestEmptyInput:
    def test_empty_text_still_persists(self, store, vault):
        cap = RawCapture(source_type=SourceType.CLI_TEXT, raw_text="")
        process_capture(cap, capture_store=store, vault_root=vault)
        # Should still go through (note type)
        loaded = store.get(cap.capture_id)
        assert loaded is not None
