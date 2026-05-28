"""Bridge governed :class:`ToolSpec` entries into the kernel as :class:`FunctionTool`s.

SecondBrain has a sophisticated governed tool layer in
:mod:`brain.kernel.tooling` — :class:`ToolSpec` declares safety class,
permissions, retries, env requirements; :class:`ToolExecutor` enforces
policies, runs hooks, emits audit events, validates contract
fingerprints. Re-implementing that for each new kernel agent would
waste it.

This module lets a kernel :class:`Runner` call any tool already in a
:class:`ToolRegistry` with all governance preserved. Two entry points:

* :func:`toolspec_to_function_tool(spec, executor, *, ...)` — wrap a
  single spec
* :func:`function_tools_from_registry(registry, executor, *, ...)` —
  bulk-convert every registered spec (with optional safety-class filter)

The wrapper:

1. Converts ``ToolSpec.args_schema`` (a list of :class:`ToolArgSchema`)
   into a strict JSON schema dict — every arg's ``type`` is mapped via
   :data:`_SCHEMA_TYPE_MAP` and the ``required`` array is rebuilt from
   the spec's ``required`` flags. Strict-mode normalisation is then
   applied so providers will accept it.
2. Maps ``safety_class`` to a default ``needs_approval`` (DESTRUCTIVE →
   True, others → False) unless the caller overrides.
3. Delegates execution to ``executor.execute(ctx, spec.tool_id, args)``
   on a worker thread; the blocking executor stays unchanged and the
   kernel event loop stays responsive.
4. Surfaces failures by raising :class:`ToolExecutionError` with the
   structured error code in the message so the calling agent can react.

Example::

    from brain.kernel.tooling import ToolRegistry, ToolExecutor, ToolPolicy
    from brain.kernel.toolspec_adapter import function_tools_from_registry
    from brain.kernel import AgentDefinition, Runner

    registry = ToolRegistry()
    # ... register vault.search, decision.lookup, web.fetch, etc ...
    executor = ToolExecutor(registry, policy=ToolPolicy.normal())

    research_tools = function_tools_from_registry(
        registry,
        executor,
        only_safety=[SafetyClass.READ_ONLY, SafetyClass.LOCAL_WRITE],
    )
    agent = AgentDefinition(name="research", tools=research_tools)
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable
from typing import Any

from brain.kernel.contracts import SafetyClass, ToolCapabilities, ToolResult, ToolSpec
from brain.kernel.run_context import RunContext
from brain.kernel.strict_schema import ensure_strict_json_schema
from brain.kernel.tool import FunctionTool, ToolExecutionError
from brain.kernel.tooling.executor import ToolExecutor
from brain.kernel.tooling.registry import ToolRegistry

__all__ = [
    "function_tools_from_registry",
    "toolspec_to_function_tool",
    "toolspec_to_json_schema",
]


# Argument types declared on a :class:`ToolArgSchema` are a small
# vocabulary; this table maps them onto JSON Schema primitive types.
# Unknown types fall through to ``string`` — adapters can override.
_SCHEMA_TYPE_MAP: dict[str, str] = {
    "string": "string",
    "str": "string",
    "integer": "integer",
    "int": "integer",
    "number": "number",
    "float": "number",
    "boolean": "boolean",
    "bool": "boolean",
    "object": "object",
    "dict": "object",
    "array": "array",
    "list": "array",
}


# Safety classes that default to requiring human approval before
# execution under the kernel's approval flow. Read-only and local
# writes are auto-approved; destructive operations gate by default.
_DEFAULT_APPROVAL_SAFETY: frozenset[SafetyClass] = frozenset({SafetyClass.DESTRUCTIVE})


def toolspec_to_json_schema(spec: ToolSpec, *, strict: bool = True) -> dict[str, Any]:
    """Build a JSON schema dict from a :class:`ToolSpec`'s ``args_schema``.

    Each :class:`ToolArgSchema` maps to one property. Defaults are
    preserved when present. Pass ``strict=True`` (the default) to
    run the result through :func:`ensure_strict_json_schema` so
    providers expecting strict-mode schemas accept it.
    """
    properties: dict[str, Any] = {}
    required: list[str] = []
    for arg in spec.args_schema:
        prop: dict[str, Any] = {
            "type": _SCHEMA_TYPE_MAP.get(arg.type, "string"),
        }
        if arg.description:
            prop["description"] = arg.description
        if arg.default is not None:
            prop["default"] = arg.default
        properties[arg.name] = prop
        if arg.required:
            required.append(arg.name)
    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }
    if strict:
        schema = ensure_strict_json_schema(schema)
    return schema


def toolspec_to_function_tool(
    spec: ToolSpec,
    executor: ToolExecutor,
    *,
    needs_approval: bool | Callable[[RunContext, dict[str, Any]], bool] | None = None,
    strict_json_schema: bool = True,
    capabilities: ToolCapabilities | None = None,
) -> FunctionTool:
    """Wrap *spec* + *executor* as a :class:`FunctionTool`.

    ``needs_approval`` defaults from :data:`_DEFAULT_APPROVAL_SAFETY`
    (destructive → True, everything else → False). Pass an explicit
    bool or predicate to override.

    ``capabilities`` defaults to ``spec.resolved_capabilities()`` —
    explicit hints on the spec win, falling back to a
    safety-class-derived hint when the spec doesn't carry one. Pass an
    explicit value here only when wrapping a third-party spec whose
    declared capability is wrong.

    The resulting tool's ``name`` is the spec's ``tool_id`` (so it
    survives round-trips through provider tool schemas) and the
    description comes from ``spec.description``. The schema is built
    from ``spec.args_schema`` rather than the function signature
    because governed tools are often dynamically registered.
    """
    json_schema = toolspec_to_json_schema(spec, strict=strict_json_schema)
    resolved_needs_approval: bool | Callable[..., bool]
    if needs_approval is None:
        resolved_needs_approval = spec.safety_class in _DEFAULT_APPROVAL_SAFETY
    else:
        resolved_needs_approval = needs_approval
    resolved_capabilities = (
        capabilities if capabilities is not None else spec.resolved_capabilities()
    )

    async def _invoke(ctx: RunContext, **arguments: Any) -> Any:
        def _exec() -> ToolResult:
            return executor.execute(ctx, spec.tool_id, dict(arguments))

        result = await asyncio.to_thread(_exec)
        if not result.success:
            code = result.error_code.value if result.error_code is not None else "unknown"
            raise ToolExecutionError(
                f"governed tool {spec.tool_id!r} failed ({code}): {result.error_message}"
            )
        return result.data

    # We can't go through :func:`function_schema` because we're not
    # introspecting a real Python signature — synthesise the FuncSchema
    # by hand using the args_schema we already produced.
    from brain.kernel.function_schema import FuncSchema
    from pydantic import BaseModel, Field, create_model

    field_defs: dict[str, Any] = {}
    py_type_map = {
        "string": str,
        "integer": int,
        "number": float,
        "boolean": bool,
        "object": dict,
        "array": list,
    }
    for arg in spec.args_schema:
        py_type = py_type_map.get(_SCHEMA_TYPE_MAP.get(arg.type, "string"), Any)
        if arg.required:
            field_defs[arg.name] = (py_type, Field(..., description=arg.description or None))
        else:
            field_defs[arg.name] = (
                py_type,
                Field(default=arg.default, description=arg.description or None),
            )
    model: type[BaseModel] = create_model(
        f"{spec.tool_id.replace('.', '_')}_args",
        __base__=BaseModel,
        **field_defs,
    )

    import inspect as _inspect

    fake_params = [
        _inspect.Parameter(
            "ctx",
            kind=_inspect.Parameter.POSITIONAL_OR_KEYWORD,
            annotation=RunContext,
        )
    ] + [
        _inspect.Parameter(
            arg.name,
            kind=_inspect.Parameter.KEYWORD_ONLY,
            default=(_inspect.Parameter.empty if arg.required else arg.default),
        )
        for arg in spec.args_schema
    ]
    fake_signature = _inspect.Signature(fake_params)

    schema_obj = FuncSchema(
        name=spec.tool_id,
        description=spec.description or None,
        params_pydantic_model=model,
        params_json_schema=json_schema,
        signature=fake_signature,
        takes_context=True,
        strict_json_schema=strict_json_schema,
    )

    return FunctionTool(
        name=spec.tool_id,
        description=spec.description or None,
        schema=schema_obj,
        func=_invoke,
        needs_approval=resolved_needs_approval,
        metadata={
            "tool_spec_id": spec.tool_id,
            "safety_class": spec.safety_class.value,
            "idempotent": spec.idempotent,
            "via": "toolspec_adapter",
        },
        capabilities=resolved_capabilities,
    )


def function_tools_from_registry(
    registry: ToolRegistry,
    executor: ToolExecutor,
    *,
    only_safety: Iterable[SafetyClass] | None = None,
    exclude_tool_ids: Iterable[str] = (),
    needs_approval: bool | Callable[[RunContext, dict[str, Any]], bool] | None = None,
    strict_json_schema: bool = True,
    capabilities: ToolCapabilities | None = None,
) -> list[FunctionTool]:
    """Bulk-convert every registered spec into a list of :class:`FunctionTool`s.

    Filtering knobs:

    * ``only_safety`` — keep only specs whose ``safety_class`` is in the
      set (e.g. ``{SafetyClass.READ_ONLY}`` for a read-only research
      agent). ``None`` keeps all.
    * ``exclude_tool_ids`` — drop these tool IDs unconditionally.
    * ``needs_approval`` — passed through to
      :func:`toolspec_to_function_tool` (overrides per-spec defaults).
    * ``capabilities`` — uniform :class:`ToolCapabilities` override
      applied to every wrapped tool; pass ``None`` to use each spec's
      ``resolved_capabilities()``.
    """
    excluded = set(exclude_tool_ids)
    safety_filter = set(only_safety) if only_safety is not None else None
    out: list[FunctionTool] = []
    for tool_id, spec in _iter_specs(registry):
        if tool_id in excluded:
            continue
        if safety_filter is not None and spec.safety_class not in safety_filter:
            continue
        out.append(
            toolspec_to_function_tool(
                spec,
                executor,
                needs_approval=needs_approval,
                strict_json_schema=strict_json_schema,
                capabilities=capabilities,
            )
        )
    return out


def _iter_specs(registry: ToolRegistry):
    """Iterate the registry's (tool_id, ToolSpec) pairs.

    The registry doesn't expose a public iterator; reach into
    ``_specs`` defensively so unknown future fields don't break this.
    """
    specs: dict[str, ToolSpec] = getattr(registry, "_specs", {}) or {}
    yield from specs.items()
