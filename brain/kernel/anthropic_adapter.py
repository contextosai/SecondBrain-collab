"""Bridge the existing :mod:`brain.providers.anthropic_messages` provider into
the kernel :class:`~brain.kernel.runner.Runner`.

The kernel runner is provider-agnostic; it takes a :class:`ModelCallFn`
that maps ``(ctx, agent, items) → ModelReply``. The existing
:class:`AnthropicMessagesProvider` takes a list of dict messages and a
tool schema and returns a :class:`ProviderResult`. This adapter is the
translation glue between the two — and the place where Anthropic-specific
concerns (prompt-caching breakpoints, ``cache_stable`` system blocks,
thinking budget threading) get wired through cleanly.

Three entry points:

* :func:`make_model_call_fn(provider, *, tool_choice="auto", timeout_s=60,
  thinking_budget_tokens=0, system_cache_stable=True)` — returns a
  non-streaming :class:`ModelCallFn` you pass to ``Runner.run``.
* :func:`make_streaming_model_call_fn(provider, *, on_delta=None, ...)` —
  returns a :class:`ModelCallFn` that consumes ``provider.generate_stream``
  and forwards each text delta to ``on_delta`` (useful for
  ``Runner.run_streamed`` so token deltas reach the UI). It still
  returns a fully-assembled :class:`ModelReply` for the runner.
* :func:`items_to_provider_messages(items, system_prompt=None,
  cache_stable=True)` — exposed for callers that want to invoke the
  provider directly without the full Runner.

The adapter does not duplicate the message_serializer helpers
(``items_to_anthropic_messages`` produces the *raw* Anthropic block
shape) because the existing provider has its own
``_to_anthropic_messages`` translator that adds caching breakpoints —
re-creating those here would diverge from the rest of SecondBrain.
Instead the adapter speaks the provider's internal "OpenAI-ish" message
format (system/user/assistant/assistant_tool_calls/tool) and lets the
provider handle the Anthropic block translation.

Example::

    from brain.providers.anthropic_messages import AnthropicMessagesProvider
    from brain.kernel.anthropic_adapter import make_model_call_fn
    from brain.kernel.runner import Runner
    from brain.kernel.agent_definition import AgentDefinition

    provider = AnthropicMessagesProvider()  # picks up ANTHROPIC_API_KEY
    model_call_fn = make_model_call_fn(provider)
    agent = AgentDefinition(name="echo", instructions="You echo the user.")
    result = await Runner.run(agent, "say hi", model_call_fn=model_call_fn)
    print(result.final_output)
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from typing import Any

from brain.kernel.agent_definition import AgentDefinition
from brain.kernel.items import (
    MessageItem,
    RunItem,
    ToolCallItem,
    ToolOutputItem,
    UserMessageItem,
)
from brain.kernel.run_context import RunContext
from brain.kernel.runner import ModelCallFn, ModelReply, ModelToolCall
from brain.kernel.tool import FunctionTool
from brain.kernel.usage import Usage

__all__ = [
    "function_tools_to_provider_schema",
    "items_to_provider_messages",
    "make_model_call_fn",
    "make_streaming_model_call_fn",
    "provider_result_to_model_reply",
]


# ---------------------------------------------------------------------------
# Converters
# ---------------------------------------------------------------------------


def items_to_provider_messages(
    items: list[RunItem],
    *,
    system_prompt: str | None = None,
    system_cache_stable: bool = True,
) -> list[dict[str, Any]]:
    """Convert a kernel transcript into the existing provider's message shape.

    The provider's ``_to_anthropic_messages`` understands these roles:

    * ``system`` — plus optional ``cache_stable: bool`` to mark the static
      prefix that should carry the cache breakpoint
    * ``user`` — ``content: str``
    * ``assistant`` — ``content: str``
    * ``assistant_tool_calls`` — ``tool_calls: [{id, name, arguments}]``
    * ``tool`` — ``tool_call_id: str, content: str``

    System :class:`MessageItem` entries already in the transcript pass
    through unchanged. When ``system_prompt`` is supplied it is prepended
    as an additional stable system block — handy for static instructions
    resolved at runtime (e.g. via :meth:`AgentDefinition.resolve_instructions`).
    Pass ``system_cache_stable=False`` only when the prompt content varies
    per turn (date, session id, dynamic context) so the provider does not
    pin a cache breakpoint on volatile content.
    """
    messages: list[dict[str, Any]] = []

    if system_prompt:
        messages.append(
            {
                "role": "system",
                "content": system_prompt,
                "cache_stable": bool(system_cache_stable),
            }
        )

    pending_tool_calls: list[dict[str, Any]] = []

    def _flush_tool_calls() -> None:
        nonlocal pending_tool_calls
        if pending_tool_calls:
            messages.append(
                {"role": "assistant_tool_calls", "tool_calls": list(pending_tool_calls)}
            )
            pending_tool_calls = []

    for item in items:
        if isinstance(item, MessageItem) and item.role == "system":
            _flush_tool_calls()
            messages.append({"role": "system", "content": item.content})
            continue

        if isinstance(item, UserMessageItem):
            _flush_tool_calls()
            messages.append({"role": "user", "content": item.content})
            continue

        if isinstance(item, MessageItem):
            _flush_tool_calls()
            messages.append({"role": "assistant", "content": item.content})
            continue

        if isinstance(item, ToolCallItem):
            pending_tool_calls.append(
                {
                    "id": item.call_id or "",
                    "name": item.tool_name,
                    "arguments": dict(item.arguments),
                }
            )
            continue

        if isinstance(item, ToolOutputItem):
            _flush_tool_calls()
            content = item.error if not item.success else item.output
            if not isinstance(content, str):
                # Provider expects a string body for tool_result.
                import json

                try:
                    content = json.dumps(content, ensure_ascii=False, default=str)
                except TypeError:  # silent-ok: fail-soft, surface via metric/log elsewhere
                    content = str(content)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": item.call_id or "",
                    "content": content,
                }
            )
            continue

        # HandoffItem, ReasoningItem, GuardrailItem are bookkeeping — skip.

    _flush_tool_calls()
    return messages


def function_tools_to_provider_schema(tools: list[FunctionTool]) -> list[dict[str, Any]]:
    """Convert :class:`FunctionTool` instances into the provider tool schema.

    The existing provider expects each tool as
    ``{"type": "function", "name", "description", "parameters"}``. The
    schema field is the strict JSON schema already produced by the
    :func:`brain.kernel.function_schema.function_schema` pipeline.
    """
    out: list[dict[str, Any]] = []
    for tool in tools:
        entry: dict[str, Any] = {
            "type": "function",
            "name": tool.name,
            "description": tool.description or "",
            "parameters": tool.params_json_schema,
        }
        # Opt-in Anthropic constrained decoding. Only emit the flag when set,
        # so non-strict tools keep the exact prior wire shape.
        if getattr(tool, "strict_tool_use", False):
            entry["strict"] = True
        out.append(entry)
    return out


def provider_result_to_model_reply(result: Any) -> ModelReply:
    """Translate a :class:`ProviderResult` into a kernel :class:`ModelReply`.

    Accepts the duck-typed shape (``text``, ``tool_calls``, ``input_tokens``,
    ``output_tokens``, ``cache_read_tokens``) so tests can pass mocks
    without importing the real provider.
    """
    tool_calls: list[ModelToolCall] = []
    for tc in getattr(result, "tool_calls", []) or []:
        tool_calls.append(
            ModelToolCall(
                name=getattr(tc, "name", ""),
                arguments=dict(getattr(tc, "arguments", {}) or {}),
                call_id=getattr(tc, "id", None),
            )
        )

    usage = Usage.from_call(
        input_tokens=int(getattr(result, "input_tokens", 0) or 0),
        output_tokens=int(getattr(result, "output_tokens", 0) or 0),
        cached_input_tokens=int(getattr(result, "cache_read_tokens", 0) or 0),
    )

    text = getattr(result, "text", "") or ""
    refusal = getattr(result, "refusal", None)
    if tool_calls:
        finish_reason = "tool_calls"
    elif getattr(result, "partial", False):
        finish_reason = "length"
    else:
        finish_reason = "stop"

    return ModelReply(
        content=text,
        tool_calls=tool_calls,
        usage=usage,
        finish_reason=finish_reason,
        refusal=refusal,
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _collect_function_tools(agent: AgentDefinition) -> list[FunctionTool]:
    return [t for t in agent.tools if isinstance(t, FunctionTool)]


async def _resolve_system_prompt(agent: AgentDefinition, ctx: RunContext) -> str | None:
    """Pull the system prompt from the agent definition (handles async callable)."""
    text = await agent.resolve_instructions(ctx)
    if not text:
        return None
    return text


async def _handoff_tools_schema(agent: AgentDefinition, ctx: RunContext) -> list[dict[str, Any]]:
    """Synthesise tool entries for each enabled :class:`Handoff` on *agent*.

    The kernel runner dispatches handoffs by `tool_name` (e.g.
    ``transfer_to_refunds``), but until slice 20 the adapter only sent
    `FunctionTool`s to the provider — real LLMs never saw the handoff
    tools and could not invoke them. This builds a provider-style
    function tool entry per handoff so a real model can pick it.

    ``Handoff.is_enabled`` is awaited per call so dynamic gates work;
    disabled handoffs are simply omitted from the schema (no model
    visibility = no chance of invocation).
    """
    out: list[dict[str, Any]] = []
    for h in agent.handoffs:
        try:
            if not await h.resolve_is_enabled(ctx, agent.name):
                continue
        except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
            # Defensive: never let a flaky predicate hide the handoff.
            pass
        out.append(
            {
                "type": "function",
                "name": h.tool_name,
                "description": h.description or "",
                "parameters": h.input_json_schema
                or {"type": "object", "properties": {}, "additionalProperties": False},
            }
        )
    return out


# ---------------------------------------------------------------------------
# Non-streaming
# ---------------------------------------------------------------------------


def make_model_call_fn(
    provider: Any,
    *,
    tool_choice: str = "auto",
    timeout_s: int = 60,
    thinking_budget_tokens: int = 0,
    system_cache_stable: bool = True,
    response_schema: dict[str, Any] | None = None,
    default_max_output_tokens: int | None = None,
) -> ModelCallFn:
    """Return a :class:`ModelCallFn` backed by *provider*.

    The provider is called via its blocking ``generate()`` method on a
    worker thread (so the kernel's event loop stays responsive). The
    returned callable accepts ``(ctx, agent, items)`` and returns a
    :class:`ModelReply`.

    ``default_max_output_tokens`` is the cap applied when neither
    :class:`AgentDefinition.model_settings` nor a per-call kwarg
    specifies ``max_tokens``. Typically sourced from the provider
    catalog (:func:`~brain.kernel.providers.build_model_call_fn` sets
    it from :class:`ModelInfo.max_output_tokens`) so models with a
    bigger output ceiling aren't artificially clipped to a generic
    default. Pass ``None`` to defer entirely to the underlying
    provider's own default.
    """

    async def _call(ctx: RunContext, agent: AgentDefinition, items: list[RunItem]) -> ModelReply:
        system_prompt = await _resolve_system_prompt(agent, ctx)
        messages = items_to_provider_messages(
            items, system_prompt=system_prompt, system_cache_stable=system_cache_stable
        )
        tools_schema = function_tools_to_provider_schema(_collect_function_tools(agent))
        # Append handoffs as synthetic provider tools so the real model
        # can actually invoke them. Without this, multi-agent YAML
        # handoff graphs only worked with fake test models that emit
        # the right ``transfer_to_*`` tool name out of thin air.
        tools_schema = tools_schema + await _handoff_tools_schema(agent, ctx)
        effective_thinking = (
            thinking_budget_tokens
            if thinking_budget_tokens
            else getattr(ctx.budget, "thinking_budget_tokens", 0)
        )
        # Honour the agent's per-call ModelSettings (temperature, max_tokens,
        # tool_choice, etc.). The dict is forwarded as **kwargs so providers
        # that read specific keys (e.g. max_tokens, top_p) pick them up
        # without per-provider plumbing here. tool_choice has an explicit
        # named slot in generate(); we apply the settings override there
        # too so it lands correctly when set in YAML.
        settings_dict = agent.model_settings.to_dict(drop_none=True)
        effective_tool_choice = settings_dict.pop("tool_choice", tool_choice)
        # extra_headers / extra_body are passed through verbatim.
        extras = settings_dict

        # Build kwargs defensively — only pass the optional provider-specific
        # ones when they're meaningful, so providers with narrow signatures
        # (e.g. OpenAIResponsesProvider) don't blow up on
        # `thinking_budget_tokens=0` / `response_schema=None`.
        call_kwargs: dict[str, Any] = {
            "messages": messages,
            "tools": tools_schema,
            "tool_choice": effective_tool_choice,
            "timeout_s": timeout_s,
        }
        if effective_thinking:
            call_kwargs["thinking_budget_tokens"] = effective_thinking
        if response_schema is not None:
            call_kwargs["response_schema"] = response_schema
        call_kwargs.update(extras)
        # Apply the catalog-derived max_tokens default last so an
        # explicit ModelSettings.max_tokens (already in extras) wins.
        # Providers that don't know the kwarg already widen their
        # signature to **kwargs (slice-16 audit fix), so passing an
        # unfamiliar `max_tokens` is harmless.
        if default_max_output_tokens is not None and "max_tokens" not in call_kwargs:
            call_kwargs["max_tokens"] = default_max_output_tokens

        def _invoke() -> Any:
            return provider.generate(**call_kwargs)

        result = await asyncio.to_thread(_invoke)
        return provider_result_to_model_reply(result)

    return _call


# ---------------------------------------------------------------------------
# Streaming
# ---------------------------------------------------------------------------


DeltaHandler = Callable[[str], "None | Awaitable[None]"]
"""Callback fired for each ``text_delta`` chunk from the stream."""


def make_streaming_model_call_fn(
    provider: Any,
    *,
    on_delta: DeltaHandler | None = None,
    tool_choice: str = "auto",
    timeout_s: int = 60,
    system_cache_stable: bool = True,
) -> ModelCallFn:
    """Return a :class:`ModelCallFn` that consumes ``provider.generate_stream``.

    Each text delta is passed to ``on_delta`` (sync or async) as it
    arrives — typical use is to forward chunks to a
    :class:`~brain.kernel.run_result.StreamedRunResult` via a closure
    captured by the runner caller. The function still returns a fully
    assembled :class:`ModelReply` for the runner's bookkeeping.
    """

    async def _call(ctx: RunContext, agent: AgentDefinition, items: list[RunItem]) -> ModelReply:
        system_prompt = await _resolve_system_prompt(agent, ctx)
        messages = items_to_provider_messages(
            items, system_prompt=system_prompt, system_cache_stable=system_cache_stable
        )
        tools_schema = function_tools_to_provider_schema(_collect_function_tools(agent))
        # Same fix as non-streaming variant — handoffs exposed as tools.
        tools_schema = tools_schema + await _handoff_tools_schema(agent, ctx)

        text_parts: list[str] = []
        tool_calls: list[ModelToolCall] = []
        input_tokens = 0
        output_tokens = 0
        cache_read_tokens = 0
        partial = False
        refusal: str | None = None

        # Honour agent.model_settings on streaming calls too.
        settings_dict = agent.model_settings.to_dict(drop_none=True)
        effective_tool_choice = settings_dict.pop("tool_choice", tool_choice)
        extras = settings_dict

        async def _drain() -> None:
            nonlocal input_tokens, output_tokens, cache_read_tokens, partial, refusal

            def _stream_iter():
                return provider.generate_stream(
                    messages=messages,
                    tools=tools_schema,
                    tool_choice=effective_tool_choice,
                    timeout_s=timeout_s,
                    **extras,
                )

            # ``generate_stream`` is a blocking iterator from the provider.
            # Pull events on a worker thread to avoid blocking the event loop.
            queue: asyncio.Queue[Any] = asyncio.Queue()
            sentinel = object()

            def _producer() -> None:
                try:
                    for event in _stream_iter():
                        queue.put_nowait(event)
                finally:
                    queue.put_nowait(sentinel)

            loop = asyncio.get_event_loop()
            producer_future = loop.run_in_executor(None, _producer)
            while True:
                event = await queue.get()
                if event is sentinel:
                    break
                etype = getattr(event, "type", "")
                if etype == "text_delta":
                    chunk = getattr(event, "text", "") or ""
                    if chunk:
                        text_parts.append(chunk)
                        if on_delta is not None:
                            maybe = on_delta(chunk)
                            if inspect.isawaitable(maybe):
                                await maybe
                elif etype == "tool_call_start":
                    tc = getattr(event, "tool_call", None)
                    if tc is not None:
                        tool_calls.append(
                            ModelToolCall(
                                name=getattr(tc, "name", ""),
                                arguments=dict(getattr(tc, "arguments", {}) or {}),
                                call_id=getattr(tc, "id", None),
                            )
                        )
                elif etype == "done":
                    input_tokens = int(getattr(event, "input_tokens", 0) or 0)
                    output_tokens = int(getattr(event, "output_tokens", 0) or 0)
                    cache_read_tokens = int(getattr(event, "cache_read_tokens", 0) or 0)
                    partial = bool(getattr(event, "partial", False))
            await producer_future

        await _drain()

        usage = Usage.from_call(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_input_tokens=cache_read_tokens,
        )
        if tool_calls:
            finish_reason = "tool_calls"
        elif partial:
            finish_reason = "length"
        else:
            finish_reason = "stop"

        return ModelReply(
            content="".join(text_parts),
            tool_calls=tool_calls,
            usage=usage,
            finish_reason=finish_reason,
            refusal=refusal,
        )

    return _call
