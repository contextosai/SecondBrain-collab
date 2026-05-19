"""Transform the items list right before each LLM call.

A prompt filter is a callable ``(ctx, agent, items) → items`` (sync or
async) that the runner invokes just before serialising the transcript
for the provider. It is the right place for:

* **Redaction** — strip API keys, PII, secrets from the items the LLM
  sees while keeping the originals in the session
* **Window truncation** — keep only the last N items so the prompt
  stays under the context window
* **Role filtering** — drop ``reasoning`` items from the wire when
  the provider doesn't support them
* **Dynamic system injection** — prepend a fresh system message each
  turn (e.g. with the current vault stats)

Filters do *not* mutate the runtime's transcript — they return a new
list that the runner uses just for the upcoming model call. The
runner's own items list is unaffected, so transcript history stays
truthful.

Compose with :class:`PromptFilterChain`, which applies its filters in
order::

    chain = PromptFilterChain([
        InjectSystemFilter("You are helpful."),
        DropRolesFilter({"reasoning"}),
        TruncateFilter(max_items=20),
    ])
    filtered = await chain.apply(ctx, agent, items)

Built-in filters live below; write your own by subclassing
:class:`PromptFilter` or just passing a plain callable.
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from typing import Protocol

from brain.kernel.agent_definition import AgentDefinition
from brain.kernel.items import MessageItem, RunItem
from brain.kernel.run_context import RunContext

__all__ = [
    "DropRolesFilter",
    "InjectSystemFilter",
    "PromptFilter",
    "PromptFilterChain",
    "PromptFilterFn",
    "RedactPatternFilter",
    "TruncateFilter",
]


PromptFilterFn = Callable[
    [RunContext, AgentDefinition, list[RunItem]],
    "list[RunItem] | Awaitable[list[RunItem]]",
]


class PromptFilter(Protocol):
    """Either a callable or anything with an ``apply`` method."""

    async def apply(
        self, ctx: RunContext, agent: AgentDefinition, items: list[RunItem]
    ) -> list[RunItem]: ...


async def _coerce(
    f: PromptFilter | PromptFilterFn,
    ctx: RunContext,
    agent: AgentDefinition,
    items: list[RunItem],
) -> list[RunItem]:
    if hasattr(f, "apply"):
        out = f.apply(ctx, agent, items)  # type: ignore[union-attr]
    else:
        out = f(ctx, agent, items)
    if inspect.isawaitable(out):
        out = await out
    if not isinstance(out, list):
        raise TypeError(f"prompt filter {f!r} returned {type(out).__name__}, expected list")
    return out


# ---------------------------------------------------------------------------
# Composition
# ---------------------------------------------------------------------------


@dataclass
class PromptFilterChain:
    """Apply a sequence of filters left-to-right."""

    filters: list[PromptFilter | PromptFilterFn] = field(default_factory=list)

    async def apply(
        self, ctx: RunContext, agent: AgentDefinition, items: list[RunItem]
    ) -> list[RunItem]:
        current = list(items)
        for f in self.filters:
            current = await _coerce(f, ctx, agent, current)
        return current


# ---------------------------------------------------------------------------
# Built-ins
# ---------------------------------------------------------------------------


@dataclass
class TruncateFilter:
    """Keep only the most recent ``max_items`` items.

    When ``preserve_first`` is set, the first N items (typically a
    system prompt) are kept verbatim in addition to the tail.
    """

    max_items: int
    preserve_first: int = 0

    async def apply(self, ctx, agent, items):
        if self.max_items <= 0:
            return list(items[: self.preserve_first])
        if len(items) <= self.max_items:
            return list(items)
        head = list(items[: self.preserve_first])
        tail_len = max(0, self.max_items - len(head))
        tail = list(items[-tail_len:]) if tail_len else []
        return head + tail


@dataclass
class DropRolesFilter:
    """Drop items whose ``kind`` is in ``roles``.

    Acceptable kind names are the literals from
    :class:`brain.kernel.items.RunItemKind`. Useful for stripping
    reasoning or guardrail items the provider can't ingest.
    """

    roles: set[str] = field(default_factory=set)

    async def apply(self, ctx, agent, items):
        return [it for it in items if it.kind not in self.roles]


@dataclass
class InjectSystemFilter:
    """Prepend a system :class:`MessageItem` each turn.

    ``content`` can be a literal string or a callable
    ``(ctx, agent) → str`` (sync or async) for dynamic prompts. Set
    ``replace_existing=True`` to drop any pre-existing system items
    before injecting; the default is to add on top.
    """

    content: "str | Callable[[RunContext, AgentDefinition], str | Awaitable[str]]"
    replace_existing: bool = False

    async def apply(self, ctx, agent, items):
        if isinstance(self.content, str):
            text = self.content
        else:
            text = self.content(ctx, agent)
            if inspect.isawaitable(text):
                text = await text
        out = list(items)
        if self.replace_existing:
            out = [it for it in out if not (isinstance(it, MessageItem) and it.role == "system")]
        out.insert(0, MessageItem(agent_name=agent.name, content=text, role="system"))
        return out


@dataclass
class RedactPatternFilter:
    """Redact every regex match in user/assistant content.

    The replacement is applied per item, not across the whole
    transcript, so anchors and line-boundary patterns behave
    predictably. The original items are *not* mutated — copies with
    redacted content take their place in the returned list.
    """

    patterns: Iterable[str | re.Pattern[str]]
    replacement: str = "[redacted]"

    def __post_init__(self) -> None:
        self._compiled: list[re.Pattern[str]] = [
            p if isinstance(p, re.Pattern) else re.compile(p) for p in self.patterns
        ]

    async def apply(self, ctx, agent, items):
        out: list[RunItem] = []
        for it in items:
            text: str | None = getattr(it, "content", None)
            if not isinstance(text, str):
                out.append(it)
                continue
            redacted = text
            for pat in self._compiled:
                redacted = pat.sub(self.replacement, redacted)
            if redacted == text:
                out.append(it)
                continue
            # Build a shallow copy of the item with redacted content.
            replacement_item = _replace_content(it, redacted)
            out.append(replacement_item)
        return out


def _replace_content(item: RunItem, new_content: str) -> RunItem:
    """Return a copy of *item* with its ``content`` set to *new_content*."""
    from dataclasses import replace

    if not hasattr(item, "content"):
        return item
    return replace(item, content=new_content)  # type: ignore[arg-type]
