"""Tests for CaptureStore SQLite persistence."""

import pytest

from brain.db.migrator import run_migrations
from brain.ingest.capture_store import CaptureStore
from brain.ingest.models import (
    CaptureStatus,
    PromotionState,
    RawCapture,
    RoutingDecision,
    SourceType,
    UserIntent,
)


@pytest.fixture
def store(tmp_path):
    db_path = tmp_path / "test.db"
    run_migrations(db_path)
    return CaptureStore(db_path)


@pytest.fixture
def sample_capture():
    cap = RawCapture(
        source_type=SourceType.CLI_TEXT,
        source_ref="cli",
        raw_text="Test note content",
        user_intent=UserIntent.NOTE,
        tags=["test"],
        project_hint="myproject",
    )
    cap.compute_checksum()
    return cap


class TestSave:
    def test_save_and_get(self, store, sample_capture):
        store.save(sample_capture)
        loaded = store.get(sample_capture.capture_id)
        assert loaded is not None
        assert loaded.capture_id == sample_capture.capture_id
        assert loaded.raw_text == "Test note content"
        assert loaded.source_type == SourceType.CLI_TEXT
        assert loaded.tags == ["test"]
        assert loaded.project_hint == "myproject"

    def test_save_idempotent(self, store, sample_capture):
        store.save(sample_capture)
        store.save(sample_capture)  # should not raise
        loaded = store.get(sample_capture.capture_id)
        assert loaded is not None

    def test_get_nonexistent(self, store):
        assert store.get("cap_nonexistent") is None


class TestUpdateStatus:
    def test_update_status(self, store, sample_capture):
        store.save(sample_capture)
        store.update_status(
            sample_capture.capture_id,
            CaptureStatus.NORMALIZED,
            note_id="note_abc",
            vault_path="00_inbox/test.md",
        )
        loaded = store.get(sample_capture.capture_id)
        assert loaded.status == CaptureStatus.NORMALIZED

    def test_update_failure(self, store, sample_capture):
        store.save(sample_capture)
        store.update_status(
            sample_capture.capture_id, CaptureStatus.FAILED, failure_reason="extract: boom"
        )
        loaded = store.get(sample_capture.capture_id)
        assert loaded.status == CaptureStatus.FAILED
        assert loaded.failure_reason == "extract: boom"

    def test_update_routing_and_promotion_fields(self, store, sample_capture):
        store.save(sample_capture)
        store.update_status(
            sample_capture.capture_id,
            CaptureStatus.CLASSIFIED,
            routing_decision=RoutingDecision.PROMOTE,
            promotion_state=PromotionState.PROMOTED,
            utility_score=0.91,
            trust_score=0.85,
            durability_score=0.73,
            novelty_score=0.66,
            routing_reasons=["decision_signal", "promote_threshold"],
        )
        loaded = store.get(sample_capture.capture_id)
        assert loaded.routing_decision == RoutingDecision.PROMOTE
        assert loaded.promotion_state == PromotionState.PROMOTED
        assert loaded.utility_score == pytest.approx(0.91)
        assert loaded.routing_reasons == ["decision_signal", "promote_threshold"]


class TestDedup:
    def test_find_by_checksum(self, store, sample_capture):
        store.save(sample_capture)
        store.update_status(sample_capture.capture_id, CaptureStatus.INDEXED)
        found = store.find_by_checksum(sample_capture.checksum)
        assert found is not None
        assert found.capture_id == sample_capture.capture_id

    def test_find_by_checksum_excludes_failed(self, store, sample_capture):
        store.save(sample_capture)
        store.update_status(sample_capture.capture_id, CaptureStatus.FAILED)
        found = store.find_by_checksum(sample_capture.checksum)
        assert found is None

    def test_find_by_checksum_none(self, store):
        assert store.find_by_checksum("nonexistent_hash") is None


class TestQueries:
    def test_recent(self, store):
        for i in range(5):
            cap = RawCapture(source_type=SourceType.CLI_TEXT, raw_text=f"note {i}")
            store.save(cap)
        recent = store.recent(limit=3)
        assert len(recent) == 3

    def test_by_status(self, store, sample_capture):
        store.save(sample_capture)
        store.update_status(sample_capture.capture_id, CaptureStatus.INDEXED)
        indexed = store.by_status(CaptureStatus.INDEXED)
        assert len(indexed) == 1
        failed = store.by_status(CaptureStatus.FAILED)
        assert len(failed) == 0

    def test_status_counts(self, store):
        for i in range(3):
            cap = RawCapture(source_type=SourceType.CLI_TEXT, raw_text=f"note {i}")
            cap.status = CaptureStatus.PERSISTED
            store.save(cap)
        cap2 = RawCapture(source_type=SourceType.CLIPBOARD, raw_text="clip")
        cap2.status = CaptureStatus.FAILED
        store.save(cap2)
        counts = store.status_counts()
        assert counts.get("persisted") == 3
        assert counts.get("failed") == 1
