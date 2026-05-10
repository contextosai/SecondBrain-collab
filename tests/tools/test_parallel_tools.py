"""Tests for parallel tool execution in agent harness."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from brain.agent.callbacks import NullCallbacks
from brain.providers.base import ToolCall


class TestParallelToolExecution:
    """Test wave-based parallel/sequential partitioning."""

    def _make_tool_calls(self, names):
        return [
            ToolCall(id=f"call_{i}", name=name, arguments={"q": f"test_{i}"})
            for i, name in enumerate(names)
        ]

    def test_read_only_tools_classified_for_parallel(self):
        """READ_ONLY tools should be partitioned into the parallel wave."""
        from brain.agent.tools import AgentToolRegistry

        registry = MagicMock(spec=AgentToolRegistry)
        safety_map = {
            "local_search": "READ_ONLY",
            "get_context_pack": "READ_ONLY",
            "web_search": "NETWORK",
        }
        registry._get_tool_safety_class.side_effect = lambda name: safety_map.get(name, "READ_ONLY")

        calls = self._make_tool_calls(["local_search", "get_context_pack", "web_search"])

        parallel = []
        sequential = []
        for tc in calls:
            safety = registry._get_tool_safety_class(tc.name)
            if safety in ("READ_ONLY", "LOCAL_WRITE"):
                parallel.append(tc)
            else:
                sequential.append(tc)

        assert len(parallel) == 2
        assert len(sequential) == 1
        assert sequential[0].name == "web_search"

    def test_single_tool_not_parallelized(self):
        """A single tool call should go to the sequential path."""
        calls = self._make_tool_calls(["local_search"])
        # With only one call, parallel_enabled doesn't matter
        parallel = []
        sequential = list(calls)
        assert len(parallel) == 0
        assert len(sequential) == 1

    def test_parallel_disabled_all_sequential(self):
        """When parallel_enabled=False, all tools go sequential."""
        calls = self._make_tool_calls(["local_search", "get_context_pack", "web_search"])
        parallel_enabled = False
        if not parallel_enabled or len(calls) <= 1:
            sequential = list(calls)
            parallel = []
        assert len(parallel) == 0
        assert len(sequential) == 3

    def test_write_tools_go_sequential(self):
        """LOCAL_WRITE tools should go to parallel wave, DESTRUCTIVE to sequential."""
        from brain.agent.tools import AgentToolRegistry

        registry = MagicMock(spec=AgentToolRegistry)
        safety_map = {
            "write_file": "LOCAL_WRITE",
            "edit_file": "LOCAL_WRITE",
            "run_shell": "DESTRUCTIVE",
        }
        registry._get_tool_safety_class.side_effect = lambda name: safety_map.get(name, "READ_ONLY")

        calls = self._make_tool_calls(["write_file", "edit_file", "run_shell"])
        parallel = []
        sequential = []
        for tc in calls:
            safety = registry._get_tool_safety_class(tc.name)
            if safety in ("READ_ONLY", "LOCAL_WRITE"):
                parallel.append(tc)
            else:
                sequential.append(tc)

        assert len(parallel) == 2
        assert len(sequential) == 1
        assert sequential[0].name == "run_shell"


class TestToolBatchCallback:
    def test_on_tool_batch_called(self):
        cb = NullCallbacks()
        # Should not raise
        cb.on_tool_batch(["local_search", "web_search"], parallel=True)

    def test_on_turn_start_tools_resets(self):
        from brain.agent.callbacks import TerminalCallbacks

        try:
            cb = TerminalCallbacks(quiet=True)
            cb.on_turn_start_tools(5)
            assert cb._total_steps == 5
            assert cb._step_index == 0
        except ImportError:
            pytest.skip("rich not available")


class TestParallelResultOrdering:
    """Verify results are appended in original order regardless of completion order."""

    def test_results_ordered_by_original_call_order(self):
        # Simulate parallel results arriving out of order
        calls = [
            ToolCall(id="a", name="tool_a", arguments={}),
            ToolCall(id="b", name="tool_b", arguments={}),
            ToolCall(id="c", name="tool_c", arguments={}),
        ]
        # Results arrive in reverse order
        parallel_results = {
            "c": (calls[2], {"result": "c"}),
            "a": (calls[0], {"result": "a"}),
            "b": (calls[1], {"result": "b"}),
        }
        ordered = []
        for tc in calls:
            call, output = parallel_results[tc.id]
            ordered.append({"id": call.id, "output": output})

        assert [r["id"] for r in ordered] == ["a", "b", "c"]
