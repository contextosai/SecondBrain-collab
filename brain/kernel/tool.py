"""Generic function tool wrapper for the kernel runner.

A :class:`FunctionTool` bundles together what the runner needs to
actually execute a Python function on the agent's behalf:

* its JSON schema (auto-generated via :mod:`brain.kernel.function_schema`)
* sync/async invoker that validates inputs, injects context, and
  awaits the result
* optional ``needs_approval`` predicate (bool or callable) honoured by
  the runner's :class:`~brain.kernel.approvals.ApprovalRegistry`
* optional tool-level input/output guardrails (the three-behaviour
  :class:`~brain.kernel.guardrails.ToolGuardrailAction` API)

The companion :func:`tool` decorator turns any Python function into a
:class:`FunctionTool` with one line::

    from brain.kernel.tool import tool

    @tool
    def vault_search(query: str, top_k: int = 5) -> list[str]:
        '''Search the vault for the given query.

        Args:
            query: Free-text query.
            top_k: Maximum hits to return.
        '''
        ...

    @tool(needs_approval=True, name="dangerous")
    async def shell_exec(cmd: str) -> str:
        '''Execute a shell command.'''
        ...

The wrapped function is also still callable directly (``vault_search("hi")``)
so existing call sites keep working.
"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, overload

from brain.kernel.contracts import ToolCapabilities, infer_capabilities_from_name
from brain.kernel.function_schema import FuncSchema, function_schema
from brain.kernel.guardrails import ToolGuardrailAction
from brain.kernel.run_context import RunContext
from brain.kernel.tool_args import coerce_tool_args

__all__ = [
    "FunctionTool",
    "ToolExecutionError",
    "tool",
]


class ToolExecutionError(RuntimeError):
    """Raised when a tool invocation fails inside :meth:`FunctionTool.invoke`."""


NeedsApprovalFn = Callable[[RunContext, dict[str, Any]], "bool | Awaitable[bool]"]
ToolInputGuardrailFn = Callable[
    [RunContext, str, dict[str, Any]],
    "ToolGuardrailAction[Any] | Awaitable[ToolGuardrailAction[Any]]",
]
ToolOutputGuardrailFn = Callable[
    [RunContext, str, Any],
    "ToolGuardrailAction[Any] | Awaitable[ToolGuardrailAction[Any]]",
]


@dataclass
class FunctionTool:
    """A Python function exposed to an agent as a callable tool."""

    name: str
    description: str | None
    schema: FuncSchema
    func: Callable[..., Any]
    needs_approval: bool | NeedsApprovalFn = False
    input_guardrails: list[ToolInputGuardrailFn] = field(default_factory=list)
    output_guardrails: list[ToolOutputGuardrailFn] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    # Advisory capability hints (destructive / idempotent / read_only / open_world).
    # First-class field — *not* in ``metadata`` — so policy layers and the
    # MCP adapter can rely on the typed shape without dict lookups.
    capabilities: ToolCapabilities = field(default_factory=ToolCapabilities)
    # Opt into Anthropic constrained-decoding (``strict: true`` on the wire),
    # which guarantees tool-call inputs conform exactly to the schema. Off by
    # default because strict mode rejects recursive schemas and length/numeric
    # constraints — set it only when the tool's schema is strict-safe. The
    # params schema is already ``additionalProperties: false`` via
    # :func:`~brain.kernel.strict_schema.ensure_strict_json_schema`.
    strict_tool_use: bool = False

    @property
    def params_json_schema(self) -> dict[str, Any]:
        return self.schema.params_json_schema

    @property
    def takes_context(self) -> bool:
        return self.schema.takes_context

    @property
    def capabilities_dict(self) -> dict[str, bool]:
        """Plain-dict form of :attr:`capabilities` suitable for provider schemas / audit."""
        return self.capabilities.to_dict()

    async def resolve_needs_approval(self, ctx: RunContext, arguments: dict[str, Any]) -> bool:
        if isinstance(self.needs_approval, bool):
            return self.needs_approval
        result = self.needs_approval(ctx, arguments)
        if inspect.isawaitable(result):
            result = await result
        return bool(result)

    async def run_input_guardrails(
        self, ctx: RunContext, arguments: dict[str, Any]
    ) -> ToolGuardrailAction[Any] | None:
        """Run each input guardrail; first non-allow action wins."""
        for gr in self.input_guardrails:
            action = gr(ctx, self.name, arguments)
            if inspect.isawaitable(action):
                action = await action
            if not isinstance(action, ToolGuardrailAction):
                raise TypeError(
                    f"tool input guardrail for {self.name!r} returned "
                    f"{type(action).__name__}, expected ToolGuardrailAction"
                )
            if not action.is_allow:
                return action
        return None

    async def run_output_guardrails(
        self, ctx: RunContext, result: Any
    ) -> ToolGuardrailAction[Any] | None:
        for gr in self.output_guardrails:
            action = gr(ctx, self.name, result)
            if inspect.isawaitable(action):
                action = await action
            if not isinstance(action, ToolGuardrailAction):
                raise TypeError(
                    f"tool output guardrail for {self.name!r} returned "
                    f"{type(action).__name__}, expected ToolGuardrailAction"
                )
            if not action.is_allow:
                return action
        return None

    async def invoke(self, ctx: RunContext, arguments: dict[str, Any] | None = None) -> Any:
        """Validate *arguments* against the schema and invoke the function.

        Honours :attr:`takes_context` by injecting *ctx* as the first
        argument. Awaits async functions. Errors from validation or
        from the function itself surface as :class:`ToolExecutionError`.
        """
        args_dict = dict(arguments or {})
        # Best-effort coercion of LLM-emitted scalar strings into the
        # declared schema types ("42" → 42, "true" → True, etc.). Safe to
        # run unconditionally — already-correct values pass through.
        args_dict = coerce_tool_args(args_dict, self.schema.params_json_schema)
        try:
            validated = self.schema.params_pydantic_model.model_validate(args_dict)
        except Exception as exc:
            raise ToolExecutionError(
                f"tool {self.name!r} argument validation failed: {exc}"
            ) from exc

        positional, kwargs = self.schema.build_call_args(validated)
        if self.takes_context:
            positional = [ctx, *positional]

        try:
            result = self.func(*positional, **kwargs)
            if inspect.isawaitable(result):
                result = await result
        except ToolExecutionError:
            raise
        except Exception as exc:
            raise ToolExecutionError(f"tool {self.name!r} raised: {exc}") from exc
        return result

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        """Call the underlying function directly (bypasses schema/guardrails)."""
        return self.func(*args, **kwargs)


# ---------------------------------------------------------------------------
# Decorator
# ---------------------------------------------------------------------------


@overload
def tool(func: Callable[..., Any], /) -> FunctionTool: ...


@overload
def tool(
    *,
    name: str | None = None,
    description: str | None = None,
    needs_approval: bool | NeedsApprovalFn = False,
    input_guardrails: list[ToolInputGuardrailFn] | None = None,
    output_guardrails: list[ToolOutputGuardrailFn] | None = None,
    strict_json_schema: bool = True,
    strict_tool_use: bool = False,
    metadata: dict[str, Any] | None = None,
    capabilities: ToolCapabilities | None = None,
) -> Callable[[Callable[..., Any]], FunctionTool]: ...


def tool(
    func: Callable[..., Any] | None = None,
    /,
    *,
    name: str | None = None,
    description: str | None = None,
    needs_approval: bool | NeedsApprovalFn = False,
    input_guardrails: list[ToolInputGuardrailFn] | None = None,
    output_guardrails: list[ToolOutputGuardrailFn] | None = None,
    strict_json_schema: bool = True,
    strict_tool_use: bool = False,
    metadata: dict[str, Any] | None = None,
    capabilities: ToolCapabilities | None = None,
) -> FunctionTool | Callable[[Callable[..., Any]], FunctionTool]:
    """Wrap a function as a :class:`FunctionTool`.

    Usable bare (``@tool``) or with kwargs
    (``@tool(name="x", needs_approval=True)``).

    ``capabilities`` is optional — when omitted, an advisory hint is
    inferred from ``needs_approval`` (True → destructive_write) and the
    tool's name (``search``/``get``/``list``/... → safe_read). Pass an
    explicit :class:`ToolCapabilities` whenever the heuristic is wrong
    (e.g. a read-named tool that hits the network).
    """

    def wrap(f: Callable[..., Any]) -> FunctionTool:
        schema = function_schema(
            f,
            name_override=name,
            description_override=description,
            strict_json_schema=strict_json_schema,
        )
        # Boolean callables can't be inspected — fall back to the
        # bool-shaped default for the inference (treat predicate-style
        # ``needs_approval`` as ``False`` so we don't auto-mark every
        # gated tool as destructive_write).
        approval_for_inference = needs_approval if isinstance(needs_approval, bool) else False
        resolved_caps = (
            capabilities
            if capabilities is not None
            else infer_capabilities_from_name(schema.name, needs_approval=approval_for_inference)
        )
        return FunctionTool(
            name=schema.name,
            description=schema.description,
            schema=schema,
            func=f,
            needs_approval=needs_approval,
            input_guardrails=list(input_guardrails or []),
            output_guardrails=list(output_guardrails or []),
            metadata=dict(metadata or {}),
            capabilities=resolved_caps,
            strict_tool_use=strict_tool_use,
        )

    if func is not None:
        return wrap(func)
    return wrap
