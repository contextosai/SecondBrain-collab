"""Declarative agent definition bundle.

An :class:`AgentDefinition` is the typed contract describing what an
agent is — its name, system instructions, tools, handoffs, guardrails,
lifecycle hooks, structured-output schema, and model settings — without
any of the *machinery* that runs it. A runtime consumes a definition
and decides how to dispatch turns, fan out tool calls, persist
sessions, etc.

Keeping the definition as a frozen-ish data bundle has two upsides:

* it's easy to serialise (most fields are plain values or simple
  references) and compare two agents structurally
* multiple runtimes can share one definition — a chat REPL, a
  CLI batch runner, a workflow node — without each re-deriving the
  configuration

Instructions can be either a string or a sync/async callable
``(ctx, agent_name) -> str``. The runtime calls
:meth:`AgentDefinition.resolve_instructions` to get the live string
for the current turn — useful for dynamic system prompts that pull
in vault context or user profile.

Example::

    from brain.kernel.agent_definition import AgentDefinition
    from brain.kernel.handoff import handoff
    from brain.kernel.guardrails import input_guardrail, GuardrailResult

    @input_guardrail
    def no_secrets(ctx, agent, payload):
        return GuardrailResult(
            tripwire_triggered="API_KEY" in (payload or ""),
        )

    research = AgentDefinition(
        name="research",
        instructions="You research things and cite sources.",
        tools=["vault.search", "web.fetch"],
        input_guardrails=[no_secrets],
        handoffs=[handoff(agent_name="writer")],
    )
"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from brain.kernel.guardrails import InputGuardrail, OutputGuardrail
from brain.kernel.handoff import Handoff
from brain.kernel.lifecycle import AgentHooks
from brain.kernel.model_settings import ModelSettings
from brain.kernel.output_schema import AgentOutputSchemaBase
from brain.kernel.run_context import RunContext

__all__ = ["AgentDefinition", "InstructionsFn"]


InstructionsFn = Callable[[RunContext, str], "str | Awaitable[str]"]
"""``(ctx, agent_name) -> str`` — sync or async."""


@dataclass
class AgentDefinition:
    """A typed bundle describing one agent."""

    name: str
    """Stable identifier; also used as the default for ``transfer_to_<name>``."""

    instructions: "str | InstructionsFn | None" = None
    """System prompt — literal string or callable producing one."""

    description: str | None = None
    """One-line description shown to other agents in handoff schemas."""

    model: str | None = None
    """Provider model identifier (e.g. ``"claude-sonnet-4-6"``)."""

    model_settings: ModelSettings = field(default_factory=ModelSettings)

    tools: Sequence[Any] = field(default_factory=list)
    """Tools available on this agent (caller-defined shape — string ids, callables, ToolSpecs, etc.)."""

    handoffs: Sequence[Handoff] = field(default_factory=list)

    input_guardrails: Sequence[InputGuardrail] = field(default_factory=list)
    output_guardrails: Sequence[OutputGuardrail] = field(default_factory=list)

    hooks: AgentHooks | None = None
    """Per-agent lifecycle hooks (fires only when this agent is active)."""

    output_schema: AgentOutputSchemaBase | None = None
    """Structured-output schema; ``None`` = plain text."""

    metadata: dict[str, Any] = field(default_factory=dict)
    """Free-form bag for runtime-specific extras."""

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    async def resolve_instructions(self, ctx: RunContext) -> str | None:
        """Return the live system prompt for this turn.

        ``str`` instructions pass through unchanged. Callable
        instructions are invoked with ``(ctx, name)``; async returns
        are awaited. ``None`` instructions return ``None``.
        """
        if self.instructions is None:
            return None
        if isinstance(self.instructions, str):
            return self.instructions
        if not callable(self.instructions):
            raise TypeError(
                f"AgentDefinition.instructions must be str, callable, or None; "
                f"got {type(self.instructions).__name__}"
            )
        result = self.instructions(ctx, self.name)
        if inspect.isawaitable(result):
            result = await result
        if not isinstance(result, str):
            raise TypeError(
                f"instructions callable for {self.name!r} returned "
                f"{type(result).__name__}, expected str"
            )
        return result

    def handoff_for(self, agent_name: str) -> Handoff | None:
        """Look up the handoff that delegates to *agent_name*, if any."""
        for h in self.handoffs:
            if h.agent_name == agent_name:
                return h
        return None

    def with_overrides(self, **kwargs: Any) -> "AgentDefinition":
        """Return a copy of this definition with the given fields replaced."""
        return replace(self, **kwargs)

    def clone(self) -> "AgentDefinition":
        """Return a shallow copy (alias for ``with_overrides()``)."""
        return self.with_overrides()
