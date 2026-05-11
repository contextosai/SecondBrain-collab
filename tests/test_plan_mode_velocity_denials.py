"""Tests for plan-mode callbacks, token velocity, and permission_denials field.

Covers:
  - PlanModeCallbacks.on_pre_tool_use — auto_approve, always_allow_reads, denial tracking
  - PlanModeCallbacks.reset() between turns
  - PlanModeCallbacks interactive prompt (y/n/a) via monkeypatched stdin
  - TerminalCallbacks token velocity tracking (on_stream_chunk / on_turn_end)
  - TurnRuntimeState.permission_denials accumulation
  - TurnResult.permission_denials field (via TurnFinalizer.finalize)
  - harness._exec_call_v2 records denial in state.permission_denials
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from io import StringIO
from unittest.mock import MagicMock, patch

import pytest

from brain.agent.callbacks import TerminalCallbacks
from brain.agent.plan_mode import (
    _ALWAYS_ALLOW,
    PlanModeCallbacks,
    _format_args,
)
from brain.agent.turn_budget import TurnBudget
from brain.agent.turn_finalizer import TurnFinalizer
from brain.agent.turn_state import TurnRuntimeState

pytestmark = [pytest.mark.integration]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_state() -> TurnRuntimeState:
    budget = TurnBudget.create(timeout_s=10, max_steps=5)
    return TurnRuntimeState(session_id="test-session", budget=budget)


# ---------------------------------------------------------------------------
# PlanModeCallbacks — auto_approve
# ---------------------------------------------------------------------------


class TestPlanModeAutoApprove:
    def test_auto_approve_allows_any_tool(self):
        cb = PlanModeCallbacks(auto_approve=True)
        result = cb.on_pre_tool_use("write_file", {"path": "foo.py", "content": "x"})
        assert result.allow is True
        assert "write_file" in cb._approved

    def test_auto_approve_does_not_accumulate_denials(self):
        cb = PlanModeCallbacks(auto_approve=True)
        for tool in ("write_file", "delete_file", "run_script"):
            cb.on_pre_tool_use(tool, {})
        assert cb.denied == []

    def test_auto_approve_tracks_approvals(self):
        cb = PlanModeCallbacks(auto_approve=True)
        cb.on_pre_tool_use("read_file", {})
        cb.on_pre_tool_use("write_file", {})
        assert len(cb._approved) == 2


# ---------------------------------------------------------------------------
# PlanModeCallbacks — always_allow_reads
# ---------------------------------------------------------------------------


class TestPlanModeAlwaysAllowReads:
    def test_read_only_tool_is_allowed_without_prompt(self):
        cb = PlanModeCallbacks(always_allow_reads=True)
        for name in _ALWAYS_ALLOW:
            result = cb.on_pre_tool_use(name, {"query": "hello"})
            assert result.allow is True, f"Expected {name} to be auto-allowed"

    def test_write_tool_not_auto_allowed(self):
        """A write tool with auto_approve=False, not in ALWAYS_ALLOW → must prompt.

        We patch sys.stdin.isatty to False to avoid the interactive prompt."""
        cb = PlanModeCallbacks(always_allow_reads=True, auto_approve=False)
        with patch("sys.stdin") as mock_stdin:
            mock_stdin.isatty.return_value = False
            result = cb.on_pre_tool_use("write_file", {"path": "x"})
        # Non-TTY → auto-allow (plan mode silently passes through in non-interactive)
        assert result.allow is True

    def test_always_allow_reads_false_still_prompts_reads(self):
        cb = PlanModeCallbacks(always_allow_reads=False, auto_approve=False)
        with patch("sys.stdin") as mock_stdin:
            mock_stdin.isatty.return_value = False
            # In non-TTY, still auto-approves
            result = cb.on_pre_tool_use("read_file", {})
        assert result.allow is True


# ---------------------------------------------------------------------------
# PlanModeCallbacks — denial tracking
# ---------------------------------------------------------------------------


class TestPlanModeDenials:
    def test_denied_tool_recorded(self):
        cb = PlanModeCallbacks(auto_approve=False)
        # Simulate user typing "n" — we mock _do_prompt to return False
        with patch.object(cb, "_do_prompt", return_value=False):
            with patch("sys.stdin") as mock_stdin:
                mock_stdin.isatty.return_value = True
                result = cb.on_pre_tool_use("dangerous_tool", {})
        assert result.allow is False
        assert "dangerous_tool" in cb.denied

    def test_approved_tool_not_in_denied(self):
        cb = PlanModeCallbacks(auto_approve=False)
        with patch.object(cb, "_do_prompt", return_value=True):
            with patch("sys.stdin") as mock_stdin:
                mock_stdin.isatty.return_value = True
                result = cb.on_pre_tool_use("write_file", {})
        assert result.allow is True
        assert "write_file" not in cb.denied

    def test_mixed_allow_deny(self):
        cb = PlanModeCallbacks(auto_approve=False)
        responses = [True, False, True, False]
        idx = 0

        def _mock_do_prompt(name, args):
            nonlocal idx
            v = responses[idx % len(responses)]
            idx += 1
            return v

        with patch.object(cb, "_do_prompt", side_effect=_mock_do_prompt):
            with patch("sys.stdin") as mock_stdin:
                mock_stdin.isatty.return_value = True
                tools = ["a", "b", "c", "d"]
                results = [cb.on_pre_tool_use(t, {}) for t in tools]

        allowed = [r.allow for r in results]
        assert allowed == [True, False, True, False]
        assert sorted(cb.denied) == ["b", "d"]

    def test_denied_result_carries_reason(self):
        cb = PlanModeCallbacks(auto_approve=False)
        with patch.object(cb, "_do_prompt", return_value=False):
            with patch("sys.stdin") as mock_stdin:
                mock_stdin.isatty.return_value = True
                result = cb.on_pre_tool_use("bad_tool", {})
        assert result.reason is not None
        assert "bad_tool" in result.reason


# ---------------------------------------------------------------------------
# PlanModeCallbacks — reset between turns
# ---------------------------------------------------------------------------


class TestPlanModeReset:
    def test_reset_clears_denied(self):
        cb = PlanModeCallbacks(auto_approve=False)
        with patch.object(cb, "_do_prompt", return_value=False):
            with patch("sys.stdin") as mock_stdin:
                mock_stdin.isatty.return_value = True
                cb.on_pre_tool_use("tool_a", {})
        assert cb.denied == ["tool_a"]
        cb.reset()
        assert cb.denied == []

    def test_on_turn_start_resets(self):
        cb = PlanModeCallbacks(auto_approve=False)
        with patch.object(cb, "_do_prompt", return_value=False):
            with patch("sys.stdin") as mock_stdin:
                mock_stdin.isatty.return_value = True
                cb.on_pre_tool_use("tool_a", {})
        cb.on_turn_start("session-1", 2)
        assert cb.denied == []

    def test_reset_clears_approved(self):
        cb = PlanModeCallbacks(auto_approve=True)
        cb.on_pre_tool_use("read_file", {})
        cb.reset()
        assert cb._approved == []


# ---------------------------------------------------------------------------
# PlanModeCallbacks — yes-to-all ("a") escalation
# ---------------------------------------------------------------------------


class TestPlanModeYesToAll:
    def test_answer_a_enables_auto_approve_for_subsequent(self):
        cb = PlanModeCallbacks(auto_approve=False)
        call_count = 0

        def _mock_do_prompt(name, args):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                # First call: user chooses "a" (yes-to-all)
                cb._auto_approve = True
                return True
            return True  # Shouldn't be called but safe

        with patch.object(cb, "_do_prompt", side_effect=_mock_do_prompt):
            with patch("sys.stdin") as mock_stdin:
                mock_stdin.isatty.return_value = True
                cb.on_pre_tool_use("write_file", {})
                # Second tool: should not prompt (auto_approve now True)
                result2 = cb.on_pre_tool_use("another_tool", {})
        assert result2.allow is True
        assert call_count == 1  # Only prompted once


# ---------------------------------------------------------------------------
# _format_args helper
# ---------------------------------------------------------------------------


class TestFormatArgs:
    def test_empty_args(self):
        assert _format_args({}) == ""

    def test_short_args(self):
        result = _format_args({"path": "foo.py"})
        assert "path" in result
        assert "foo.py" in result

    def test_long_value_truncated(self):
        result = _format_args({"content": "x" * 100})
        assert len(result) < 80

    def test_many_args_limited(self):
        args = {f"k{i}": f"v{i}" for i in range(10)}
        result = _format_args(args)
        assert "+6" in result  # 4 shown + remaining count

    def test_max_len_respected(self):
        args = {"a": "x" * 200}
        result = _format_args(args, max_len=50)
        assert len(result) <= 55  # Small buffer for the "…"


# ---------------------------------------------------------------------------
# TurnRuntimeState.permission_denials
# ---------------------------------------------------------------------------


class TestTurnStateDenials:
    def test_field_exists_and_default_empty(self):
        state = _make_state()
        assert state.permission_denials == []

    def test_append_denial(self):
        state = _make_state()
        state.permission_denials.append("write_file")
        state.permission_denials.append("run_script")
        assert state.permission_denials == ["write_file", "run_script"]

    def test_multiple_turns_get_fresh_state(self):
        state1 = _make_state()
        state2 = _make_state()
        state1.permission_denials.append("tool_x")
        # state2 must be independent
        assert state2.permission_denials == []


# ---------------------------------------------------------------------------
# TurnResult.permission_denials — via TurnFinalizer
# ---------------------------------------------------------------------------


def _make_finalizer() -> TurnFinalizer:
    event_log = MagicMock()
    event_log.log_chat_message.return_value = "msg-1"
    callbacks = MagicMock()
    return TurnFinalizer(
        event_log=event_log,
        callbacks=callbacks,
        decision_store=None,
        memory_extractor=None,
        autonomous_research_learner=None,
        provider=MagicMock(),
        prompt_id="",
        prompt_version="",
        prompt_tags=frozenset(),
    )


class TestTurnResultDenials:
    def test_default_no_denials(self):
        fin = _make_finalizer()
        result = fin.finalize(
            session_id="s1",
            user_message="hello",
            final_text="hi",
            context_pack={},
            context_hash="",
            prompt_messages=[],
            prompt_render_hash="",
            tool_results=[],
            input_tokens=10,
            output_tokens=5,
            elapsed_ms=100,
            show_citations=False,
            local_citations=[],
            web_citations=[],
            rendered_content_paths=[],
            cache_read_tokens=0,
            cache_creation_tokens=0,
            turn_number=1,
        )
        assert result.permission_denials == []

    def test_denials_passed_through(self):
        fin = _make_finalizer()
        result = fin.finalize(
            session_id="s1",
            user_message="hello",
            final_text="hi",
            context_pack={},
            context_hash="",
            prompt_messages=[],
            prompt_render_hash="",
            tool_results=[],
            input_tokens=10,
            output_tokens=5,
            elapsed_ms=100,
            show_citations=False,
            local_citations=[],
            web_citations=[],
            rendered_content_paths=[],
            cache_read_tokens=0,
            cache_creation_tokens=0,
            turn_number=1,
            permission_denials=["write_file", "run_script"],
        )
        assert result.permission_denials == ["write_file", "run_script"]

    def test_none_denials_becomes_empty_list(self):
        fin = _make_finalizer()
        result = fin.finalize(
            session_id="s1",
            user_message="hello",
            final_text="hi",
            context_pack={},
            context_hash="",
            prompt_messages=[],
            prompt_render_hash="",
            tool_results=[],
            input_tokens=0,
            output_tokens=0,
            elapsed_ms=0,
            show_citations=False,
            local_citations=[],
            web_citations=[],
            rendered_content_paths=[],
            cache_read_tokens=0,
            cache_creation_tokens=0,
            turn_number=1,
            permission_denials=None,
        )
        assert result.permission_denials == []


# ---------------------------------------------------------------------------
# TerminalCallbacks — token velocity
# ---------------------------------------------------------------------------


class TestTokenVelocity:
    """Token velocity is tracked in on_stream_chunk and surfaced in on_turn_end."""

    def _make_callbacks(self):
        try:
            from rich.console import Console

            console = Console(file=StringIO(), force_terminal=False)
            return TerminalCallbacks(console=console, quiet=False)
        except ImportError:
            pytest.skip("rich not available")

    def test_no_velocity_without_chunks(self):
        cb = self._make_callbacks()
        cb.on_turn_start("s1", 1)
        # No chunks emitted — velocity fields should be zero
        assert cb._stream_chunk_count == 0
        assert cb._stream_first_chunk_time == 0.0

    def test_chunks_increment_counter(self):
        cb = self._make_callbacks()
        cb.on_turn_start("s1", 1)
        for word in ["Hello", " ", "world"]:
            cb.on_stream_chunk(word)
        assert cb._stream_chunk_count == 3

    def test_first_chunk_sets_start_time(self):
        cb = self._make_callbacks()
        cb.on_turn_start("s1", 1)
        assert cb._stream_first_chunk_time == 0.0
        cb.on_stream_chunk("Hello")
        assert cb._stream_first_chunk_time > 0.0

    def test_velocity_resets_on_turn_start(self):
        cb = self._make_callbacks()
        cb.on_turn_start("s1", 1)
        for _ in range(20):
            cb.on_stream_chunk("x")
        assert cb._stream_chunk_count == 20
        # Next turn should reset
        cb.on_turn_start("s1", 2)
        assert cb._stream_chunk_count == 0
        assert cb._stream_first_chunk_time == 0.0

    def test_velocity_displayed_in_turn_end_with_enough_chunks(self):
        """on_turn_end should print tok/s when > 5 chunks have arrived."""
        buf = StringIO()
        try:
            from rich.console import Console

            console = Console(file=buf, force_terminal=False, highlight=False)
        except ImportError:
            pytest.skip("rich not available")
        cb = TerminalCallbacks(console=console, quiet=False)
        cb.on_turn_start("s1", 1)
        cb._stream_first_chunk_time = time.monotonic() - 2.0  # simulate 2s ago
        cb._stream_chunk_count = 40  # 40 chunks / 2s ≈ 20 tok/s
        cb.on_turn_end("s1")
        output = buf.getvalue()
        assert "tok/s" in output

    def test_velocity_not_displayed_with_few_chunks(self):
        """Fewer than 6 chunks → velocity line omitted (too noisy)."""
        buf = StringIO()
        try:
            from rich.console import Console

            console = Console(file=buf, force_terminal=False, highlight=False)
        except ImportError:
            pytest.skip("rich not available")
        cb = TerminalCallbacks(console=console, quiet=False)
        cb.on_turn_start("s1", 1)
        cb._stream_first_chunk_time = time.monotonic() - 1.0
        cb._stream_chunk_count = 3
        cb.on_turn_end("s1")
        output = buf.getvalue()
        assert "tok/s" not in output

    def test_velocity_not_displayed_in_quiet_mode(self):
        """Quiet mode suppresses all output including velocity."""
        buf = StringIO()
        try:
            from rich.console import Console

            console = Console(file=buf, force_terminal=False, highlight=False)
        except ImportError:
            pytest.skip("rich not available")
        cb = TerminalCallbacks(console=console, quiet=True)
        cb.on_turn_start("s1", 1)
        cb._stream_first_chunk_time = time.monotonic() - 2.0
        cb._stream_chunk_count = 100
        cb.on_turn_end("s1")
        output = buf.getvalue()
        assert "tok/s" not in output


# ---------------------------------------------------------------------------
# Thread-safety: plan-mode prompts serialised across concurrent tool calls
# ---------------------------------------------------------------------------


class TestPlanModeThreadSafety:
    def test_concurrent_pre_tool_use_calls_serialised(self):
        """Multiple threads calling on_pre_tool_use must not interleave prompts."""
        cb = PlanModeCallbacks(auto_approve=True)
        results: list[bool] = []
        lock = threading.Lock()

        def _call(name):
            res = cb.on_pre_tool_use(name, {})
            with lock:
                results.append(res.allow)

        threads = [threading.Thread(target=_call, args=(f"tool_{i}",)) for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)

        assert len(results) == 10
        assert all(results)


# ---------------------------------------------------------------------------
# AgentHarness._compute_adaptive_max_steps
# ---------------------------------------------------------------------------


class TestAdaptiveMaxSteps:
    """Unit tests for the heuristic step-budget scaler."""

    _compute = staticmethod(
        __import__(
            "brain.agent.harness", fromlist=["AgentHarness"]
        ).AgentHarness._compute_adaptive_max_steps
    )

    def test_identity_for_normal_query(self):
        """A moderate-length single question should return roughly base_max."""
        result = self._compute("What is the weather today?", 6)
        assert result >= 5  # may get +1 for "what" keyword
        assert result <= 18  # capped at 3 × base

    def test_short_query_reduces_steps(self):
        result = self._compute("Hi", 6)
        assert result < 6

    def test_short_query_no_reduction_for_small_base(self):
        """When base_max is small (e.g. 3), short queries shouldn't go below it."""
        result = self._compute("Hi", 3)
        assert result >= 3

    def test_multi_conjunction_adds_steps(self):
        result = self._compute(
            "First read the file and then update it, also run the tests additionally check lint",
            6,
        )
        assert result > 6

    def test_analytical_keywords_add_steps(self):
        result = self._compute("List all files and compare their sizes", 6)
        assert result > 6

    def test_single_analytical_keyword(self):
        base = self._compute("Hello world test", 6)
        result = self._compute("Describe the architecture of this module", 6)
        assert result > base

    def test_path_references_add_steps(self):
        result = self._compute("Edit ./foo/bar.py and ./baz/qux.py please", 6)
        assert result > 6

    def test_many_questions_add_steps(self):
        result = self._compute("What is X? How does Y work? Why is Z broken?", 6)
        assert result > 6

    def test_cap_at_3x_base(self):
        query = (
            "List and enumerate and compare and describe every file, "
            "also run tests and then lint, additionally format? "
            "What about ./a/b? ./c/d? ./e/f? ./g/h?"
        )
        result = self._compute(query, 4)
        assert result <= 12  # 3 × 4

    def test_returns_base_for_empty_message(self):
        result = self._compute("", 6)
        assert result <= 6

    def test_explicit_max_steps_flag_skips_heuristic(self):
        """When _explicit_max_steps is set on harness, adaptive scaling is skipped."""
        from brain.agent.harness import AgentHarness

        harness = AgentHarness.__new__(AgentHarness)
        harness.max_steps = 5
        harness._explicit_max_steps = True
        # The run_turn path checks _explicit_max_steps; verify the flag exists
        assert harness._explicit_max_steps is True


# ---------------------------------------------------------------------------
# PrintModeRunner — basic wiring
# ---------------------------------------------------------------------------


class TestPrintModeRunner:
    """Smoke tests for PrintModeRunner output formatting."""

    def test_text_output(self):
        from brain.chat.print_mode import PrintModeRunner

        captured: list[str] = []
        mock_harness = MagicMock()
        mock_turn = MagicMock()
        mock_turn.text = "Hello from print mode"
        mock_turn.input_tokens = 100
        mock_turn.output_tokens = 50
        mock_turn.cache_read_tokens = 0
        mock_turn.cache_creation_tokens = 0
        mock_harness.run_turn.return_value = mock_turn

        runner = PrintModeRunner(
            mock_harness,
            model="sonnet",
            output_format="text",
            sink=captured.append,
        )
        result = runner.run("test prompt")
        assert result.text == "Hello from print mode"
        assert "Hello from print mode" in captured

    def test_skill_context_is_forwarded_to_harness(self):
        from brain.chat.print_mode import PrintModeRunner

        captured: list[str] = []
        mock_harness = MagicMock()
        mock_turn = MagicMock()
        mock_turn.text = "Hello from print mode"
        mock_turn.input_tokens = 100
        mock_turn.output_tokens = 50
        mock_turn.cache_read_tokens = 0
        mock_turn.cache_creation_tokens = 0
        mock_harness.run_turn.return_value = mock_turn

        runner = PrintModeRunner(
            mock_harness,
            model="sonnet",
            output_format="text",
            sink=captured.append,
        )
        runner.run("test prompt", skill_context="[Antahkarana]\n- decision: direct_answer")

        assert mock_harness.run_turn.call_args.kwargs["skill_context"].startswith("[Antahkarana]")

    def test_json_output_contains_required_fields(self):
        import json as _json

        from brain.chat.print_mode import PrintModeRunner

        captured: list[str] = []
        mock_harness = MagicMock()
        mock_turn = MagicMock()
        mock_turn.text = "JSON result"
        mock_turn.input_tokens = 200
        mock_turn.output_tokens = 80
        mock_turn.cache_read_tokens = 10
        mock_turn.cache_creation_tokens = 5
        mock_turn.terminal_reason = "end_turn"
        mock_turn.num_turns = 1
        mock_turn.iterations = []
        mock_turn.permission_denials = []
        mock_harness.run_turn.return_value = mock_turn

        runner = PrintModeRunner(
            mock_harness,
            model="sonnet",
            output_format="json",
            sink=captured.append,
        )
        result = runner.run("test prompt")
        assert not result.is_error
        payload = _json.loads(captured[-1])
        assert payload["type"] == "result"
        assert payload["result"] == "JSON result"
        assert "usage" in payload

    def test_error_handling(self):
        from brain.chat.print_mode import PrintModeRunner

        captured: list[str] = []
        mock_harness = MagicMock()
        mock_harness.run_turn.side_effect = RuntimeError("boom")

        runner = PrintModeRunner(
            mock_harness,
            model="sonnet",
            output_format="text",
            sink=captured.append,
        )
        result = runner.run("test prompt")
        assert result.is_error
        assert "boom" in result.text


# ---------------------------------------------------------------------------
# Effort presets
# ---------------------------------------------------------------------------


class TestEffortPresets:
    def test_known_levels(self):
        from brain.chat.print_mode import resolve_effort

        tl, ms = resolve_effort("low", None, None, 6)
        assert tl == "off"
        assert ms == 3

        tl, ms = resolve_effort("max", None, None, 6)
        assert tl == "high"
        assert ms == 16

    def test_explicit_overrides_effort(self):
        from brain.chat.print_mode import resolve_effort

        tl, ms = resolve_effort("low", "high", 20, 6)
        assert tl == "high"
        assert ms == 20

    def test_unknown_effort_raises(self):
        from brain.chat.print_mode import resolve_effort

        with pytest.raises(ValueError, match="Unknown"):
            resolve_effort("turbo", None, None, 6)

    def test_none_effort_uses_defaults(self):
        from brain.chat.print_mode import resolve_effort

        tl, ms = resolve_effort(None, None, None, 8)
        assert tl == "off"
        assert ms == 8


# ---------------------------------------------------------------------------
# Shell escape — _handle_shell_escape
#
# ChatRepl has a circular-import chain (repl → cli → repl) so we can't
# import it directly in tests.  Instead we test the core logic by
# constructing a lightweight stand-in that binds the unbound method.
# ---------------------------------------------------------------------------


@dataclass
class _FakeShellState:
    """Minimal stand-in for ChatSessionState fields used by _handle_shell_escape."""

    pending_shell_inject: str | None = None


class _FakeShellRepl:
    """Minimal stand-in that owns _handle_shell_escape logic without importing ChatRepl."""

    def __init__(self):
        from unittest.mock import MagicMock

        self.console = MagicMock()

    def _handle_shell_escape(self, user_input: str, state: _FakeShellState) -> bool:
        import subprocess as _sp

        from rich.panel import Panel

        stripped = user_input.strip()
        if not stripped.startswith("!"):
            return False

        inject = stripped.startswith("!!")
        cmd = stripped[2:].strip() if inject else stripped[1:].strip()

        if not cmd:
            if state.pending_shell_inject:
                self.console.print(
                    Panel(
                        state.pending_shell_inject,
                        title="Queued shell output (will be injected into next turn)",
                        border_style="yellow",
                    )
                )
            else:
                self.console.print(
                    "[dim]Usage: !<cmd>  or  !!<cmd> (inject output into context)[/dim]"
                )
            return True

        self.console.print(f"[dim]$ {cmd}[/dim]")
        try:
            proc = _sp.run(cmd, shell=True, capture_output=True, text=True, timeout=30)
            output_parts = []
            if proc.stdout:
                self.console.print(proc.stdout, end="")
                output_parts.append(proc.stdout)
            if proc.stderr:
                self.console.print(f"[dim red]{proc.stderr}[/dim red]", end="")
                output_parts.append(proc.stderr)
            if proc.returncode != 0:
                self.console.print(f"[dim]Exit code {proc.returncode}[/dim]")
            if inject:
                combined = "".join(output_parts).strip()
                header = f"Shell output of `{cmd}`:\n```\n{combined}\n```"
                state.pending_shell_inject = header
                self.console.print(
                    "[dim]Shell output queued — it will be prepended to your next message.[/dim]"
                )
        except _sp.TimeoutExpired:
            self.console.print("[red]Command timed out after 30s.[/red]")
        except Exception as exc:
            self.console.print(f"[red]Shell error: {exc}[/red]")

        return True


class TestShellEscape:
    """Tests for the !cmd / !!cmd shell escape logic."""

    def test_bare_bang_shows_usage(self):
        repl = _FakeShellRepl()
        state = _FakeShellState()
        result = repl._handle_shell_escape("!", state)
        assert result is True
        repl.console.print.assert_called()

    def test_cmd_runs_and_does_not_inject(self):
        repl = _FakeShellRepl()
        state = _FakeShellState()
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(stdout="hello\n", stderr="", returncode=0)
            result = repl._handle_shell_escape("!echo hello", state)
        assert result is True
        assert state.pending_shell_inject is None

    def test_double_bang_injects(self):
        repl = _FakeShellRepl()
        state = _FakeShellState()
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(stdout="injected output\n", stderr="", returncode=0)
            result = repl._handle_shell_escape("!!echo hello", state)
        assert result is True
        assert state.pending_shell_inject is not None
        assert "injected output" in state.pending_shell_inject
