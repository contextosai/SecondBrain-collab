"""Tests for brain.kernel.aggregate — knowledge aggregation orchestrator."""

from __future__ import annotations

import pytest

from brain.kernel.aggregate import (
    AggregateOutcome,
    AggregateStrategy,
    AggregateTrigger,
    Aggregator,
    ConversationSummaryAggregate,
    InMemoryKnowledgeSink,
    KnowledgeSink,
    WorkingMemoryAggregate,
)
from brain.kernel.events import AggregationCompleted, EventBus
from brain.kernel.policies import ChatMessage


# ---------------------------------------------------------------------------
# Fake summariser
# ---------------------------------------------------------------------------


class FakeSummarizer:
    def __init__(self, text: str = "summary"):
        self.text = text
        self.calls: list[list[ChatMessage]] = []

    def summarize(self, messages: list[ChatMessage]) -> str:
        self.calls.append(messages)
        return self.text


class FailingSummarizer:
    def summarize(self, messages: list[ChatMessage]) -> str:
        raise RuntimeError("boom")


# ---------------------------------------------------------------------------
# InMemoryKnowledgeSink
# ---------------------------------------------------------------------------


def test_sink_satisfies_protocol():
    sink = InMemoryKnowledgeSink()
    assert isinstance(sink, KnowledgeSink)


def test_sink_write_read_list_metadata_roundtrip():
    sink = InMemoryKnowledgeSink()
    sink.write("a/1.md", "hello", metadata={"strategy": "x"})
    sink.write("a/2.md", "world")
    sink.write("b/1.md", "other")
    assert sink.read("a/1.md") == "hello"
    assert sink.read("missing") == ""
    assert sink.list("a/") == ["a/1.md", "a/2.md"]
    assert sink.metadata("a/1.md") == {"strategy": "x"}
    assert sink.metadata("a/2.md") == {}


# ---------------------------------------------------------------------------
# AggregateTrigger
# ---------------------------------------------------------------------------


def test_trigger_default_never_fires():
    trigger = AggregateTrigger()
    should, _ = trigger.evaluate([{"role": "user", "content": "x"}] * 10)
    assert should is False


def test_trigger_fires_on_end_when_opted_in():
    trigger = AggregateTrigger(on_end=True)
    should, reason = trigger.evaluate([], ended=True)
    assert should is True
    assert reason == "on_end"


def test_trigger_on_end_quiet_when_not_ended():
    trigger = AggregateTrigger(on_end=True)
    should, _ = trigger.evaluate([{"role": "user", "content": "x"}], ended=False)
    assert should is False


def test_trigger_every_n_messages_fires_on_boundary():
    trigger = AggregateTrigger(every_n_messages=3)
    msgs: list[ChatMessage] = [{"role": "user", "content": "x"}] * 3
    should, reason = trigger.evaluate(msgs)
    assert should is True
    assert reason == "every_n_messages"


def test_trigger_every_n_messages_quiet_between_boundaries():
    trigger = AggregateTrigger(every_n_messages=3)
    msgs: list[ChatMessage] = [{"role": "user", "content": "x"}] * 4
    should, _ = trigger.evaluate(msgs)
    assert should is False


def test_trigger_quiet_for_empty_messages():
    trigger = AggregateTrigger(every_n_messages=3)
    should, _ = trigger.evaluate([])
    assert should is False


# ---------------------------------------------------------------------------
# ConversationSummaryAggregate
# ---------------------------------------------------------------------------


def test_conversation_summary_writes_keyed_entry():
    summariser = FakeSummarizer("convo summary")
    strategy = ConversationSummaryAggregate(summarizer=summariser, key_prefix="conv/")
    sink = InMemoryKnowledgeSink()
    messages: list[ChatMessage] = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
    ]
    outcome = strategy.aggregate(messages, sink)
    assert outcome.skipped is False
    assert len(outcome.written_keys) == 1
    key = outcome.written_keys[0]
    assert key.startswith("conv/") and key.endswith(".md")
    assert sink.read(key) == "convo summary"
    assert sink.metadata(key)["strategy"] == "conversation_summary"
    assert sink.metadata(key)["message_count"] == 2


def test_conversation_summary_skips_empty_messages():
    strategy = ConversationSummaryAggregate(summarizer=FakeSummarizer())
    outcome = strategy.aggregate([], InMemoryKnowledgeSink())
    assert outcome.skipped is True
    assert "empty_messages" in outcome.notes


def test_conversation_summary_skips_empty_summary():
    strategy = ConversationSummaryAggregate(summarizer=FakeSummarizer(text="   "))
    outcome = strategy.aggregate(
        [{"role": "user", "content": "x"}],
        InMemoryKnowledgeSink(),
    )
    assert outcome.skipped is True
    assert "empty_summary" in outcome.notes


# ---------------------------------------------------------------------------
# WorkingMemoryAggregate
# ---------------------------------------------------------------------------


def test_working_memory_merges_existing_with_events():
    summariser = FakeSummarizer("merged memory")
    strategy = WorkingMemoryAggregate(summarizer=summariser, key="memory/working.md")
    sink = InMemoryKnowledgeSink()
    sink.write("memory/working.md", "prior facts")

    messages: list[ChatMessage] = [{"role": "user", "content": "new fact"}]
    outcome = strategy.aggregate(messages, sink)
    assert outcome.skipped is False
    assert outcome.written_keys == ["memory/working.md"]
    assert sink.read("memory/working.md") == "merged memory"

    # Summariser received a framing system message that includes the existing memory.
    sent = summariser.calls[0]
    assert sent[0]["role"] == "system"
    assert "prior facts" in sent[0]["content"]


def test_working_memory_handles_empty_prior_memory():
    summariser = FakeSummarizer("first note")
    strategy = WorkingMemoryAggregate(summarizer=summariser)
    sink = InMemoryKnowledgeSink()
    outcome = strategy.aggregate([{"role": "user", "content": "x"}], sink)
    assert outcome.skipped is False
    # Framing prompt shows "(empty)" when nothing prior.
    assert "(empty)" in summariser.calls[0][0]["content"]


def test_working_memory_skips_empty_messages():
    strategy = WorkingMemoryAggregate(summarizer=FakeSummarizer())
    outcome = strategy.aggregate([], InMemoryKnowledgeSink())
    assert outcome.skipped is True


def test_working_memory_skips_empty_summary():
    strategy = WorkingMemoryAggregate(summarizer=FakeSummarizer(text=""))
    outcome = strategy.aggregate(
        [{"role": "user", "content": "x"}],
        InMemoryKnowledgeSink(),
    )
    assert outcome.skipped is True


# ---------------------------------------------------------------------------
# Aggregator orchestrator
# ---------------------------------------------------------------------------


def test_aggregator_requires_strategies():
    with pytest.raises(ValueError):
        Aggregator(
            trigger=AggregateTrigger(on_end=True),
            strategies=[],
            sink=InMemoryKnowledgeSink(),
        )


def test_aggregator_no_op_when_trigger_quiet():
    agg = Aggregator(
        trigger=AggregateTrigger(every_n_messages=10),
        strategies=[ConversationSummaryAggregate(summarizer=FakeSummarizer())],
        sink=InMemoryKnowledgeSink(),
    )
    outcomes = agg.maybe_aggregate([{"role": "user", "content": "x"}])
    assert outcomes == []


def test_aggregator_runs_all_strategies_on_trigger():
    sink = InMemoryKnowledgeSink()
    summariser = FakeSummarizer("summary text")
    agg = Aggregator(
        trigger=AggregateTrigger(on_end=True),
        strategies=[
            ConversationSummaryAggregate(summarizer=summariser, key_prefix="convo/"),
            WorkingMemoryAggregate(summarizer=summariser, key="wm.md"),
        ],
        sink=sink,
    )
    messages: list[ChatMessage] = [
        {"role": "user", "content": "u"},
        {"role": "assistant", "content": "a"},
    ]
    outcomes = agg.maybe_aggregate(messages, ended=True)
    assert len(outcomes) == 2
    assert {o.strategy for o in outcomes} == {"conversation_summary", "working_memory"}
    assert sink.read("wm.md") == "summary text"


def test_aggregator_emits_event_per_successful_strategy():
    bus = EventBus()
    bus.enable_history()
    sink = InMemoryKnowledgeSink()
    agg = Aggregator(
        trigger=AggregateTrigger(on_end=True),
        strategies=[
            ConversationSummaryAggregate(summarizer=FakeSummarizer("hello")),
            WorkingMemoryAggregate(summarizer=FakeSummarizer("world")),
        ],
        sink=sink,
        event_bus=bus,
    )
    agg.maybe_aggregate(
        [{"role": "user", "content": "x"}],
        ended=True,
        run_id="run-1",
    )
    events = [e for e in bus.history() if isinstance(e, AggregationCompleted)]
    assert len(events) == 2
    assert {e.strategy for e in events} == {"conversation_summary", "working_memory"}
    assert all(e.run_id == "run-1" for e in events)
    assert all(e.reason == "on_end" for e in events)
    assert all(e.written_keys == 1 for e in events)


def test_aggregator_isolates_strategy_failure():
    class BoomStrategy:
        name = "boom"

        def aggregate(self, messages, sink):
            raise RuntimeError("kaboom")

    bus = EventBus()
    bus.enable_history()
    sink = InMemoryKnowledgeSink()
    ok = ConversationSummaryAggregate(summarizer=FakeSummarizer("ok"), key_prefix="c/")
    agg = Aggregator(
        trigger=AggregateTrigger(on_end=True),
        strategies=[BoomStrategy(), ok],
        sink=sink,
        event_bus=bus,
    )
    outcomes = agg.maybe_aggregate([{"role": "user", "content": "x"}], ended=True)
    assert len(outcomes) == 2
    boom = next(o for o in outcomes if o.strategy == "boom")
    assert boom.skipped is True
    assert any("failed: RuntimeError" in n for n in boom.notes)
    # The good strategy still wrote and emitted.
    good = next(o for o in outcomes if o.strategy == "conversation_summary")
    assert good.skipped is False
    assert sink.list("c/")
    events = [e for e in bus.history() if isinstance(e, AggregationCompleted)]
    # Only the successful strategy emits.
    assert [e.strategy for e in events] == ["conversation_summary"]


def test_aggregator_propagates_summariser_failure_as_skipped():
    sink = InMemoryKnowledgeSink()
    agg = Aggregator(
        trigger=AggregateTrigger(on_end=True),
        strategies=[ConversationSummaryAggregate(summarizer=FailingSummarizer())],
        sink=sink,
    )
    outcomes = agg.maybe_aggregate([{"role": "user", "content": "x"}], ended=True)
    assert len(outcomes) == 1
    assert outcomes[0].skipped is True
    assert any("RuntimeError" in n for n in outcomes[0].notes)


# ---------------------------------------------------------------------------
# Custom strategy duck-typing
# ---------------------------------------------------------------------------


class _CustomStrategy:
    name = "custom"

    def __init__(self) -> None:
        self.called = 0

    def aggregate(self, messages, sink):
        self.called += 1
        sink.write("custom.md", "content")
        return AggregateOutcome(strategy=self.name, written_keys=["custom.md"])


def test_aggregator_accepts_custom_strategy_via_protocol():
    custom = _CustomStrategy()
    assert isinstance(custom, AggregateStrategy)
    sink = InMemoryKnowledgeSink()
    agg = Aggregator(
        trigger=AggregateTrigger(on_end=True),
        strategies=[custom],
        sink=sink,
    )
    outcomes = agg.maybe_aggregate([{"role": "user", "content": "x"}], ended=True)
    assert custom.called == 1
    assert outcomes[0].strategy == "custom"
    assert sink.read("custom.md") == "content"
