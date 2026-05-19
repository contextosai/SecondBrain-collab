"""Load an :class:`AgentDefinition` from YAML or dict configuration.

Lets agent shape live as data instead of code — useful for CLI
``sb agent run agent.yaml``, version-controlled agent catalogs, and
non-developer authoring.

Schema (everything except ``name`` is optional)::

    name: research
    description: Researches things and cites sources.
    instructions: |
      You are a research assistant. Cite every claim.
    model: claude-sonnet-4-6
    model_settings:
      temperature: 0.7
      max_tokens: 2000
      tool_choice: auto
    tools:
      - kind: registry           # uses brain.kernel.tooling registry
        tool_id: vault.search
      - kind: function           # Python import
        module: brain.tools.example
        name: my_tool
    handoffs:
      - agent: writer
        description: Hand off to writer for prose.
      - agent: refunds
        tool_name_override: escalate_to_refunds
    input_guardrails:
      - kind: viveka             # built-in antahkarana bridge
    output_guardrails:
      - kind: viveka
    metadata:
      team: research

Tool reference kinds:

* ``registry`` — looks up ``tool_id`` in a :class:`ToolRegistry` you
  pass to :func:`load_agent_from_dict(..., tool_registry=, executor=)`.
  Wraps via the slice-9 :func:`toolspec_to_function_tool` adapter so
  governance is preserved.
* ``function`` — imports ``module.name`` from Python and wraps with
  :func:`tool` (the slice-5 decorator). The target must be a plain
  function (not already a :class:`FunctionTool`); pre-wrapped tools
  are accepted as-is.

Guardrail kinds: ``viveka`` (input or output) needs a
``stack`` keyword to :func:`load_agent_from_dict`. Pass any
:class:`StackLike` (real :class:`AntahkaranaStack` or a fake). When
the stack isn't supplied and the YAML asks for ``viveka``, the loader
raises :class:`AgentDefinitionLoadError` rather than silently
producing an agent with no ethics gate.

The loader is deliberately strict — unknown keys raise so typos are
caught at config time, not at run time. Use ``strict=False`` to opt
into the lenient behaviour (unknown keys logged + dropped) for
forward compatibility.
"""

from __future__ import annotations

import importlib
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from brain.kernel.agent_definition import AgentDefinition
from brain.kernel.handoff import Handoff, handoff
from brain.kernel.model_settings import ModelSettings
from brain.kernel.tool import FunctionTool, tool as tool_decorator

__all__ = [
    "AgentDefinitionLoadError",
    "AgentGraph",
    "load_agent_from_dict",
    "load_agent_from_yaml",
    "load_agents_from_dict",
    "load_agents_from_yaml",
]


log = logging.getLogger(__name__)


_AGENT_FIELDS = {
    "name",
    "description",
    "instructions",
    "provider",
    "model",
    "model_settings",
    "tools",
    "handoffs",
    "input_guardrails",
    "output_guardrails",
    "metadata",
}

_TOOL_KINDS = {"registry", "function"}
_GUARDRAIL_KINDS = {"viveka"}


class AgentDefinitionLoadError(ValueError):
    """Raised for any malformed agent-definition config."""


_MULTI_AGENT_FIELDS = {"schema_version", "agents", "entry_point", "metadata"}


# ---------------------------------------------------------------------------
# Multi-agent helpers
# ---------------------------------------------------------------------------


@dataclass
class AgentGraph:
    """A loaded multi-agent file: entry-point agent + populated registry.

    Pass ``registry.all()`` to :paramref:`Runner.run.agent_registry`
    and ``entry`` as the starting agent. The graph also exposes the
    optional file-level ``metadata`` for downstream tooling.
    """

    entry: AgentDefinition
    registry: Any  # AgentRegistry (avoid circular import at module load)
    metadata: dict[str, Any]

    @property
    def entry_name(self) -> str:
        return self.entry.name

    def all(self) -> dict[str, AgentDefinition]:
        return self.registry.all()


def load_agent_from_yaml(
    source: str | Path,
    *,
    tool_registry: Any = None,
    executor: Any = None,
    stack: Any = None,
    strict: bool = True,
) -> AgentDefinition:
    """Read a YAML file and convert to :class:`AgentDefinition`.

    Imports ``yaml`` lazily so the kernel doesn't grow a hard
    dependency. Pass a :class:`Path` or a YAML string body.
    """
    try:
        import yaml  # type: ignore[import-untyped]
    except ImportError as exc:
        raise AgentDefinitionLoadError(
            "yaml loader requires the PyYAML package — install it via `pip install pyyaml`"
        ) from exc

    if isinstance(source, Path) or (isinstance(source, str) and Path(source).exists()):
        text = Path(source).read_text(encoding="utf-8")
    else:
        text = source  # treat as inline YAML body

    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise AgentDefinitionLoadError(f"YAML parse error: {exc}") from exc

    if not isinstance(data, dict):
        raise AgentDefinitionLoadError(
            f"YAML must decode to a mapping at the top level; got {type(data).__name__}"
        )

    return load_agent_from_dict(
        data, tool_registry=tool_registry, executor=executor, stack=stack, strict=strict
    )


def load_agent_from_dict(
    data: dict[str, Any],
    *,
    tool_registry: Any = None,
    executor: Any = None,
    stack: Any = None,
    strict: bool = True,
) -> AgentDefinition:
    """Build an :class:`AgentDefinition` from a config dict.

    See module docstring for the schema. ``tool_registry`` and
    ``executor`` are needed only when the config references
    ``kind: registry`` tools. ``stack`` is needed only when the
    config references built-in guardrails (e.g. ``kind: viveka``).
    """
    if "name" not in data:
        raise AgentDefinitionLoadError("agent definition requires a `name`")

    unknown = set(data.keys()) - _AGENT_FIELDS
    if unknown:
        msg = f"unknown agent config keys: {sorted(unknown)}"
        if strict:
            raise AgentDefinitionLoadError(msg)
        log.warning("yaml_loader: %s (lenient mode)", msg)

    model_settings = _build_model_settings(data.get("model_settings"))
    tools = _build_tools(data.get("tools", []), tool_registry, executor, strict=strict)
    handoffs = _build_handoffs(data.get("handoffs", []), strict=strict)
    input_guardrails = _build_guardrails(
        data.get("input_guardrails", []), stack, kind="input", strict=strict
    )
    output_guardrails = _build_guardrails(
        data.get("output_guardrails", []), stack, kind="output", strict=strict
    )

    metadata = dict(data.get("metadata") or {})
    if "provider" in data:
        # Stash provider name in metadata so the CLI / runner can pick a
        # default when --provider isn't supplied. Keeping it in metadata
        # avoids growing AgentDefinition for a CLI-side concern.
        metadata.setdefault("provider", str(data["provider"]))

    return AgentDefinition(
        name=str(data["name"]),
        description=data.get("description"),
        instructions=data.get("instructions"),
        model=data.get("model"),
        model_settings=model_settings,
        tools=tools,
        handoffs=handoffs,
        input_guardrails=input_guardrails,
        output_guardrails=output_guardrails,
        metadata=metadata,
    )


# ---------------------------------------------------------------------------
# Multi-agent loaders
# ---------------------------------------------------------------------------


def load_agents_from_yaml(
    source: str | Path,
    *,
    tool_registry: Any = None,
    executor: Any = None,
    stack: Any = None,
    strict: bool = True,
) -> AgentGraph:
    """Read a multi-agent YAML file and build an :class:`AgentGraph`.

    Multi-agent shape::

        schema_version: "1.0"
        agents:
          - name: triage
            instructions: ...
            handoffs:
              - agent: refunds
              - agent: billing
          - name: refunds
            instructions: ...
          - name: billing
            instructions: ...
        entry_point: triage    # optional; defaults to first agent
        metadata:
          team: customer-service

    A single-agent YAML (without the ``agents:`` key) is also
    accepted and wrapped into a one-entry graph for callers that
    want uniform handling.
    """
    try:
        import yaml  # type: ignore[import-untyped]
    except ImportError as exc:
        raise AgentDefinitionLoadError(
            "yaml loader requires the PyYAML package — install it via `pip install pyyaml`"
        ) from exc

    if isinstance(source, Path) or (isinstance(source, str) and Path(source).exists()):
        text = Path(source).read_text(encoding="utf-8")
    else:
        text = source

    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise AgentDefinitionLoadError(f"YAML parse error: {exc}") from exc

    if not isinstance(data, dict):
        raise AgentDefinitionLoadError(
            f"YAML must decode to a mapping at the top level; got {type(data).__name__}"
        )

    return load_agents_from_dict(
        data,
        tool_registry=tool_registry,
        executor=executor,
        stack=stack,
        strict=strict,
    )


def load_agents_from_dict(
    data: dict[str, Any],
    *,
    tool_registry: Any = None,
    executor: Any = None,
    stack: Any = None,
    strict: bool = True,
) -> AgentGraph:
    """Build an :class:`AgentGraph` from a dict config.

    Accepts both single-agent (existing shape) and multi-agent
    (``agents:`` list) inputs. Single-agent inputs are wrapped into a
    one-entry graph.
    """
    if "agents" not in data:
        # Single-agent shape — wrap.
        agent = load_agent_from_dict(
            data,
            tool_registry=tool_registry,
            executor=executor,
            stack=stack,
            strict=strict,
        )
        registry = _new_agent_registry()
        registry.register(agent)
        return AgentGraph(entry=agent, registry=registry, metadata=dict(agent.metadata))

    # Multi-agent shape.
    unknown = set(data.keys()) - _MULTI_AGENT_FIELDS
    if unknown:
        msg = f"unknown multi-agent config keys: {sorted(unknown)}"
        if strict:
            raise AgentDefinitionLoadError(msg)
        log.warning("yaml_loader: %s (lenient mode)", msg)

    agents_raw = data["agents"]
    if not isinstance(agents_raw, list) or not agents_raw:
        raise AgentDefinitionLoadError("`agents:` must be a non-empty list of agent definitions")

    registry = _new_agent_registry()
    seen_names: set[str] = set()
    loaded: list[AgentDefinition] = []
    for idx, entry in enumerate(agents_raw):
        if not isinstance(entry, dict):
            raise AgentDefinitionLoadError(
                f"agents[{idx}] must be a mapping; got {type(entry).__name__}"
            )
        agent = load_agent_from_dict(
            entry,
            tool_registry=tool_registry,
            executor=executor,
            stack=stack,
            strict=strict,
        )
        if agent.name in seen_names:
            raise AgentDefinitionLoadError(f"duplicate agent name in `agents:` — {agent.name!r}")
        seen_names.add(agent.name)
        loaded.append(agent)
        registry.register(agent)

    entry_name = data.get("entry_point")
    if entry_name is None:
        entry = loaded[0]
    else:
        if not isinstance(entry_name, str):
            raise AgentDefinitionLoadError(
                f"entry_point must be a string; got {type(entry_name).__name__}"
            )
        if entry_name not in registry:
            raise AgentDefinitionLoadError(
                f"entry_point {entry_name!r} not found among agents: {sorted(seen_names)}"
            )
        entry = registry[entry_name]

    # Validate every handoff target resolves to a registered agent.
    for agent in loaded:
        for h in agent.handoffs:
            if h.agent_name not in registry:
                raise AgentDefinitionLoadError(
                    f"agent {agent.name!r} declares handoff to unknown agent "
                    f"{h.agent_name!r}; registry only has {sorted(seen_names)}"
                )

    return AgentGraph(
        entry=entry,
        registry=registry,
        metadata=dict(data.get("metadata") or {}),
    )


def _new_agent_registry():
    """Build a fresh :class:`AgentRegistry` (imports lazily to avoid cycle)."""
    from brain.kernel.agent_registry import AgentRegistry

    return AgentRegistry()


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------


def _build_model_settings(raw: Any) -> ModelSettings:
    if raw is None:
        return ModelSettings()
    if not isinstance(raw, dict):
        raise AgentDefinitionLoadError(
            f"model_settings must be a mapping; got {type(raw).__name__}"
        )
    try:
        return ModelSettings.from_dict(raw)
    except Exception as exc:
        raise AgentDefinitionLoadError(f"model_settings invalid: {exc}") from exc


def _build_tools(
    raw: Any,
    registry: Any,
    executor: Any,
    *,
    strict: bool,
) -> list[FunctionTool]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise AgentDefinitionLoadError(f"tools must be a list; got {type(raw).__name__}")
    out: list[FunctionTool] = []
    for idx, entry in enumerate(raw):
        if not isinstance(entry, dict):
            raise AgentDefinitionLoadError(
                f"tools[{idx}] must be a mapping; got {type(entry).__name__}"
            )
        kind = entry.get("kind")
        if kind not in _TOOL_KINDS:
            raise AgentDefinitionLoadError(
                f"tools[{idx}].kind must be one of {sorted(_TOOL_KINDS)}; got {kind!r}"
            )
        if kind == "registry":
            out.append(_resolve_registry_tool(entry, registry, executor, idx))
        elif kind == "function":
            out.append(_resolve_function_tool(entry, idx))
    return out


def _resolve_registry_tool(
    entry: dict[str, Any], registry: Any, executor: Any, idx: int
) -> FunctionTool:
    tool_id = entry.get("tool_id")
    if not tool_id:
        raise AgentDefinitionLoadError(f"tools[{idx}].tool_id is required for kind=registry")
    if registry is None or executor is None:
        raise AgentDefinitionLoadError(
            f"tools[{idx}] (registry:{tool_id}) requires both `tool_registry` and `executor` "
            "kwargs on load_agent_from_dict"
        )
    spec = registry.get(tool_id)
    if spec is None:
        raise AgentDefinitionLoadError(
            f"tools[{idx}]: tool_id {tool_id!r} not registered in the provided registry"
        )
    from brain.kernel.toolspec_adapter import toolspec_to_function_tool

    needs_approval = entry.get("needs_approval")
    return toolspec_to_function_tool(spec, executor, needs_approval=needs_approval)


def _resolve_function_tool(entry: dict[str, Any], idx: int) -> FunctionTool:
    module = entry.get("module")
    name = entry.get("name")
    if not module or not name:
        raise AgentDefinitionLoadError(
            f"tools[{idx}] kind=function requires both `module` and `name`"
        )
    try:
        mod = importlib.import_module(module)
    except ImportError as exc:
        raise AgentDefinitionLoadError(
            f"tools[{idx}]: cannot import module {module!r}: {exc}"
        ) from exc
    target = getattr(mod, name, None)
    if target is None:
        raise AgentDefinitionLoadError(f"tools[{idx}]: {module!r} has no attribute {name!r}")
    if isinstance(target, FunctionTool):
        # Already a wrapped tool — let the caller honour any decorator settings.
        return target
    if not callable(target):
        raise AgentDefinitionLoadError(
            f"tools[{idx}]: {module}.{name} is {type(target).__name__}, expected callable"
        )
    return tool_decorator(
        name=entry.get("tool_name") or name,
        description=entry.get("description"),
        needs_approval=bool(entry.get("needs_approval", False)),
    )(target)


def _build_handoffs(raw: Any, *, strict: bool) -> list[Handoff]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise AgentDefinitionLoadError(f"handoffs must be a list; got {type(raw).__name__}")
    out: list[Handoff] = []
    for idx, entry in enumerate(raw):
        if not isinstance(entry, dict):
            raise AgentDefinitionLoadError(
                f"handoffs[{idx}] must be a mapping; got {type(entry).__name__}"
            )
        agent_name = entry.get("agent")
        if not agent_name:
            raise AgentDefinitionLoadError(f"handoffs[{idx}].agent is required")
        out.append(
            handoff(
                agent_name=str(agent_name),
                description=entry.get("description"),
                tool_name_override=entry.get("tool_name_override"),
            )
        )
    return out


def _build_guardrails(
    raw: Any,
    stack: Any,
    *,
    kind: str,
    strict: bool,
) -> list[Any]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise AgentDefinitionLoadError(
            f"{kind}_guardrails must be a list; got {type(raw).__name__}"
        )
    out: list[Any] = []
    for idx, entry in enumerate(raw):
        if not isinstance(entry, dict):
            raise AgentDefinitionLoadError(
                f"{kind}_guardrails[{idx}] must be a mapping; got {type(entry).__name__}"
            )
        gkind = entry.get("kind")
        if gkind not in _GUARDRAIL_KINDS:
            raise AgentDefinitionLoadError(
                f"{kind}_guardrails[{idx}].kind must be one of {sorted(_GUARDRAIL_KINDS)}; "
                f"got {gkind!r}"
            )
        if gkind == "viveka":
            if stack is None:
                raise AgentDefinitionLoadError(
                    f"{kind}_guardrails[{idx}] (kind=viveka) requires `stack` kwarg "
                    "on load_agent_from_dict"
                )
            from brain.kernel.antahkarana_bridge import (
                viveka_input_guardrail,
                viveka_output_guardrail,
            )

            factory = viveka_input_guardrail if kind == "input" else viveka_output_guardrail
            out.append(factory(stack, name=entry.get("name", f"viveka_{kind}")))
    return out
