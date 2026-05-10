"""Tests for live turn progress in TerminalCallbacks."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from brain.agent.callbacks import NullCallbacks


class TestNullCallbacksNewMethods:
    def test_on_tool_batch(self):
        cb = NullCallbacks()
        cb.on_tool_batch(["a", "b"], parallel=True)

    def test_on_turn_start_tools(self):
        cb = NullCallbacks()
        cb.on_turn_start_tools(5)

    def test_on_context_warning(self):
        cb = NullCallbacks()
        cb.on_context_warning("test warning")

    def test_on_loop_warning(self):
        cb = NullCallbacks()
        cb.on_loop_warning({"status": "warning"})


class TestTerminalCallbacksProgress:
    @pytest.fixture
    def cb(self):
        try:
            from brain.agent.callbacks import TerminalCallbacks

            return TerminalCallbacks(quiet=True)
        except ImportError:
            pytest.skip("rich not available")

    def test_turn_start_tools_resets(self, cb):
        cb.on_turn_start_tools(5)
        assert cb._total_steps == 5
        assert cb._step_index == 0

    def test_tool_call_increments_step(self, cb):
        cb.on_turn_start_tools(3)
        cb.on_tool_call("local_search", {"q": "test"})
        assert cb._step_index == 1
        cb.on_tool_call("web_search", {"q": "test2"})
        assert cb._step_index == 2

    def test_tool_call_records_start_time(self, cb):
        cb.on_turn_start_tools(1)
        cb.on_tool_call("local_search", {})
        assert cb._step_start_time > 0

    def test_tool_result_does_not_crash(self, cb):
        cb.on_turn_start_tools(1)
        cb.on_tool_call("local_search", {})
        cb.on_tool_result("local_search", {"chunks": []})

    def test_tool_result_with_error(self, cb):
        cb.on_turn_start_tools(1)
        cb.on_tool_call("bad_tool", {})
        cb.on_tool_result("bad_tool", {"error": "oops"})

    def test_on_tool_batch_parallel(self, cb):
        cb.on_tool_batch(["a", "b", "c"], parallel=True)

    def test_on_context_warning_warning(self, cb):
        from brain.context.compaction import ContextWarning

        warning = ContextWarning(
            level="warning",
            usage_pct=85,
            tokens_used=8500,
            budget=10000,
            message="Context 85% full",
        )
        cb.on_context_warning(warning)

    def test_on_context_warning_critical(self, cb):
        from brain.context.compaction import ContextWarning

        warning = ContextWarning(
            level="critical",
            usage_pct=97,
            tokens_used=9700,
            budget=10000,
            message="Context 97% full",
        )
        cb.on_context_warning(warning)


class TestCompositeCallbacksNewMethods:
    def test_on_tool_batch_forwarded(self):
        from brain.agent.callbacks import CompositeCallbacks

        cb1 = MagicMock()
        cb2 = MagicMock()
        composite = CompositeCallbacks([cb1, cb2])
        composite.on_tool_batch(["a", "b"], parallel=True)
        cb1.on_tool_batch.assert_called_once_with(["a", "b"], True)
        cb2.on_tool_batch.assert_called_once_with(["a", "b"], True)

    def test_on_turn_start_tools_forwarded(self):
        from brain.agent.callbacks import CompositeCallbacks

        cb1 = MagicMock()
        composite = CompositeCallbacks([cb1])
        composite.on_turn_start_tools(3)
        cb1.on_turn_start_tools.assert_called_once_with(3)

    def test_on_context_warning_forwarded(self):
        from brain.agent.callbacks import CompositeCallbacks

        cb1 = MagicMock()
        composite = CompositeCallbacks([cb1])
        composite.on_context_warning("warn")
        cb1.on_context_warning.assert_called_once_with("warn")

    def test_on_loop_warning_forwarded(self):
        from brain.agent.callbacks import CompositeCallbacks

        cb1 = MagicMock()
        composite = CompositeCallbacks([cb1])
        payload = {"status": "blocked"}
        composite.on_loop_warning(payload)
        cb1.on_loop_warning.assert_called_once_with(payload)
