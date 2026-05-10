"""Tests for enhanced TerminalCallbacks display (Claude Code style).

Covers: thinking traces, step progress, turn summaries, verbose mode,
and the /verbose + /think command wiring.
"""

from __future__ import annotations
import pytest

import time
from io import StringIO
from types import SimpleNamespace
from unittest.mock import MagicMock

from rich.console import Console

from brain.agent_runtime.policy import PermissionPolicy
from brain.agent.callbacks import TerminalCallbacks
from brain.db.migrator import run_migrations

pytestmark = [pytest.mark.integration]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_cb(**kwargs) -> tuple[TerminalCallbacks, StringIO]:
    """Create a TerminalCallbacks with a captured console."""
    buf = StringIO()
    console = Console(file=buf, force_terminal=False, width=120)
    defaults = dict(
        console=console, show_tool_calls=True, show_thinking=False, show_reflection=False
    )
    defaults.update(kwargs)
    cb = TerminalCallbacks(**defaults)
    return cb, buf


# ---------------------------------------------------------------------------
# Verbose mode
# ---------------------------------------------------------------------------


class TestVerboseMode:
    def test_default_is_normal(self):
        cb, _ = _make_cb()
        assert cb.verbose_mode == TerminalCallbacks.VERBOSE_NORMAL

    def test_set_verbose_off(self):
        cb, _ = _make_cb()
        cb.set_verbose("off")
        assert cb.verbose_mode == "off"
        assert not cb.show_tool_calls
        assert not cb.show_thinking
        assert not cb.show_reflection

    def test_set_verbose_full(self):
        cb, _ = _make_cb()
        cb.set_verbose("full")
        assert cb.verbose_mode == "full"
        assert cb.show_tool_calls
        assert cb.show_thinking
        assert cb.show_reflection

    def test_set_verbose_normal(self):
        cb, _ = _make_cb()
        cb.set_verbose("full")
        cb.set_verbose("normal")
        assert cb.verbose_mode == "normal"
        assert cb.show_tool_calls
        assert not cb.show_thinking
        assert not cb.show_reflection


# ---------------------------------------------------------------------------
# Thinking display
# ---------------------------------------------------------------------------


class TestThinkingDisplay:
    def test_thinking_hidden_by_default(self):
        cb, buf = _make_cb(show_thinking=False)
        cb.on_turn_start("s1", 1)
        cb.on_thinking("I need to consider this carefully")
        output = buf.getvalue()
        # Should NOT contain the thinking text
        assert "I need to consider" not in output

    def test_thinking_shown_when_enabled(self):
        cb, buf = _make_cb(show_thinking=True)
        cb.on_turn_start("s1", 1)
        cb.on_thinking("I need to consider this carefully")
        cb._stop_spinner()
        output = buf.getvalue()
        assert "I need to consider" in output

    def test_thinking_short_text_all_lines(self):
        cb, buf = _make_cb(show_thinking=True)
        cb.on_turn_start("s1", 1)
        text = "\n".join(f"line {i}" for i in range(5))
        cb.on_thinking(text)
        output = buf.getvalue()
        assert "line 0" in output
        assert "line 4" in output

    def test_thinking_long_text_truncated(self):
        cb, buf = _make_cb(show_thinking=True)
        cb.on_turn_start("s1", 1)
        text = "\n".join(f"line {i}" for i in range(30))
        cb.on_thinking(text)
        output = buf.getvalue()
        # First 5 and last 5 shown, middle truncated
        assert "line 0" in output
        assert "line 29" in output
        assert "more lines" in output

    def test_thinking_quiet_suppresses(self):
        cb, buf = _make_cb(show_thinking=True, quiet=True)
        cb.on_turn_start("s1", 1)
        cb.on_thinking("deep thoughts")
        assert "deep thoughts" not in buf.getvalue()

    def test_thinking_chars_tracked(self):
        cb, _ = _make_cb()
        cb.on_turn_start("s1", 1)
        cb.on_thinking("hello world")
        assert cb._turn_thinking_chars == 11


# ---------------------------------------------------------------------------
# Step progress
# ---------------------------------------------------------------------------


class TestStepProgress:
    def test_tool_call_increments_step(self):
        cb, buf = _make_cb()
        cb.on_turn_start("s1", 1)
        cb.on_turn_start_tools(3)
        cb.on_tool_call("search", {"query": "test"})
        assert cb._step_index == 1
        assert cb._turn_tool_count == 1

    def test_tool_call_shows_step_fraction(self):
        cb, buf = _make_cb()
        cb.on_turn_start("s1", 1)
        cb.on_turn_start_tools(2)
        cb.on_tool_call("search", {"query": "test"})
        output = buf.getvalue()
        assert "1/2" in output
        assert "search" in output

    def test_tool_result_error_shown(self):
        cb, buf = _make_cb()
        cb.on_turn_start("s1", 1)
        cb.on_turn_start_tools(1)
        cb.on_tool_call("bad_tool", {})
        cb.on_tool_result("bad_tool", {"error": "something broke"})
        output = buf.getvalue()
        assert "something broke" in output

    def test_tool_result_success_shown(self):
        cb, buf = _make_cb()
        cb.on_turn_start("s1", 1)
        cb.on_turn_start_tools(1)
        cb.on_tool_call("search", {"query": "test"})
        cb.on_tool_result("search", {"chunks": [1, 2, 3]})
        output = buf.getvalue()
        assert "3 chunks" in output

    def test_tool_calls_hidden_in_verbose_off(self):
        cb, buf = _make_cb()
        cb.set_verbose("off")
        cb.on_turn_start("s1", 1)
        cb.on_turn_start_tools(1)
        cb.on_tool_call("search", {"query": "test"})
        cb.on_tool_result("search", {"chunks": [1, 2]})
        output = buf.getvalue()
        assert "search" not in output


# ---------------------------------------------------------------------------
# Turn summary
# ---------------------------------------------------------------------------


class TestTurnSummary:
    def test_turn_summary_with_tools(self):
        cb, buf = _make_cb()
        cb.on_turn_start("s1", 1)
        cb.on_turn_start_tools(2)
        cb.on_tool_call("search", {"q": "a"})
        cb.on_tool_result("search", {"ok": True})
        cb.on_tool_call("fetch", {"url": "b"})
        cb.on_tool_result("fetch", {"ok": True})
        # Simulate some time passing
        cb._turn_start_time = time.monotonic() - 2.0
        cb.on_turn_end("s1")
        output = buf.getvalue()
        assert "2 tools" in output

    def test_turn_summary_with_thinking(self):
        cb, buf = _make_cb()
        cb.on_turn_start("s1", 1)
        cb.on_thinking("some thinking")
        cb._turn_start_time = time.monotonic() - 1.0
        cb.on_turn_end("s1")
        output = buf.getvalue()
        assert "thinking" in output

    def test_turn_summary_quiet(self):
        cb, buf = _make_cb(quiet=True)
        cb.on_turn_start("s1", 1)
        cb._turn_start_time = time.monotonic() - 5.0
        cb.on_turn_end("s1")
        assert buf.getvalue() == ""

    def test_turn_metrics_reset_each_turn(self):
        cb, _ = _make_cb()
        cb.on_turn_start("s1", 1)
        cb._turn_tool_count = 5
        cb._turn_thinking_chars = 100
        cb.on_turn_start("s1", 2)
        assert cb._turn_tool_count == 0
        assert cb._turn_thinking_chars == 0


# ---------------------------------------------------------------------------
# Reflection display
# ---------------------------------------------------------------------------


class TestReflectionDisplay:
    def test_reflection_hidden_by_default(self):
        cb, buf = _make_cb(show_reflection=False)
        cb.on_reflection(MagicMock(reflection="I should try harder"))
        assert "try harder" not in buf.getvalue()

    def test_reflection_shown_when_enabled(self):
        cb, buf = _make_cb(show_reflection=True)
        cb.on_reflection(MagicMock(reflection="I should try harder"))
        output = buf.getvalue()
        assert "try harder" in output
        assert "Reflection" in output


# ---------------------------------------------------------------------------
# ProviderResult thinking_text field
# ---------------------------------------------------------------------------


class TestProviderResultThinking:
    def test_thinking_text_default(self):
        from brain.providers.base import ProviderResult

        r = ProviderResult()
        assert r.thinking_text == ""

    def test_thinking_text_set(self):
        from brain.providers.base import ProviderResult

        r = ProviderResult(thinking_text="I am reasoning about this")
        assert r.thinking_text == "I am reasoning about this"


# ---------------------------------------------------------------------------
# Anthropic parse_response with thinking blocks
# ---------------------------------------------------------------------------


class TestAnthropicThinkingParse:
    def test_parse_thinking_block(self):
        from brain.providers.anthropic_messages import AnthropicMessagesProvider

        payload = {
            "content": [
                {"type": "thinking", "thinking": "Let me reason about this..."},
                {"type": "text", "text": "The answer is 42."},
            ],
            "usage": {"input_tokens": 10, "output_tokens": 20},
        }
        result = AnthropicMessagesProvider._parse_response(payload)
        assert result.thinking_text == "Let me reason about this..."
        assert result.text == "The answer is 42."

    def test_parse_no_thinking(self):
        from brain.providers.anthropic_messages import AnthropicMessagesProvider

        payload = {
            "content": [{"type": "text", "text": "hello"}],
            "usage": {"input_tokens": 5, "output_tokens": 3},
        }
        result = AnthropicMessagesProvider._parse_response(payload)
        assert result.thinking_text == ""

    def test_parse_multiple_thinking_blocks(self):
        from brain.providers.anthropic_messages import AnthropicMessagesProvider

        payload = {
            "content": [
                {"type": "thinking", "thinking": "First thought"},
                {"type": "text", "text": "partial"},
                {"type": "thinking", "thinking": "Second thought"},
                {"type": "text", "text": "answer"},
            ],
            "usage": {"input_tokens": 10, "output_tokens": 20},
        }
        result = AnthropicMessagesProvider._parse_response(payload)
        assert "First thought" in result.thinking_text
        assert "Second thought" in result.thinking_text
        assert result.text == "partial\nanswer"


# ---------------------------------------------------------------------------
# VerboseCommand
# ---------------------------------------------------------------------------


class TestVerboseCommand:
    def test_import(self):
        from brain.chat.commands.config import VerboseCommand

        cmd = VerboseCommand(ctx=None)
        assert cmd.name == "verbose"
        assert "v" in cmd.aliases

    def test_cycle_modes(self):
        from brain.chat.commands.config import VerboseCommand

        buf = StringIO()
        console = Console(file=buf, force_terminal=False, width=120)
        cb = TerminalCallbacks(console=console)

        harness = MagicMock()
        harness.callbacks = cb
        ctx = MagicMock()
        ctx.harness = harness
        ctx.console = console

        cmd = VerboseCommand(ctx=ctx)

        # Default is normal, cycle to full
        cmd.handle(["/verbose"], None, ctx)
        assert cb.verbose_mode == "full"

        # Cycle to off
        cmd.handle(["/verbose"], None, ctx)
        assert cb.verbose_mode == "off"

        # Cycle to normal
        cmd.handle(["/verbose"], None, ctx)
        assert cb.verbose_mode == "normal"

    def test_explicit_mode(self):
        from brain.chat.commands.config import VerboseCommand

        buf = StringIO()
        console = Console(file=buf, force_terminal=False, width=120)
        cb = TerminalCallbacks(console=console)

        harness = MagicMock()
        harness.callbacks = cb
        ctx = MagicMock()
        ctx.harness = harness
        ctx.console = console

        cmd = VerboseCommand(ctx=ctx)
        cmd.handle(["/verbose", "full"], None, ctx)
        assert cb.verbose_mode == "full"

        cmd.handle(["/verbose", "off"], None, ctx)
        assert cb.verbose_mode == "off"


# ---------------------------------------------------------------------------
# ThinkCommand auto-toggle
# ---------------------------------------------------------------------------


class TestThinkCommandToggle:
    def test_think_high_enables_thinking_display(self):
        from brain.chat.commands.config import ThinkCommand

        buf = StringIO()
        console = Console(file=buf, force_terminal=False, width=120)
        cb = TerminalCallbacks(console=console)
        assert not cb.show_thinking

        harness = MagicMock()
        harness.callbacks = cb
        from brain.agent.thinking import ThinkingManager

        harness._thinking = ThinkingManager()
        ctx = MagicMock()
        ctx.harness = harness
        ctx.console = console

        cmd = ThinkCommand(ctx=ctx)
        cmd.handle(["/think", "high"], None, ctx)
        assert cb.show_thinking is True
        assert cb.show_reflection is True

    def test_think_low_enables_thinking_no_reflection(self):
        from brain.chat.commands.config import ThinkCommand

        buf = StringIO()
        console = Console(file=buf, force_terminal=False, width=120)
        cb = TerminalCallbacks(console=console)

        harness = MagicMock()
        harness.callbacks = cb
        from brain.agent.thinking import ThinkingManager

        harness._thinking = ThinkingManager()
        ctx = MagicMock()
        ctx.harness = harness
        ctx.console = console

        cmd = ThinkCommand(ctx=ctx)
        cmd.handle(["/think", "low"], None, ctx)
        assert cb.show_thinking is True
        assert cb.show_reflection is False

    def test_think_off_disables_both(self):
        from brain.chat.commands.config import ThinkCommand

        buf = StringIO()
        console = Console(file=buf, force_terminal=False, width=120)
        cb = TerminalCallbacks(console=console, show_thinking=True, show_reflection=True)

        harness = MagicMock()
        harness.callbacks = cb
        from brain.agent.thinking import ThinkingManager

        harness._thinking = ThinkingManager()
        ctx = MagicMock()
        ctx.harness = harness
        ctx.console = console

        cmd = ThinkCommand(ctx=ctx)
        cmd.handle(["/think", "off"], None, ctx)
        assert cb.show_thinking is False
        assert cb.show_reflection is False


class TestWriteApprovalRules:
    def test_write_approval_can_persist_global_rule(self, tmp_path, monkeypatch):
        state_db = tmp_path / "state.db"
        run_migrations(state_db)
        settings = SimpleNamespace(paths=SimpleNamespace(db_path=state_db))
        cb, buf = _make_cb(settings=settings)
        cb.on_turn_start("chat_write_rules", 1)

        monkeypatch.setattr(cb, "_prompt_write_decision", lambda: "global")

        assert cb.on_write_confirm("write_file", {"path": "demo.txt"}, diff="+hello") is True

        policy = PermissionPolicy(state_db, approval_mode="safe")
        decision = policy.lookup_approval(
            "sb.chat.repl.write:write_file",
            agent_id=TerminalCallbacks.WRITE_APPROVAL_AGENT_ID,
            person_id=cb._approval_person_id,
        )
        assert decision == "allow"
        output = buf.getvalue()
        assert "Diff preview" in output
        assert "Saved allow rule for global scope." in output

    def test_write_approval_reuses_saved_rule_without_prompt(self, tmp_path, monkeypatch):
        state_db = tmp_path / "state.db"
        run_migrations(state_db)
        settings = SimpleNamespace(paths=SimpleNamespace(db_path=state_db))
        policy = PermissionPolicy(state_db, approval_mode="safe")
        ok, _message = policy.remember_approval_rule(
            "sb.chat.repl.write:write_file",
            approve=True,
            scope="global",
            agent_id=TerminalCallbacks.WRITE_APPROVAL_AGENT_ID,
            person_id="local_cli",
        )
        assert ok is True

        cb, buf = _make_cb(settings=settings)
        cb._approval_person_id = "local_cli"
        cb.on_turn_start("chat_write_rules", 1)

        monkeypatch.setattr(
            cb,
            "_prompt_write_decision",
            lambda: (_ for _ in ()).throw(AssertionError("prompt should not run")),
        )

        assert cb.on_write_confirm("write_file", {"path": "demo.txt"}) is True
        assert "matched saved approval rule" in buf.getvalue()
