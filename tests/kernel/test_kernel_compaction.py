"""Tests for brain.kernel.compaction — Compactor orchestrator and strategies."""

from __future__ import annotations

import pytest

from brain.kernel.compaction import (
    CompactionDecision,
    Compactor,
    CompactStrategy,
    CompactTrigger,
    SummarizeStrategy,
    TailWindowStrategy,
)
from brain.kernel.events import CompactionTriggered, EventBus
from brain.kernel.policies import ChatMessage


# ---------------------------------------------------------------------------
# CompactTrigger
# ---------------------------------------------------------------------------


def test_trigger_disabled_by_default():
    trigger = CompactTrigger()
    msgs = [{"role": "user", "content": "x" * 5000}] * 50
    should, reason = trigger.evaluate(msgs)
    assert should is False
    assert reason == ""


def test_trigger_fires_on_max_messages():
    trigger = CompactTrigger(max_messages=3)
    msgs: list[ChatMessage] = [{"role": "user", "content": "x"}] * 5
    should, reason = trigger.evaluate(msgs)
    assert should is True
    assert reason == "max_messages"


def test_trigger_fires_on_max_tokens():
    trigger = CompactTrigger(max_tokens=10)
    msgs: list[ChatMessage] = [{"role": "user", "content": "x" * 200}]
    should, reason = trigger.evaluate(msgs)
    assert should is True
    assert reason == "max_tokens"


def test_trigger_max_messages_takes_priority_when_both_fire():
    # max_messages is checked first in evaluate().
    trigger = CompactTrigger(max_messages=1, max_tokens=10)
    msgs: list[ChatMessage] = [
        {"role": "user", "content": "x" * 100},
        {"role": "assistant", "content": "y" * 100},
    ]
    should, reason = trigger.evaluate(msgs)
    assert should is True
    assert reason == "max_messages"


# ---------------------------------------------------------------------------
# TailWindowStrategy
# ---------------------------------------------------------------------------


def test_tail_window_keeps_recent_and_preserves_system():
    strategy = TailWindowStrategy(max_messages=2)
    msgs: list[ChatMessage] = [
        {"role": "system", "content": "S"},
        {"role": "user", "content": "u1"},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "u2"},
    ]
    decision = strategy.compact(msgs)
    assert decision.strategy == "tail_window"
    assert decision.messages[0]["role"] == "system"
    # Should keep last 2 non-system messages plus system head.
    non_system = [m for m in decision.messages if m["role"] != "system"]
    assert len(non_system) == 2
    assert non_system[-1]["content"] == "u2"


def test_tail_window_drops_orphan_tool_results():
    strategy = TailWindowStrategy(max_messages=1)
    msgs: list[ChatMessage] = [
        {"role": "assistant_tool_calls", "tool_calls": [{"id": "c1"}]},
        {"role": "tool", "tool_call_id": "c1", "content": "r"},
        {"role": "user", "content": "next"},
    ]
    decision = strategy.compact(msgs)
    # The remaining tool result must not be orphaned.
    assert all(m.get("role") != "tool" for m in decision.messages)


def test_tail_window_token_budget_caps_size():
    strategy = TailWindowStrategy(max_messages=10, max_tokens=30)
    msgs: list[ChatMessage] = [
        {"role": "user", "content": "a" * 500},
        {"role": "assistant", "content": "b" * 500},
        {"role": "user", "content": "c" * 500},
    ]
    decision = strategy.compact(msgs)
    assert decision.tokens_after <= 200  # heuristic; far below tokens_before


def test_tail_window_rejects_zero():
    with pytest.raises(ValueError):
        TailWindowStrategy(max_messages=0)


# ---------------------------------------------------------------------------
# SummarizeStrategy
# ---------------------------------------------------------------------------


class FakeSummarizer:
    def __init__(self, text: str = "older context summary"):
        self.text = text
        self.calls: list[list[ChatMessage]] = []

    def summarize(self, messages: list[ChatMessage]) -> str:
        self.calls.append(messages)
        return self.text


class FailingSummarizer:
    def summarize(self, messages: list[ChatMessage]) -> str:
        raise RuntimeError("nope")


def test_summarize_replaces_older_with_synthetic_system_message():
    summariser = FakeSummarizer("topic was X, decision Y")
    strategy = SummarizeStrategy(keep_recent=2, summarizer=summariser)
    msgs: list[ChatMessage] = [
        {"role": "system", "content": "S"},
        {"role": "user", "content": "old1"},
        {"role": "assistant", "content": "old2"},
        {"role": "user", "content": "old3"},
        {"role": "user", "content": "new1"},
        {"role": "assistant", "content": "new2"},
    ]
    decision = strategy.compact(msgs)
    assert decision.summary_text == "topic was X, decision Y"

    # Synthetic summary message present with prefix.
    summary_messages = [
        m for m in decision.messages if "Earlier conversation summary" in str(m.get("content", ""))
    ]
    assert len(summary_messages) == 1
    # System head preserved.
    assert decision.messages[0]["role"] == "system"
    # Two most-recent non-system messages preserved at the tail.
    assert decision.messages[-1]["content"] == "new2"
    assert decision.messages[-2]["content"] == "new1"
    # Summariser was called with the dropped older messages only.
    assert summariser.calls and len(summariser.calls[0]) == 3


def test_summarize_is_noop_when_under_keep_recent():
    summariser = FakeSummarizer("won't run")
    strategy = SummarizeStrategy(keep_recent=10, summarizer=summariser)
    msgs: list[ChatMessage] = [
        {"role": "user", "content": "u"},
        {"role": "assistant", "content": "a"},
    ]
    decision = strategy.compact(msgs)
    assert decision.summary_text == ""
    assert summariser.calls == []  # not called when nothing to summarise
    assert decision.messages == msgs


def test_summarize_falls_back_to_tail_window_on_failure():
    strategy = SummarizeStrategy(keep_recent=1, summarizer=FailingSummarizer())
    msgs: list[ChatMessage] = [
        {"role": "user", "content": "u1"},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "u2"},
    ]
    decision = strategy.compact(msgs)
    assert decision.strategy == "summarize"
    # Fallback note attached.
    assert any("summarizer_failed" in n for n in decision.notes)
    # Tail still trimmed.
    assert len(decision.messages) <= 2


def test_summarize_empty_summary_falls_back():
    strategy = SummarizeStrategy(keep_recent=1, summarizer=FakeSummarizer(text="   "))
    msgs: list[ChatMessage] = [
        {"role": "user", "content": "u1"},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "u2"},
    ]
    decision = strategy.compact(msgs)
    assert any("summarizer_returned_empty" in n for n in decision.notes)


def test_summarize_rejects_zero_keep_recent():
    with pytest.raises(ValueError):
        SummarizeStrategy(keep_recent=0, summarizer=FakeSummarizer())


# ---------------------------------------------------------------------------
# Compactor
# ---------------------------------------------------------------------------


def test_compactor_no_op_when_trigger_does_not_fire():
    compactor = Compactor(
        trigger=CompactTrigger(max_messages=100),
        strategy=TailWindowStrategy(max_messages=2),
    )
    msgs: list[ChatMessage] = [
        {"role": "user", "content": "u"},
        {"role": "assistant", "content": "a"},
    ]
    assert compactor.maybe_compact(msgs) is None


def test_compactor_invokes_strategy_when_triggered():
    compactor = Compactor(
        trigger=CompactTrigger(max_messages=2),
        strategy=TailWindowStrategy(max_messages=1),
    )
    msgs: list[ChatMessage] = [
        {"role": "user", "content": "u1"},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "u2"},
    ]
    decision = compactor.maybe_compact(msgs)
    assert decision is not None
    assert isinstance(decision, CompactionDecision)
    assert len(decision.messages) <= 1 + sum(1 for m in msgs if m["role"] == "system")


def test_compactor_emits_compaction_triggered_event():
    bus = EventBus()
    bus.enable_history()
    compactor = Compactor(
        trigger=CompactTrigger(max_messages=1),
        strategy=TailWindowStrategy(max_messages=1),
        event_bus=bus,
    )
    msgs: list[ChatMessage] = [
        {"role": "user", "content": "u1"},
        {"role": "user", "content": "u2"},
    ]
    decision = compactor.maybe_compact(msgs, run_id="run-xyz")
    assert decision is not None
    history = bus.history()
    triggers = [e for e in history if isinstance(e, CompactionTriggered)]
    assert len(triggers) == 1
    evt = triggers[0]
    assert evt.run_id == "run-xyz"
    assert evt.reason == "max_messages"
    assert evt.after_tokens <= evt.before_tokens
    assert evt.kept_recent == decision.kept_recent


def test_compactor_does_not_emit_when_trigger_quiet():
    bus = EventBus()
    bus.enable_history()
    compactor = Compactor(
        trigger=CompactTrigger(max_messages=100),
        strategy=TailWindowStrategy(max_messages=1),
        event_bus=bus,
    )
    compactor.maybe_compact([{"role": "user", "content": "u"}])
    assert all(not isinstance(e, CompactionTriggered) for e in bus.history())


# ---------------------------------------------------------------------------
# Custom strategy duck-typing
# ---------------------------------------------------------------------------


class _CustomStrategy:
    name = "custom"

    def __init__(self) -> None:
        self.called = 0

    def compact(self, messages: list[ChatMessage]) -> CompactionDecision:
        self.called += 1
        return CompactionDecision(
            messages=messages[-1:],
            tokens_before=100,
            tokens_after=10,
            kept_recent=1,
            strategy=self.name,
            summary_text="",
            notes=["custom"],
        )


def test_compactor_accepts_custom_strategy_via_protocol():
    custom = _CustomStrategy()
    assert isinstance(custom, CompactStrategy)
    compactor = Compactor(
        trigger=CompactTrigger(max_messages=1),
        strategy=custom,
    )
    msgs: list[ChatMessage] = [
        {"role": "user", "content": "u1"},
        {"role": "user", "content": "u2"},
    ]
    decision = compactor.maybe_compact(msgs)
    assert decision is not None
    assert custom.called == 1
    assert decision.strategy == "custom"
