"""Soak-style and chaos scenarios for brain.chat.transport.ChatTransport.

These tests simulate rare failure modes called out in the reliability spec:

* Many consecutive turns — long session UI stability (no leaked accumulator
  state, no duplicate journal rows).
* Alternating success/fallback/success without losing either signal.
* Harness exception mid-turn leaves transport in a clean state for the next
  turn.
* 429/overload simulated by repeated fallback results — consecutive-fallback
  counter increments and resets.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from brain.agent.callbacks import NullCallbacks
from brain.chat.transport import ChatTransport, TransportConfig


@dataclass
class _StubEventLog:
    db_path: Path


@dataclass
class _StubProvider:
    name: str = "anthropic"


@dataclass
class _Result:
    text: str = "ok"
    input_tokens: int = 0
    output_tokens: int = 0
    num_turns: int = 1
    terminal_reason: str = "end_turn"
    degraded: bool = False
    degradation_reason: str = ""
    responding_provider: str = ""
    provider_failures: list[dict[str, str]] = field(default_factory=list)


class _ScriptedHarness:
    """Emits a scripted list of results or exceptions, one per run_turn."""

    def __init__(self, script: list[Any]) -> None:
        self.callbacks: Any = NullCallbacks()
        self.provider = _StubProvider()
        self._script = list(script)
        self.calls = 0

    def run_turn(self, **kwargs: Any) -> Any:
        self.calls += 1
        step = self._script.pop(0)
        if isinstance(step, BaseException):
            raise step
        return step


class _SilentConsole:
    def print(self, *args: Any, **kwargs: Any) -> None:
        pass


def _make_transport(tmp_path: Path, harness: _ScriptedHarness) -> ChatTransport:
    db = tmp_path / "runtime.db"
    sqlite3.connect(str(db)).close()
    return ChatTransport(
        harness=harness,
        event_log=_StubEventLog(db_path=db),
        console=_SilentConsole(),
        config=TransportConfig(),
    )


# ---------------------------------------------------------------------------


def test_long_session_writes_one_row_per_turn(tmp_path: Path) -> None:
    N = 20
    harness = _ScriptedHarness([_Result() for _ in range(N)])
    transport = _make_transport(tmp_path, harness)

    for i in range(N):
        transport.run_turn(
            session_id="s",
            history=[],
            user_message=f"msg-{i}",
            top_k=5,
            web_mode="off",
            show_citations=False,
            runtime_provider="anthropic",
            runtime_model="m",
        )

    rows = transport.journal.query_recent(limit=N + 5)
    assert len(rows) == N
    # All turn_ids unique.
    assert len({r["turn_id"] for r in rows}) == N


def test_alternating_fallbacks_dont_leak_state(tmp_path: Path) -> None:
    script = [
        _Result(),  # clean
        _Result(degraded=True, responding_provider="openai", degradation_reason="x"),
        _Result(),  # clean again
        _Result(degraded=True, responding_provider="openai", degradation_reason="y"),
    ]
    harness = _ScriptedHarness(script)
    transport = _make_transport(tmp_path, harness)

    for _ in range(4):
        transport.run_turn(
            session_id="s",
            history=[],
            user_message="m",
            top_k=5,
            web_mode="off",
            show_citations=False,
            runtime_provider="anthropic",
            runtime_model="m",
        )

    degraded = transport.journal.query_degraded(limit=10)
    assert len(degraded) == 2  # only the two fallback turns
    # Consecutive-fallback counter correctly tracked and reset.
    # After turn 2: 1, turn 3 resets to 0, turn 4: 1 again.
    assert transport._consecutive_fallbacks == 1


def test_exception_does_not_poison_next_turn(tmp_path: Path) -> None:
    script = [RuntimeError("transient"), _Result()]
    harness = _ScriptedHarness(script)
    transport = _make_transport(tmp_path, harness)

    with pytest.raises(RuntimeError):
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

    # After exception, the second call must succeed cleanly.
    result = transport.run_turn(
        session_id="s",
        history=[],
        user_message="q2",
        top_k=5,
        web_mode="off",
        show_citations=False,
        runtime_provider="anthropic",
        runtime_model="m",
    )
    assert result.text == "ok"

    # Journal contains both turns (one aborted, one successful).
    rows = transport.journal.query_recent(limit=5)
    assert len(rows) == 2
    abort = [r for r in rows if r["abort_reason"]]
    assert len(abort) == 1
    assert "RuntimeError" in abort[0]["abort_reason"]


def test_repeated_overload_counted_as_consecutive_fallbacks(tmp_path: Path) -> None:
    # Simulate 3 consecutive 429-style fallbacks.
    script = [
        _Result(degraded=True, responding_provider="openai", degradation_reason="rate_limit")
        for _ in range(3)
    ]
    harness = _ScriptedHarness(script)
    transport = _make_transport(tmp_path, harness)

    for _ in range(3):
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
    assert transport._consecutive_fallbacks == 3

    # One clean turn resets the counter.
    harness._script.append(_Result())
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
    assert transport._consecutive_fallbacks == 0


def test_current_turn_id_is_cleared_between_turns(tmp_path: Path) -> None:
    harness = _ScriptedHarness([_Result(), _Result()])
    transport = _make_transport(tmp_path, harness)

    transport.run_turn(
        session_id="s",
        history=[],
        user_message="a",
        top_k=5,
        web_mode="off",
        show_citations=False,
        runtime_provider="anthropic",
        runtime_model="m",
    )
    assert transport._current_turn_id == ""

    transport.run_turn(
        session_id="s",
        history=[],
        user_message="b",
        top_k=5,
        web_mode="off",
        show_citations=False,
        runtime_provider="anthropic",
        runtime_model="m",
    )
    assert transport._current_turn_id == ""
