"""LLM provider abstractions for chat agent execution."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterator


@dataclass
class ToolCall:
    """Structured function/tool call emitted by a provider."""

    id: str
    name: str
    arguments: dict[str, Any]
    thought_signature: str | None = None


@dataclass
class ProviderResult:
    """Single model generation step result."""

    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0  # tokens served from the prompt cache (cheaper)
    cache_creation_tokens: int = 0  # tokens written into the prompt cache this call
    thinking_text: str = ""  # interleaved thinking content (if provider supports it)
    degraded: bool = False
    degradation_reason: str | None = None
    provider_failures: list[dict[str, str]] = field(default_factory=list)
    partial: bool = False
    # Which provider actually produced this response (empty = primary / unknown).
    # Set by ProviderChain when a fallback was used so callers can surface it.
    responding_provider: str = ""
    # Estimated cost in USD for this generation call. Populated by each provider
    # using brain.providers.cost.estimate_cost_usd(). Zero for unknown models.
    cost_usd: float = 0.0
    # False when a bridge/provider did not expose authoritative usage.
    usage_available: bool = True


@dataclass
class StreamEvent:
    """A single event from a streaming LLM response.

    Event types:
      text_delta       — incremental text output; `text` contains the fragment
      tool_call_start  — a fully-assembled tool call; `tool_call` is populated
      done             — stream is complete; `input_tokens`/`output_tokens` carry
                         usage counts when the provider reports them
    """

    type: str
    text: str = ""
    tool_call: ToolCall | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    degraded: bool = False
    degradation_reason: str | None = None
    provider_failures: list[dict[str, str]] = field(default_factory=list)
    partial: bool = False
    # Which provider produced this stream (empty = primary / unknown).
    responding_provider: str = ""
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    cost_usd: float = 0.0
    usage_available: bool = True


class LLMProvider:
    """Provider interface used by the agent harness."""

    @property
    def name(self) -> str:
        """Return a unique identifier for this provider instance."""
        return self.__class__.__name__

    def generate(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
        stream: bool = False,
        timeout_s: int = 60,
        response_schema: dict[str, Any] | None = None,
        thinking_budget_tokens: int = 0,
        **kwargs: Any,
    ) -> ProviderResult:
        """Generate a response.

        Args:
            messages: Conversation history.
            tools: Tool schemas available to the model.
            tool_choice: Tool selection mode ("auto", "none", "required", "tool:<name>").
            stream: Deprecated — use generate_stream() instead.
            timeout_s: Request timeout in seconds.
            response_schema: Optional JSON Schema; when provided, the provider
                             SHOULD constrain its response to match this schema.
                             Providers that don't natively support structured output
                             will ignore this (use StructuredOutputEngine as wrapper).
            thinking_budget_tokens: Extended thinking budget (0 = disabled).
            **kwargs: Provider-specific extras passed through verbatim.
        """
        raise NotImplementedError

    def generate_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
        timeout_s: int = 60,
        **kwargs: Any,
    ) -> Iterator[StreamEvent]:
        """Stream generation events. Default fallback calls generate() and yields events.

        ``**kwargs`` carries per-call provider-specific knobs (max_tokens,
        temperature, etc.). The default fallback forwards them to
        :meth:`generate` so subclasses that override only ``generate``
        still receive them on streaming runs.
        """
        result = self.generate(
            messages=messages,
            tools=tools,
            tool_choice=tool_choice,
            stream=False,
            timeout_s=timeout_s,
            **kwargs,
        )
        if result.text:
            yield StreamEvent(type="text_delta", text=result.text)
        for tc in result.tool_calls:
            yield StreamEvent(type="tool_call_start", tool_call=tc)
        yield StreamEvent(
            type="done",
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            cache_read_tokens=result.cache_read_tokens,
            cache_creation_tokens=result.cache_creation_tokens,
            cost_usd=result.cost_usd,
            usage_available=result.usage_available,
            degraded=result.degraded,
            degradation_reason=result.degradation_reason,
            provider_failures=result.provider_failures,
            partial=result.partial,
            responding_provider=result.responding_provider,
        )
