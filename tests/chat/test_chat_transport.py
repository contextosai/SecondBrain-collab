"""Unit tests for brain.chat.transport.ChatTransport.

Covers the reliability wrapper's observable effects:

* Fallback notice is printed when TurnResult.degraded is True.
* Model mismatch between requested provider and responding provider is
  routed through the fallback notice path.
* Phase changes are propagated to TerminalCallbacks.set_phase.
* Tool lifecycle invariants (abandoned-at-cancel, orphan completion) are
  written to the journal as transport warnings.
* An exception inside harness.run_turn records an abort_reason.
* Content-idle watchdog writes a warning without aborting the turn.
* _JournalingToolCallback detects duplicate tool_call_id.

The tests avoid pulling in the full AgentHarness — they use a tiny stub that
exposes ``callbacks``, ``provider``, and ``run_turn`` — which is all the
transport interacts with.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from brain.agent.callbacks import NullCallbacks, TerminalCallbacks
from brain.agent_harness import AgentRunTraceStore
from brain.chat.transport import (
    ChatTransport,
    TransportConfig,
    _ContentIdleWatchdog,
)
from brain.obs import RuntimeObservationStore
from brain.chat.transport_events import (
    PHASE_STREAMING,
    PHASE_THINKING,
    PHASE_TOOL_RUNNING,
)


# ---------------------------------------------------------------------------
# Helpers / stubs
# ---------------------------------------------------------------------------


@dataclass
class _StubEventLog:
    db_path: Path


@dataclass
class _StubProvider:
    name: str = "anthropic"


@dataclass
class _StubTurnResult:
    text: str = "ok"
    input_tokens: int = 0
    output_tokens: int = 0
    num_turns: int = 1
    terminal_reason: str = "end_turn"
    degraded: bool = False
    degradation_reason: str = ""
    responding_provider: str = ""
    provider_failures: list[dict[str, str]] = field(default_factory=list)


class _StubHarness:
    """Minimal harness stub: records the call, returns a configured TurnResult."""

    def __init__(
        self,
        *,
        result: _StubTurnResult | None = None,
        raise_exc: BaseException | None = None,
        on_call: Any = None,
    ) -> None:
        self.callbacks: Any = NullCallbacks()
        self.provider = _StubProvider()
        self._result = result or _StubTurnResult()
        self._raise = raise_exc
        self._on_call = on_call
        self.last_kwargs: dict[str, Any] = {}

    def run_turn(self, **kwargs: Any) -> Any:
        self.last_kwargs = kwargs
        if self._on_call is not None:
            self._on_call(self)
        if self._raise is not None:
            raise self._raise
        return self._result


class _RecordingConsole:
    """Rich console replacement — records printed messages."""

    def __init__(self) -> None:
        self.messages: list[str] = []

    def print(self, *args: Any, **kwargs: Any) -> None:
        self.messages.append(" ".join(str(a) for a in args))


@pytest.fixture
def transport(tmp_path: Path) -> ChatTransport:
    db = tmp_path / "runtime.db"
    import sqlite3

    sqlite3.connect(str(db)).close()
    event_log = _StubEventLog(db_path=db)
    harness = _StubHarness()
    console = _RecordingConsole()
    return ChatTransport(
        harness=harness,
        event_log=event_log,
        console=console,
        config=TransportConfig(
            connection_timeout_s=30,
            network_idle_timeout_s=45,
            content_idle_timeout_s=120,
        ),
    )


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


def test_run_turn_records_journal_row(transport: ChatTransport) -> None:
    transport.run_turn(
        session_id="s1",
        history=[],
        user_message="hi",
        top_k=5,
        web_mode="off",
        show_citations=False,
        runtime_provider="anthropic",
        runtime_model="claude-opus-4-7",
    )

    rows = transport.journal.query_recent(limit=5)
    assert len(rows) == 1
    row = rows[0]
    assert row["session_id"] == "s1"
    assert row["provider"] == "anthropic"
    assert row["model_requested"] == "claude-opus-4-7"
    assert row["terminal_reason"] == "end_turn"
    assert row["degraded"] == 0

    observations = RuntimeObservationStore(transport.journal._db_path).list_recent(
        limit=10,
        session_id="s1",
    )
    assert [item["event_type"] for item in observations][:2] == [
        "turn.completed",
        "turn.started",
    ]
    assert observations[0]["provider"] == "anthropic"
    assert observations[0]["metrics"]["latency_ms"] >= 0


def test_run_turn_can_persist_agent_trace(tmp_path: Path) -> None:
    db = tmp_path / "runtime.db"
    import sqlite3

    sqlite3.connect(str(db)).close()
    event_log = _StubEventLog(db_path=db)
    harness = _StubHarness(result=_StubTurnResult(input_tokens=11, output_tokens=3))
    transport = ChatTransport(
        harness=harness,
        event_log=event_log,
        console=_RecordingConsole(),
        trace_state_dir=tmp_path / "state",
    )

    transport.run_turn(
        session_id="s-trace",
        history=[],
        user_message="summarize this",
        top_k=5,
        web_mode="off",
        show_citations=False,
        runtime_provider="local",
        runtime_model="local-echo",
    )

    traces = AgentRunTraceStore(tmp_path / "state").list()
    assert len(traces) == 1
    trace = traces[0]
    assert trace.task_run is not None
    assert trace.task_run.status == "completed"
    assert trace.task_run.session_id == "s-trace"
    assert trace.context_budget is not None
    assert trace.context_budget.used_input_tokens == 11
    assert [event.event_type for event in trace.events] == [
        "chat.turn_started",
        "chat.completed",
    ]


def test_run_turn_forwards_all_kwargs_to_harness(transport: ChatTransport) -> None:
    transport.run_turn(
        session_id="s1",
        history=[{"role": "user", "content": "x"}],
        user_message="q",
        top_k=7,
        web_mode="auto",
        show_citations=True,
        runtime_provider="openai",
        runtime_model="gpt-4o",
        skill_context="skill-xyz",
    )
    kw = transport._harness.last_kwargs  # type: ignore[attr-defined]
    assert kw["session_id"] == "s1"
    assert kw["top_k"] == 7
    assert kw["web_mode"] == "auto"
    assert kw["show_citations"] is True
    assert kw["runtime_provider"] == "openai"
    assert kw["runtime_model"] == "gpt-4o"
    assert kw["skill_context"] == "skill-xyz"


# ---------------------------------------------------------------------------
# Fallback notice
# ---------------------------------------------------------------------------


def test_degraded_result_prints_fallback_notice(tmp_path: Path) -> None:
    db = tmp_path / "runtime.db"
    import sqlite3

    sqlite3.connect(str(db)).close()
    harness = _StubHarness(
        result=_StubTurnResult(
            degraded=True,
            degradation_reason="rate_limit",
            responding_provider="openai",
        )
    )
    console = _RecordingConsole()
    transport = ChatTransport(
        harness=harness,
        event_log=_StubEventLog(db_path=db),
        console=console,
        config=TransportConfig(),
    )
    transport.run_turn(
        session_id="s",
        history=[],
        user_message="hi",
        top_k=5,
        web_mode="off",
        show_citations=False,
        runtime_provider="anthropic",
        runtime_model="claude-opus-4-7",
    )

    # Visible notice went to the console.
    joined = "\n".join(console.messages)
    assert "provider fallback" in joined
    assert "anthropic" in joined and "openai" in joined
    assert "rate_limit" in joined

    # Journal row records the fallback.
    rows = transport.journal.query_degraded(limit=5)
    assert len(rows) == 1
    assert rows[0]["fallback_reason"].startswith("anthropic→openai")
    assert rows[0]["degraded"] == 1


def test_responding_provider_mismatch_triggers_fallback_notice(tmp_path: Path) -> None:
    db = tmp_path / "runtime.db"
    import sqlite3

    sqlite3.connect(str(db)).close()
    harness = _StubHarness(result=_StubTurnResult(degraded=False, responding_provider="openai"))
    console = _RecordingConsole()
    transport = ChatTransport(
        harness=harness,
        event_log=_StubEventLog(db_path=db),
        console=console,
        config=TransportConfig(),
    )
    transport.run_turn(
        session_id="s",
        history=[],
        user_message="hi",
        top_k=5,
        web_mode="off",
        show_citations=False,
        runtime_provider="anthropic",
        runtime_model="m",
    )
    assert any("provider fallback" in m for m in console.messages)


def test_clean_result_prints_nothing(transport: ChatTransport) -> None:
    console = transport._console  # type: ignore[attr-defined]
    transport.run_turn(
        session_id="s",
        history=[],
        user_message="hi",
        top_k=5,
        web_mode="off",
        show_citations=False,
        runtime_provider="anthropic",
        runtime_model="m",
    )
    assert not any("fallback" in m for m in console.messages)


def test_show_fallback_notice_false_suppresses_console_but_journals(tmp_path: Path) -> None:
    db = tmp_path / "runtime.db"
    import sqlite3

    sqlite3.connect(str(db)).close()
    harness = _StubHarness(
        result=_StubTurnResult(
            degraded=True,
            degradation_reason="overload",
            responding_provider="openai",
        )
    )
    console = _RecordingConsole()
    transport = ChatTransport(
        harness=harness,
        event_log=_StubEventLog(db_path=db),
        console=console,
        config=TransportConfig(show_fallback_notice=False),
    )
    transport.run_turn(
        session_id="s",
        history=[],
        user_message="hi",
        top_k=5,
        web_mode="off",
        show_citations=False,
        runtime_provider="anthropic",
        runtime_model="m",
    )
    # Console silent
    assert not console.messages
    # Journal still records the degradation.
    rows = transport.journal.query_degraded(limit=5)
    assert len(rows) == 1


# ---------------------------------------------------------------------------
# Exception path
# ---------------------------------------------------------------------------


def test_harness_exception_records_abort_and_reraises(tmp_path: Path) -> None:
    db = tmp_path / "runtime.db"
    import sqlite3

    sqlite3.connect(str(db)).close()
    err = RuntimeError("boom")
    harness = _StubHarness(raise_exc=err)
    transport = ChatTransport(
        harness=harness,
        event_log=_StubEventLog(db_path=db),
        console=_RecordingConsole(),
        config=TransportConfig(),
    )

    with pytest.raises(RuntimeError, match="boom"):
        transport.run_turn(
            session_id="s",
            history=[],
            user_message="hi",
            top_k=5,
            web_mode="off",
            show_citations=False,
            runtime_provider="anthropic",
            runtime_model="m",
        )

    rows = transport.journal.query_degraded(limit=5)
    assert len(rows) == 1
    assert "RuntimeError" in rows[0]["abort_reason"]
    assert "boom" in rows[0]["abort_reason"]


# ---------------------------------------------------------------------------
# Tool invariants
# ---------------------------------------------------------------------------


def test_abandoned_tool_at_cancellation_records_warning(tmp_path: Path) -> None:
    db = tmp_path / "runtime.db"
    import sqlite3

    sqlite3.connect(str(db)).close()

    def _feed_in_flight(h: _StubHarness) -> None:
        # Simulate a tool that was requested but never completed.
        turn_id = h.callbacks._inner._transport._current_turn_id  # not used
        _ = turn_id  # unused

    # We simulate "tool requested but never completed" by seeding the
    # journal accumulator directly during the stubbed run_turn call.
    class _SeedHarness(_StubHarness):
        def run_turn(self, **kwargs: Any) -> Any:
            self.last_kwargs = kwargs
            turn_id = self._owner._current_turn_id  # type: ignore[attr-defined]
            self._owner.journal.record_tool_event(  # type: ignore[attr-defined]
                turn_id=turn_id,
                tool_name="slow_tool",
                tool_call_id="tc-1",
                status="requested",
            )
            # Terminal reason cancelled so invariant fires.
            return _StubTurnResult(terminal_reason="cancelled")

    harness = _SeedHarness()
    transport = ChatTransport(
        harness=harness,
        event_log=_StubEventLog(db_path=db),
        console=_RecordingConsole(),
        config=TransportConfig(),
    )
    harness._owner = transport  # type: ignore[attr-defined]
    transport.run_turn(
        session_id="s",
        history=[],
        user_message="q",
        top_k=5,
        web_mode="off",
        show_citations=False,
        runtime_provider="anthropic",
        runtime_model="m",
    )

    stalls = transport.journal.query_stalls(limit=5)
    assert len(stalls) == 1
    warnings = stalls[0]["transport_warnings_json"]
    warn_types = {w["type"] for w in warnings}
    assert "tools_abandoned_at_cancellation" in warn_types


def test_orphan_tool_completion_records_warning(tmp_path: Path) -> None:
    db = tmp_path / "runtime.db"
    import sqlite3

    sqlite3.connect(str(db)).close()

    class _OrphanHarness(_StubHarness):
        def run_turn(self, **kwargs: Any) -> Any:
            self.last_kwargs = kwargs
            turn_id = self._owner._current_turn_id  # type: ignore[attr-defined]
            # A completed event with no matching "requested" entry.
            self._owner.journal.record_tool_event(  # type: ignore[attr-defined]
                turn_id=turn_id,
                tool_name="ghost",
                tool_call_id="tc-orphan",
                status="completed",
            )
            return _StubTurnResult(terminal_reason="end_turn")

    harness = _OrphanHarness()
    transport = ChatTransport(
        harness=harness,
        event_log=_StubEventLog(db_path=db),
        console=_RecordingConsole(),
        config=TransportConfig(),
    )
    harness._owner = transport  # type: ignore[attr-defined]
    transport.run_turn(
        session_id="s",
        history=[],
        user_message="q",
        top_k=5,
        web_mode="off",
        show_citations=False,
        runtime_provider="anthropic",
        runtime_model="m",
    )

    stalls = transport.journal.query_stalls(limit=5)
    assert len(stalls) == 1
    warnings = stalls[0]["transport_warnings_json"]
    assert any(w["type"] == "orphan_tool_completion" for w in warnings)


def test_normal_tool_pair_does_not_flag_invariants(tmp_path: Path) -> None:
    db = tmp_path / "runtime.db"
    import sqlite3

    sqlite3.connect(str(db)).close()

    class _NormalHarness(_StubHarness):
        def run_turn(self, **kwargs: Any) -> Any:
            self.last_kwargs = kwargs
            turn_id = self._owner._current_turn_id  # type: ignore[attr-defined]
            for status in ("requested", "completed"):
                self._owner.journal.record_tool_event(  # type: ignore[attr-defined]
                    turn_id=turn_id,
                    tool_name="search",
                    tool_call_id="tc-ok",
                    status=status,
                )
            return _StubTurnResult(terminal_reason="end_turn")

    harness = _NormalHarness()
    transport = ChatTransport(
        harness=harness,
        event_log=_StubEventLog(db_path=db),
        console=_RecordingConsole(),
        config=TransportConfig(),
    )
    harness._owner = transport  # type: ignore[attr-defined]
    transport.run_turn(
        session_id="s",
        history=[],
        user_message="q",
        top_k=5,
        web_mode="off",
        show_citations=False,
        runtime_provider="anthropic",
        runtime_model="m",
    )
    # No stall warnings for a clean tool lifecycle.
    assert transport.journal.query_stalls(limit=5) == []


# ---------------------------------------------------------------------------
# Phase tracking — TerminalCallbacks.set_phase is called
# ---------------------------------------------------------------------------


class _PhaseSpyTerminal(TerminalCallbacks):
    """Terminal callbacks that records every phase set by the transport."""

    def __init__(self) -> None:
        # Avoid instantiating Rich — monkey-patch minimal state.
        self._phase = ""
        self._phase_detail = ""
        self.cancel_fn = None
        self.phase_log: list[str] = []

    def set_phase(self, phase: str, detail: str = "") -> None:  # type: ignore[override]
        self.phase_log.append(phase)
        self._phase = phase
        self._phase_detail = detail


def test_phase_changes_propagate_to_terminal_callbacks(tmp_path: Path) -> None:
    db = tmp_path / "runtime.db"
    import sqlite3

    sqlite3.connect(str(db)).close()

    spy = _PhaseSpyTerminal()

    class _StreamingHarness(_StubHarness):
        def run_turn(self, **kwargs: Any) -> Any:
            # The transport wraps self.callbacks with _PhaseTrackingCallbacks.
            # Simulate a stream chunk → phase should transition to streaming.
            self.callbacks.on_stream_chunk("hello")
            self.callbacks.on_tool_call("local_search", {})
            self.callbacks.on_tool_result("local_search", {"ok": True})
            return _StubTurnResult()

    harness = _StreamingHarness()
    harness.callbacks = spy
    transport = ChatTransport(
        harness=harness,
        event_log=_StubEventLog(db_path=db),
        console=_RecordingConsole(),
        config=TransportConfig(),
    )
    transport.run_turn(
        session_id="s",
        history=[],
        user_message="q",
        top_k=5,
        web_mode="off",
        show_citations=False,
        runtime_provider="anthropic",
        runtime_model="m",
    )
    # The sequence should include streaming → tool_running → thinking.
    assert PHASE_STREAMING in spy.phase_log
    assert PHASE_TOOL_RUNNING in spy.phase_log
    assert PHASE_THINKING in spy.phase_log


# ---------------------------------------------------------------------------
# Content-idle watchdog
# ---------------------------------------------------------------------------


def test_content_idle_watchdog_fires_after_threshold() -> None:
    fired = threading.Event()

    def _on_idle() -> None:
        fired.set()

    wd = _ContentIdleWatchdog(threshold_s=0.05, on_idle=_on_idle)
    wd.start()
    assert fired.wait(1.0), "watchdog should have fired within 1s"
    wd.stop()


def test_content_idle_watchdog_reset_suppresses_callback() -> None:
    fired = threading.Event()

    def _on_idle() -> None:
        fired.set()

    wd = _ContentIdleWatchdog(threshold_s=0.2, on_idle=_on_idle)
    wd.start()
    time.sleep(0.05)
    wd.reset()
    time.sleep(0.3)
    assert not fired.is_set(), "watchdog should not fire after reset"


# ---------------------------------------------------------------------------
# _JournalingToolCallback — exercised through repl module
# ---------------------------------------------------------------------------


def test_journaling_callback_records_per_tool_events(tmp_path: Path) -> None:
    db = tmp_path / "runtime.db"
    import sqlite3

    sqlite3.connect(str(db)).close()

    from brain.chat.repl import _JournalingToolCallback

    harness = _StubHarness()
    transport = ChatTransport(
        harness=harness,
        event_log=_StubEventLog(db_path=db),
        console=_RecordingConsole(),
        config=TransportConfig(),
    )
    cb = _JournalingToolCallback(transport)

    # Simulate a turn scope: transport records_start before tool events.
    transport.journal.record_start("t1", "s1", "anthropic", "m")
    transport._current_turn_id = "t1"

    cb.reset_turn()
    cb.on_tool_call("local_search", {"_tool_call_id": "call-1", "query": "x"})
    cb.on_tool_result("local_search", {"ok": True})

    # Check the accumulator.
    events = transport.journal._active["t1"]["tool_summary"]
    assert any(e["status"] == "requested" for e in events)
    assert any(e["status"] == "completed" for e in events)


def test_journaling_callback_detects_duplicate_tool_call_id(tmp_path: Path) -> None:
    db = tmp_path / "runtime.db"
    import sqlite3

    sqlite3.connect(str(db)).close()

    from brain.chat.repl import _JournalingToolCallback

    harness = _StubHarness()
    transport = ChatTransport(
        harness=harness,
        event_log=_StubEventLog(db_path=db),
        console=_RecordingConsole(),
        config=TransportConfig(),
    )
    cb = _JournalingToolCallback(transport)

    transport.journal.record_start("t2", "s", "anthropic", "m")
    transport._current_turn_id = "t2"
    cb.reset_turn()

    cb.on_tool_call("search", {"_tool_call_id": "dup-id"})
    cb.on_tool_call("search", {"_tool_call_id": "dup-id"})

    warnings = transport.journal._active["t2"]["transport_warnings"]
    assert any(w["type"] == "duplicate_tool_call_id" for w in warnings)


def test_journaling_callback_marks_error_result_as_failed(tmp_path: Path) -> None:
    db = tmp_path / "runtime.db"
    import sqlite3

    sqlite3.connect(str(db)).close()

    from brain.chat.repl import _JournalingToolCallback

    harness = _StubHarness()
    transport = ChatTransport(
        harness=harness,
        event_log=_StubEventLog(db_path=db),
        console=_RecordingConsole(),
        config=TransportConfig(),
    )
    cb = _JournalingToolCallback(transport)
    transport.journal.record_start("t3", "s", "anthropic", "m")
    transport._current_turn_id = "t3"
    cb.reset_turn()

    cb.on_tool_call("search", {"_tool_call_id": "c1"})
    cb.on_tool_result("search", {"error": "timeout"})

    events = transport.journal._active["t3"]["tool_summary"]
    statuses = [e["status"] for e in events]
    assert "requested" in statuses
    assert "failed" in statuses


def test_reset_journaling_callbacks_walks_composite_chain(tmp_path: Path) -> None:
    """_reset_journaling_callbacks traverses into nested callbacks."""
    db = tmp_path / "runtime.db"
    import sqlite3

    sqlite3.connect(str(db)).close()

    from brain.agent.callbacks import CompositeCallbacks
    from brain.chat.repl import _JournalingToolCallback

    harness = _StubHarness()
    transport = ChatTransport(
        harness=harness,
        event_log=_StubEventLog(db_path=db),
        console=_RecordingConsole(),
        config=TransportConfig(),
    )
    cb = _JournalingToolCallback(transport)
    # Seed state so reset clears it.
    cb._seen_ids.add("prior")

    composite = CompositeCallbacks([NullCallbacks(), cb])
    transport._reset_journaling_callbacks(composite)
    assert cb._seen_ids == set()
