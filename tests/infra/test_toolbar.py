"""Tests for brain.chat.toolbar."""

from __future__ import annotations

from types import SimpleNamespace

from brain.chat.toolbar import build_toolbar
from brain.chat.toolbar import context_label
from brain.policies.engine import PermissionMode


class TestBuildToolbar:
    def test_basic_toolbar(self):
        state = SimpleNamespace(
            model="claude-sonnet-4-6",
            permission_mode=PermissionMode.ASK,
            cost_tracker=None,
            context_pct=None,
        )
        result = build_toolbar(state)
        assert "claude-sonnet-4-6" in result
        assert "ask" in result

    def test_with_cost_tracker(self):
        from brain.chat.cost_tracker import SessionCostTracker

        tracker = SessionCostTracker()
        tracker.record_turn(1000, 500, "claude-sonnet")

        state = SimpleNamespace(
            model="claude-sonnet",
            permission_mode=PermissionMode.ASK,
            cost_tracker=tracker,
            context_pct=None,
        )
        result = build_toolbar(state)
        assert "$" in result
        assert "tokens" in result

    def test_with_context_pct(self):
        state = SimpleNamespace(
            model="gpt-4o",
            permission_mode=PermissionMode.AUTO,
            cost_tracker=None,
            context_pct=42,
        )
        result = build_toolbar(state)
        assert "ctx 42%" in result

    def test_empty_state(self):
        state = SimpleNamespace()
        result = build_toolbar(state)
        assert result == ""

    def test_all_fields(self):
        from brain.chat.cost_tracker import SessionCostTracker

        tracker = SessionCostTracker()
        tracker.record_turn(2000, 1000, "claude-opus")

        state = SimpleNamespace(
            model="claude-opus",
            permission_mode=PermissionMode.BYPASS,
            cost_tracker=tracker,
            context_pct=75,
        )
        result = build_toolbar(state)
        assert "claude-opus" in result
        assert "bypass" in result
        assert "$" in result
        assert "ctx 75%" in result
        assert "|" in result

    def test_no_model(self):
        state = SimpleNamespace(
            model="",
            permission_mode=PermissionMode.ASK,
            cost_tracker=None,
            context_pct=50,
        )
        result = build_toolbar(state)
        assert "ctx 50%" in result

    def test_auto_mode(self):
        state = SimpleNamespace(
            model="gemini",
            permission_mode=PermissionMode.AUTO,
            cost_tracker=None,
            context_pct=None,
        )
        result = build_toolbar(state)
        assert "auto" in result


def test_context_label_caches_estimate_for_unchanged_history():
    calls = {"count": 0}

    def _fake_estimate(messages):
        calls["count"] += 1
        return 40

    state = SimpleNamespace(
        history=[{"role": "user", "content": "hello"}],
        context_pct=None,
    )

    first = context_label(
        state,
        max_tokens=100,
        estimate_messages_tokens_fn=_fake_estimate,
    )
    second = context_label(
        state,
        max_tokens=100,
        estimate_messages_tokens_fn=_fake_estimate,
    )

    assert first == second
    assert first == "ctx: [====------] 40%"
    assert state.context_pct == 40
    assert calls["count"] == 1


def test_context_label_invalidates_cache_when_history_changes():
    calls = {"count": 0}

    def _fake_estimate(messages):
        calls["count"] += 1
        return len(messages) * 30

    state = SimpleNamespace(
        history=[{"role": "user", "content": "hello"}],
        context_pct=None,
    )

    first = context_label(
        state,
        max_tokens=100,
        estimate_messages_tokens_fn=_fake_estimate,
    )
    state.history.append({"role": "assistant", "content": "world"})
    second = context_label(
        state,
        max_tokens=100,
        estimate_messages_tokens_fn=_fake_estimate,
    )

    assert first == "ctx: [===-------] 30%"
    assert second == "ctx: [######----] 60%"
    assert state.context_pct == 60
    assert calls["count"] == 2
