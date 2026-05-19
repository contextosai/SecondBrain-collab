"""Human-in-the-loop approval flow for sensitive tool calls.

A tool can be marked as requiring approval — for instance "send email"
or "execute SQL against prod" — and the runtime then pauses the run,
emits an :class:`ApprovalRequest`, and waits for an
:class:`ApprovalResponse` before executing the call. Pending requests
live in an :class:`ApprovalRegistry` keyed by ``call_id`` so a
front-end (CLI, web UI, Slack message) can fetch them, present them
to a human, and post back a decision.

Three policy shapes are supported:

* :class:`AlwaysApproval` — every call to this tool needs approval
* :class:`NeverApproval` — never asks (the default for read-only tools)
* :class:`PredicateApproval` — arbitrary callable
  ``(tool_name, arguments, ctx) → bool | Awaitable[bool]``
* :class:`MappingApproval` — per-tool dict, with a default fallback

Use :func:`approval_policy_from` to coerce any of the simple shapes
(bool, callable, mapping) into the right policy object — handy for
config files.

Example::

    from brain.kernel.approvals import (
        ApprovalRegistry,
        approval_policy_from,
        ApprovalDecision,
    )

    registry = ApprovalRegistry(policy=approval_policy_from({
        "shell.exec": True,
        "vault.write": True,
        "*": False,
    }))

    needs_approval = await registry.needs_approval(ctx, "shell.exec", {"cmd": "ls"})
    if needs_approval:
        req = registry.create_request(
            tool_name="shell.exec", arguments={"cmd": "ls"}, call_id="c1"
        )
        # ... show req to human, get decision back ...
        registry.resolve(req.call_id, ApprovalDecision.APPROVE, note="ack")
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import uuid4

from brain.kernel.run_context import RunContext

__all__ = [
    "AlwaysApproval",
    "ApprovalDecision",
    "ApprovalPolicy",
    "ApprovalRegistry",
    "ApprovalRequest",
    "ApprovalResponse",
    "ApprovalTimeout",
    "MappingApproval",
    "NeverApproval",
    "PredicateApproval",
    "approval_policy_from",
]


class ApprovalDecision(str, Enum):
    APPROVE = "approve"
    REJECT = "reject"


class ApprovalTimeout(TimeoutError):
    """Raised by :meth:`ApprovalRegistry.wait_for` when the deadline elapses."""


@dataclass(frozen=True)
class ApprovalRequest:
    """A pending request for human approval of a tool call."""

    call_id: str
    tool_name: str
    arguments: Mapping[str, Any]
    agent_name: str | None = None
    reason: str | None = None
    requested_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


@dataclass(frozen=True)
class ApprovalResponse:
    """A human's decision about an :class:`ApprovalRequest`."""

    call_id: str
    decision: ApprovalDecision
    note: str | None = None
    decided_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    @property
    def approved(self) -> bool:
        return self.decision is ApprovalDecision.APPROVE


# ---------------------------------------------------------------------------
# Policies
# ---------------------------------------------------------------------------


class ApprovalPolicy:
    """Base class — override :meth:`needs_approval`."""

    async def needs_approval(
        self, ctx: RunContext, tool_name: str, arguments: Mapping[str, Any]
    ) -> bool:
        raise NotImplementedError


class AlwaysApproval(ApprovalPolicy):
    async def needs_approval(self, ctx, tool_name, arguments) -> bool:
        return True


class NeverApproval(ApprovalPolicy):
    async def needs_approval(self, ctx, tool_name, arguments) -> bool:
        return False


PredicateFn = Callable[[str, Mapping[str, Any], RunContext], "bool | Awaitable[bool]"]


@dataclass
class PredicateApproval(ApprovalPolicy):
    """Wrap a sync or async predicate."""

    predicate: PredicateFn

    async def needs_approval(self, ctx, tool_name, arguments) -> bool:
        result = self.predicate(tool_name, arguments, ctx)
        if inspect.isawaitable(result):
            result = await result
        return bool(result)


@dataclass
class MappingApproval(ApprovalPolicy):
    """Per-tool decisions with a default fallback.

    Keys are tool names; values are bool, predicate, or another
    :class:`ApprovalPolicy`. The literal key ``"*"`` is used when no
    other key matches.
    """

    rules: dict[str, "bool | PredicateFn | ApprovalPolicy"]

    async def needs_approval(self, ctx, tool_name, arguments) -> bool:
        rule = self.rules.get(tool_name, self.rules.get("*", False))
        return await _evaluate_rule(rule, ctx, tool_name, arguments)


async def _evaluate_rule(
    rule: "bool | PredicateFn | ApprovalPolicy",
    ctx: RunContext,
    tool_name: str,
    arguments: Mapping[str, Any],
) -> bool:
    if isinstance(rule, bool):
        return rule
    if isinstance(rule, ApprovalPolicy):
        return await rule.needs_approval(ctx, tool_name, arguments)
    if callable(rule):
        result = rule(tool_name, arguments, ctx)
        if inspect.isawaitable(result):
            result = await result
        return bool(result)
    raise TypeError(f"approval rule must be bool, callable, or ApprovalPolicy; got {type(rule)!r}")


def approval_policy_from(
    value: "bool | PredicateFn | Mapping[str, Any] | ApprovalPolicy",
) -> ApprovalPolicy:
    """Coerce config-friendly shapes into an :class:`ApprovalPolicy`."""
    if isinstance(value, ApprovalPolicy):
        return value
    if isinstance(value, bool):
        return AlwaysApproval() if value else NeverApproval()
    if isinstance(value, Mapping):
        return MappingApproval(rules=dict(value))
    if callable(value):
        return PredicateApproval(predicate=value)
    raise TypeError(
        f"approval_policy_from: expected bool, callable, Mapping, or ApprovalPolicy; got {type(value)!r}"
    )


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


class ApprovalRegistry:
    """Holds pending approval requests and routes decisions back.

    Thread-safe for single-event-loop use; not designed for cross-loop
    sharing. Each pending request has an :class:`asyncio.Event` that
    wakes up the awaiting tool call site when a decision posts.
    """

    def __init__(self, *, policy: ApprovalPolicy | None = None) -> None:
        self.policy: ApprovalPolicy = policy or NeverApproval()
        self._pending: dict[str, ApprovalRequest] = {}
        self._responses: dict[str, ApprovalResponse] = {}
        self._events: dict[str, asyncio.Event] = {}

    async def needs_approval(
        self, ctx: RunContext, tool_name: str, arguments: Mapping[str, Any]
    ) -> bool:
        return await self.policy.needs_approval(ctx, tool_name, arguments)

    def create_request(
        self,
        *,
        tool_name: str,
        arguments: Mapping[str, Any],
        call_id: str | None = None,
        agent_name: str | None = None,
        reason: str | None = None,
    ) -> ApprovalRequest:
        cid = call_id or uuid4().hex
        if cid in self._pending or cid in self._responses:
            raise ValueError(f"approval call_id {cid!r} already exists")
        req = ApprovalRequest(
            call_id=cid,
            tool_name=tool_name,
            arguments=dict(arguments),
            agent_name=agent_name,
            reason=reason,
        )
        self._pending[cid] = req
        self._events[cid] = asyncio.Event()
        return req

    def pending(self) -> list[ApprovalRequest]:
        return list(self._pending.values())

    def get(self, call_id: str) -> ApprovalRequest | None:
        return self._pending.get(call_id)

    def resolve(
        self,
        call_id: str,
        decision: ApprovalDecision,
        *,
        note: str | None = None,
    ) -> ApprovalResponse:
        """Post a decision; wakes up any awaiter for ``call_id``."""
        if call_id not in self._pending:
            raise KeyError(f"no pending approval for call_id {call_id!r}")
        response = ApprovalResponse(call_id=call_id, decision=decision, note=note)
        self._responses[call_id] = response
        self._pending.pop(call_id, None)
        event = self._events.pop(call_id, None)
        if event is not None:
            event.set()
        return response

    async def wait_for(self, call_id: str, *, timeout: float | None = None) -> ApprovalResponse:
        """Block until a decision posts for ``call_id`` (or timeout)."""
        if call_id in self._responses:
            return self._responses[call_id]
        event = self._events.get(call_id)
        if event is None:
            raise KeyError(f"no pending approval for call_id {call_id!r}")
        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
        except asyncio.TimeoutError as exc:
            raise ApprovalTimeout(f"approval timed out for call_id {call_id!r}") from exc
        return self._responses[call_id]

    def snapshot(self) -> dict[str, Any]:
        """Serialise pending+resolved approvals for checkpointing."""
        return {
            "pending": [
                {
                    "call_id": req.call_id,
                    "tool_name": req.tool_name,
                    "arguments": dict(req.arguments),
                    "agent_name": req.agent_name,
                    "reason": req.reason,
                    "requested_at": req.requested_at,
                }
                for req in self._pending.values()
            ],
            "responses": [
                {
                    "call_id": resp.call_id,
                    "decision": resp.decision.value,
                    "note": resp.note,
                    "decided_at": resp.decided_at,
                }
                for resp in self._responses.values()
            ],
        }

    def load(self, data: Mapping[str, Any]) -> None:
        """Rehydrate state produced by :meth:`snapshot`.

        Wakes up any awaiters for previously-resolved approvals; new
        pending entries get fresh :class:`asyncio.Event` instances so
        a fresh runtime can post decisions to them.
        """
        for req_data in data.get("pending", []):
            req = ApprovalRequest(
                call_id=req_data["call_id"],
                tool_name=req_data["tool_name"],
                arguments=dict(req_data["arguments"]),
                agent_name=req_data.get("agent_name"),
                reason=req_data.get("reason"),
                requested_at=req_data.get("requested_at", datetime.now(timezone.utc).isoformat()),
            )
            self._pending[req.call_id] = req
            self._events[req.call_id] = asyncio.Event()
        for resp_data in data.get("responses", []):
            resp = ApprovalResponse(
                call_id=resp_data["call_id"],
                decision=ApprovalDecision(resp_data["decision"]),
                note=resp_data.get("note"),
                decided_at=resp_data.get("decided_at", datetime.now(timezone.utc).isoformat()),
            )
            self._responses[resp.call_id] = resp
