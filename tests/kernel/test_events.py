"""Tests for brain.kernel.events — agent event bus + lifecycle events."""

from __future__ import annotations

import threading

import pytest

from brain.kernel.events import (
    BudgetExhausted,
    CompactionTriggered,
    EventBus,
    PlanRevised,
    RunCompleted,
    RunFailed,
    RunStarted,
    TaskReturned,
    TaskSpawned,
    ThinkingEnded,
    ThinkingStarted,
    ToolInvoked,
    ToolReturned,
)


# ---------------------------------------------------------------------------
# Event construction
# ---------------------------------------------------------------------------


def test_run_started_carries_required_fields() -> None:
    event = RunStarted(run_id="r1", agent_name="planner", intent="research")
    assert event.run_id == "r1"
    assert event.agent_name == "planner"
    assert event.intent == "research"
    assert event.timestamp_ms > 0


def test_events_are_frozen_dataclasses() -> None:
    event = RunStarted(run_id="r1", agent_name="planner")
    with pytest.raises(Exception):  # FrozenInstanceError is dataclasses.FrozenInstanceError
        event.run_id = "r2"  # type: ignore[misc]


def test_event_classes_are_distinct() -> None:
    bag = [
        RunStarted(run_id="r1"),
        RunCompleted(run_id="r1"),
        RunFailed(run_id="r1"),
        ThinkingStarted(run_id="r1"),
        ThinkingEnded(run_id="r1"),
        ToolInvoked(run_id="r1"),
        ToolReturned(run_id="r1"),
        TaskSpawned(run_id="r1"),
        TaskReturned(run_id="r1"),
        CompactionTriggered(run_id="r1"),
        BudgetExhausted(run_id="r1"),
        PlanRevised(run_id="r1"),
    ]
    assert len({type(e) for e in bag}) == len(bag)


# ---------------------------------------------------------------------------
# Subscribe / emit basics
# ---------------------------------------------------------------------------


def test_subscriber_receives_emitted_events() -> None:
    bus = EventBus()
    received: list = []
    bus.subscribe(received.append)
    bus.emit(RunStarted(run_id="r1", agent_name="planner"))
    bus.emit(RunCompleted(run_id="r1", duration_ms=42))
    assert len(received) == 2
    assert isinstance(received[0], RunStarted)
    assert isinstance(received[1], RunCompleted)
    assert received[1].duration_ms == 42


def test_subscriber_filtered_by_event_type() -> None:
    bus = EventBus()
    only_tools: list = []
    bus.subscribe(only_tools.append, event_types=[ToolInvoked, ToolReturned])
    bus.emit(RunStarted(run_id="r1"))
    bus.emit(ToolInvoked(run_id="r1", tool_name="vector_search"))
    bus.emit(ToolReturned(run_id="r1", tool_name="vector_search", success=True))
    bus.emit(RunCompleted(run_id="r1"))
    assert [type(e).__name__ for e in only_tools] == ["ToolInvoked", "ToolReturned"]


def test_unsubscribe_stops_delivery() -> None:
    bus = EventBus()
    received: list = []
    sub = bus.subscribe(received.append)
    bus.emit(RunStarted(run_id="r1"))
    sub.cancel()
    bus.emit(RunCompleted(run_id="r1"))
    assert len(received) == 1


def test_cancel_is_idempotent() -> None:
    bus = EventBus()
    sub = bus.subscribe(lambda _e: None)
    sub.cancel()
    sub.cancel()  # must not raise
    assert bus.subscriber_count() == 0


def test_multiple_subscribers_each_receive() -> None:
    bus = EventBus()
    a: list = []
    b: list = []
    bus.subscribe(a.append)
    bus.subscribe(b.append)
    bus.emit(RunStarted(run_id="r1"))
    assert len(a) == 1 and len(b) == 1


# ---------------------------------------------------------------------------
# Subscriber isolation
# ---------------------------------------------------------------------------


def test_buggy_subscriber_does_not_break_emit() -> None:
    bus = EventBus()
    good: list = []

    def boom(_event):
        raise RuntimeError("boom")

    bus.subscribe(boom)
    bus.subscribe(good.append)
    bus.emit(RunStarted(run_id="r1"))
    assert len(good) == 1


def test_error_handler_receives_subscriber_exception() -> None:
    captured: list = []

    def handler(exc, event, subscriber):
        captured.append((type(exc).__name__, type(event).__name__))

    bus = EventBus(error_handler=handler)

    def boom(_event):
        raise ValueError("nope")

    bus.subscribe(boom)
    bus.emit(RunStarted(run_id="r1"))
    assert captured == [("ValueError", "RunStarted")]


def test_error_handler_failure_does_not_propagate() -> None:
    def bad_handler(_exc, _event, _sub):
        raise RuntimeError("handler-failed")

    bus = EventBus(error_handler=bad_handler)
    bus.subscribe(lambda _e: (_ for _ in ()).throw(ValueError("subscriber-failed")))
    # Must not raise.
    bus.emit(RunStarted(run_id="r1"))


# ---------------------------------------------------------------------------
# History
# ---------------------------------------------------------------------------


def test_history_disabled_by_default() -> None:
    bus = EventBus()
    bus.emit(RunStarted(run_id="r1"))
    assert bus.history() == []


def test_enable_history_records_events() -> None:
    bus = EventBus()
    bus.enable_history()
    bus.emit(RunStarted(run_id="r1"))
    bus.emit(RunCompleted(run_id="r1"))
    history = bus.history()
    assert len(history) == 2
    assert isinstance(history[0], RunStarted)


def test_clear_history() -> None:
    bus = EventBus()
    bus.enable_history()
    bus.emit(RunStarted(run_id="r1"))
    bus.clear_history()
    assert bus.history() == []


def test_disable_history_stops_recording() -> None:
    bus = EventBus()
    bus.enable_history()
    bus.emit(RunStarted(run_id="r1"))
    bus.disable_history()
    bus.emit(RunCompleted(run_id="r1"))
    assert len(bus.history()) == 1


# ---------------------------------------------------------------------------
# Context manager helper
# ---------------------------------------------------------------------------


def test_subscribed_context_manager_unsubscribes_on_exit() -> None:
    bus = EventBus()
    captured: list = []
    with bus.subscribed(captured.append):
        bus.emit(RunStarted(run_id="r1"))
    bus.emit(RunCompleted(run_id="r1"))
    assert len(captured) == 1
    assert bus.subscriber_count() == 0


def test_subscribed_context_manager_with_filter() -> None:
    bus = EventBus()
    captured: list = []
    with bus.subscribed(captured.append, event_types=[BudgetExhausted]):
        bus.emit(RunStarted(run_id="r1"))
        bus.emit(BudgetExhausted(run_id="r1", dimension="tool_calls", used=20, limit=20))
    assert len(captured) == 1
    assert isinstance(captured[0], BudgetExhausted)


# ---------------------------------------------------------------------------
# Thread safety
# ---------------------------------------------------------------------------


def test_concurrent_emit_is_thread_safe() -> None:
    bus = EventBus()
    received: list = []
    lock = threading.Lock()

    def collect(event):
        with lock:
            received.append(event)

    bus.subscribe(collect)

    def worker(start: int) -> None:
        for i in range(50):
            bus.emit(RunStarted(run_id=f"r{start + i}"))

    threads = [threading.Thread(target=worker, args=(t * 100,)) for t in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(received) == 200
