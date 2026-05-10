"""Typed tool specifications for brain.patterns agents.

``ToolSpec`` wraps a plain Python function with a name, description, and
JSON-schema parameter definition.  Agents that accept ``tools`` can accept
either raw callables **or** ``ToolSpec`` objects — both work identically at
call time.

The ``@tool`` decorator is the ergonomic entry-point::

    from brain.patterns.tools import tool

    @tool("Search the web for recent information")
    def search(query: str) -> str:
        return f"[result: {query}]"

    # Use directly
    print(search("RAG vs fine-tuning"))

    # Pass to any pattern
    from brain.patterns import ReActAgent
    agent = ReActAgent(tools={"search": search})

    # Export to OpenAI / Anthropic function-calling format
    print(search.to_openai_schema())
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass, field
from typing import Any, Callable, get_type_hints

__all__ = ["ToolSpec", "tool", "tools_to_dict", "tools_to_openai_schemas"]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_PY_TO_JSON_TYPE: dict[Any, str] = {
    str: "string",
    int: "integer",
    float: "number",
    bool: "boolean",
    list: "array",
    dict: "object",
}


def _infer_parameters(fn: Callable[..., Any]) -> dict[str, Any]:
    """Build a minimal JSON-schema ``parameters`` object from function hints."""
    sig = inspect.signature(fn)
    try:
        hints = get_type_hints(fn)
    except Exception:
        hints = {}

    props: dict[str, dict[str, str]] = {}
    required: list[str] = []

    for name, param in sig.parameters.items():
        if name in ("self", "cls"):
            continue
        py_type = hints.get(name, str)
        json_type = _PY_TO_JSON_TYPE.get(py_type, "string")
        props[name] = {"type": json_type}
        if param.default is inspect.Parameter.empty:
            required.append(name)

    return {
        "type": "object",
        "properties": props,
        "required": required,
    }


# ---------------------------------------------------------------------------
# ToolSpec
# ---------------------------------------------------------------------------


@dataclass
class ToolSpec:
    """A callable tool with typed metadata.

    Attributes:
        name: Unique identifier used by the agent (e.g. ``"search"``).
        fn: The underlying Python callable.
        description: Human-readable description shown to the LLM.
        parameters: JSON-schema ``parameters`` object describing inputs.
    """

    name: str
    fn: Callable[..., Any]
    description: str
    parameters: dict[str, Any] = field(default_factory=dict)

    # ------------------------------------------------------------------
    # Callable interface — agents can call ToolSpec objects directly
    # ------------------------------------------------------------------

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self.fn(*args, **kwargs)

    # ------------------------------------------------------------------
    # Schema exports
    # ------------------------------------------------------------------

    def to_openai_schema(self) -> dict[str, Any]:
        """Return an OpenAI / Anthropic function-calling schema dict.

        Compatible with ``openai.ChatCompletion`` ``tools`` parameter and
        Anthropic ``tools`` parameter.

        Returns:
            dict with keys ``type``, ``function`` (name, description,
            parameters).
        """
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    def to_anthropic_schema(self) -> dict[str, Any]:
        """Return an Anthropic tool-use schema dict.

        Returns:
            dict with keys ``name``, ``description``, ``input_schema``.
        """
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.parameters,
        }

    def to_dict(self) -> dict[str, Any]:
        """Plain dict representation (useful for JSON serialisation)."""
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters,
        }

    # ------------------------------------------------------------------
    # Repr
    # ------------------------------------------------------------------

    def __repr__(self) -> str:  # pragma: no cover
        return f"ToolSpec(name={self.name!r}, description={self.description!r})"


# ---------------------------------------------------------------------------
# @tool decorator
# ---------------------------------------------------------------------------


def tool(
    description: str,
    *,
    name: str | None = None,
    parameters: dict[str, Any] | None = None,
) -> Callable[[Callable[..., Any]], ToolSpec]:
    """Decorator that wraps a function as a :class:`ToolSpec`.

    Args:
        description: Human-readable description shown to the LLM.
        name: Override the tool name (default: function ``__name__``).
        parameters: Override the JSON-schema ``parameters`` object.
            If omitted, parameters are inferred from type hints.

    Returns:
        A :class:`ToolSpec` instance that is also callable.

    Example::

        @tool("Search the web for current information")
        def search(query: str) -> str:
            return requests.get(f"https://api.search.com?q={query}").text

        @tool("Look up a value in the database", parameters={
            "type": "object",
            "properties": {"key": {"type": "string"}},
            "required": ["key"],
        })
        def db_lookup(key: str) -> str:
            return db[key]
    """

    def decorator(fn: Callable[..., Any]) -> ToolSpec:
        resolved_name = name or fn.__name__
        resolved_params = parameters if parameters is not None else _infer_parameters(fn)
        spec = ToolSpec(
            name=resolved_name,
            fn=fn,
            description=description,
            parameters=resolved_params,
        )
        # Preserve function metadata for introspection
        spec.__name__ = resolved_name  # type: ignore[attr-defined]
        spec.__doc__ = fn.__doc__
        return spec

    return decorator


# ---------------------------------------------------------------------------
# Utility helpers
# ---------------------------------------------------------------------------


def tools_to_dict(specs: list[ToolSpec]) -> dict[str, Callable[..., Any]]:
    """Convert a list of ToolSpecs to the ``{name: callable}`` dict that
    agents accept.

    Args:
        specs: List of :class:`ToolSpec` objects.

    Returns:
        Dict mapping tool name → callable.
    """
    return {s.name: s for s in specs}


def tools_to_openai_schemas(specs: list[ToolSpec]) -> list[dict[str, Any]]:
    """Convert a list of ToolSpecs to OpenAI function-calling schemas.

    Args:
        specs: List of :class:`ToolSpec` objects.

    Returns:
        List of OpenAI-compatible schema dicts.
    """
    return [s.to_openai_schema() for s in specs]
