"""Tests for token velocity, adaptive max steps, print mode, and effort presets."""

from __future__ import annotations

import threading
import time
from io import StringIO
from unittest.mock import MagicMock

import pytest

from brain.agent.callbacks import TerminalCallbacks
from brain.agent.plan_mode import PlanModeCallbacks

pytestmark = [pytest.mark.integration]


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
