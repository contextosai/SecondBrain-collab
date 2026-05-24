"""Tests for brain.kernel.output_scrubber.StreamingScrubber."""

from __future__ import annotations


from brain.kernel.output_scrubber import ScrubRule, StreamingScrubber


def _scrub(chunks: list[str], rules=None) -> str:
    """Helper: run *chunks* through a fresh scrubber and return concat output."""
    s = StreamingScrubber(rules=rules) if rules is not None else StreamingScrubber()
    parts: list[str] = []
    for c in chunks:
        parts.append(s.feed(c))
    parts.append(s.flush())
    return "".join(parts)


# ---------------------------------------------------------------------------
# Passthrough
# ---------------------------------------------------------------------------


class TestPassthrough:
    def test_no_markup_passes_through_unchanged(self):
        assert _scrub(["Hello, world!"]) == "Hello, world!"

    def test_multiple_chunks_passthrough(self):
        chunks = ["Hello, ", "world", "!"]
        assert _scrub(chunks) == "Hello, world!"

    def test_empty_chunks_are_safe(self):
        chunks = ["", "abc", "", "def", ""]
        assert _scrub(chunks) == "abcdef"

    def test_flush_on_empty_stream(self):
        s = StreamingScrubber()
        assert s.flush() == ""


# ---------------------------------------------------------------------------
# Tool-call spans
# ---------------------------------------------------------------------------


class TestToolCallSpans:
    def test_single_chunk_tool_call_removed(self):
        msg = 'visible <tool_call>{"x":1}</tool_call> rest'
        out = _scrub([msg])
        assert "tool_call" not in out
        assert "visible" in out and "rest" in out

    def test_split_open_token(self):
        # The < and rest of the open tag arrive in separate chunks.
        out = _scrub(["before <", "tool_call>secret</tool_call> after"])
        assert "secret" not in out
        assert out == "before  after"

    def test_split_close_token(self):
        out = _scrub(["before <tool_call>secret</tool", "_call> after"])
        assert "secret" not in out
        assert "tool_call" not in out
        assert "after" in out

    def test_only_open_token_seen_then_flush(self):
        # Open token without a close — flush should emit replacement only.
        s = StreamingScrubber()
        emitted = s.feed("before <tool_call>partial")
        emitted += s.flush()
        assert "partial" not in emitted
        assert "before " in emitted

    def test_multiple_spans_in_one_chunk(self):
        msg = "<tool_call>a</tool_call> mid <tool_call>b</tool_call>"
        out = _scrub([msg])
        assert "a" not in out and "b" not in out
        assert "mid" in out


# ---------------------------------------------------------------------------
# Memory and context tags
# ---------------------------------------------------------------------------


class TestMemoryTags:
    def test_memory_tag_in_single_chunk(self):
        msg = "Hello [[memory:user_prefers_quiet]] there"
        out = _scrub([msg])
        assert "memory" not in out
        assert "user_prefers_quiet" not in out
        assert "Hello" in out and "there" in out

    def test_memory_tag_split_across_chunks(self):
        out = _scrub(["pre [[memo", "ry:secret_id]] post"])
        assert "secret_id" not in out
        assert "pre" in out and "post" in out

    def test_context_tag_removed(self):
        out = _scrub(["[[context:project]]hi"])
        assert "context" not in out
        assert out == "hi"


# ---------------------------------------------------------------------------
# Chat template markers
# ---------------------------------------------------------------------------


class TestChatTemplateMarkers:
    def test_im_start_end_block_removed(self):
        msg = "before <|im_start|>system\nleak<|im_end|> after"
        out = _scrub([msg])
        assert "leak" not in out
        assert "im_start" not in out and "im_end" not in out
        assert "before" in out and "after" in out


# ---------------------------------------------------------------------------
# Custom rules
# ---------------------------------------------------------------------------


class TestCustomRules:
    def test_custom_rule_with_replacement(self):
        rules = (ScrubRule("redact", r"<redact>", r"</redact>", replacement="[REDACTED]"),)
        out = _scrub(["pre <redact>secret</redact> post"], rules=rules)
        assert "secret" not in out
        assert "[REDACTED]" in out
        assert out == "pre [REDACTED] post"

    def test_only_specified_rules_apply(self):
        # Only the custom rule is active — default tool_call markup leaks.
        rules = (ScrubRule("foo", r"<foo>", r"</foo>"),)
        out = _scrub(["<tool_call>x</tool_call> <foo>y</foo>"], rules=rules)
        assert "<tool_call>" in out  # not in the custom ruleset
        assert "y" not in out


# ---------------------------------------------------------------------------
# Edge cases
# ---------------------------------------------------------------------------


class TestEdgeCases:
    def test_partial_open_at_stream_end_is_emitted(self):
        # We saw "<" but the stream ended before any real open token —
        # better to surface the literal char than swallow user content.
        out = _scrub(["hello <"])
        assert "<" in out
        assert "hello" in out

    def test_byte_by_byte_streaming(self):
        # Feed a tool-call span one character at a time.
        msg = "A<tool_call>X</tool_call>B"
        s = StreamingScrubber()
        out = ""
        for ch in msg:
            out += s.feed(ch)
        out += s.flush()
        assert "X" not in out
        assert "A" in out and "B" in out

    def test_back_to_back_spans_no_intervening_text(self):
        msg = "<tool_call>a</tool_call><tool_call>b</tool_call>"
        out = _scrub([msg])
        assert "a" not in out and "b" not in out
        assert out.strip() == ""

    def test_unicode_preserved(self):
        msg = "héllo 🚀 <tool_call>nope</tool_call> wörld"
        out = _scrub([msg])
        assert "🚀" in out and "héllo" in out and "wörld" in out

    def test_long_buffered_content_emitted_eventually(self):
        # Make sure we don't hoard arbitrarily long passthrough text
        # between scans (only the trailing tail should be held).
        s = StreamingScrubber()
        big = "x" * 10_000
        chunk_out = s.feed(big)
        # We must have emitted most of it already (only a small tail held).
        assert len(chunk_out) >= 9_000
        chunk_out += s.flush()
        assert len(chunk_out) == 10_000
