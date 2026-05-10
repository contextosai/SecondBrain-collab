"""Tests for per-model context window awareness."""

from __future__ import annotations

from brain.context.compaction import (
    CompactionConfig,
    ContextCompactor,
    estimate_tokens,
    get_effective_budget,
)


class TestGetEffectiveBudget:
    def test_known_model(self) -> None:
        windows = {"gemini-2.0-flash": 1_000_000}
        assert get_effective_budget("gemini-2.0-flash", windows) == 800_000

    def test_gemini_flash_latest_alias_uses_large_window(self) -> None:
        windows = {"gemini-flash-latest": 1_048_576}
        assert get_effective_budget("gemini-flash-latest", windows) == 838_860

    def test_claude_model(self) -> None:
        windows = {"claude-opus-4-20250514": 200_000}
        assert get_effective_budget("claude-opus-4-20250514", windows) == 160_000

    def test_unknown_model_returns_default(self) -> None:
        assert get_effective_budget("unknown-model", {}) == 8000

    def test_none_model_returns_default(self) -> None:
        assert get_effective_budget(None, {"model": 100_000}) == 8000

    def test_none_windows_returns_default(self) -> None:
        assert get_effective_budget("gemini-2.0-flash", None) == 8000

    def test_prefix_match(self) -> None:
        windows = {"claude-opus-4": 200_000}
        # "claude-opus-4-20250514" should match "claude-opus-4" prefix
        assert get_effective_budget("claude-opus-4-20250514", windows) == 160_000

    def test_80_percent_utilization(self) -> None:
        windows = {"test-model": 100_000}
        assert get_effective_budget("test-model", windows) == 80_000


class TestEstimateTokens:
    def test_basic_estimation(self) -> None:
        text = "Hello world this is a test"
        tokens = estimate_tokens(text)
        assert tokens > 0
        # Should be roughly len/4 if tiktoken not available
        assert tokens <= len(text)

    def test_empty_string(self) -> None:
        assert estimate_tokens("") == 0


class TestContextCompactorModelAware:
    def test_model_budget_overrides_config(self) -> None:
        config = CompactionConfig(max_tokens=8000)
        compactor = ContextCompactor(config=config, model_context_window=100_000)
        assert compactor.effective_max_tokens == 100_000

    def test_no_model_budget_uses_config(self) -> None:
        config = CompactionConfig(max_tokens=8000)
        compactor = ContextCompactor(config=config)
        assert compactor.effective_max_tokens == 8000

    def test_compact_uses_model_budget(self) -> None:
        """With large model budget, compact should not trigger."""
        config = CompactionConfig(max_tokens=100)  # would normally trigger
        compactor = ContextCompactor(config=config, model_context_window=1_000_000)
        messages = [
            {"role": "user", "content": "Hello " * 100},
            {"role": "assistant", "content": "World " * 100},
        ]
        result = compactor.compact(messages)
        # Should NOT compact because model budget is huge
        assert not result.was_compacted

    def test_compact_triggers_with_small_model_budget(self) -> None:
        """With small model budget, compact should trigger."""
        config = CompactionConfig(max_tokens=100_000)  # would not normally trigger
        compactor = ContextCompactor(config=config, model_context_window=10)
        messages = [
            {"role": "system", "content": "System prompt"},
            {"role": "user", "content": "Hello " * 100},
            {"role": "assistant", "content": "World " * 100},
            {"role": "user", "content": "Another " * 100},
            {"role": "assistant", "content": "Reply " * 100},
            {"role": "user", "content": "More " * 100},
            {"role": "assistant", "content": "Final " * 100},
        ]
        result = compactor.compact(messages)
        assert result.was_compacted

    def test_compact_preserves_triggering_user_for_tool_suffix(self) -> None:
        config = CompactionConfig(max_tokens=10, preserve_recent=4)
        compactor = ContextCompactor(config=config)
        messages = [
            {"role": "user", "content": "Earlier context " * 20},
            {"role": "assistant", "content": "Earlier answer " * 20},
            {"role": "user", "content": "Check my calendar for today."},
            {
                "role": "assistant_tool_calls",
                "tool_calls": [{"id": "c1", "name": "calendar_read", "arguments": {}}],
            },
            {"role": "tool", "tool_call_id": "c1", "content": '{"events": []}'},
            {
                "role": "assistant_tool_calls",
                "tool_calls": [
                    {"id": "s1", "name": "local_search", "arguments": {"query": "today"}}
                ],
            },
            {"role": "tool", "tool_call_id": "s1", "content": '{"chunks": []}'},
        ]

        result = compactor.compact(messages, force=True)

        assert result.was_compacted
        preserved_roles = [msg["role"] for msg in result.messages if msg.get("role") != "system"]
        assert preserved_roles == [
            "user",
            "assistant_tool_calls",
            "tool",
            "assistant_tool_calls",
            "tool",
        ]

    def test_safe_preserve_start_index_leaves_plain_suffix_unchanged(self) -> None:
        messages = [
            {"role": "user", "content": "one"},
            {"role": "assistant", "content": "two"},
            {"role": "user", "content": "three"},
            {"role": "assistant", "content": "four"},
        ]

        start = ContextCompactor._safe_preserve_start_index(messages, 2)

        assert start == 2
