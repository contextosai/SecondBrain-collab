"""Tests for brain.chat.cost_tracker."""

from __future__ import annotations

from brain.chat.cost_tracker import (
    CostSummary,
    SessionCostTracker,
    _estimate_cost,
)


class TestEstimateCost:
    def test_known_model_sonnet(self):
        cost = _estimate_cost(1000, 1000, "claude-sonnet-4-6")
        expected = (1000 / 1000) * 0.003 + (1000 / 1000) * 0.015
        assert abs(cost - expected) < 1e-6

    def test_known_model_opus(self):
        cost = _estimate_cost(1000, 500, "claude-opus-4-6")
        expected = (1000 / 1000) * 0.015 + (500 / 1000) * 0.075
        assert abs(cost - expected) < 1e-6

    def test_known_model_gemini(self):
        cost = _estimate_cost(2000, 1000, "gemini-2.0-flash")
        in_cost, out_cost = 0.0001, 0.0004
        expected = (2000 / 1000) * in_cost + (1000 / 1000) * out_cost
        assert abs(cost - expected) < 1e-6

    def test_unknown_model_is_unknown_cost(self):
        cost = _estimate_cost(1000, 1000, "unknown-model-xyz")
        assert cost == 0.0

    def test_zero_tokens(self):
        assert _estimate_cost(0, 0, "claude-sonnet") == 0.0

    def test_local_model_free(self):
        assert _estimate_cost(5000, 5000, "local-echo") == 0.0


class TestSessionCostTracker:
    def test_initial_state(self):
        tracker = SessionCostTracker()
        assert tracker.input_tokens == 0
        assert tracker.output_tokens == 0
        assert tracker.turns == 0
        assert tracker.total_cost_usd == 0.0

    def test_record_turn(self):
        tracker = SessionCostTracker()
        delta = tracker.record_turn(500, 200, "claude-sonnet")
        assert tracker.input_tokens == 500
        assert tracker.output_tokens == 200
        assert tracker.turns == 1
        assert delta > 0
        assert abs(tracker.total_cost_usd - delta) < 1e-9

    def test_multiple_turns_accumulate(self):
        tracker = SessionCostTracker()
        tracker.record_turn(1000, 500, "claude-sonnet")
        tracker.record_turn(2000, 1000, "claude-sonnet")
        assert tracker.input_tokens == 3000
        assert tracker.output_tokens == 1500
        assert tracker.turns == 2

    def test_record_turn_tracks_cache_tokens_and_explicit_cost(self):
        tracker = SessionCostTracker()
        delta = tracker.record_turn(
            1000,
            500,
            "claude-sonnet-4-6",
            cache_read_tokens=200,
            cache_creation_tokens=100,
            cost_usd=0.123,
        )
        assert delta == 0.123
        assert tracker.cache_read_tokens == 200
        assert tracker.cache_creation_tokens == 100
        assert tracker.total_cost_usd == 0.123

    def test_record_tool_call(self):
        tracker = SessionCostTracker()
        tracker.record_tool_call()
        tracker.record_tool_call()
        assert tracker.tool_calls == 2

    def test_summary(self):
        tracker = SessionCostTracker()
        tracker.record_turn(1000, 500, "claude-sonnet")
        s = tracker.summary()
        assert isinstance(s, CostSummary)
        assert s.total_input_tokens == 1000
        assert s.total_output_tokens == 500
        assert s.turns == 1
        assert s.total_cost_usd > 0
        assert s.elapsed_s >= 0

    def test_format_oneline_empty(self):
        tracker = SessionCostTracker()
        assert tracker.format_oneline() == "0 tokens"

    def test_format_oneline_with_data(self):
        tracker = SessionCostTracker()
        tracker.record_turn(1000, 500, "claude-sonnet")
        line = tracker.format_oneline()
        assert "1,500 tokens" in line
        assert "$" in line

    def test_format_summary(self):
        tracker = SessionCostTracker()
        tracker.record_turn(1000, 500, "claude-sonnet")
        tracker.record_tool_call()
        summary = tracker.format_summary()
        assert "Session Cost Summary" in summary
        assert "Input tokens" in summary
        assert "Output tokens" in summary
        assert "Cache read" in summary
        assert "Tool calls" in summary
        assert "claude-sonnet" in summary
