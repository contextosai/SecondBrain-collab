"""Tests for the /diag REPL command.

Uses a stub ``CommandContext`` with a recording console. The command reads
``ctx.transport.journal`` and renders Rich tables; we assert on the captured
console output.
"""

from __future__ import annotations

import io
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console

from brain.chat.commands.diag import DiagCommand
from brain.chat.transport import ChatTransport
from brain.chat.turn_journal import TurnJournal, TurnSummary


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@dataclass
class _StubEventLog:
    db_path: Path


def _make_console() -> tuple[Console, io.StringIO]:
    """Return a Rich Console that writes to an in-memory StringIO.

    Tests assert against ``buf.getvalue()``.
    """
    buf = io.StringIO()
    console = Console(file=buf, force_terminal=False, width=200, record=False)
    return console, buf


@dataclass
class _StubCtx:
    """Bare minimum CommandContext subset DiagCommand reads."""

    console: Any
    transport: Any = None


@pytest.fixture
def journal_with_data(tmp_path: Path) -> TurnJournal:
    db = tmp_path / "runtime.db"
    sqlite3.connect(str(db)).close()
    j = TurnJournal(_StubEventLog(db_path=db))

    # Clean turn
    j.record_start("t-clean", "s1", "anthropic", "claude-opus-4-7")
    j.record_tool_event("t-clean", "local_search", "c1", "requested")
    j.record_tool_event("t-clean", "local_search", "c1", "completed", latency_ms=50)
    j.record_end(
        "t-clean",
        summary=TurnSummary(
            terminal_reason="end_turn",
            latency_ms=1000,
            input_tokens=100,
            output_tokens=50,
            num_turns=1,
        ),
    )
    # Degraded turn
    j.record_start("t-deg", "s1", "anthropic", "claude-opus-4-7")
    j.record_fallback("t-deg", "anthropic", "openai", "rate_limit")
    j.record_end("t-deg", summary=TurnSummary(latency_ms=2000))
    # Stall turn
    j.record_start("t-stall", "s1", "anthropic", "m")
    j.record_transport_warning("t-stall", "content_idle", "no content", 120_000)
    j.record_end("t-stall", summary=TurnSummary(latency_ms=3000))
    return j


def _make_transport_with_journal(journal: TurnJournal) -> ChatTransport:
    """Wrap a pre-populated journal in a minimal ChatTransport shell."""

    class _FakeTransport:
        def __init__(self, jrn: TurnJournal) -> None:
            self._jrn = jrn

        @property
        def journal(self) -> TurnJournal:
            return self._jrn

    return _FakeTransport(journal)  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# Command dispatch
# ---------------------------------------------------------------------------


def test_diag_without_transport_prints_hint() -> None:
    console, buf = _make_console()
    ctx = _StubCtx(console=console, transport=None)
    cmd = DiagCommand(ctx)
    cmd.handle(["/diag"], state=None, ctx=ctx)
    joined = buf.getvalue()
    assert "Transport layer not wired" in joined


def test_diag_default_renders_summary(journal_with_data: TurnJournal) -> None:
    console, buf = _make_console()
    ctx = _StubCtx(
        console=console,
        transport=_make_transport_with_journal(journal_with_data),
    )
    cmd = DiagCommand(ctx)
    cmd.handle(["/diag"], state=None, ctx=ctx)
    joined = buf.getvalue()
    assert "Session health summary" in joined
    assert "/diag turns|retries|tools|stalls" in joined


def test_diag_turns_renders_table(journal_with_data: TurnJournal) -> None:
    console, buf = _make_console()
    ctx = _StubCtx(
        console=console,
        transport=_make_transport_with_journal(journal_with_data),
    )
    cmd = DiagCommand(ctx)
    cmd.handle(["/diag", "turns"], state=None, ctx=ctx)
    joined = buf.getvalue()
    assert "Recent turns" in joined


def test_diag_retries_renders_fallback_row(journal_with_data: TurnJournal) -> None:
    console, buf = _make_console()
    ctx = _StubCtx(
        console=console,
        transport=_make_transport_with_journal(journal_with_data),
    )
    cmd = DiagCommand(ctx)
    cmd.handle(["/diag", "retries"], state=None, ctx=ctx)
    joined = buf.getvalue()
    assert "Fallback / degraded turns" in joined


def test_diag_tools_renders_tool_stats(journal_with_data: TurnJournal) -> None:
    console, buf = _make_console()
    ctx = _StubCtx(
        console=console,
        transport=_make_transport_with_journal(journal_with_data),
    )
    cmd = DiagCommand(ctx)
    cmd.handle(["/diag", "tools"], state=None, ctx=ctx)
    joined = buf.getvalue()
    assert "Tool call statistics" in joined


def test_diag_stalls_renders_warning_row(journal_with_data: TurnJournal) -> None:
    console, buf = _make_console()
    ctx = _StubCtx(
        console=console,
        transport=_make_transport_with_journal(journal_with_data),
    )
    cmd = DiagCommand(ctx)
    cmd.handle(["/diag", "stalls"], state=None, ctx=ctx)
    joined = buf.getvalue()
    assert "transport warnings" in joined.lower()


def test_diag_empty_journal_shows_no_data(tmp_path: Path) -> None:
    db = tmp_path / "runtime.db"
    sqlite3.connect(str(db)).close()
    journal = TurnJournal(_StubEventLog(db_path=db))

    console, buf = _make_console()
    ctx = _StubCtx(
        console=console,
        transport=_make_transport_with_journal(journal),
    )
    cmd = DiagCommand(ctx)
    cmd.handle(["/diag", "retries"], state=None, ctx=ctx)
    joined = buf.getvalue()
    assert "No fallback" in joined


def test_diag_returns_false_to_stay_in_repl(journal_with_data: TurnJournal) -> None:
    """/diag must NEVER return True (would exit REPL)."""
    console, buf = _make_console()
    ctx = _StubCtx(
        console=console,
        transport=_make_transport_with_journal(journal_with_data),
    )
    cmd = DiagCommand(ctx)
    assert cmd.handle(["/diag"], state=None, ctx=ctx) is False
    assert cmd.handle(["/diag", "turns"], state=None, ctx=ctx) is False
    assert cmd.handle(["/diag", "retries"], state=None, ctx=ctx) is False


def test_diag_unknown_subcommand_falls_through_to_summary(
    journal_with_data: TurnJournal,
) -> None:
    console, buf = _make_console()
    ctx = _StubCtx(
        console=console,
        transport=_make_transport_with_journal(journal_with_data),
    )
    cmd = DiagCommand(ctx)
    cmd.handle(["/diag", "bogus"], state=None, ctx=ctx)
    joined = buf.getvalue()
    assert "Session health summary" in joined
