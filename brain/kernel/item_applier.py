"""Pure-function applier registry that folds an item stream into state.

The killer abstraction for a typed-item session log: every consumer
(thread-metadata view, search index, audit log, replay) can register a
tiny pure function ``(state, item, envelope) -> state'`` and stay
coherent with the canonical stream without having to reach into the
runner.

The registry is a dispatch table keyed by
:data:`brain.kernel.items.RunItemKind`; one applier per kind is the
contract. Multiple consumers stack their *own* registries; the registry
itself never assumes ownership of any particular state shape — it's
just a routing layer.

Design choices
--------------

* **Pure functions.** Appliers must not perform I/O or mutate the
  input ``state`` dict. They return a new (or shallowly-mutated)
  state dict. Tests rely on this.
* **Identity on unknown kinds.** A registry without an applier for a
  given kind passes the state through unchanged. This means a new
  item type doesn't crash old consumers — they ignore what they don't
  recognise.
* **One applier per kind.** Multiple registrations replace, they don't
  stack. Stacking would make ordering load-bearing and turn the
  registry into an ad-hoc framework. Compose at the *registry* layer
  instead — make a new registry, register the composite function.
* **No exception swallowing.** A buggy applier raises out of
  :meth:`apply`. Callers decide whether to skip-and-log or abort —
  this module has no opinion.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from brain.kernel.event_envelope import EventEnvelope
from brain.kernel.items import (
    AgentMetadataItem,
    CompactionItem,
    ErrorItem,
    ForkItem,
    SubagentStartItem,
    SubagentStopItem,
    ToolCallItem,
    TurnContextItem,
    RunItem,
)

__all__ = [
    "ItemApplier",
    "ItemApplierRegistry",
    "default_metadata_appliers",
    "replay_to_state",
]


# An applier takes the current derived state, the item just observed,
# and the envelope that came with it, and returns the new derived
# state. The Callable type alias keeps signature drift surface-able.
ItemApplier = Callable[[dict[str, Any], RunItem, EventEnvelope], dict[str, Any]]


@dataclass
class ItemApplierRegistry:
    """Map ``RunItemKind`` → :data:`ItemApplier`. Dispatch lookup is O(1).

    Construct empty (``ItemApplierRegistry()``) for full control, or
    call :func:`default_metadata_appliers` to get a registry pre-loaded
    with the appliers SecondBrain ships for thread-metadata views.
    """

    _appliers: dict[str, ItemApplier] = field(default_factory=dict)

    def register(self, kind: str, applier: ItemApplier) -> None:
        """Bind ``applier`` to ``kind``.

        Replaces any previous binding for the same kind — registrations
        do not stack. Pass ``None`` to remove a binding via
        :meth:`unregister`.
        """
        if not kind:
            raise ValueError("kind must be a non-empty string")
        if applier is None:
            raise ValueError("applier must be a callable; use unregister(kind) to remove")
        self._appliers[kind] = applier

    def unregister(self, kind: str) -> None:
        """Drop the applier for ``kind``. Idempotent."""
        self._appliers.pop(kind, None)

    def has(self, kind: str) -> bool:
        return kind in self._appliers

    def kinds(self) -> list[str]:
        return sorted(self._appliers.keys())

    def apply(
        self, state: dict[str, Any], item: RunItem, envelope: EventEnvelope
    ) -> dict[str, Any]:
        """Dispatch to the applier for ``item.kind``; identity if none registered."""
        applier = self._appliers.get(item.kind)
        if applier is None:
            return state
        return applier(state, item, envelope)


# ---------------------------------------------------------------------------
# Default appliers — derive thread metadata from the canonical stream
# ---------------------------------------------------------------------------


def _apply_turn_context(
    state: dict[str, Any], item: RunItem, envelope: EventEnvelope
) -> dict[str, Any]:
    assert isinstance(item, TurnContextItem)
    state["model"] = item.model
    state["cwd"] = item.cwd
    state["safety_mode"] = item.safety_mode
    if item.budget_max_turns is not None:
        state["budget_max_turns"] = item.budget_max_turns
    if item.budget_max_tool_calls is not None:
        state["budget_max_tool_calls"] = item.budget_max_tool_calls
    if item.metadata:
        # Shallow-merge — the latest turn wins on per-key conflicts.
        merged = dict(state.get("turn_metadata") or {})
        merged.update(item.metadata)
        state["turn_metadata"] = merged
    return state


def _apply_agent_metadata(
    state: dict[str, Any], item: RunItem, envelope: EventEnvelope
) -> dict[str, Any]:
    assert isinstance(item, AgentMetadataItem)
    state["current_agent"] = item.agent_name
    # Preserve raw lists rather than sets so insertion order is
    # observable (deterministic snapshots are easier to diff).
    state["tools"] = list(item.tools)
    state["handoffs"] = list(item.handoffs)
    if item.agent_version is not None:
        state["agent_version"] = item.agent_version
    if item.output_schema_name is not None:
        state["output_schema_name"] = item.output_schema_name
    return state


def _apply_tool_call(
    state: dict[str, Any], item: RunItem, envelope: EventEnvelope
) -> dict[str, Any]:
    assert isinstance(item, ToolCallItem)
    state["tool_call_count"] = int(state.get("tool_call_count", 0)) + 1
    # Track *which* tools were called — useful for "what does this
    # session do?" introspection without scanning every item again.
    seen = list(state.get("tools_invoked") or [])
    if item.tool_name and item.tool_name not in seen:
        seen.append(item.tool_name)
        state["tools_invoked"] = seen
    return state


def _apply_compaction(
    state: dict[str, Any], item: RunItem, envelope: EventEnvelope
) -> dict[str, Any]:
    assert isinstance(item, CompactionItem)
    # original_range is inclusive on both ends.
    state["last_compaction_seq"] = item.original_range[1]
    state["compaction_count"] = int(state.get("compaction_count", 0)) + 1
    return state


def _apply_error(state: dict[str, Any], item: RunItem, envelope: EventEnvelope) -> dict[str, Any]:
    assert isinstance(item, ErrorItem)
    errors = list(state.get("errors") or [])
    errors.append(
        {
            "seq": envelope.seq,
            "ts": envelope.ts,
            "kind": item.error_kind,
            "message": item.message,
            "retryable": item.retryable,
        }
    )
    state["errors"] = errors
    return state


def _apply_fork(state: dict[str, Any], item: RunItem, envelope: EventEnvelope) -> dict[str, Any]:
    assert isinstance(item, ForkItem)
    state["forked_from"] = item.forked_from_session_id
    state["forked_at_seq"] = item.forked_at_seq
    return state


def _apply_subagent_start(
    state: dict[str, Any], item: RunItem, envelope: EventEnvelope
) -> dict[str, Any]:
    assert isinstance(item, SubagentStartItem)
    active = dict(state.get("active_subagents") or {})
    active[item.subagent_session_id] = item.subagent_name
    state["active_subagents"] = active
    return state


def _apply_subagent_stop(
    state: dict[str, Any], item: RunItem, envelope: EventEnvelope
) -> dict[str, Any]:
    assert isinstance(item, SubagentStopItem)
    active = dict(state.get("active_subagents") or {})
    active.pop(item.subagent_session_id, None)
    state["active_subagents"] = active
    state["subagent_run_count"] = int(state.get("subagent_run_count", 0)) + 1
    return state


def default_metadata_appliers() -> ItemApplierRegistry:
    """Registry pre-populated with the appliers SecondBrain ships.

    Derived state shape (every key is optional — appears only after the
    corresponding item is observed):

    * ``model``, ``cwd``, ``safety_mode``, ``budget_max_turns``,
      ``budget_max_tool_calls``, ``turn_metadata`` — from
      :class:`TurnContextItem`.
    * ``current_agent``, ``tools``, ``handoffs``, ``agent_version``,
      ``output_schema_name`` — from :class:`AgentMetadataItem`.
    * ``tool_call_count``, ``tools_invoked`` — from
      :class:`ToolCallItem`.
    * ``last_compaction_seq``, ``compaction_count`` — from
      :class:`CompactionItem`.
    * ``errors`` (append-only list of ``{seq, ts, kind, message,
      retryable}``) — from :class:`ErrorItem`.
    * ``forked_from``, ``forked_at_seq`` — from :class:`ForkItem`.
    * ``active_subagents`` (dict mapping ``subagent_session_id`` →
      name), ``subagent_run_count`` — from :class:`SubagentStartItem`
      / :class:`SubagentStopItem`.
    """
    registry = ItemApplierRegistry()
    registry.register("turn_context", _apply_turn_context)
    registry.register("agent_metadata", _apply_agent_metadata)
    registry.register("tool_call", _apply_tool_call)
    registry.register("compaction", _apply_compaction)
    registry.register("error", _apply_error)
    registry.register("fork", _apply_fork)
    registry.register("subagent_start", _apply_subagent_start)
    registry.register("subagent_stop", _apply_subagent_stop)
    return registry


def replay_to_state(
    items: Iterable[tuple[EventEnvelope, RunItem]],
    registry: ItemApplierRegistry,
    *,
    initial: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Fold the registry's appliers over an item stream.

    Items are processed in the order yielded by ``items``. The
    ``initial`` dict (defaults to ``{}``) is the seed for the fold;
    callers can pass a snapshot to resume from. The returned dict is
    the same object that was threaded through every applier — appliers
    that mutate in place are honoured, those that return a fresh dict
    rebind the local accumulator.
    """
    state = dict(initial) if initial else {}
    for envelope, item in items:
        state = registry.apply(state, item, envelope)
    return state
