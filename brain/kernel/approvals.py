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

Audit emission (Wave 2)
-----------------------

When a :class:`SessionProtocol` is attached via
:meth:`ApprovalRegistry.attach_session`, every gated tool call writes
a paired :class:`brain.kernel.items.ApprovalRequestItem` +
:class:`brain.kernel.items.ApprovalDecisionItem` to the session through
``add_enveloped`` with ``source="approval"``. The two items share the
same ``call_id`` so :func:`brain.kernel.items.pair_approvals` can
reconstruct the audit trail. The session is consulted under a lock so
two parallel approvals don't race on seq assignment.

Call-id keying (Wave 2)
-----------------------

The registry has *always* keyed pending entries by ``call_id``. What
Wave 2 adds is:

* :meth:`request` — one-shot helper that takes ``(call_id, tool_name,
  arguments, justification)``, evaluates the policy, emits the audit
  pair, and (for non-trivial policies) blocks until a decision posts.
  Auto-approval policies (``Always``/``Mapping(true)``) short-circuit
  and emit both items in the same envelope batch.
* :meth:`respond` — paired with :meth:`resolve` for clarity; takes
  ``(call_id, tool_name, approved, reason)`` and is what the runner
  calls when a human decision arrives.
* Mapping/Predicate callables can now accept a ``call_id`` first arg
  (introspected via :mod:`inspect.signature`); legacy
  ``(tool_name, args, ctx)`` callables keep working without changes.
* Snapshot/load round-trips the full keying — and tolerantly accepts
  snapshots from a pre-Wave-2 kernel.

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
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from brain.kernel.event_envelope import EnvelopedItem, make_envelope
from brain.kernel.items import ApprovalDecisionItem, ApprovalRequestItem
from brain.kernel.run_context import RunContext

if TYPE_CHECKING:  # pragma: no cover - typing only
    from brain.kernel.session import SessionProtocol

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


_LOG = logging.getLogger(__name__)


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
        result = _call_with_optional_call_id(self.predicate, None, tool_name, arguments, ctx)
        if inspect.isawaitable(result):
            result = await result
        return bool(result)


@dataclass
class MappingApproval(ApprovalPolicy):
    """Per-tool decisions with a default fallback.

    Keys are tool names; values are bool, predicate, or another
    :class:`ApprovalPolicy`. The literal key ``"*"`` is used when no
    other key matches. Callable values may use either the legacy
    ``(tool_name, args, ctx)`` signature or the Wave 2
    ``(call_id, tool_name, args, ctx)`` signature — see
    :func:`_call_with_optional_call_id`.
    """

    rules: dict[str, "bool | PredicateFn | ApprovalPolicy"]

    async def needs_approval(self, ctx, tool_name, arguments) -> bool:
        rule = self.rules.get(tool_name, self.rules.get("*", False))
        return await _evaluate_rule(rule, ctx, tool_name, arguments, call_id=None)


def _call_with_optional_call_id(
    fn: Callable[..., Any],
    call_id: str | None,
    tool_name: str,
    arguments: Mapping[str, Any],
    ctx: RunContext,
) -> Any:
    """Dispatch *fn* with the right arity.

    Back-compat: a callable registered before Wave 2 expected
    ``(tool_name, args, ctx)`` (3 positional). The new signature is
    ``(call_id, tool_name, args, ctx)`` (4 positional). We introspect
    once via :mod:`inspect.signature`; variadic ``*args`` callables get
    the 4-arg form so they can accept whatever's passed.

    Functions whose signatures we cannot read (built-ins, partials with
    confused metadata) fall back to the 3-arg legacy form because the
    overwhelming majority of registered predicates predate Wave 2.
    """
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):  # silent-ok: builtins / odd partials
        return fn(tool_name, arguments, ctx)

    has_varargs = any(p.kind is inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
    # Count positional-ish parameters (excludes keyword-only and
    # explicit ``self``). Plain functions don't bind ``self`` so this
    # is conservative either way.
    positional_kinds = {
        inspect.Parameter.POSITIONAL_ONLY,
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
    }
    positional_count = sum(1 for p in sig.parameters.values() if p.kind in positional_kinds)

    if has_varargs or positional_count >= 4:
        return fn(call_id, tool_name, arguments, ctx)
    return fn(tool_name, arguments, ctx)


async def _evaluate_rule(
    rule: "bool | PredicateFn | ApprovalPolicy",
    ctx: RunContext,
    tool_name: str,
    arguments: Mapping[str, Any],
    *,
    call_id: str | None,
) -> bool:
    if isinstance(rule, bool):
        return rule
    if isinstance(rule, ApprovalPolicy):
        return await rule.needs_approval(ctx, tool_name, arguments)
    if callable(rule):
        result = _call_with_optional_call_id(rule, call_id, tool_name, arguments, ctx)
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

    Wave 2 additions:

    * :meth:`attach_session` — wire a :class:`SessionProtocol` so every
      approval interaction is persisted as a paired
      :class:`ApprovalRequestItem` + :class:`ApprovalDecisionItem`
      with envelope ``source="approval"``.
    * Pending+responses now key on ``(call_id, tool_name)`` to defend
      against an upstream that reuses the same ``call_id`` for two
      different tools in the same run. The legacy
      ``call_id``-only lookups still work — the ``(call_id, tool_name)``
      mapping is the canonical home, and the ``call_id``-only path
      walks it.
    """

    def __init__(self, *, policy: ApprovalPolicy | None = None) -> None:
        self.policy: ApprovalPolicy = policy or NeverApproval()
        self._pending: dict[tuple[str, str], ApprovalRequest] = {}
        self._responses: dict[tuple[str, str], ApprovalResponse] = {}
        self._events: dict[tuple[str, str], asyncio.Event] = {}
        # Session sink for audit emissions. ``None`` means "no audit
        # log" — the registry stays a pure in-memory coordinator.
        self._session: "SessionProtocol | None" = None
        # Externally-injected helpers when the registry is wired into a
        # live run: every emission needs a fresh seq + the run's
        # provenance metadata.
        self._seq_fn: Callable[[], int] | None = None
        self._run_id: str = ""
        self._trace_id: str | None = None
        self._emit_lock = asyncio.Lock()

    # -- audit emission wiring --------------------------------------------

    def attach_session(
        self,
        session: "SessionProtocol",
        *,
        seq_fn: Callable[[], int],
        run_id: str,
        trace_id: str | None = None,
    ) -> None:
        """Wire ``session`` so every approval emits a paired audit record.

        ``seq_fn`` returns the next monotonic seq for the session — the
        runner owns seq allocation so two parallel emission paths
        (approvals, runner tool-call emission) don't race. ``run_id``
        and ``trace_id`` are stamped into every envelope so the audit
        log slots into the same observability backplane as the rest of
        the run's items.
        """
        self._session = session
        self._seq_fn = seq_fn
        self._run_id = run_id
        self._trace_id = trace_id

    def detach_session(self) -> None:
        """Drop the audit-emission wiring; safe to call from teardown."""
        self._session = None
        self._seq_fn = None
        self._run_id = ""
        self._trace_id = None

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
        key = (cid, tool_name)
        if key in self._pending or key in self._responses:
            raise ValueError(f"approval call_id {cid!r} already exists for tool {tool_name!r}")
        req = ApprovalRequest(
            call_id=cid,
            tool_name=tool_name,
            arguments=dict(arguments),
            agent_name=agent_name,
            reason=reason,
        )
        self._pending[key] = req
        self._events[key] = asyncio.Event()
        return req

    def pending(self) -> list[ApprovalRequest]:
        return list(self._pending.values())

    def get(self, call_id: str, tool_name: str | None = None) -> ApprovalRequest | None:
        """Look up a pending request.

        When ``tool_name`` is omitted we fall through any ``call_id``
        match. With Wave 2 keying the ``call_id``-only lookup is still
        single-valued in 99% of cases (the runner mints unique call_ids
        per tool invocation), but a pathological upstream could submit
        two requests with the same ``call_id`` across two tools — pass
        ``tool_name`` to disambiguate in that case.
        """
        if tool_name is not None:
            return self._pending.get((call_id, tool_name))
        for key, req in self._pending.items():
            if key[0] == call_id:
                return req
        return None

    def resolve(
        self,
        call_id: str,
        decision: ApprovalDecision,
        *,
        note: str | None = None,
        tool_name: str | None = None,
    ) -> ApprovalResponse:
        """Post a decision; wakes up any awaiter for ``call_id``.

        ``tool_name`` is optional but recommended — see :meth:`get`.
        """
        key = self._resolve_key(call_id, tool_name, action="resolve")
        response = ApprovalResponse(call_id=call_id, decision=decision, note=note)
        self._responses[key] = response
        self._pending.pop(key, None)
        event = self._events.pop(key, None)
        if event is not None:
            event.set()
        return response

    def respond(
        self,
        call_id: str,
        tool_name: str,
        *,
        approved: bool,
        reason: str | None = None,
    ) -> ApprovalResponse:
        """Wave-2-friendly :meth:`resolve` alias.

        Mirrors the spec's ``respond(call_id, tool_name, approved,
        reason)`` shape so call sites read naturally. Internally this
        is :meth:`resolve` with a bool→Enum coercion and ``tool_name``
        forced.
        """
        decision = ApprovalDecision.APPROVE if approved else ApprovalDecision.REJECT
        return self.resolve(call_id, decision, note=reason, tool_name=tool_name)

    def _resolve_key(self, call_id: str, tool_name: str | None, *, action: str) -> tuple[str, str]:
        """Resolve ``(call_id, tool_name?)`` to the canonical pending key.

        Raises :class:`KeyError` when no match exists, matching the
        pre-Wave-2 :meth:`resolve` contract. When ``tool_name`` is
        omitted and ``call_id`` matches more than one entry we refuse
        to guess — an audit log that pairs the wrong decision with the
        wrong request silently corrupts the trail.
        """
        if tool_name is not None:
            key = (call_id, tool_name)
            if key not in self._pending:
                raise KeyError(f"no pending approval for call_id {call_id!r} / tool {tool_name!r}")
            return key
        matches = [k for k in self._pending if k[0] == call_id]
        if not matches:
            raise KeyError(f"no pending approval for call_id {call_id!r}")
        if len(matches) > 1:
            tools = sorted(k[1] for k in matches)
            raise KeyError(
                f"ambiguous {action!r}: call_id {call_id!r} matches multiple tools "
                f"({tools}); pass tool_name=…"
            )
        return matches[0]

    async def wait_for(
        self,
        call_id: str,
        *,
        timeout: float | None = None,
        tool_name: str | None = None,
    ) -> ApprovalResponse:
        """Block until a decision posts for ``call_id`` (or timeout)."""
        # Hit the response cache via the unambiguous key when we can.
        if tool_name is not None:
            key = (call_id, tool_name)
            if key in self._responses:
                return self._responses[key]
            event = self._events.get(key)
            if event is None:
                raise KeyError(f"no pending approval for call_id {call_id!r} / tool {tool_name!r}")
        else:
            # Walk both maps; raise if we'd have to guess between
            # tools (same disambiguation rule as :meth:`resolve`).
            resp_matches = [k for k in self._responses if k[0] == call_id]
            if len(resp_matches) > 1:
                tools = sorted(k[1] for k in resp_matches)
                raise KeyError(
                    f"ambiguous 'wait_for': call_id {call_id!r} resolved for "
                    f"multiple tools ({tools}); pass tool_name=…"
                )
            if resp_matches:
                return self._responses[resp_matches[0]]
            pending_matches = [k for k in self._events if k[0] == call_id]
            if len(pending_matches) > 1:
                tools = sorted(k[1] for k in pending_matches)
                raise KeyError(
                    f"ambiguous 'wait_for': call_id {call_id!r} matches multiple "
                    f"tools ({tools}); pass tool_name=…"
                )
            if not pending_matches:
                raise KeyError(f"no pending approval for call_id {call_id!r}")
            key = pending_matches[0]
            event = self._events[key]
        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
        except asyncio.TimeoutError as exc:
            raise ApprovalTimeout(f"approval timed out for call_id {call_id!r}") from exc
        return self._responses[key]

    # -- one-shot request flow (Wave 2) -----------------------------------

    async def request(
        self,
        *,
        call_id: str,
        tool_name: str,
        arguments: Mapping[str, Any],
        ctx: RunContext,
        agent_name: str | None = None,
        justification: str | None = None,
        timeout: float | None = None,
        auto_decision: ApprovalDecision | None = None,
    ) -> ApprovalResponse:
        """High-level helper: evaluate policy, gate, emit audit pair, return.

        ``needs_approval`` is *False* → the run never paused and no
        audit row is emitted; we return a synthesised
        :class:`ApprovalResponse` with ``approver="policy:never"``.

        Otherwise we *always* await a decision — every approval policy
        in this kernel describes whether a call *needs* an approval,
        not whether one should be auto-granted. The decision arrives
        through :meth:`resolve` (or its alias :meth:`respond`) from a
        human, a CI hook, or an automated agent. ``auto_decision`` lets
        a test or scripted runner short-circuit by pre-staging the
        outcome before calling :meth:`request`; it is *not* used in
        production paths.

        ``timeout`` propagates to :meth:`wait_for`. Returns the
        :class:`ApprovalResponse` exactly as if the caller had walked
        the lower-level API manually.
        """
        needs = await self.needs_approval(ctx, tool_name, arguments)
        if not needs:
            # No persistence — the run never gated.
            return ApprovalResponse(
                call_id=call_id, decision=ApprovalDecision.APPROVE, note="policy:never"
            )

        req = self.create_request(
            tool_name=tool_name,
            arguments=arguments,
            call_id=call_id,
            agent_name=agent_name,
            reason=justification,
        )
        await self._emit_request(
            req=req,
            agent_name=agent_name,
            justification=justification,
        )

        if auto_decision is not None:
            # Test-only shortcut: stamp the decision in line and skip
            # the wait. Real callers post the decision out-of-band.
            response = self.resolve(
                call_id,
                auto_decision,
                note="auto",
                tool_name=tool_name,
            )
            await self._emit_decision(
                call_id=call_id,
                tool_name=tool_name,
                agent_name=agent_name,
                response=response,
                approver="policy:auto",
            )
            return response

        response = await self.wait_for(call_id, timeout=timeout, tool_name=tool_name)
        await self._emit_decision(
            call_id=call_id,
            tool_name=tool_name,
            agent_name=agent_name,
            response=response,
            approver="user",
        )
        return response

    # -- audit emission internals -----------------------------------------

    async def _emit_request(
        self,
        *,
        req: ApprovalRequest,
        agent_name: str | None,
        justification: str | None,
    ) -> None:
        if self._session is None or self._seq_fn is None:
            return
        async with self._emit_lock:
            env = make_envelope(
                seq=self._seq_fn(),
                run_id=self._run_id,
                source="approval",
                trace_id=self._trace_id,
            )
            item = ApprovalRequestItem(
                agent_name=agent_name or "framework",
                tool_name=req.tool_name,
                call_id=req.call_id,
                arguments=dict(req.arguments),
                justification=justification,
            )
            try:
                await self._session.add_enveloped(  # type: ignore[attr-defined]
                    [EnvelopedItem(envelope=env, item=item)]
                )
            except Exception:  # noqa: BLE001 — emission must never block the run
                _LOG.debug("ApprovalRegistry._emit_request failed", exc_info=True)

        # Wave 3C: fire PERMISSION_REQUEST so audit / ExecPolicy / metrics
        # subscribers see every approval request. Observation-only — the
        # decision still belongs to this registry. Best-effort; a hook
        # failure must not block the run.
        try:
            from brain.kernel.hook_registry import get_hook_registry
            from brain.kernel.hooks import HookEvent, PermissionRequestPayload

            await get_hook_registry().dispatch(
                HookEvent.PERMISSION_REQUEST,
                PermissionRequestPayload(
                    event=HookEvent.PERMISSION_REQUEST,
                    run_id=self._run_id,
                    agent_name=agent_name or "framework",
                    ts=env.ts,
                    tool_name=req.tool_name,
                    call_id=req.call_id,
                    arguments=dict(req.arguments),
                    justification=justification,
                ),
            )
        except Exception:  # noqa: BLE001 — hooks must not block the run
            _LOG.debug("ApprovalRegistry PERMISSION_REQUEST dispatch failed", exc_info=True)

    async def _emit_decision(
        self,
        *,
        call_id: str,
        tool_name: str,
        agent_name: str | None,
        response: ApprovalResponse,
        approver: str,
    ) -> None:
        if self._session is None or self._seq_fn is None:
            return
        async with self._emit_lock:
            env = make_envelope(
                seq=self._seq_fn(),
                run_id=self._run_id,
                source="approval",
                trace_id=self._trace_id,
            )
            item = ApprovalDecisionItem(
                agent_name=agent_name or "framework",
                tool_name=tool_name,
                call_id=call_id,
                approved=response.approved,
                approver=approver,
                reason=response.note,
            )
            try:
                await self._session.add_enveloped(  # type: ignore[attr-defined]
                    [EnvelopedItem(envelope=env, item=item)]
                )
            except Exception:  # noqa: BLE001
                _LOG.debug("ApprovalRegistry._emit_decision failed", exc_info=True)

    async def _emit_audit_pair(
        self,
        *,
        req: ApprovalRequest,
        response: ApprovalResponse,
        approver: str,
        agent_name: str | None,
        justification: str | None,
    ) -> None:
        """Emit request + decision atomically (auto-approve path)."""
        if self._session is None or self._seq_fn is None:
            return
        async with self._emit_lock:
            env_req = make_envelope(
                seq=self._seq_fn(),
                run_id=self._run_id,
                source="approval",
                trace_id=self._trace_id,
            )
            env_dec = make_envelope(
                seq=self._seq_fn(),
                run_id=self._run_id,
                source="approval",
                trace_id=self._trace_id,
            )
            req_item = ApprovalRequestItem(
                agent_name=agent_name or "framework",
                tool_name=req.tool_name,
                call_id=req.call_id,
                arguments=dict(req.arguments),
                justification=justification,
            )
            dec_item = ApprovalDecisionItem(
                agent_name=agent_name or "framework",
                tool_name=req.tool_name,
                call_id=req.call_id,
                approved=response.approved,
                approver=approver,
                reason=response.note,
            )
            try:
                await self._session.add_enveloped(  # type: ignore[attr-defined]
                    [
                        EnvelopedItem(envelope=env_req, item=req_item),
                        EnvelopedItem(envelope=env_dec, item=dec_item),
                    ]
                )
            except Exception:  # noqa: BLE001
                _LOG.debug("ApprovalRegistry._emit_audit_pair failed", exc_info=True)

    # -- snapshot / load --------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        """Serialise pending+resolved approvals for checkpointing.

        The serialised shape now records the ``(call_id, tool_name)``
        keying so a round-trip is lossless. Pre-Wave-2 snapshots (no
        ``tool_name`` on a response row) are tolerated by :meth:`load`
        — see its docstring.
        """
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
                    "tool_name": tool_name,
                    "decision": resp.decision.value,
                    "note": resp.note,
                    "decided_at": resp.decided_at,
                }
                for (_, tool_name), resp in self._responses.items()
            ],
            "schema_version": 2,
        }

    def load(self, data: Mapping[str, Any]) -> None:
        """Rehydrate state produced by :meth:`snapshot`.

        Wakes up any awaiters for previously-resolved approvals; new
        pending entries get fresh :class:`asyncio.Event` instances so
        a fresh runtime can post decisions to them.

        Pre-Wave-2 snapshots stored responses without ``tool_name`` —
        we tolerate that by stamping a sentinel ``"<legacy>"`` so the
        response remains addressable by ``call_id``-only lookups (the
        old API the snapshot was written for). A warning is logged so
        operators can spot the legacy shape in flight.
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
            key = (req.call_id, req.tool_name)
            self._pending[key] = req
            self._events[key] = asyncio.Event()
        for resp_data in data.get("responses", []):
            tool_name = resp_data.get("tool_name")
            if tool_name is None:
                _LOG.warning(
                    "ApprovalRegistry.load: response for call_id %r missing tool_name "
                    "(pre-Wave-2 snapshot); using sentinel '<legacy>'",
                    resp_data["call_id"],
                )
                tool_name = "<legacy>"
            resp = ApprovalResponse(
                call_id=resp_data["call_id"],
                decision=ApprovalDecision(resp_data["decision"]),
                note=resp_data.get("note"),
                decided_at=resp_data.get("decided_at", datetime.now(timezone.utc).isoformat()),
            )
            self._responses[(resp.call_id, tool_name)] = resp
