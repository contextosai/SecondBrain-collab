"""Tests for context warning tracker."""

from __future__ import annotations

from brain.context.compaction import ContextWarningTracker


class TestContextWarningTracker:
    def test_no_warning_below_threshold(self):
        tracker = ContextWarningTracker()
        result = tracker.check(7000, 10000)  # 70%
        assert result is None

    def test_warning_at_80_percent(self):
        tracker = ContextWarningTracker()
        result = tracker.check(8500, 10000)  # 85%
        assert result is not None
        assert result.level == "warning"
        assert result.usage_pct == 85

    def test_critical_at_95_percent(self):
        tracker = ContextWarningTracker()
        result = tracker.check(9600, 10000)  # 96%
        assert result is not None
        assert result.level == "critical"
        assert result.usage_pct == 96

    def test_warning_not_repeated(self):
        tracker = ContextWarningTracker()
        result1 = tracker.check(8500, 10000)
        assert result1 is not None
        # Same level should not re-trigger
        result2 = tracker.check(8700, 10000)
        assert result2 is None

    def test_escalates_from_warning_to_critical(self):
        tracker = ContextWarningTracker()
        result1 = tracker.check(8500, 10000)  # warning at 80%
        assert result1 is not None
        assert result1.level == "warning"
        result2 = tracker.check(9600, 10000)  # critical at 95%
        assert result2 is not None
        assert result2.level == "critical"

    def test_rearms_after_compaction(self):
        tracker = ContextWarningTracker()
        result1 = tracker.check(8500, 10000)  # triggers warning
        assert result1 is not None
        # Simulate compaction dropping tokens
        result2 = tracker.check(4000, 10000)  # dropped to 40%
        assert result2 is None
        # Now crossing 80% again should re-trigger
        result3 = tracker.check(8200, 10000)
        assert result3 is not None

    def test_zero_budget(self):
        tracker = ContextWarningTracker()
        result = tracker.check(5000, 0)
        assert result is None

    def test_reset(self):
        tracker = ContextWarningTracker()
        tracker.check(8500, 10000)  # triggers warning
        tracker.reset()
        result = tracker.check(8500, 10000)  # should trigger again
        assert result is not None

    def test_custom_thresholds(self):
        tracker = ContextWarningTracker(thresholds=(0.50, 0.70))
        result = tracker.check(5500, 10000)  # 55%
        assert result is not None
        assert result.level == "warning"

    def test_warning_message_format(self):
        tracker = ContextWarningTracker()
        result = tracker.check(8500, 10000)
        assert result is not None
        assert "85%" in result.message
        assert "/compact" in result.message
        assert "8,500" in result.message
