"""Tiny templating engine for system prompts.

When an agent's instructions need a dash of runtime context — the
current date, the active user, the vault stats — embedding string
formatting inside a callable is workable but quickly clutters. This
module gives you a focused, dependency-free template:

* ``{{ var }}`` is replaced with ``str(value)``
* ``{{ var | upper }}`` and a handful of other filters work the same way
* values can be literals, callables, or sync/async callables (awaited
  lazily, so an expensive context fetch only runs if the template uses
  the variable)
* required variables that are missing raise :class:`PromptRenderError`
  with the variable name — no silent ``{{ var }}`` left in output

Partials let you define reusable snippets (a "tool list" block, a
"safety reminders" block) and reference them via ``{% include name %}``.

The template grammar is intentionally tiny — no loops, no conditionals,
no expressions. Anything richer should live in code.

Example::

    from brain.kernel.prompt_template import PromptTemplate

    tpl = PromptTemplate(
        "You are {{ role }}. The vault has {{ vault_size }} notes. "
        "Today is {{ today }}."
    )
    text = await tpl.render({
        "role": "a research assistant",
        "vault_size": 1245,
        "today": lambda: date.today().isoformat(),
    })
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

__all__ = ["PromptRenderError", "PromptTemplate"]


_VAR_PATTERN = re.compile(r"\{\{\s*([\w.]+)(?:\s*\|\s*([\w]+))?\s*\}\}")
_INCLUDE_PATTERN = re.compile(r"\{%\s*include\s+([\w.]+)\s*%\}")


class PromptRenderError(ValueError):
    """Raised when a template references a missing variable or filter."""


_FILTERS: dict[str, Callable[[Any], str]] = {
    "upper": lambda v: str(v).upper(),
    "lower": lambda v: str(v).lower(),
    "strip": lambda v: str(v).strip(),
    "trim": lambda v: str(v).strip(),
    "json": __import__("json").dumps,
    "len": lambda v: str(len(v)),
}


@dataclass
class PromptTemplate:
    """A render-once template with named partials.

    ``partials`` maps a name to either a literal string or another
    :class:`PromptTemplate` (recursively rendered with the same
    variable scope). Cycles between partials raise
    :class:`PromptRenderError`.
    """

    source: str
    partials: dict[str, "str | PromptTemplate"] = field(default_factory=dict)

    async def render(self, variables: Mapping[str, Any]) -> str:
        """Render the template, awaiting any callable values lazily."""
        return await _render(self.source, variables, self.partials, _stack=[])

    def render_sync(self, variables: Mapping[str, Any]) -> str:
        """Like :meth:`render` but rejects async callable values up front."""
        for key, value in variables.items():
            if inspect.iscoroutinefunction(value):
                raise PromptRenderError(
                    f"variable {key!r} is async; use render() (the async variant) instead"
                )
        # Run the rendering loop on a fresh event loop slice.
        import asyncio

        return asyncio.run(self.render(variables))


async def _render(
    source: str,
    variables: Mapping[str, Any],
    partials: Mapping[str, "str | PromptTemplate"],
    *,
    _stack: list[str],
) -> str:
    # Inline includes first so the variable pass sees fully expanded text.
    expanded = await _expand_includes(source, variables, partials, _stack=_stack)
    # Resolve {{ var [| filter] }} references.
    out_parts: list[str] = []
    last = 0
    for match in _VAR_PATTERN.finditer(expanded):
        out_parts.append(expanded[last : match.start()])
        name = match.group(1)
        filter_name = match.group(2)
        value = await _resolve_variable(name, variables)
        if filter_name is not None:
            if filter_name not in _FILTERS:
                raise PromptRenderError(f"unknown filter {filter_name!r} on variable {name!r}")
            out_parts.append(_FILTERS[filter_name](value))
        else:
            out_parts.append(str(value))
        last = match.end()
    out_parts.append(expanded[last:])
    return "".join(out_parts)


async def _expand_includes(
    source: str,
    variables: Mapping[str, Any],
    partials: Mapping[str, "str | PromptTemplate"],
    *,
    _stack: list[str],
) -> str:
    def _matches() -> list[re.Match[str]]:
        return list(_INCLUDE_PATTERN.finditer(source))

    matches = _matches()
    if not matches:
        return source
    parts: list[str] = []
    last = 0
    for match in matches:
        parts.append(source[last : match.start()])
        name = match.group(1)
        if name in _stack:
            raise PromptRenderError(f"partial cycle detected including {name!r} (stack={_stack!r})")
        if name not in partials:
            raise PromptRenderError(f"unknown partial {name!r}")
        partial = partials[name]
        if isinstance(partial, PromptTemplate):
            rendered = await _render(
                partial.source, variables, {**partials, **partial.partials}, _stack=[*_stack, name]
            )
        else:
            rendered = await _render(partial, variables, partials, _stack=[*_stack, name])
        parts.append(rendered)
        last = match.end()
    parts.append(source[last:])
    return "".join(parts)


async def _resolve_variable(name: str, variables: Mapping[str, Any]) -> Any:
    if "." in name:
        head, *rest = name.split(".")
        if head not in variables:
            raise PromptRenderError(f"missing variable {head!r} (referenced as {name!r})")
        value: Any = variables[head]
        for key in rest:
            try:
                value = value[key] if isinstance(value, Mapping) else getattr(value, key)
            except (KeyError, AttributeError) as exc:
                raise PromptRenderError(f"cannot resolve {name!r}: missing {key!r}") from exc
        return await _maybe_call(value)
    if name not in variables:
        raise PromptRenderError(f"missing variable {name!r}")
    return await _maybe_call(variables[name])


async def _maybe_call(value: Any) -> Any:
    if callable(value):
        result = value()
        if inspect.isawaitable(result):
            result = await result
        return result
    return value
