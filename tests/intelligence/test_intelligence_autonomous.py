"""Tests for autonomous research queue and ignorance-triggered learning."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from brain.config import get_settings
from brain.intelligence import AutonomousResearchLearner, IgnoranceDetector, ResearchQueueStore
from brain.state import EventLog, run_migrations


@dataclass(frozen=True)
class _MockHit:
    content: str
    source_path: str
    anchor: str
    score: float
    source_type: str = "keyword"


class _MockRetriever:
    def search(self, query: str, top_k: int = 6):  # noqa: ARG002
        return [
            _MockHit(
                content=f"Answer candidate for {query}",
                source_path="vault/guide.md",
                anchor="vault/guide.md#L10",
                score=0.74,
            )
        ]


def _build_components() -> tuple[ResearchQueueStore, EventLog, Path]:
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    event_log = EventLog(settings.paths.db_path)
    queue_store = ResearchQueueStore(settings.paths.db_path, event_log=event_log)
    return queue_store, event_log, settings.paths.vault


def test_ignorance_detector_detects_uncertainty():
    detector = IgnoranceDetector()
    signals = detector.detect(
        user_text="How does token compaction work?",
        assistant_text="I don't know yet. I need more context before I can confirm this.",
    )
    assert signals
    assert any(signal.reason in {"explicit_unknown", "needs_more_context"} for signal in signals)


def test_research_queue_enqueue_dedups_recent_items(test_env):
    _ = test_env
    queue_store, _event_log, _vault = _build_components()

    one = queue_store.enqueue(
        topic="migration drift",
        query_text="sqlite migration drift updated_at column",
        trigger_type="manual",
        trigger_text="first enqueue",
    )
    two = queue_store.enqueue(
        topic="migration drift",
        query_text="sqlite migration drift updated_at column",
        trigger_type="manual",
        trigger_text="duplicate enqueue",
    )

    assert one.queue_id == two.queue_id
    assert queue_store.count(status="pending") == 1


def test_autonomous_observe_turn_enqueues_from_ignorance_signal(test_env):
    _ = test_env
    queue_store, event_log, vault_path = _build_components()
    learner = AutonomousResearchLearner(
        queue_store=queue_store,
        retriever=_MockRetriever(),
        event_log=event_log,
        vault_path=vault_path,
        enabled=True,
        auto_queue=True,
    )

    rows = learner.observe_turn(
        session_id="sess-autonomous",
        user_text="What is the exact migration history for events.db?",
        assistant_text="I'm not sure and I need additional context.",
    )

    assert rows
    assert queue_store.count(status="pending") == 1


def test_autonomous_process_due_generates_patch_file(test_env):
    _ = test_env
    queue_store, event_log, vault_path = _build_components()
    learner = AutonomousResearchLearner(
        queue_store=queue_store,
        retriever=_MockRetriever(),
        event_log=event_log,
        vault_path=vault_path,
        patch_dir="vault/05_playbooks/knowledge_patches",
        enabled=True,
        auto_queue=True,
    )
    item = queue_store.enqueue(
        topic="updated_at migration issue",
        query_text="why updated_at missing in episodic_events",
        trigger_type="manual",
        trigger_text="manual queue for migration debugging",
    )

    out = learner.process_due(max_items=2, dry_run=False)

    assert out
    assert out[0]["queue_id"] == item.queue_id
    assert out[0]["status"] == "completed"
    patch_path = Path(out[0]["patch_path"])
    assert patch_path.exists()
    body = patch_path.read_text(encoding="utf-8")
    assert "Knowledge Patch" in body
    assert "updated_at migration issue" in body
