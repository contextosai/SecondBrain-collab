"""Tests for FeedbackStore and MetaCognition."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from brain.config import get_settings
from brain.intelligence import FeedbackStore, MetaCognition
from brain.intelligence.models import FeedbackRecord
from brain.state import EventLog, run_migrations


def _build_components() -> tuple[FeedbackStore, MetaCognition]:
    settings = get_settings()
    run_migrations(settings.paths.db_path)
    event_log = EventLog(settings.paths.db_path)
    feedback_store = FeedbackStore(settings.paths.db_path, event_log=event_log)
    meta = MetaCognition(feedback_store=feedback_store)
    return feedback_store, meta


def test_feedback_crud(test_env):
    """Basic CRUD: add, get, list, mark_applied."""
    _ = test_env
    store, _ = _build_components()

    # Add
    record = store.add(
        FeedbackRecord(
            feedback_id="",
            feedback_type="correction",
            context_summary="searching files",
            correction="exclude node_modules from search",
        )
    )
    assert record.feedback_id
    assert record.applied is False

    # Get
    fetched = store.get(record.feedback_id)
    assert fetched is not None
    assert fetched.correction == "exclude node_modules from search"

    # List recent
    recent = store.list_recent(limit=10)
    assert any(r.feedback_id == record.feedback_id for r in recent)

    # List unapplied
    unapplied = store.list_unapplied()
    assert any(r.feedback_id == record.feedback_id for r in unapplied)

    # Mark applied
    applied = store.mark_applied(
        record.feedback_id, strategy_adjustment="Always exclude node_modules"
    )
    assert applied.applied is True
    assert applied.strategy_adjustment == "Always exclude node_modules"

    # No longer in unapplied
    unapplied_after = store.list_unapplied()
    assert not any(r.feedback_id == record.feedback_id for r in unapplied_after)


def test_feedback_type_filter(test_env):
    """List filters by feedback_type."""
    _ = test_env
    store, _ = _build_components()

    store.add(
        FeedbackRecord(
            feedback_id="",
            feedback_type="correction",
            context_summary="code review",
            correction="check for SQL injection",
        )
    )
    store.add(
        FeedbackRecord(
            feedback_id="",
            feedback_type="tip",
            context_summary="formatting",
            correction="use 4-space indentation",
        )
    )

    corrections = store.list_recent(feedback_type="correction")
    tips = store.list_recent(feedback_type="tip")
    assert all(r.feedback_type == "correction" for r in corrections)
    assert all(r.feedback_type == "tip" for r in tips)


def test_meta_derive_adjustments(test_env):
    """MetaCognition derives heuristic adjustments from unapplied feedback."""
    _ = test_env
    store, meta = _build_components()

    store.add(
        FeedbackRecord(
            feedback_id="",
            feedback_type="correction",
            context_summary="file search",
            correction="exclude vendor directories",
        )
    )
    store.add(
        FeedbackRecord(
            feedback_id="",
            feedback_type="tip",
            context_summary="code generation",
            correction="prefer type hints in Python",
        )
    )

    adjustments = meta.derive_adjustments(dry_run=False)
    assert len(adjustments) == 2
    assert any("vendor" in a.rule.lower() for a in adjustments)
    assert any("type hints" in a.rule.lower() for a in adjustments)

    # All feedback should now be applied
    unapplied = store.list_unapplied()
    assert len(unapplied) == 0


def test_meta_derive_adjustments_dry_run(test_env):
    """Dry-run returns adjustments without marking feedback as applied."""
    _ = test_env
    store, meta = _build_components()

    store.add(
        FeedbackRecord(
            feedback_id="",
            feedback_type="correction",
            context_summary="testing",
            correction="always run tests before commit",
        )
    )

    adjustments = meta.derive_adjustments(dry_run=True)
    assert len(adjustments) == 1

    # Feedback still unapplied
    unapplied = store.list_unapplied()
    assert len(unapplied) == 1


def test_get_active_tips(test_env):
    """get_active_tips returns relevant strategy tips."""
    _ = test_env
    store, meta = _build_components()

    # Add and apply some feedback
    r1 = store.add(
        FeedbackRecord(
            feedback_id="",
            feedback_type="correction",
            context_summary="searching python files",
            correction="exclude site-packages",
        )
    )
    store.mark_applied(
        r1.feedback_id, strategy_adjustment="When searching Python files, exclude site-packages"
    )

    r2 = store.add(
        FeedbackRecord(
            feedback_id="",
            feedback_type="tip",
            context_summary="javascript bundling",
            correction="prefer esbuild over webpack",
        )
    )
    store.mark_applied(
        r2.feedback_id, strategy_adjustment="For JavaScript bundling, prefer esbuild"
    )

    # Query matching python context
    tips = meta.get_active_tips("searching python")
    assert any("site-packages" in t.lower() for t in tips)

    # Query matching javascript context
    tips_js = meta.get_active_tips("javascript build")
    assert any("esbuild" in t.lower() for t in tips_js)

    # No contextual match falls back to recent global tips
    tips_no_match = meta.get_active_tips("kubernetes autoscaling")
    assert tips_no_match

    # Empty query returns all tips
    all_tips = meta.get_active_tips("")
    assert len(all_tips) == 2


def test_get_active_tips_ranks_relevant_and_dedups(test_env):
    """Relevant tips rank first and duplicate adjustments are suppressed."""
    _ = test_env
    store, meta = _build_components()

    one = store.add(
        FeedbackRecord(
            feedback_id="",
            feedback_type="correction",
            context_summary="python file search",
            correction="exclude __pycache__ directories",
        )
    )
    store.mark_applied(
        one.feedback_id, strategy_adjustment="Exclude __pycache__ during Python file search"
    )

    two = store.add(
        FeedbackRecord(
            feedback_id="",
            feedback_type="tip",
            context_summary="python repository navigation",
            correction="ignore generated artifacts",
        )
    )
    # Intentional duplicate adjustment text to verify dedup
    store.mark_applied(
        two.feedback_id, strategy_adjustment="Exclude __pycache__ during Python file search"
    )

    three = store.add(
        FeedbackRecord(
            feedback_id="",
            feedback_type="tip",
            context_summary="javascript bundling",
            correction="prefer esbuild",
        )
    )
    store.mark_applied(
        three.feedback_id, strategy_adjustment="Prefer esbuild for JavaScript bundling"
    )

    tips = meta.get_active_tips("python file search")
    assert tips
    assert "python" in tips[0].lower() or "__pycache__" in tips[0].lower()
    # duplicate adjustment should appear only once
    assert sum(1 for tip in tips if "__pycache__" in tip.lower()) == 1


def test_meta_with_mock_llm(test_env):
    """MetaCognition uses LLM provider when available."""
    _ = test_env
    store, _ = _build_components()

    @dataclass
    class MockResult:
        text: str = ""
        tool_calls: list[Any] = field(default_factory=list)
        input_tokens: int = 0
        output_tokens: int = 0

    class MockProvider:
        name = "mock"

        def generate(self, messages, tools, tool_choice="auto"):
            return MockResult(
                text='[{"feedback_id": "", "rule": "Always validate input", "scope": "global", "confidence": 0.8}]'  # noqa: E501
            )

    _ = store.add(
        FeedbackRecord(
            feedback_id="",
            feedback_type="correction",
            context_summary="input handling",
            correction="validate user input",
        )
    )

    meta = MetaCognition(feedback_store=store, llm_provider=MockProvider())
    adjustments = meta.derive_adjustments(dry_run=True)
    assert len(adjustments) >= 1
    assert any("validate" in a.rule.lower() for a in adjustments)


def test_feedback_invalid_type_rejected(test_env):
    """FeedbackStore.add() rejects invalid feedback_type."""
    _ = test_env
    store, _ = _build_components()

    import pytest

    with pytest.raises(ValueError, match="Invalid feedback_type"):
        store.add(
            FeedbackRecord(
                feedback_id="",
                feedback_type="invalid_type",
                context_summary="test",
                correction="test",
            )
        )


def test_meta_llm_failure_falls_back(test_env):
    """MetaCognition falls back to heuristic when LLM fails."""
    _ = test_env
    store, _ = _build_components()

    store.add(
        FeedbackRecord(
            feedback_id="",
            feedback_type="correction",
            context_summary="error handling",
            correction="always log errors before retrying",
        )
    )

    class FailingProvider:
        name = "failing"

        def generate(self, messages, tools, tool_choice="auto"):
            raise ConnectionError("LLM unreachable")

    meta = MetaCognition(feedback_store=store, llm_provider=FailingProvider())
    adjustments = meta.derive_adjustments(dry_run=False)
    # Should fall back to heuristic, not raise
    assert len(adjustments) == 1
    assert "log errors" in adjustments[0].rule.lower()

    # Feedback should be marked applied via heuristic fallback
    unapplied = store.list_unapplied()
    assert len(unapplied) == 0


def test_feedback_empty_correction_skipped(test_env):
    """MetaCognition skips feedback with empty correction text."""
    _ = test_env
    store, meta = _build_components()

    store.add(
        FeedbackRecord(
            feedback_id="",
            feedback_type="correction",
            context_summary="some context",
            correction="",
        )
    )

    adjustments = meta.derive_adjustments(dry_run=False)
    assert len(adjustments) == 0
