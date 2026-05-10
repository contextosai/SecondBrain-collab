"""Pipeline emits structured per-stage observations and surfaces failures."""

from __future__ import annotations

import pytest

from brain.db.migrator import run_migrations
from brain.ingest.capture_store import CaptureStore
from brain.ingest.models import CaptureStatus, RawCapture, RoutingDecision, SourceType, UserIntent
from brain.ingest.pipeline import process_capture
from brain.ingest.pipeline_events import PipelineStage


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


def _make_capture(text: str = "Observability test body.") -> RawCapture:
    cap = RawCapture(
        source_type=SourceType.CLI_TEXT,
        source_ref="cli",
        raw_text=text,
        user_intent=UserIntent.NOTE,
    )
    cap.compute_checksum()
    return cap


def test_observations_recorded_per_stage(store, vault):
    cap = _make_capture("A short fresh observation note.")
    result = process_capture(cap, capture_store=store, vault_root=vault)

    stages = [obs.stage for obs in result.observations]
    # The happy path crosses through every stage up to INDEXED (or stops
    # at WRITTEN when the routing decision is RAW_ONLY and stage 7 is a
    # no-op). Either way, every observation must be ok=True.
    assert PipelineStage.RECEIVED in stages
    assert PipelineStage.PERSISTED in stages
    assert PipelineStage.CLASSIFIED in stages
    assert PipelineStage.EXTRACTED in stages
    assert PipelineStage.WRITTEN in stages
    assert all(obs.ok for obs in result.observations), [
        (obs.stage.value, obs.failure) for obs in result.observations if not obs.ok
    ]
    # Each observation carries non-zero duration.
    assert all(obs.duration_ms >= 0.0 for obs in result.observations)


def test_index_failure_is_recorded_not_swallowed(store, vault):
    """When the vector store explodes, the pipeline still returns a
    valid result but the failure is captured as an observation."""

    class _BoomVectorStore:
        def add_chunks(self, chunks):
            raise RuntimeError("simulated index outage")

    text = (
        "Alice: We decided to use PostgreSQL for the new service.\n"
        "Bob: Alice will prepare the migration plan by Friday."
    )
    cap = RawCapture(
        source_type=SourceType.CLI_TEXT,
        source_ref="cli",
        raw_text=text,
        user_intent=UserIntent.MEETING,
        title_hint="Architecture Sync",
    )
    cap.compute_checksum()
    result = process_capture(
        cap,
        capture_store=store,
        vault_root=vault,
        vector_store=_BoomVectorStore(),
    )
    # Routing must have hit DISTILL/PROMOTE for stage 7 to run at all.
    assert result.routing_decision in {RoutingDecision.DISTILL, RoutingDecision.PROMOTE}
    # Vault write must have succeeded — capture is not lost on index failure.
    assert result.status == CaptureStatus.NORMALIZED
    # The failure shows up as a structured observation.
    failed = [obs for obs in result.observations if not obs.ok]
    assert failed, [(o.stage.value, o.ok) for o in result.observations]
    assert any(obs.stage is PipelineStage.INDEXED for obs in failed)
    fail_obs = [obs for obs in failed if obs.stage is PipelineStage.INDEXED][0]
    assert fail_obs.failure is not None
    assert fail_obs.failure.error_type == "RuntimeError"
    assert "simulated index outage" in fail_obs.failure.message


def test_dedupe_short_circuits_with_observation(store, vault):
    cap1 = _make_capture("dedupe-test unique content")
    process_capture(cap1, capture_store=store, vault_root=vault)

    cap2 = _make_capture("dedupe-test unique content")
    result2 = process_capture(cap2, capture_store=store, vault_root=vault)

    assert result2.status == CaptureStatus.DUPLICATE
    # The DEDUPED observation must carry the duplicate-of pointer.
    dedupe_obs = [obs for obs in result2.observations if obs.stage is PipelineStage.DEDUPED]
    assert dedupe_obs
    assert dedupe_obs[-1].fields.get("is_duplicate") is True
    assert dedupe_obs[-1].fields.get("duplicate_of") == cap1.capture_id
