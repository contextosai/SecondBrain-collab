"""RunContext — per-request state envelope for the SecondBrain Kernel.

Every agent run gets one RunContext, created at the entry point and threaded
through all kernel calls.  It carries the stable IDs, budgets, locale, and
safety flags for that specific request.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from brain.agent_identity import RunIdentity

if TYPE_CHECKING:
    from brain.agent_identity import IdentityClaim, Principal, SignedIdentityClaim
    from brain.codebase.working_set import WorkingSet


def _default_working_set() -> "WorkingSet":
    from brain.codebase.working_set import WorkingSet

    return WorkingSet()


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class SafetyMode(str, Enum):
    NORMAL = "normal"
    SAFE = "safe"  # read-only + local-only tools
    STRICT = "strict"  # no external calls, maximal redaction


class LocaleCode(str, Enum):
    EN_US = "en-US"
    EN_IN = "en-IN"
    HI_IN = "hi-IN"


# ---------------------------------------------------------------------------
# Budget envelope
# ---------------------------------------------------------------------------


@dataclass
class RunBudget:
    """Resource budget for a single agent run.

    All accumulator mutations go through the atomic methods (``claim_tool_call``,
    ``add_latency``) which hold ``_lock`` — safe to call from multiple threads
    when parallel wave execution is active.
    """

    max_tool_calls: int = 20
    max_retries_per_tool: int = 3
    max_prompt_tokens: int = 4000
    max_latency_ms: int = 30_000
    max_cost_usd_cents: float = 10.0
    thinking_budget_tokens: int = 0  # 0 = disabled; >0 enables extended thinking

    # Runtime accumulators — mutate only via atomic methods below
    tool_calls_used: int = 0
    prompt_tokens_used: int = 0
    latency_ms_used: float = 0.0
    cost_usd_cents_used: float = 0.0

    # Internal lock — not serialised, not compared
    _lock: threading.Lock = field(
        default_factory=threading.Lock, repr=False, compare=False, hash=False
    )

    # ------------------------------------------------------------------
    # Atomic accumulator operations (thread-safe)
    # ------------------------------------------------------------------

    def claim_tool_call(self) -> bool:
        """Atomically check budget and claim one tool call.

        Returns ``True`` and increments ``tool_calls_used`` if a call is
        available.  Returns ``False`` (without mutating) if the budget is
        already exhausted.  This eliminates the TOCTOU race that arises when
        parallel wave steps all call ``remaining_tool_calls()`` then ``+= 1``
        separately.
        """
        with self._lock:
            if self.tool_calls_used >= self.max_tool_calls:
                return False
            self.tool_calls_used += 1
            return True

    def release_tool_call(self) -> None:
        """Atomically refund one claimed tool call (floor 0).

        Used by the executor to undo a :meth:`claim_tool_call` when a
        *pre-execution* gate after the claim denies the call (e.g. sandbox
        unavailable), so a denied call consumes no budget.
        """
        with self._lock:
            if self.tool_calls_used > 0:
                self.tool_calls_used -= 1

    def add_latency(self, ms: float) -> None:
        """Thread-safely add *ms* to ``latency_ms_used``."""
        with self._lock:
            self.latency_ms_used += ms

    def add_cost(self, usd_cents: float) -> None:
        """Thread-safely add *usd_cents* to ``cost_usd_cents_used``."""
        with self._lock:
            self.cost_usd_cents_used += usd_cents

    def add_prompt_tokens(self, n: int) -> None:
        """Thread-safely add *n* to ``prompt_tokens_used``."""
        with self._lock:
            self.prompt_tokens_used += n

    def cost_budget_exceeded(self) -> bool:
        """Return True if cost budget is exhausted."""
        with self._lock:
            return self.cost_usd_cents_used >= self.max_cost_usd_cents

    # ------------------------------------------------------------------
    # Read helpers (snapshot under lock for consistency)
    # ------------------------------------------------------------------

    def remaining_tool_calls(self) -> int:
        with self._lock:
            return max(0, self.max_tool_calls - self.tool_calls_used)

    def budget_exceeded(self) -> bool:
        with self._lock:
            return (
                self.tool_calls_used >= self.max_tool_calls
                or self.prompt_tokens_used >= self.max_prompt_tokens
                or self.latency_ms_used >= self.max_latency_ms
                or self.cost_usd_cents_used >= self.max_cost_usd_cents
            )

    def to_dict(self) -> dict[str, Any]:
        with self._lock:
            return {
                "max_tool_calls": self.max_tool_calls,
                "max_prompt_tokens": self.max_prompt_tokens,
                "max_latency_ms": self.max_latency_ms,
                "max_cost_usd_cents": self.max_cost_usd_cents,
                "thinking_budget_tokens": self.thinking_budget_tokens,
                "tool_calls_used": self.tool_calls_used,
                "prompt_tokens_used": self.prompt_tokens_used,
                "latency_ms_used": self.latency_ms_used,
                "cost_usd_cents_used": self.cost_usd_cents_used,
            }


# ---------------------------------------------------------------------------
# Irreversibility budget
# ---------------------------------------------------------------------------

# Per-dimension weighting of a committed action's "un-undoable" cost. A
# reversible action accrues no debt; a compensable one accrues a small
# fraction (recovery has latency/fees); an irreversible one accrues full
# value. Matches the ReversalClass ladder in brain.kernel.contracts.
_REVERSAL_DEBT_WEIGHT: dict[str, float] = {
    "reversible": 0.0,
    "compensable": 0.1,
    "irreversible": 1.0,
}

# The five accountable dimensions of irreversible consequence. A run accrues
# debt independently on each axis so a wire transfer (money) and a customer
# email (comms) don't net against each other.
IRREVERSIBILITY_DIMENSIONS: tuple[str, ...] = (
    "money",
    "comms",
    "commitments",
    "exposure",
    "regulatory",
)


@dataclass
class IrreversibilityBudget:
    """Vector budget on un-undoable consequence per run.

    Companion to :class:`RunBudget`: where RunBudget caps *resource* spend
    (tokens, cost, tool calls), this caps *irreversible* spend per dimension.
    Hitting a ceiling **escalates** (asks for human judgment) rather than
    hard-denying — an irreversible action near the ceiling may still be the
    right call, but a human should say so. Thread-safe (``_lock``) so it is
    consistent under parallel tool waves, exactly like RunBudget.

    Ceilings default to ``inf`` (unbounded) so a default RunContext never
    escalates; callers opt in by setting ``ceilings``.
    """

    ceilings: dict[str, float] = field(
        default_factory=lambda: {dim: float("inf") for dim in IRREVERSIBILITY_DIMENSIONS}
    )
    used: dict[str, float] = field(
        default_factory=lambda: {dim: 0.0 for dim in IRREVERSIBILITY_DIMENSIONS}
    )

    _lock: threading.Lock = field(
        default_factory=threading.Lock, repr=False, compare=False, hash=False
    )

    def debit(
        self,
        dimension: str,
        reversal_class: str,
        value: float,
    ) -> Literal["ok", "escalate"]:
        """Accrue ``weight(reversal_class) × value`` of debt on *dimension*.

        Returns ``"escalate"`` (without exceeding the ceiling silently — the
        debt is still recorded so the audit trail is complete) when the new
        total would cross the dimension's ceiling; ``"ok"`` otherwise.
        Unknown dimensions fall back to ``commitments`` so a typo never drops
        the debit on the floor.
        """
        dim = dimension if dimension in self.ceilings else "commitments"
        weight = _REVERSAL_DEBT_WEIGHT.get(reversal_class, 1.0)
        delta = weight * float(value)
        with self._lock:
            new_total = self.used.get(dim, 0.0) + delta
            self.used[dim] = new_total
            ceiling = self.ceilings.get(dim, float("inf"))
            return "escalate" if new_total > ceiling else "ok"

    def to_dict(self) -> dict[str, Any]:
        with self._lock:
            return {
                "ceilings": {
                    dim: (None if ceiling == float("inf") else ceiling)
                    for dim, ceiling in self.ceilings.items()
                },
                "used": dict(self.used),
            }


# ---------------------------------------------------------------------------
# RunContext
# ---------------------------------------------------------------------------


@dataclass(init=False)
class RunContext:
    """Per-request state envelope.

    Created once at the entry point (CLI, REPL, API) and passed to every
    kernel call.  Immutable IDs, mutable budget accumulators.
    """

    # Stable identifiers
    run_id: str = field(default_factory=lambda: f"run_{uuid4().hex[:16]}")
    trace_id: str = field(default_factory=lambda: uuid4().hex)
    session_id: str = ""

    # Request metadata
    agent_name: str = "default"
    intent: str = ""
    locale: LocaleCode = LocaleCode.EN_US

    # Safety + governance
    safety_mode: SafetyMode = SafetyMode.NORMAL

    # Caller/approval surface — consulted by the action gateway, policy engine,
    # and event log to decide consent, logging, and provider routing.
    permission_mode: str = "ask"
    web_mode: str = "auto"
    workspace: str | None = None
    policy_profile: str | None = None
    provider: str | None = None
    model: str | None = None
    timeout_s: int | None = None

    # Budget
    budget: RunBudget = field(default_factory=RunBudget)

    # Vector budget on un-undoable consequence (money/comms/
    # commitments/exposure/regulatory). Unbounded by default; the
    # ToolExecutor debits it per committed mutation when reversibility
    # tracking is enabled.
    irreversibility: IrreversibilityBudget = field(default_factory=IrreversibilityBudget)

    # Working set — files and symbols touched during this run (codebase awareness).
    # Default-constructed lazily so kernel imports don't pull in brain.codebase.
    working_set: "WorkingSet" = field(default_factory=_default_working_set)

    # Timing
    started_at: float = field(default_factory=time.perf_counter)
    created_at_iso: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    # Arbitrary metadata for pass-through
    metadata: dict[str, Any] = field(default_factory=dict)

    # Canonical identity state for the run — principal chain + attached
    # HMAC identity-claim summary. This is the "who" + "on-behalf-of"
    # envelope every existing audit and policy hook reads.
    identity: RunIdentity = field(default_factory=RunIdentity)

    # Cryptographically signed identity claim (Wave 3A — Ed25519 JWS +
    # AgentBillOfMaterials + replay-protection metadata). Optional; when
    # populated the runner emits ``AgentMetadataItem.agent_version`` from
    # ``signed_identity.abom.agent_version`` so downstream readers can
    # answer "what build of which agent produced this transcript span?"
    # without an out-of-band lookup. None means the run was started
    # without a signed proof (legacy / dev / local runs).
    signed_identity: "SignedIdentityClaim | None" = None

    # Internal: child span counter for nested tooling (lock keeps it thread-safe)
    _span_counter: int = field(default=0, repr=False)
    _span_lock: threading.Lock = field(
        default_factory=threading.Lock, repr=False, compare=False, hash=False
    )

    # -----------------------------------------------------------------------
    # Helpers
    # -----------------------------------------------------------------------

    def __init__(
        self,
        *,
        run_id: str | None = None,
        trace_id: str | None = None,
        session_id: str = "",
        agent_name: str = "default",
        intent: str = "",
        locale: LocaleCode = LocaleCode.EN_US,
        safety_mode: SafetyMode = SafetyMode.NORMAL,
        permission_mode: str = "ask",
        web_mode: str = "auto",
        workspace: str | None = None,
        policy_profile: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        timeout_s: int | None = None,
        budget: RunBudget | None = None,
        irreversibility: IrreversibilityBudget | None = None,
        working_set: "WorkingSet | None" = None,
        started_at: float | None = None,
        created_at_iso: str | None = None,
        metadata: dict[str, Any] | None = None,
        identity: RunIdentity | None = None,
        signed_identity: "SignedIdentityClaim | None" = None,
        principal_chain: "Iterable[Principal | Mapping[str, Any]] | None" = None,
        agent_identity_claim: "IdentityClaim | Mapping[str, Any] | None" = None,
        user_sid: str = "",
        actor: str = "agent",
    ) -> None:
        self.run_id = run_id or f"run_{uuid4().hex[:16]}"
        self.trace_id = trace_id or uuid4().hex
        self.session_id = session_id
        self.agent_name = agent_name
        self.intent = intent
        self.locale = locale
        self.safety_mode = safety_mode
        self.permission_mode = permission_mode
        self.web_mode = web_mode
        self.workspace = workspace
        self.policy_profile = policy_profile
        self.provider = provider
        self.model = model
        self.timeout_s = timeout_s
        self.budget = budget or RunBudget()
        self.irreversibility = irreversibility or IrreversibilityBudget()
        self.working_set = working_set or _default_working_set()
        self.started_at = started_at if started_at is not None else time.perf_counter()
        self.created_at_iso = created_at_iso or datetime.now(timezone.utc).isoformat()
        self.metadata = metadata or {}
        automation_id = str(self.metadata.get("automation_id", "")).strip()
        if identity is not None:
            self.identity = identity.copy()
            if principal_chain is not None:
                self.identity.set_principal_chain(principal_chain)
            if agent_identity_claim is not None:
                self.identity.attach_claim(agent_identity_claim)
        else:
            self.identity = RunIdentity.from_inputs(
                user_sid=user_sid,
                automation_id=automation_id,
                actor=actor,
                principal_chain=principal_chain,
                claim=agent_identity_claim,
            )
        self.signed_identity = signed_identity
        self._span_counter = 0
        self._span_lock = threading.Lock()

    def elapsed_ms(self) -> float:
        return (time.perf_counter() - self.started_at) * 1000

    def next_span_id(self) -> str:
        with self._span_lock:
            self._span_counter += 1
            n = self._span_counter
        return f"{self.trace_id[:8]}_s{n:04d}"

    def is_safe_mode(self) -> bool:
        return self.safety_mode in (SafetyMode.SAFE, SafetyMode.STRICT)

    @property
    def user_sid(self) -> str:
        """User principal id derived from the canonical run identity."""

        return self.identity.user_sid

    @property
    def actor(self) -> str:
        """Current actor label derived from the active principal."""

        return self.identity.actor

    @property
    def principal_chain(self) -> list[dict[str, Any]]:
        """Serialized principal chain derived from canonical identity state."""

        return self.identity.principal_chain

    @property
    def agent_identity_claim(self) -> dict[str, Any]:
        """Serialized signed claim derived from canonical identity state."""

        return self.identity.claim

    @property
    def agent_version(self) -> str | None:
        """Agent build version from the signed identity claim, if any.

        Returns ``signed_identity.abom.agent_version`` when a cryptographic
        proof is attached to this run, else ``None``. The runner uses this
        to populate :attr:`AgentMetadataItem.agent_version` at run-start
        and on every handoff so the audit transcript records *which build*
        of the active agent was driving each span.
        """

        if self.signed_identity is None:
            return None
        return self.signed_identity.abom.agent_version

    def attach_agent_identity(
        self,
        claim: "IdentityClaim | Mapping[str, Any]",
    ) -> None:
        """Attach a signed agent identity claim to this run."""

        self.identity.attach_claim(claim)

    def set_principal_chain(
        self,
        chain: "Iterable[Principal | Mapping[str, Any]]",
    ) -> None:
        """Attach a normalized ordered principal chain to this run."""

        self.identity.set_principal_chain(chain)

    def principal_chain_values(self) -> "tuple[Principal, ...]":
        """Return the principal chain as typed Principal objects."""

        return self.identity.principal_chain_values()

    def clear_agent_identity(self) -> None:
        """Remove any attached identity claim from this run."""

        self.identity.clear_claim()

    def agent_identity_summary(self) -> dict[str, Any]:
        """Return a trace-safe summary of the attached identity claim."""

        return self.identity.claim_summary()

    def agent_identity_audit_metadata(self) -> dict[str, Any]:
        """Return event-log metadata for the attached identity claim."""

        return self.identity.claim_audit_metadata()

    def agent_identity_scopes(self) -> tuple[str, ...]:
        """Return normalized scopes from the attached identity claim."""

        return self.identity.claim_scopes()

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "trace_id": self.trace_id,
            "session_id": self.session_id,
            "agent_name": self.agent_name,
            "intent": self.intent,
            "locale": self.locale.value,
            "safety_mode": self.safety_mode.value,
            "permission_mode": self.permission_mode,
            "web_mode": self.web_mode,
            "workspace": self.workspace,
            "policy_profile": self.policy_profile,
            "provider": self.provider,
            "model": self.model,
            "timeout_s": self.timeout_s,
            "budget": self.budget.to_dict(),
            "irreversibility": self.irreversibility.to_dict(),
            "working_set": self.working_set.to_dict(),
            "identity": self.identity.to_dict(),
            # to_dict on SignedIdentityClaim is wire-safe — encoded JWS +
            # iat/exp/jti/kid + claim + abom. None when no proof attached.
            "signed_identity": (
                self.signed_identity.to_dict() if self.signed_identity is not None else None
            ),
            "created_at_iso": self.created_at_iso,
            "elapsed_ms": self.elapsed_ms(),
            "metadata": self.metadata,
        }

    @classmethod
    def create(
        cls,
        *,
        agent_name: str = "default",
        intent: str = "",
        user_sid: str = "",
        session_id: str = "",
        safety_mode: SafetyMode = SafetyMode.NORMAL,
        budget: RunBudget | None = None,
        locale: LocaleCode = LocaleCode.EN_US,
        metadata: dict[str, Any] | None = None,
        identity: RunIdentity | None = None,
        signed_identity: "SignedIdentityClaim | None" = None,
        principal_chain: "Iterable[Principal | Mapping[str, Any]] | None" = None,
        agent_identity_claim: "IdentityClaim | Mapping[str, Any] | None" = None,
        actor: str = "agent",
    ) -> "RunContext":
        """Factory method with sensible defaults."""
        return cls(
            agent_name=agent_name,
            intent=intent,
            user_sid=user_sid,
            session_id=session_id,
            safety_mode=safety_mode,
            budget=budget or RunBudget(),
            locale=locale,
            metadata=metadata or {},
            identity=identity,
            signed_identity=signed_identity,
            principal_chain=principal_chain,
            agent_identity_claim=agent_identity_claim,
            actor=actor,
        )
