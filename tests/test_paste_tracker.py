"""Tests for the paste-detection feature in sb chat REPL."""

from __future__ import annotations

from brain.chat.io import PasteTracker, PastedBlock


# ---------------------------------------------------------------------------
# PasteTracker unit tests
# ---------------------------------------------------------------------------


class TestPasteTrackerDetect:
    def test_short_input_not_detected(self):
        tracker = PasteTracker()
        result = tracker.detect("hello world")
        assert result is None

    def test_multiline_below_threshold_not_detected(self):
        tracker = PasteTracker(threshold=4)
        text = "line1\nline2\nline3\nline4"
        assert tracker.detect(text) is None

    def test_multiline_above_threshold_detected(self):
        tracker = PasteTracker(threshold=4)
        text = "line1\nline2\nline3\nline4\nline5"
        block = tracker.detect(text)
        assert block is not None
        assert isinstance(block, PastedBlock)
        assert block.number == 1
        assert block.line_count == 5
        assert block.text == text
        assert block.preview == "line1"

    def test_increments_counter(self):
        tracker = PasteTracker(threshold=2)
        tracker.detect("a\nb\nc")
        block2 = tracker.detect("x\ny\nz")
        assert block2 is not None
        assert block2.number == 2

    def test_preview_truncates_long_first_line(self):
        tracker = PasteTracker(threshold=2)
        long_first = "A" * 200
        text = long_first + "\nsecond\nthird"
        block = tracker.detect(text)
        assert block is not None
        assert len(block.preview) <= 121  # 120 + ellipsis char
        assert block.preview.endswith("…")

    def test_preview_no_ellipsis_for_short_first_line(self):
        tracker = PasteTracker(threshold=2)
        block = tracker.detect("short\nline2\nline3")
        assert block is not None
        assert not block.preview.endswith("…")
        assert block.preview == "short"


class TestPasteTrackerGet:
    def test_get_existing(self):
        tracker = PasteTracker(threshold=2)
        tracker.detect("a\nb\nc")
        block = tracker.get(1)
        assert block is not None
        assert block.number == 1

    def test_get_nonexistent(self):
        tracker = PasteTracker()
        assert tracker.get(99) is None

    def test_get_multiple(self):
        tracker = PasteTracker(threshold=1)
        tracker.detect("a\nb")
        tracker.detect("c\nd")
        tracker.detect("e\nf")
        assert tracker.get(1) is not None
        assert tracker.get(2) is not None
        assert tracker.get(3) is not None
        assert tracker.get(4) is None


class TestPasteTrackerSummary:
    def test_summary_line_format(self):
        tracker = PasteTracker(threshold=2)
        block = tracker.detect("first line\nsecond\nthird\nfourth")
        assert block is not None
        summary = tracker.summary_line(block)
        assert "pasted #1" in summary
        assert "<4 lines>" in summary
        assert "first line" in summary

    def test_placeholder_format(self):
        tracker = PasteTracker(threshold=2)
        block = tracker.detect("first line\nsecond\nthird")
        assert block is not None
        assert tracker.placeholder(block) == "[[sb-paste:1 lines=3]]"


class TestPasteTrackerEdgeCases:
    def test_empty_string(self):
        tracker = PasteTracker()
        assert tracker.detect("") is None

    def test_only_newlines(self):
        tracker = PasteTracker(threshold=2)
        result = tracker.detect("\n\n\n\n\n")
        # 5 lines (splitlines on trailing newlines) — above threshold
        assert result is not None
        assert result.line_count == 5

    def test_custom_threshold(self):
        tracker = PasteTracker(threshold=10)
        lines = "\n".join(f"line{i}" for i in range(10))
        assert tracker.detect(lines) is None
        lines = "\n".join(f"line{i}" for i in range(11))
        assert tracker.detect(lines) is not None

    def test_stores_full_text(self):
        tracker = PasteTracker(threshold=2)
        original = "def foo():\n    return 42\n\n# comment"
        block = tracker.detect(original)
        assert block is not None
        assert block.text == original


class TestPasteTrackerPlaceholders:
    def test_small_paste_stays_inline(self):
        tracker = PasteTracker(threshold=4)
        text = "one\ntwo"
        assert tracker.collapse_for_buffer(text) == text

    def test_large_paste_collapses_to_placeholder(self):
        tracker = PasteTracker(threshold=2)
        text = "line1\nline2\nline3"
        assert tracker.collapse_for_buffer(text) == "[[sb-paste:1 lines=3]]"

    def test_expand_placeholders_restores_original_text(self):
        tracker = PasteTracker(threshold=2)
        original = "def foo():\n    return 42\n\n# comment"
        placeholder = tracker.collapse_for_buffer(original)
        assert (
            tracker.expand_placeholders(f"Review this:\n{placeholder}")
            == f"Review this:\n{original}"
        )

    def test_expand_unknown_placeholder_leaves_marker(self):
        tracker = PasteTracker()
        marker = "[[sb-paste:99 lines=42]]"
        assert tracker.expand_placeholders(marker) == marker

    def test_expand_placeholders_preserves_surrounding_whitespace(self):
        tracker = PasteTracker(threshold=2)
        original = "\n\n  section:\n    value: 1\n"
        placeholder = tracker.collapse_for_buffer(original)
        wrapped = f"  before\n{placeholder}\n  after  \n"
        assert tracker.expand_placeholders(wrapped) == f"  before\n{original}\n  after  \n"


# ---------------------------------------------------------------------------
# PasteCommand integration (minimal, no actual REPL)
# ---------------------------------------------------------------------------


class TestPasteCommand:
    def test_import(self):
        from brain.chat.commands.core import PasteCommand

        cmd = PasteCommand(ctx=None)
        assert cmd.name == "paste"
        assert "pastes" in cmd.aliases
