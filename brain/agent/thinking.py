"""Thinking levels and reflection for enhanced reasoning."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any


class ThinkLevel(Enum):
    """
    Thinking intensity levels for agent reasoning.

    Each level represents different depth of reasoning:
    - OFF: No explicit thinking, fastest responses
    - LOW: Brief consideration (~500 tokens budget)
    - MEDIUM: Moderate reasoning (~2000 tokens budget)
    - HIGH: Deep analysis (~5000 tokens budget)
    """

    OFF = "off"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"

    @property
    def token_budget(self) -> int:
        """Suggested token budget for thinking at this level."""
        budgets = {
            ThinkLevel.OFF: 0,
            ThinkLevel.LOW: 500,
            ThinkLevel.MEDIUM: 2000,
            ThinkLevel.HIGH: 5000,
        }
        return budgets[self]

    @property
    def prompt_prefix(self) -> str:
        """System prompt addition for this thinking level."""
        prefixes = {
            ThinkLevel.OFF: "",
            ThinkLevel.LOW: "Think briefly before responding. Consider the key aspects.",
            ThinkLevel.MEDIUM: "Wrap your reasoning in <think>...</think> before your answer.",
            ThinkLevel.HIGH: (
                "Think deeply. Wrap all reasoning in <think>...</think>. Be thorough before answering."  # noqa: E501
            ),
        }
        return prefixes[self]

    @classmethod
    def from_string(cls, value: str) -> "ThinkLevel":
        """Parse a string into a ThinkLevel."""
        try:
            return cls(value.lower())
        except ValueError:
            return cls.OFF


@dataclass
class ThinkingConfig:
    """Configuration for thinking behavior."""

    level: ThinkLevel = ThinkLevel.OFF
    reflect_every: int = 0  # 0 = never, N = reflect every N turns
    reflect_on_tool_error: bool = True
    reflect_on_uncertainty: bool = True


def build_thinking_prompt(
    base_prompt: str,
    think_level: ThinkLevel,
    turn_number: int = 0,
    context_summary: str | None = None,
) -> str:
    """
    Build a system prompt enhanced with thinking instructions.

    Args:
        base_prompt: The base system prompt
        think_level: Desired thinking intensity
        turn_number: Current turn number in conversation
        context_summary: Optional summary of conversation context

    Returns:
        Enhanced system prompt
    """
    parts = [base_prompt]

    if think_level != ThinkLevel.OFF:
        parts.append("")
        parts.append("## Thinking Instructions")
        parts.append(think_level.prompt_prefix)

    if context_summary:
        parts.append("")
        parts.append("## Context Summary")
        parts.append(context_summary)

    return "\n".join(parts)


def build_reflection_prompt(
    messages: list[dict[str, Any]],
    tool_results: list[dict[str, Any]] | None = None,
    error: str | None = None,
) -> str:
    """
    Build a prompt for reflection on recent actions.

    Args:
        messages: Recent conversation messages
        tool_results: Results from recent tool calls
        error: Optional error that triggered reflection

    Returns:
        Reflection prompt
    """
    parts = [
        "Reflect on the recent conversation and actions.",
        "",
        "Consider:",
        "1. What has been accomplished so far?",
        "2. Are we on track to answer the user's question?",
        "3. What information might still be missing?",
        "4. Should we adjust our approach?",
        "",
    ]

    if error:
        parts.append(f"Note: An error occurred: {error}")
        parts.append("Consider how to recover or work around this issue.")
        parts.append("")

    if tool_results:
        parts.append("Recent tool results to consider:")
        for result in tool_results[-3:]:  # Last 3 results
            tool_name = result.get("tool_name", "unknown")
            status = result.get("status", "unknown")
            parts.append(f"- {tool_name}: {status}")
        parts.append("")

    parts.append("Provide a brief reflection (2-3 sentences) on next steps.")

    return "\n".join(parts)


@dataclass
class ReflectionResult:
    """Result of a reflection step."""

    reflection: str
    should_continue: bool = True
    suggested_action: str | None = None
    confidence: float = 0.7  # 0.0 to 1.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "reflection": self.reflection,
            "should_continue": self.should_continue,
            "suggested_action": self.suggested_action,
            "confidence": self.confidence,
        }


class ThinkingManager:
    """
    Manages thinking and reflection for agent sessions.

    Tracks conversation state and determines when to trigger
    reflection steps.
    """

    def __init__(self, config: ThinkingConfig | None = None):
        self.config = config or ThinkingConfig()
        self._turn_count = 0
        self._tool_errors: list[str] = []
        self._last_reflection: ReflectionResult | None = None

    def reset(self) -> None:
        """Reset state for a new conversation."""
        self._turn_count = 0
        self._tool_errors = []
        self._last_reflection = None

    def on_turn_start(self) -> None:
        """Called at the start of each turn."""
        self._turn_count += 1

    def on_tool_error(self, error: str) -> None:
        """Record a tool execution error."""
        self._tool_errors.append(error)

    def should_reflect(self) -> bool:
        """Check if we should trigger a reflection step."""
        if self.config.level == ThinkLevel.OFF:
            return False

        # Reflect on tool errors
        if self.config.reflect_on_tool_error and self._tool_errors:
            return True

        # Periodic reflection
        if self.config.reflect_every > 0:
            if self._turn_count % self.config.reflect_every == 0:
                return True

        return False

    def get_thinking_prompt(self, base_prompt: str, context_summary: str | None = None) -> str:
        """Get the enhanced system prompt with thinking instructions."""
        return build_thinking_prompt(
            base_prompt=base_prompt,
            think_level=self.config.level,
            turn_number=self._turn_count,
            context_summary=context_summary,
        )

    def get_reflection_prompt(
        self,
        messages: list[dict[str, Any]],
        tool_results: list[dict[str, Any]] | None = None,
    ) -> str:
        """Get a reflection prompt based on current state."""
        error = self._tool_errors[-1] if self._tool_errors else None
        return build_reflection_prompt(
            messages=messages,
            tool_results=tool_results,
            error=error,
        )

    def record_reflection(self, result: ReflectionResult) -> None:
        """Record a reflection result."""
        self._last_reflection = result
        self._tool_errors = []  # Clear errors after reflection

    @property
    def last_reflection(self) -> ReflectionResult | None:
        """Get the last reflection result."""
        return self._last_reflection

    @property
    def turn_count(self) -> int:
        """Get current turn count."""
        return self._turn_count
