"""Context compaction with summarization to manage token budgets."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from brain.prompts import PromptStore as _PromptStore

# Default context budget (tokens) for warning math when no model/windows match.
# Matches ``get_effective_budget`` fallback so harness and compactor stay aligned.
DEFAULT_CONTEXT_WARNING_BUDGET: int = 8000

_COMPACTION_SYSTEM_PROMPT: str = (
    _PromptStore(allow_overrides=False).resolve("context.compaction.summarize").text or ""
)


@dataclass
class CompactionResult:
    """Result of context compaction."""

    messages: list[dict[str, Any]]
    original_count: int
    compacted_count: int
    estimated_tokens_before: int
    estimated_tokens_after: int
    summary: str | None = None

    @property
    def was_compacted(self) -> bool:
        return self.compacted_count < self.original_count

    @property
    def tokens_saved(self) -> int:
        return self.estimated_tokens_before - self.estimated_tokens_after


@dataclass
class CompactionConfig:
    """Configuration for context compaction."""

    max_tokens: int = 8000
    preserve_recent: int = 4  # Always preserve last N messages
    summarize_batch_size: int = 6  # Number of messages to summarize at once
    summary_max_tokens: int = 500


def estimate_tokens(text: str) -> int:
    """Token estimation — uses tiktoken when available, falls back to 4-char heuristic."""
    try:
        import tiktoken

        enc = tiktoken.get_encoding("cl100k_base")
        return len(enc.encode(text))
    except (ImportError, Exception):  # silent-ok: fail-soft, surface via metric/log elsewhere
        return len(text) // 4


def get_effective_budget(model: str | None, context_windows: dict[str, int] | None = None) -> int:
    """Return token budget for the given model at 80% utilization.

    Falls back to 8000 (the default ``CompactionConfig.max_tokens``) when
    the model is unknown.
    """
    if model and context_windows:
        # Try exact match first, then prefix match for versioned model IDs
        window = context_windows.get(model)
        if window is None:
            for known, size in context_windows.items():
                if model.startswith(known) or known.startswith(model):
                    window = size
                    break
        if window is not None:
            return int(window * 0.8)
    return DEFAULT_CONTEXT_WARNING_BUDGET


def estimate_message_tokens(msg: dict[str, Any]) -> int:
    """Estimate tokens in a message."""
    content = msg.get("content", "")
    if isinstance(content, str):
        return estimate_tokens(content) + 4  # role overhead
    elif isinstance(content, list):
        # Handle structured content
        total = 4
        for part in content:
            if isinstance(part, dict):
                total += estimate_tokens(str(part.get("text", "")))
        return total
    return 10


def estimate_messages_tokens(messages: list[dict[str, Any]]) -> int:
    """Estimate total tokens in messages."""
    return sum(estimate_message_tokens(m) for m in messages)


@dataclass
class ContextWarning:
    """Warning emitted when context usage crosses a threshold."""

    level: str  # "warning" or "critical"
    usage_pct: int
    tokens_used: int
    budget: int
    message: str


class ContextWarningTracker:
    """Tracks context usage and emits warnings at configured thresholds.

    Re-arms after compaction (when token count drops below the last warning level).
    """

    def __init__(self, thresholds: tuple[float, ...] = (0.80, 0.95)) -> None:
        self.thresholds = sorted(thresholds)
        self._last_warned_pct: float = 0.0

    def check(self, current_tokens: int, budget: int) -> ContextWarning | None:
        """Check if a warning should be emitted. Returns None if no warning needed."""
        if budget <= 0:
            return None
        pct = current_tokens / budget
        # Re-arm: if tokens dropped below last warning level, reset
        if pct < self._last_warned_pct * 0.9:
            self._last_warned_pct = 0.0

        for threshold in reversed(self.thresholds):
            if pct >= threshold and threshold > self._last_warned_pct:
                self._last_warned_pct = threshold
                pct_int = int(pct * 100)
                level = "critical" if threshold >= 0.95 else "warning"
                return ContextWarning(
                    level=level,
                    usage_pct=pct_int,
                    tokens_used=current_tokens,
                    budget=budget,
                    message=(
                        f"Context {pct_int}% full ({current_tokens:,}/{budget:,} tokens). "
                        "Use /compact to summarize."
                    ),
                )
        return None

    def reset(self) -> None:
        """Reset warning state (e.g., after compaction)."""
        self._last_warned_pct = 0.0


class ContextCompactor:
    """
    Compacts conversation context to fit within token budgets.

    Strategy:
    1. Always preserve system messages
    2. Always preserve the most recent N messages
    3. Summarize older conversation turns
    """

    def __init__(
        self,
        config: CompactionConfig | None = None,
        summarizer: Any = None,
        model_context_window: int | None = None,
    ):
        self.config = config or CompactionConfig()
        self._summarizer = summarizer
        self.model_context_window = model_context_window

    @property
    def effective_max_tokens(self) -> int:
        """Return the active token budget (model-aware or config default)."""
        if self.model_context_window is not None:
            return self.model_context_window
        return self.config.max_tokens

    def compact(
        self,
        messages: list[dict[str, Any]],
        force: bool = False,
    ) -> CompactionResult:
        """
        Compact messages if they exceed the token budget.

        Args:
            messages: List of chat messages
            force: Force compaction even if under budget

        Returns:
            CompactionResult with compacted messages
        """
        original_count = len(messages)
        tokens_before = estimate_messages_tokens(messages)

        # Check if compaction needed
        if not force and tokens_before <= self.effective_max_tokens:
            return CompactionResult(
                messages=messages,
                original_count=original_count,
                compacted_count=original_count,
                estimated_tokens_before=tokens_before,
                estimated_tokens_after=tokens_before,
                summary=None,
            )

        # Separate message types
        system_messages: list[dict[str, Any]] = []
        conversation_messages: list[dict[str, Any]] = []

        for msg in messages:
            role = msg.get("role", "")
            if role == "system":
                system_messages.append(msg)
            else:
                conversation_messages.append(msg)

        # Preserve recent messages
        preserve_count = min(self.config.preserve_recent, len(conversation_messages))
        preserve_start = (
            self._safe_preserve_start_index(
                conversation_messages, len(conversation_messages) - preserve_count
            )
            if preserve_count > 0
            else 0
        )
        recent_messages = conversation_messages[preserve_start:] if preserve_count > 0 else []
        older_messages = conversation_messages[:preserve_start]

        # Summarize older messages
        summary = None
        if older_messages:
            summary = self._summarize_messages(older_messages)

        # Build compacted message list
        compacted: list[dict[str, Any]] = []
        compacted.extend(system_messages)

        if summary:
            compacted.append(
                {
                    "role": "system",
                    "content": f"[Conversation summary: {summary}]",
                }
            )

        compacted.extend(recent_messages)

        tokens_after = estimate_messages_tokens(compacted)

        return CompactionResult(
            messages=compacted,
            original_count=original_count,
            compacted_count=len(compacted),
            estimated_tokens_before=tokens_before,
            estimated_tokens_after=tokens_after,
            summary=summary,
        )

    @staticmethod
    def _safe_preserve_start_index(messages: list[dict[str, Any]], default_start: int) -> int:
        """Choose a preserve boundary that does not split tool-call sequences.

        Raw message slicing can start on ``assistant_tool_calls`` or ``tool``,
        which leaves provider adapters with an invalid suffix like
        ``tool -> assistant_tool_calls`` without the triggering user turn.
        When the recent suffix contains tool-structured messages, back up to the
        nearest preceding user message so the preserved tail remains coherent.
        """
        if not messages:
            return 0

        start = max(0, min(default_start, len(messages) - 1))
        suffix = messages[start:]
        has_tool_sequence = any(
            str(msg.get("role", "")) in {"assistant_tool_calls", "tool"} for msg in suffix
        )
        if not has_tool_sequence:
            return start

        while start > 0 and str(messages[start].get("role", "")) in {
            "assistant_tool_calls",
            "tool",
        }:
            start -= 1

        while start > 0 and str(messages[start].get("role", "")) != "user":
            start -= 1

        return start

    def _summarize_messages(self, messages: list[dict[str, Any]]) -> str:
        """
        Summarize a list of messages.

        Uses an LLM summarizer if available, otherwise falls back to
        a simple extraction approach.
        """
        if self._summarizer:
            return self._summarize_with_llm(messages)
        return self._simple_summarize(messages)

    def _summarize_with_llm(self, messages: list[dict[str, Any]]) -> str:
        """Use LLM to generate summary."""
        conversation_text = self._messages_to_text(messages)
        try:
            result = self._summarizer.generate(
                messages=[
                    {
                        "role": "system",
                        "content": _COMPACTION_SYSTEM_PROMPT,
                        "cache_stable": True,
                    },
                    {"role": "user", "content": conversation_text},
                ],
                tools=[],
            )
            return result.text.strip()
        except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return self._simple_summarize(messages)

    def _simple_summarize(self, messages: list[dict[str, Any]]) -> str:
        """Simple summarization without LLM."""
        topics: list[str] = []
        key_facts: list[str] = []

        for msg in messages:
            content = msg.get("content", "")
            if not isinstance(content, str):
                continue

            # Extract potential topics (capitalized phrases)
            caps = re.findall(r"\b[A-Z][a-z]+(?:\s+[A-Z][a-z]+)*\b", content)
            topics.extend(caps[:3])

            # Extract sentences with "is", "are", "was", "were" (likely facts)
            sentences = re.split(r"[.!?]+", content)
            for sent in sentences:
                if any(
                    word in sent.lower() for word in [" is ", " are ", " was ", " were ", " will "]
                ):
                    clean = sent.strip()
                    if 10 < len(clean) < 200:
                        key_facts.append(clean)

        # Build summary
        parts = []
        if topics:
            unique_topics = list(dict.fromkeys(topics))[:5]
            parts.append(f"Topics discussed: {', '.join(unique_topics)}")
        if key_facts:
            parts.append(f"Key points: {'; '.join(key_facts[:3])}")

        if parts:
            return ". ".join(parts)
        return f"Previous {len(messages)} messages summarized."

    def _messages_to_text(self, messages: list[dict[str, Any]]) -> str:
        """Convert messages to plain text for summarization."""
        lines = []
        for msg in messages:
            role = msg.get("role", "unknown")
            content = msg.get("content", "")
            if isinstance(content, str):
                lines.append(f"{role}: {content}")
        return "\n".join(lines)
