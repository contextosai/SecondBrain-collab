"""Serializable snapshot of an in-progress agent run.

Captures everything needed to resume a run from where it left off —
typically because a tool needs human approval, the user wants to
pause the conversation, or the runtime crashed and we want to retry
without re-executing earlier turns.

The snapshot is a plain JSON-able dict so it can be persisted to
SQLite, a file, S3, or wherever. It includes a ``schema_version``
field so future changes can be migrated explicitly rather than
silently corrupting old snapshots.

What's captured
---------------

* ``current_agent`` — name of the active agent at snapshot time
* ``run_id`` / ``trace_id`` / ``session_id`` — propagated from
  :class:`RunContext`
* ``items`` — full transcript of :class:`RunItem` instances
* ``budget`` — current consumption snapshot (tool calls, tokens,
  latency, cost)
* ``pending_approvals`` — snapshot of any
  :class:`~brain.kernel.approvals.ApprovalRegistry`
* ``turn_count`` — turns completed so far
* ``metadata`` — free-form extra state the runtime wants to round-trip

The class itself only knows how to round-trip — it deliberately does
*not* know how to drive an agent. The runtime calling
:meth:`RunState.resume_into` is responsible for re-attaching to a
live context, replaying the items, and continuing from there.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping

from brain.kernel.items import (
    GuardrailItem,
    HandoffItem,
    MessageItem,
    ReasoningItem,
    RunItem,
    ToolCallItem,
    ToolOutputItem,
    UserMessageItem,
)
from brain.kernel.run_context import RunBudget, RunContext

__all__ = [
    "RunState",
    "RunStateError",
    "RunStateVersion",
    "SCHEMA_VERSION",
]


SCHEMA_VERSION = "1.0"


class RunStateError(ValueError):
    """Raised on schema-version mismatch or malformed snapshot input."""


class RunStateVersion(str):
    """Marker type — a schema version string from a snapshot."""


_ITEM_KIND_TO_CLASS: dict[str, type] = {
    "user_message": UserMessageItem,
    "message": MessageItem,
    "tool_call": ToolCallItem,
    "tool_output": ToolOutputItem,
    "handoff": HandoffItem,
    "reasoning": ReasoningItem,
    "guardrail": GuardrailItem,
}


def _serialise_item(item: RunItem) -> dict[str, Any]:
    return {
        "kind": item.kind,
        "agent_name": item.agent_name,
        "raw": item.raw,
        "created_at": item.created_at,
        # Per-kind fields below.
        **{
            k: v
            for k, v in item.__dict__.items()
            if k not in {"kind", "agent_name", "raw", "created_at"}
        },
    }


def _deserialise_item(payload: Mapping[str, Any]) -> RunItem:
    kind = payload.get("kind")
    if kind not in _ITEM_KIND_TO_CLASS:
        raise RunStateError(f"unknown run-item kind {kind!r}")
    cls = _ITEM_KIND_TO_CLASS[kind]
    # Drop the discriminator; everything else is a constructor arg.
    fields = {k: v for k, v in payload.items() if k != "kind"}
    return cls(**fields)


def _serialise_budget(budget: RunBudget) -> dict[str, Any]:
    return budget.to_dict()


def _deserialise_budget(data: Mapping[str, Any]) -> RunBudget:
    """Rehydrate a :class:`RunBudget` from its dict form.

    Unknown keys are ignored so older snapshots keep loading after new
    fields are added.
    """
    valid = {
        "max_tool_calls",
        "max_retries_per_tool",
        "max_prompt_tokens",
        "max_latency_ms",
        "max_cost_usd_cents",
        "thinking_budget_tokens",
        "tool_calls_used",
        "prompt_tokens_used",
        "latency_ms_used",
        "cost_usd_cents_used",
    }
    kwargs = {k: v for k, v in data.items() if k in valid}
    return RunBudget(**kwargs)


@dataclass
class RunState:
    """A snapshot of an in-progress run."""

    schema_version: str = SCHEMA_VERSION
    run_id: str = ""
    trace_id: str = ""
    session_id: str | None = None
    current_agent: str = ""
    turn_count: int = 0
    items: list[RunItem] = field(default_factory=list)
    budget: RunBudget = field(default_factory=RunBudget)
    pending_approvals: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)
    saved_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    # ------------------------------------------------------------------
    # Constructors
    # ------------------------------------------------------------------

    @classmethod
    def capture(
        cls,
        ctx: RunContext,
        *,
        current_agent: str,
        items: list[RunItem],
        turn_count: int = 0,
        pending_approvals: Mapping[str, Any] | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> "RunState":
        """Build a snapshot from the live context + transcript."""
        return cls(
            run_id=getattr(ctx, "run_id", "") or "",
            trace_id=getattr(ctx, "trace_id", "") or "",
            session_id=getattr(ctx, "session_id", None),
            current_agent=current_agent,
            turn_count=turn_count,
            items=list(items),
            budget=getattr(ctx, "budget", RunBudget()) or RunBudget(),
            pending_approvals=dict(pending_approvals or {}),
            metadata=dict(metadata or {}),
        )

    # ------------------------------------------------------------------
    # Serialisation
    # ------------------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "run_id": self.run_id,
            "trace_id": self.trace_id,
            "session_id": self.session_id,
            "current_agent": self.current_agent,
            "turn_count": self.turn_count,
            "saved_at": self.saved_at,
            "items": [_serialise_item(it) for it in self.items],
            "budget": _serialise_budget(self.budget),
            "pending_approvals": dict(self.pending_approvals),
            "metadata": dict(self.metadata),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "RunState":
        version = data.get("schema_version")
        if version != SCHEMA_VERSION:
            raise RunStateError(
                f"unsupported run-state schema version {version!r}; expected {SCHEMA_VERSION!r}"
            )
        items = [_deserialise_item(it) for it in data.get("items", [])]
        budget = _deserialise_budget(data.get("budget", {}))
        return cls(
            schema_version=version,
            run_id=data.get("run_id", ""),
            trace_id=data.get("trace_id", ""),
            session_id=data.get("session_id"),
            current_agent=data.get("current_agent", ""),
            turn_count=int(data.get("turn_count", 0)),
            items=items,
            budget=budget,
            pending_approvals=dict(data.get("pending_approvals", {})),
            metadata=dict(data.get("metadata", {})),
            saved_at=data.get("saved_at", datetime.now(timezone.utc).isoformat()),
        )

    @classmethod
    def from_json(cls, payload: str) -> "RunState":
        try:
            data = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise RunStateError(f"malformed run-state JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise RunStateError("run-state JSON must decode to an object")
        return cls.from_dict(data)

    # ------------------------------------------------------------------
    # Resume helpers
    # ------------------------------------------------------------------

    def resume_into(self, ctx: RunContext) -> None:
        """Mutate *ctx* in place so it reflects the saved budget.

        The runtime is responsible for re-attaching the transcript
        (``self.items``) to its working memory and re-activating
        ``self.current_agent`` — this only restores the consumption
        counters so the budget enforcer doesn't grant tokens the run
        already spent.
        """
        target = getattr(ctx, "budget", None)
        if target is None:
            return
        # Mutate atomically through the existing budget API so the
        # internal lock keeps consistent state.
        with target._lock:
            target.max_tool_calls = self.budget.max_tool_calls
            target.max_retries_per_tool = self.budget.max_retries_per_tool
            target.max_prompt_tokens = self.budget.max_prompt_tokens
            target.max_latency_ms = self.budget.max_latency_ms
            target.max_cost_usd_cents = self.budget.max_cost_usd_cents
            target.thinking_budget_tokens = self.budget.thinking_budget_tokens
            target.tool_calls_used = self.budget.tool_calls_used
            target.prompt_tokens_used = self.budget.prompt_tokens_used
            target.latency_ms_used = self.budget.latency_ms_used
            target.cost_usd_cents_used = self.budget.cost_usd_cents_used
