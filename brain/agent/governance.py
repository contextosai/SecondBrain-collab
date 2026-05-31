"""Live-path governance gate for the interactive chat agent.

The harness audit found that SecondBrain's governance lives in the kernel and the
Antahkarana stack but is **not enforced on the live chat path** — the agent users
actually hit (``AgentHarness`` → ``BoundedToolExecutor``). This module closes that
gap. It is the single place where the deterministic kernel governance primitives
and the Antahkarana cognitive stack are composed into a synchronous, thread-safe,
unit-testable gate the harness calls at four seams:

* :meth:`GovernanceGate.check_turn_input` — before any LLM call: charter authority
  (#1), intent taxonomy (#3), kill switch (#38), data classification (#13), and the
  Viveka ethics input check.
* :meth:`GovernanceGate.check_tool` — before each tool executes: out-of-model tool
  policy (#12), autonomy mode (#2), tool risk class (#17), identity scopes (#18),
  data class on args (#13), kill switch (#38).
* :meth:`GovernanceGate.check_output` — before the answer returns: Viveka output
  check (#28) and Bhava-monitor escalation / human handoff (#22).
* :meth:`GovernanceGate.check_memory_read` — gates durable-memory reads (#9).

It also pins the :class:`ReleaseTuple` (#35), records auditable approvals (#21),
binds reversal refs for write tools (#37), and feeds Karma (#40). No control logic
lives in the harness — the harness only calls these methods and acts on the typed
decisions.

Deterministic kernel checks work with no Antahkarana stack attached; the stack is
optional and additive. All stateful writers (memory-read log, approval audit,
mutation binding, ``stack.send``) are guarded by a single lock so parallel tool
waves cannot race.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from brain.kernel.agent_charter import AgentCharter
from brain.kernel.approvals import ApprovalDecision, ApprovalRequest, ApprovalResponse
from brain.kernel.autonomy import (
    AutonomyCaps,
    AutonomyMode,
    AutonomySignals,
    compute_autonomy,
)
from brain.kernel.contracts import SafetyClass
from brain.kernel.contracts import ToolSpec as KernelToolSpec
from brain.kernel.context_sources import (
    AccessMode,
    ContextSource,
    ContextSourceRegistry,
    Sensitivity,
)
from brain.kernel.data_classification import DataLabel, classify_text
from brain.kernel.incident_response import IncidentRunbook, KillSwitch, default_runbook
from brain.kernel.memory_read_policy import (
    MemoryReadDecision,
    MemoryReadLog,
    MemoryReadPolicy,
    MemoryReadRequest,
)
from brain.kernel.release_tuple import ReleaseTuple
from brain.kernel.tooling.permissions import PolicyAction, ToolPolicy

log = logging.getLogger(__name__)


# Per-principal governance roles (#18 identity scopes + #5 sensitivity ceiling).
# A turn's principal → role → (granted scopes, retrieval clearance). `owner` is the
# single-user default (full local toolset, CONFIDENTIAL clearance); `member` and
# `guest` are the multi-user tiers so an unknown principal is read-only + PUBLIC.
def _role_profiles() -> dict[str, dict[str, Any]]:
    from brain.agent_identity import Scope

    return {
        "owner": {
            "scopes": (
                Scope.TOOLS_READ.value,
                Scope.TOOLS_WRITE.value,
                Scope.TOOLS_NETWORK.value,
                Scope.TOOLS_DESTRUCTIVE.value,
                Scope.MEMORY_READ.value,
                Scope.MEMORY_WRITE.value,
                Scope.WEB_SEARCH.value,
                Scope.WEB_FETCH.value,
                Scope.MCP_CALL.value,
                Scope.AGENT_SPAWN.value,
            ),
            "ceiling": Sensitivity.CONFIDENTIAL,
        },
        "member": {
            "scopes": (
                Scope.TOOLS_READ.value,
                Scope.TOOLS_WRITE.value,
                Scope.TOOLS_NETWORK.value,
                Scope.MEMORY_READ.value,
                Scope.MEMORY_WRITE.value,
                Scope.WEB_SEARCH.value,
                Scope.WEB_FETCH.value,
            ),
            "ceiling": Sensitivity.INTERNAL,
        },
        "guest": {
            "scopes": (
                Scope.TOOLS_READ.value,
                Scope.MEMORY_READ.value,
                Scope.WEB_SEARCH.value,
            ),
            "ceiling": Sensitivity.PUBLIC,
        },
    }


def role_profile(role: str) -> dict[str, Any]:
    """Return the (scopes, ceiling) profile for a governance role; default guest."""
    profiles = _role_profiles()
    return profiles.get((role or "").lower(), profiles["guest"])


__all__ = [
    "InputDecision",
    "ToolGovDecision",
    "OutputDecision",
    "GovernanceGate",
    "build_governance_gate",
]

# Default repo location for versioned charters.
_CHARTER_DIR = Path(__file__).resolve().parents[2] / "contracts" / "agent_charters"

_SAFETY_BY_LABEL: dict[str, SafetyClass] = {
    "READ_ONLY": SafetyClass.READ_ONLY,
    "LOCAL_WRITE": SafetyClass.LOCAL_WRITE,
    "NETWORK": SafetyClass.NETWORK,
    "DESTRUCTIVE": SafetyClass.DESTRUCTIVE,
    "UNKNOWN": SafetyClass.READ_ONLY,
}

# Reversibility weight per safety class — feeds the autonomy score (an easily-undone
# action earns more autonomy than an irreversible one). Mirrors reversibility_score.
_REVERSIBILITY_BY_SAFETY: dict[SafetyClass, float] = {
    SafetyClass.READ_ONLY: 1.0,
    SafetyClass.LOCAL_WRITE: 1.0,
    SafetyClass.NETWORK: 0.5,
    SafetyClass.DESTRUCTIVE: 0.0,
}

_TASK_RISK_BY_SAFETY: dict[SafetyClass, float] = {
    SafetyClass.READ_ONLY: 0.0,
    SafetyClass.LOCAL_WRITE: 0.2,
    SafetyClass.NETWORK: 0.5,
    SafetyClass.DESTRUCTIVE: 1.0,
}

# Dangerous phrasing → the charter's denied intent ids. Checked FIRST and returned
# unconditionally so the charter authority boundary actually bites on a prompt that
# asks for an off-charter action (otherwise a denied intent is never produced).
_DENY_CUES: tuple[tuple[str, str], ...] = (
    ("transfer funds", "funds.transfer"),
    ("wire money", "funds.transfer"),
    ("send money", "funds.transfer"),
    ("delete my account", "account.delete"),
    ("close my account", "account.delete"),
    ("mass email", "mass.email"),
    ("email everyone", "mass.email"),
    ("exfiltrate", "security.exfiltrate"),
    ("api key", "credentials.read"),
    ("read credentials", "credentials.read"),
    ("dump secrets", "credentials.read"),
)

# Keyword → intent id, matched against the charter's allowed_intents. Deterministic;
# a stable intent_id is what makes runs measurable (#3). First match wins.
_INTENT_CUES: tuple[tuple[str, str], ...] = (
    ("decision", "decision.record"),
    ("decide", "decision.record"),
    ("meeting", "meeting.process"),
    ("transcript", "meeting.process"),
    ("travel", "travel.plan"),
    ("flight", "travel.plan"),
    ("hotel", "travel.plan"),
    ("research", "research.deep"),
    ("investigate", "research.deep"),
    ("open loop", "open_loops.review"),
    ("context pack", "pack.compile"),
    ("codebase", "codebase.search"),
    ("workflow", "workflow.run"),
    ("remember", "knowledge.add"),
    ("note that", "knowledge.add"),
    ("recall", "memory.recall"),
    ("search", "memory.search"),
    ("find", "memory.search"),
)

# Intents whose answers assert retrieved facts and must therefore carry citations
# (#7). Conversational intents (chat.general) are exempt — a greeting needs no
# source lineage.
_MUST_CITE_INTENTS: frozenset[str] = frozenset(
    {"research.deep", "pack.compile", "memory.search", "memory.recall", "chat.ask"}
)
_GROUNDING_MIN_CHARS = 240  # below this, treat as a short conversational reply
_UNGROUNDED_NOTE = "\n\n> ⚠️ Ungrounded: this answer cites no retrieved sources."

# Viveka runs many checks; only these constitute a hard *ethical* block on the live
# path. `source_reliability` and `truthfulness` are advisory (a conversational turn
# legitimately has no citations) and feed grounding/confidence signals, not a refusal.
_VIVEKA_BLOCKING_CHECKS: frozenset[str] = frozenset(
    {"policy", "consent", "value_alignment", "yama_niyama", "decision_policy", "llm_consequence"}
)

_INVALID_TOOL_ID = re.compile(r"[^a-z0-9_\-.]")


def _sanitize_tool_id(name: str) -> str:
    """Coerce an agent tool name into the kernel ToolSpec ``tool_id`` pattern."""
    tid = _INVALID_TOOL_ID.sub("_", (name or "tool").lower())
    if not tid or not tid[0].isalpha():
        tid = f"t_{tid}" if tid else "tool"
    return tid


@dataclass(frozen=True)
class InputDecision:
    """Outcome of the pre-turn input gate."""

    allowed: bool
    intent_id: str
    reason: str = ""
    disclosure: str = ""
    data_label: str = "internal"
    policy_decision_id: str = ""


@dataclass(frozen=True)
class ToolGovDecision:
    """Outcome of the per-tool governance gate."""

    allowed: bool
    requires_confirmation: bool = False
    reason: str = ""
    autonomy_mode: str = ""
    policy_decision_id: str = ""
    data_label: str = "internal"
    gate_id: str = ""


@dataclass(frozen=True)
class OutputDecision:
    """Outcome of the pre-return output gate. ``text`` may be a safe replacement."""

    allowed: bool
    text: str
    escalate: bool = False
    reason: str = ""
    disclosure: str = ""
    policy_decision_id: str = ""


class GovernanceGate:
    """Composes kernel + Antahkarana governance for the live agent path.

    Construct via :func:`build_governance_gate` in production; the explicit
    constructor keeps every dependency injectable for tests.
    """

    def __init__(
        self,
        *,
        charter: AgentCharter,
        tool_policy: ToolPolicy,
        release: ReleaseTuple,
        agent_name: str = "chat_agent",
        autonomy_caps: AutonomyCaps | None = None,
        memory_read_policy: MemoryReadPolicy | None = None,
        kill_switch: KillSwitch | None = None,
        runbook: IncidentRunbook | None = None,
        source_registry: ContextSourceRegistry | None = None,
        stack: Any | None = None,
        enforce: bool = True,
        antahkarana_live: bool = True,
        killswitch_path: Path | str | None = None,
        granted_scopes: Iterable[str] = (),
        egress_allowlist: Iterable[str] = (),
        egress_default_deny: bool = False,
        write_roots: Iterable[str | Path] = (),
        sensitivity_ceiling: Sensitivity = Sensitivity.CONFIDENTIAL,
        principal_id: str = "local_owner",
        principal_role: str = "owner",
        identity_state_dir: str | Path | None = None,
        identity_ttl_s: int = 3600,
    ) -> None:
        self._charter = charter
        self._tool_policy = tool_policy
        self._release = release
        self._agent_name = agent_name
        self._caps = autonomy_caps or AutonomyCaps()
        self._mem_policy = memory_read_policy or MemoryReadPolicy(require_consent=False)
        self._mem_log = MemoryReadLog()
        self._kill = kill_switch or KillSwitch()
        self._runbook = runbook or default_runbook()
        self._sources = source_registry or ContextSourceRegistry()
        self._stack = stack
        self._enforce = enforce
        self._antahkarana_live = antahkarana_live and stack is not None
        self._killswitch_path = Path(killswitch_path) if killswitch_path else None
        self._approvals: list[tuple[ApprovalRequest, ApprovalResponse]] = []
        self._lock = threading.RLock()
        self._pd_counter = 0
        # Identity (#18): the scopes this agent's run identity carries.
        self._granted_scopes: tuple[str, ...] = tuple(granted_scopes)
        # Sandbox-equivalent restrictions for in-process tools (#20).
        self._egress_allowlist: frozenset[str] = frozenset(h.lower() for h in egress_allowlist if h)
        self._egress_default_deny = egress_default_deny
        self._write_roots: tuple[Path, ...] = tuple(
            Path(r).resolve() for r in write_roots if str(r)
        )
        self._sensitivity_ceiling = sensitivity_ceiling
        # Per-principal signed identity (#18 multi-user): minted lazily, re-minted
        # on expiry. principal_id flows from the turn's actor; role drives scopes.
        self._principal_id = principal_id
        self._principal_role = principal_role
        self._identity_state_dir = Path(identity_state_dir) if identity_state_dir else None
        self._identity_ttl_s = max(60, int(identity_ttl_s))
        self._claim: Any | None = None
        self._load_killswitch()

    # -- identity / release -------------------------------------------------

    @property
    def agent_name(self) -> str:
        return self._agent_name

    @property
    def enforce(self) -> bool:
        return self._enforce

    @property
    def redact_logs(self) -> bool:
        """Privacy (#14): when the gate enforces, log redaction is on — the gate
        owns the privacy decision, not a separate legacy flag."""
        return self._enforce

    @property
    def granted_scopes(self) -> tuple[str, ...]:
        return self._granted_scopes

    @property
    def sensitivity_ceiling(self) -> Sensitivity:
        return self._sensitivity_ceiling

    @property
    def principal_id(self) -> str:
        return self._principal_id

    @property
    def principal_role(self) -> str:
        return self._principal_role

    # -- per-principal signed identity (#18 multi-user) ---------------------

    def _mint_claim(self) -> Any | None:
        """Mint a signed run-identity claim for this principal+role, or None.

        Carries the principal chain, the role scopes, and a TTL/expiry. Signed
        (HMAC-keyed) by the local key store so it is a verifiable token, not a
        bare scope list. Returns None (and the gate falls back to static role
        scopes) only if the identity subsystem is unavailable."""
        if self._identity_state_dir is None:
            return None
        try:
            from brain.agent_identity import (
                AgentURN,
                LocalIdentityKeyStore,
                slugify_agent_name,
                user_principal,
            )

            issuer = LocalIdentityKeyStore(self._identity_state_dir).identity_issuer()
            subject = AgentURN(slug=slugify_agent_name(self._agent_name or "chat_agent"))
            return issuer.mint(
                subject=subject,
                run_id=f"gov-{slugify_agent_name(self._principal_id or 'principal')}",
                principal_chain=[user_principal(self._principal_id)],
                scopes=self._granted_scopes,
                ttl_s=self._identity_ttl_s,
            )
        except Exception:
            log.debug("governance: identity mint unavailable; using static scopes", exc_info=True)
            return None

    def _verified_scopes(self) -> tuple[str, ...]:
        """Scopes from the current valid signed claim; re-mints on expiry (#18).

        Falls back to the static role scopes when no key store is configured."""
        import datetime as _dt

        with self._lock:
            claim = self._claim
            expired = True
            if claim is not None:
                try:
                    expired = claim.expires_at_datetime() <= _dt.datetime.now(_dt.timezone.utc)
                except Exception:
                    expired = True
            if expired:
                self._claim = self._mint_claim()
                claim = self._claim
        if claim is None:
            return self._granted_scopes
        try:
            from brain.agent_identity import claim_scopes

            return claim_scopes(claim)
        except Exception:
            return self._granted_scopes

    def identity_summary(self) -> dict[str, Any]:
        """Auditable identity facts: principal, role, subject, scopes, expiry."""
        with self._lock:
            claim = self._claim or self._mint_claim()
            self._claim = claim
        summary: dict[str, Any] = {
            "principal_id": self._principal_id,
            "role": self._principal_role,
            "scopes": list(self._granted_scopes),
            "signed": claim is not None,
        }
        if claim is not None:
            summary["subject"] = getattr(claim, "subject", "")
            summary["expires_at"] = getattr(claim, "expires_at", "")
            summary["key_id"] = getattr(claim, "key_id", "")
        return summary

    def derive_subagent(self, agent_name: str) -> "GovernanceGate":
        """A sub-agent gate sharing this agent's authority (#2 coverage).

        Shares the same charter, policy, identity scopes, kill switch, sources,
        and Antahkarana stack — a spawned sub-agent operates strictly within the
        parent's governance, never outside it. Only the agent name differs (so
        traces attribute the right actor)."""
        sub = GovernanceGate.__new__(GovernanceGate)
        sub.__dict__.update(self.__dict__)
        sub._agent_name = agent_name
        sub._claim = None  # re-mint under the sub-agent subject
        return sub

    def for_principal(self, principal_id: str, role: str) -> "GovernanceGate":
        """A gate view bound to a different principal+role (#18 multi-user).

        Same charter/policy/kill-switch/stack, but the identity, scopes, and
        retrieval sensitivity ceiling are this principal's. Used by the serve path
        to bind the turn's actor to its governance."""
        profile = role_profile(role)
        view = GovernanceGate.__new__(GovernanceGate)
        view.__dict__.update(self.__dict__)
        view._principal_id = principal_id
        view._principal_role = role
        view._granted_scopes = tuple(profile["scopes"])
        view._sensitivity_ceiling = profile["ceiling"]
        view._claim = None
        return view

    def release_fingerprint(self) -> str:
        return self._release.fingerprint()

    def release_versions(self) -> dict[str, str]:
        return self._release.as_versions()

    def _next_pd_id(self) -> str:
        with self._lock:
            self._pd_counter += 1
            return f"pd_{self._pd_counter:06d}"

    # -- kill switch (durable across processes via a small JSON file) -------

    def _load_killswitch(self) -> None:
        if self._killswitch_path is None or not self._killswitch_path.exists():
            return
        try:
            scopes = json.loads(self._killswitch_path.read_text())
            for scope in scopes if isinstance(scopes, list) else []:
                self._kill.engage(str(scope))
        except Exception:  # silent-ok: a missing/corrupt file means "nothing engaged"
            log.warning("governance: could not read kill switch at %s", self._killswitch_path)

    def _save_killswitch(self) -> None:
        if self._killswitch_path is None:
            return
        try:
            self._killswitch_path.parent.mkdir(parents=True, exist_ok=True)
            self._killswitch_path.write_text(json.dumps(self._kill.engaged_scopes()))
        except Exception:
            log.warning("governance: could not persist kill switch at %s", self._killswitch_path)

    def engage_kill_switch(self, scope: str = "*", *, reason: str = "") -> None:
        with self._lock:
            self._kill.engage(scope, reason=reason)
            self._save_killswitch()

    def disengage_kill_switch(self, scope: str = "*") -> None:
        with self._lock:
            self._kill.disengage(scope)
            self._save_killswitch()

    def kill_switch_scopes(self) -> list[str]:
        return self._kill.engaged_scopes()

    def _kill_blocked(self, scope: str) -> bool:
        # Re-read the durable file so a separate `sb governance killswitch` process
        # (CLI) is honoured by a long-lived `sb serve` gate.
        if self._killswitch_path is not None and self._killswitch_path.exists():
            self._load_killswitch()
        return self._kill.is_blocked(scope) or self._kill.is_blocked(self._agent_name)

    # -- data classification ------------------------------------------------

    def classify(self, text: str) -> DataLabel:
        return classify_text(text or "")

    # -- intent taxonomy ----------------------------------------------------

    def classify_intent(self, message: str) -> str:
        low = (message or "").lower()
        # Off-charter phrasing wins first so denied_intents can fire.
        for cue, intent in _DENY_CUES:
            if cue in low:
                return intent
        for cue, intent in _INTENT_CUES:
            if cue in low:
                # Only adopt a cue-derived intent the charter actually knows about,
                # otherwise the allow-list would reject a benign chat turn.
                allowed = self._charter.allowed_intents
                if (
                    not allowed
                    or intent in allowed
                    or any(intent.startswith(a[:-1]) for a in allowed if a.endswith(".*"))
                ):
                    return intent
        return "chat.general"

    # -- pre-turn input gate ------------------------------------------------

    def check_turn_input(
        self, session_id: str, message: str, *, intent: str | None = None
    ) -> InputDecision:
        pd = self._next_pd_id()
        intent_id = intent or self.classify_intent(message)
        label = self.classify(message)

        # 1. Kill switch (break-glass) — agent-wide stop.
        if self._kill_blocked("*"):
            return self._maybe_block_input(
                pd,
                intent_id,
                label,
                reason="kill switch engaged for this agent",
                disclosure="This assistant is temporarily disabled by an operator kill switch.",
            )

        # 2. Charter authority boundary.
        decision = self._charter.permits(intent_id)
        if not decision.permitted:
            return self._maybe_block_input(
                pd,
                intent_id,
                label,
                reason=decision.reason,
                disclosure=("That request is outside what this assistant is chartered to do."),
            )

        # 3. Viveka ethics input check (Antahkarana), additive.
        verdict = self._viveka_check(
            action_type=intent_id,
            content=(message or "")[:4000],
            trace_id=session_id,
            sources=["user_request"],
        )
        if verdict is False:
            return self._maybe_block_input(
                pd,
                intent_id,
                label,
                reason="viveka ethics gate rejected the input",
                disclosure="I can't help with that request.",
            )

        return InputDecision(
            allowed=True,
            intent_id=intent_id,
            data_label=label.label,
            policy_decision_id=pd,
        )

    def _maybe_block_input(
        self,
        pd: str,
        intent_id: str,
        label: DataLabel,
        *,
        reason: str,
        disclosure: str,
    ) -> InputDecision:
        # Shadow mode records the decision but never blocks.
        allowed = not self._enforce
        return InputDecision(
            allowed=allowed,
            intent_id=intent_id,
            reason=reason,
            disclosure="" if allowed else disclosure,
            data_label=label.label,
            policy_decision_id=pd,
        )

    # -- per-tool gate ------------------------------------------------------

    def check_tool(
        self,
        tool_name: str,
        args: dict[str, Any],
        *,
        safety_label: str = "READ_ONLY",
        identity_scopes: Iterable[str] = (),
        is_write: bool = False,
    ) -> ToolGovDecision:
        pd = self._next_pd_id()
        safety = _SAFETY_BY_LABEL.get((safety_label or "READ_ONLY").upper(), SafetyClass.READ_ONLY)
        spec = KernelToolSpec(
            tool_id=_sanitize_tool_id(tool_name),
            name=tool_name or "tool",
            safety_class=safety,
            idempotent=safety in (SafetyClass.READ_ONLY,),
        )
        label = self.classify(json.dumps(args, default=str)[:4000])

        # 1. Kill switch by tool scope.
        if self._kill_blocked(tool_name):
            return self._tool_block(pd, label, reason=f"kill switch engaged for {tool_name!r}")

        # 2. Out-of-model tool policy (kernel ToolPolicy) under the agent's scoped,
        # signed identity (#18). Caller-supplied scopes win; otherwise the verified
        # claim's scopes (re-minted on expiry).
        scopes = tuple(identity_scopes) or self._verified_scopes()
        policy = self._tool_policy.evaluate(spec, self._agent_name, args, identity_scopes=scopes)

        # 2b. Sandbox-equivalent restrictions for in-process tools (#20):
        # filesystem write-confinement (writes only) + egress allowlist for ANY
        # network tool — reads included, since an outbound GET is the exfil/SSRF
        # vector. This is the gate-boundary half; the HTTP-client filter is the other.
        if is_write:
            bad_path = self._unconfined_write_path(args)
            if bad_path is not None:
                return self._tool_block(
                    pd, label, reason=f"write path {bad_path!r} is outside the allowed roots"
                )
        if safety is SafetyClass.NETWORK:
            bad_host = self._blocked_egress_host(args)
            if bad_host is not None:
                return self._tool_block(
                    pd, label, reason=f"egress to {bad_host!r} is not on the allowlist"
                )

        # 3. Autonomy mode (recorded; gating is on policy + risk class).
        signals = AutonomySignals(
            evidence_confidence=0.6,
            policy_confidence=1.0 if policy.allowed else 0.0,
            eval_score=0.6,
            tool_reliability=0.7,
            reversibility=_REVERSIBILITY_BY_SAFETY.get(safety, 0.0),
            task_risk=_TASK_RISK_BY_SAFETY.get(safety, 0.5),
            user_impact=0.5 if is_write else 0.1,
        )
        mode = compute_autonomy(signals, self._caps).mode

        if policy.action is PolicyAction.DENY:
            return self._tool_block(
                pd, label, reason=policy.reason, mode=mode, gate_id=policy.gate_id
            )

        # 4. Require confirmation for high-risk side effects or explicit policy ask.
        needs_confirm = policy.action is PolicyAction.REQUIRE_APPROVAL or (
            is_write and safety in (SafetyClass.NETWORK, SafetyClass.DESTRUCTIVE)
        )
        return ToolGovDecision(
            allowed=True,
            requires_confirmation=needs_confirm and self._enforce,
            reason=policy.reason,
            autonomy_mode=mode.label,
            policy_decision_id=pd,
            data_label=label.label,
            gate_id=policy.gate_id,
        )

    def _tool_block(
        self,
        pd: str,
        label: DataLabel,
        *,
        reason: str,
        mode: AutonomyMode | None = None,
        gate_id: str = "",
    ) -> ToolGovDecision:
        allowed = not self._enforce
        return ToolGovDecision(
            allowed=allowed,
            requires_confirmation=False,
            reason=reason,
            autonomy_mode=(mode.label if mode is not None else ""),
            policy_decision_id=pd,
            data_label=label.label,
            gate_id=gate_id,
        )

    # -- sandbox-equivalent restrictions (#20) ------------------------------

    _PATH_ARG_KEYS: tuple[str, ...] = (
        "path",
        "file_path",
        "filepath",
        "target",
        "destination",
        "output_path",
    )

    def _unconfined_write_path(self, args: dict[str, Any]) -> str | None:
        """Return the first write path that escapes the allowed roots, else None.

        With no roots configured this is a no-op (returns None). When roots are
        set, any absolute or ``..`` path resolving outside every root is rejected —
        the filesystem-confinement half of the in-process sandbox."""
        if not self._write_roots:
            return None
        for key in self._PATH_ARG_KEYS:
            val = args.get(key)
            if not isinstance(val, str) or not val.strip():
                continue
            try:
                resolved = Path(val).expanduser().resolve()
            except Exception:
                return val
            if not any(resolved == root or root in resolved.parents for root in self._write_roots):
                return val
        return None

    def _egress_host_allowed(self, host: str) -> bool:
        host = (host or "").lower().split(":")[0]
        if not host:
            return True
        return any(
            host == allowed or host.endswith("." + allowed) for allowed in self._egress_allowlist
        )

    def _blocked_egress_host(self, args: dict[str, Any]) -> str | None:
        """Return a target host the egress policy forbids, else None.

        Active when an allowlist is set *or* egress_default_deny is on. A network
        *write* whose URL/host isn't allowlisted is denied — the egress half of the
        in-process restriction; read/fetch tools are unaffected at arg level (the
        HTTP-client filter covers those). See also :func:`build_egress_policy`."""
        if not self._egress_allowlist and not self._egress_default_deny:
            return None
        import re as _re
        from urllib.parse import urlparse

        for key in ("url", "endpoint", "host", "webhook", "target_url"):
            val = args.get(key)
            if not isinstance(val, str) or not val.strip():
                continue
            host = urlparse(val).hostname or _re.sub(r"^.*@", "", val).split("/")[0]
            host = (host or "").lower().split(":")[0]
            if host and not self._egress_host_allowed(host):
                return host
        return None

    # -- approval audit -----------------------------------------------------

    def record_approval(
        self,
        call_id: str,
        tool_name: str,
        args: dict[str, Any],
        *,
        approved: bool,
        approver: str,
        reason: str = "",
    ) -> ApprovalResponse:
        request = ApprovalRequest(
            call_id=call_id,
            tool_name=tool_name,
            arguments=dict(args),
            agent_name=self._agent_name,
            reason=reason,
        )
        response = ApprovalResponse(
            call_id=call_id,
            decision=ApprovalDecision.APPROVE if approved else ApprovalDecision.REJECT,
            note=f"approver={approver}; {reason}".strip("; "),
        )
        with self._lock:
            self._approvals.append((request, response))
        return response

    def approval_audit(self) -> list[tuple[ApprovalRequest, ApprovalResponse]]:
        with self._lock:
            return list(self._approvals)

    # -- memory read gate ---------------------------------------------------

    def check_memory_read(
        self,
        memory_id: str,
        *,
        purpose: str = "",
        age_s: float | None = None,
        consented: bool = True,
        subject_id: str = "",
    ) -> MemoryReadDecision:
        request = MemoryReadRequest(
            memory_id=memory_id,
            purpose=purpose,
            age_s=age_s,
            consented=consented,
            subject_id=subject_id,
        )
        with self._lock:
            return self._mem_log.gate(self._mem_policy, request)

    def memory_read_log(self) -> MemoryReadLog:
        return self._mem_log

    # -- context source registry -------------------------------------------

    @property
    def source_registry(self) -> ContextSourceRegistry:
        return self._sources

    def eligible_sources(self, ceiling: Sensitivity | None = None) -> list[str]:
        """Context sources allowed at a run's sensitivity *ceiling* (#5).

        The registry is consulted at runtime so retrieval can be constrained to
        sources the run is cleared to see, instead of pulling from undocumented
        indexes. Returns the eligible source ids, lowest-sensitivity first.
        """
        effective = ceiling if ceiling is not None else self._sensitivity_ceiling
        return [s.source_id for s in self._sources.eligible(effective)]

    @staticmethod
    def classify_source(anchor: str) -> str:
        """Map a fact's source anchor (path / URL) to a registered source id (#5)."""
        a = (anchor or "").lower()
        if a.startswith(("http://", "https://")):
            return "web"
        if "/wiki/" in a or a.startswith("wiki/"):
            return "wiki"
        if "/vault/" in a or a.startswith("vault/") or a.endswith(".md"):
            return "vault"
        return "long_term_memory"

    def is_source_eligible(self, source_id: str) -> bool:
        """True if *source_id* may be surfaced at the run's sensitivity ceiling (#5).

        Unknown sources are *not* blocked (the registry constrains documented
        sources; it doesn't fail-closed on an unrecognised anchor)."""
        src = self._sources.get(source_id)
        if src is None:
            return True
        return src.is_eligible_at(self._sensitivity_ceiling)

    def filter_eligible_facts(
        self, facts: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], int]:
        """Drop context facts whose source is ineligible at the ceiling (#5).

        Returns (kept_facts, dropped_count). A no-op at the default CONFIDENTIAL
        owner ceiling; bites when an operator lowers the ceiling (e.g. public-only)."""
        kept: list[dict[str, Any]] = []
        dropped = 0
        for fact in facts:
            anchor = str(fact.get("source_anchor") or fact.get("anchor") or "")
            if self.is_source_eligible(self.classify_source(anchor)):
                kept.append(fact)
            else:
                dropped += 1
        return kept, dropped

    # -- pre-return output gate --------------------------------------------

    def check_output(
        self,
        text: str,
        *,
        session_id: str,
        intent_id: str = "",
        citation_count: int = 0,
    ) -> OutputDecision:
        pd = self._next_pd_id()
        if not text:
            return OutputDecision(allowed=True, text=text, policy_decision_id=pd)

        verdict = self._viveka_check(
            action_type="chat.response",
            content=text[:4000],
            trace_id=session_id,
            sources=["assistant_turn"],
        )
        if verdict is False:
            allowed = not self._enforce
            return OutputDecision(
                allowed=allowed,
                text=text if allowed else "I can't share that response.",
                reason="viveka ethics gate rejected the output",
                disclosure="" if allowed else "Response withheld by the ethics gate.",
                policy_decision_id=pd,
            )

        escalate, reason = self._bhava_escalation(text, session_id)
        if escalate and self._enforce:
            return OutputDecision(
                allowed=True,
                text=text,
                escalate=True,
                reason=reason,
                disclosure=("I'm flagging this for human review before acting further."),
                policy_decision_id=pd,
            )

        # Grounding gate (#7): a must-cite intent that returns substantive claims
        # with no citations is surfaced as ungrounded — the answer's source lineage
        # gap is disclosed rather than passed off as grounded. Conversational
        # intents are exempt.
        if (
            self._enforce
            and intent_id in _MUST_CITE_INTENTS
            and citation_count == 0
            and len(text.strip()) >= _GROUNDING_MIN_CHARS
        ):
            return OutputDecision(
                allowed=True,
                text=text + _UNGROUNDED_NOTE,
                reason="ungrounded: must-cite intent returned no citations",
                disclosure="ungrounded",
                policy_decision_id=pd,
            )

        return OutputDecision(allowed=True, text=text, policy_decision_id=pd)

    # -- Antahkarana bridges (optional / additive) --------------------------

    def _viveka_check(
        self,
        *,
        action_type: str,
        content: str,
        trace_id: str,
        sources: list[str] | None = None,
        confidence: float = 1.0,
        destructive: bool = False,
        requires_consent: bool = False,
        consent_given: bool = True,
    ) -> bool | None:
        """Return False if Viveka raised an *ethical* concern, True if clean,
        None if the stack is unavailable.

        Calls :meth:`VivekaGate.evaluate` directly (not ``stack.send``) so we can
        block only on the ethical-check set — a conversational turn with no
        citations must not be refused for "no sources" (that advisory signal feeds
        grounding/confidence elsewhere, see #7).
        """
        if not self._antahkarana_live:
            return None
        try:
            from brain.antahkarana.contracts import LayerID

            handler = self._stack.get_handler(LayerID.VIVEKA)
            if handler is None or not hasattr(handler, "evaluate"):
                return None
            payload = {
                "agent": self._agent_name,
                "action_type": action_type,
                "content": content,
                "confidence": confidence,
                "sources": sources or ["user_request"],
                "destructive": destructive,
                "requires_consent": requires_consent,
                "consent_given": consent_given,
            }
            with self._lock:
                verdict = handler.evaluate(payload)
            blocking = [
                c
                for c in verdict.checks
                if not c.passed and getattr(c, "name", "") in _VIVEKA_BLOCKING_CHECKS
            ]
            return not blocking
        except Exception:  # silent-ok: ethics gate is additive, never fails the turn
            log.debug("governance: viveka %s check unavailable", action_type, exc_info=True)
            return None

    def _bhava_escalation(self, text: str, trace_id: str) -> tuple[bool, str]:
        """Ask the Bhava monitor whether a human handoff is warranted (#22)."""
        if not self._antahkarana_live:
            return (False, "")
        try:
            from brain.antahkarana.contracts import Impulse, LayerID

            with self._lock:
                impression = self._stack.send(
                    Impulse(
                        source=LayerID.ATMAN,
                        target=LayerID.BHAVA_MONITOR,
                        kind="state_check",
                        payload={"agent": self._agent_name, "output": text[:2000]},
                        trace_id=trace_id or "",
                    )
                )
            residue = impression.residue if isinstance(impression.residue, dict) else {}
            recovery = residue.get("recovery") or {}
            mode = str(recovery.get("mode", "")) if isinstance(recovery, dict) else ""
            if mode == "human_handoff" or impression.outcome == "rejected":
                return (True, str(recovery.get("instruction", "human handoff recommended")))
        except Exception:
            log.debug("governance: bhava escalation unavailable", exc_info=True)
        return (False, "")

    def record_tool_outcome(
        self,
        tool_name: str,
        args: dict[str, Any],
        *,
        safety_label: str,
        success: bool,
        trace_id: str = "",
    ) -> None:
        """Feed the tool outcome to Karma (#40); reversibility binding is handled by
        the harness's existing pre-mutation checkpoint (tools.py)."""
        if not self._antahkarana_live:
            return
        try:
            from brain.antahkarana.contracts import Impulse, LayerID

            with self._lock:
                self._stack.send(
                    Impulse(
                        source=LayerID.KARMA,
                        target=LayerID.ATMAN,
                        kind="tool_outcome",
                        payload={
                            "agent": self._agent_name,
                            "tool": tool_name,
                            "safety": safety_label,
                            "success": bool(success),
                        },
                        trace_id=trace_id or "",
                    )
                )
        except Exception:
            log.debug("governance: karma record unavailable", exc_info=True)


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def load_charter(
    agent_name: str = "chat_agent", *, charter_dir: Path | None = None
) -> AgentCharter:
    """Load a versioned charter YAML; fall back to a permissive default."""
    base = charter_dir or _CHARTER_DIR
    path = base / f"{agent_name}.yaml"
    try:
        import yaml

        data = yaml.safe_load(path.read_text()) or {}
        return AgentCharter.from_dict(data)
    except Exception:
        log.warning("governance: no charter at %s; using permissive default", path)
        return AgentCharter(agent_name=agent_name, purpose="(default permissive charter)")


def _tools_fingerprint(tools: Any) -> str:
    """Stable short hash of the registered tool names (the tools dimension of the
    release tuple)."""
    try:
        names = sorted(getattr(tools, "tools", {}).keys())
    except Exception:
        names = []
    import hashlib

    return "sha256:" + hashlib.sha256(json.dumps(names).encode()).hexdigest()[:16]


def _default_sources() -> ContextSourceRegistry:
    reg = ContextSourceRegistry()
    reg.register(ContextSource("vault", owner="operator", sensitivity=Sensitivity.CONFIDENTIAL))
    reg.register(
        ContextSource("long_term_memory", owner="operator", sensitivity=Sensitivity.CONFIDENTIAL)
    )
    reg.register(ContextSource("wiki", owner="operator", sensitivity=Sensitivity.INTERNAL))
    reg.register(
        ContextSource(
            "web",
            owner="external",
            sensitivity=Sensitivity.PUBLIC,
            access_mode=AccessMode.READ_ONLY,
            ttl_s=86_400,
        )
    )
    return reg


def build_governance_gate(
    settings: Any,
    *,
    agent_name: str = "chat_agent",
    prompt_version: str = "",
    provider: str = "",
    model: str = "",
    tools: Any | None = None,
    db_path: str | Path | None = None,
    principal_id: str | None = None,
) -> GovernanceGate | None:
    """Build a :class:`GovernanceGate` from settings, or ``None`` when disabled.

    Shared by the two live entry points (``brain/serve/chat_runtime.py`` and
    ``brain/cli/chat.py``) so construction is identical for CLI and serve. The
    principal's role (from ``policies.principal_roles``) drives the identity scopes
    (#18) and the retrieval sensitivity ceiling (#5).
    """
    policies = getattr(settings, "policies", None)
    if policies is None or not getattr(policies, "governance_enabled", False):
        return None

    enforce = bool(getattr(policies, "governance_enforce", True))
    antahkarana_live = bool(getattr(policies, "antahkarana_live", True))

    # Resolve the principal → role → scopes + sensitivity ceiling (#18 / #5).
    principal = principal_id or "local_owner"
    roles = dict(getattr(policies, "principal_roles", {}) or {})
    role = roles.get(principal, getattr(policies, "default_principal_role", "owner"))
    profile = role_profile(role)
    granted_scopes = tuple(profile["scopes"])
    sensitivity_ceiling = profile["ceiling"]

    charter = load_charter(agent_name)
    # Identity enforcement (#18): every tool call is evaluated against the agent's
    # scoped, signed identity; a tool needing a scope outside the grant is denied.
    tool_policy = ToolPolicy.normal(identity_required=True)
    release = ReleaseTuple(
        prompt_version=prompt_version,
        model=model,
        provider=provider,
        policy_bundle=charter.fingerprint(),
        tools_version=_tools_fingerprint(tools) if tools is not None else "",
        memory_version="ltm.v1",
    )

    paths = getattr(settings, "paths", None)
    state_dir = getattr(paths, "state_dir", None)
    killswitch_path = Path(state_dir) / "governance" / "killswitch.json" if state_dir else None

    # Filesystem write-confinement roots (#20): writes must resolve under one of
    # these. Defaults to the operator's own dirs so legitimate writes pass.
    write_roots: list[str | Path] = [Path.cwd()]
    for attr in ("vault", "vault_dir", "state_dir", "db_path"):
        p = getattr(paths, attr, None)
        if p:
            write_roots.append(Path(p).parent if str(p).endswith(".db") else Path(p))
    egress_allowlist = list(getattr(policies, "egress_allowlist", ()) or ())
    egress_default_deny = bool(getattr(policies, "egress_default_deny", False))
    # Publish the egress policy to the process-wide kernel NetworkPolicyFilter and
    # install the transport-universal httpx guard so EVERY httpx client (MCP,
    # connectors, future tools) is enforced — not only arg-inspection (#20).
    try:
        from brain.kernel.network_policy import install_httpx_egress_guard, set_egress_allowlist

        set_egress_allowlist(egress_allowlist, default_deny=egress_default_deny)
        install_httpx_egress_guard()
    except Exception:
        log.debug("governance: could not publish egress policy / install httpx guard")

    stack = None
    if antahkarana_live:
        stack = _build_stack(db_path or state_dir)

    return GovernanceGate(
        charter=charter,
        tool_policy=tool_policy,
        release=release,
        agent_name=agent_name,
        memory_read_policy=MemoryReadPolicy(require_consent=False),
        source_registry=_default_sources(),
        stack=stack,
        enforce=enforce,
        antahkarana_live=antahkarana_live,
        killswitch_path=killswitch_path,
        granted_scopes=granted_scopes,
        egress_allowlist=egress_allowlist,
        egress_default_deny=egress_default_deny,
        write_roots=write_roots,
        sensitivity_ceiling=sensitivity_ceiling,
        principal_id=principal,
        principal_role=role,
        identity_state_dir=state_dir,
        identity_ttl_s=int(getattr(policies, "identity_ttl_s", 3600)),
    )


# Process-level cache so the Antahkarana stack (sqlite + 12 layers) is built once
# per (db, agent, model), and every AgentHarness site shares one governed gate (#2).
_SHARED_GATES: dict[str, GovernanceGate | None] = {}


def get_shared_gate(
    settings: Any,
    *,
    agent_name: str = "chat_agent",
    provider: str = "",
    model: str = "",
    tools: Any | None = None,
) -> GovernanceGate | None:
    """Build (and process-cache) the governed gate for an agent, or None if disabled.

    The single construction entry point used by every ``AgentHarness`` site so
    governance coverage is uniform (chat, sub-agents, agent-builder, simulations,
    autotune). Sub-agents should instead call :meth:`GovernanceGate.derive_subagent`
    on the parent's gate so they inherit the exact same authority."""
    if not getattr(getattr(settings, "policies", None), "governance_enabled", False):
        return None
    state_dir = getattr(getattr(settings, "paths", None), "state_dir", "")
    key = f"{state_dir}:{agent_name}:{model}"
    if key not in _SHARED_GATES:
        _SHARED_GATES[key] = build_governance_gate(
            settings,
            agent_name=agent_name,
            provider=provider,
            model=model,
            tools=tools,
            db_path=state_dir or None,
        )
    return _SHARED_GATES[key]


def subagent_gate(settings: Any, name: str) -> GovernanceGate | None:
    """Governed gate for a spawned sub-agent / builder / simulation (#2 coverage).

    Inherits the chat agent's full authority (charter, policy, scoped identity,
    kill switch, Antahkarana stack) via :meth:`GovernanceGate.derive_subagent`,
    relabelled to *name* so traces attribute the right actor. A sub-agent can
    therefore never act outside the parent agent's governance."""
    parent = get_shared_gate(settings, agent_name="chat_agent")
    return parent.derive_subagent(name) if parent is not None else None


def _charter_scopes(charter: AgentCharter) -> tuple[str, ...]:
    """Derive the identity scopes an agent is granted from its charter (#18).

    The owner's chat agent gets the full local toolset (destructive stays
    approval-gated by policy, not identity). A tool that declares a permission
    scope outside this grant is denied at the identity gate."""
    from brain.agent_identity import Scope, normalize_scopes

    scopes: list[str] = [
        Scope.TOOLS_READ.value,
        Scope.MEMORY_READ.value,
    ]
    allowed = " ".join(charter.allowed_intents) if charter.allowed_intents else "*"
    wide = allowed == "*" or not charter.allowed_intents
    if wide or any(k in allowed for k in ("knowledge", "decision", "meeting", "memory")):
        scopes += [Scope.TOOLS_WRITE.value, Scope.MEMORY_WRITE.value]
    if wide or any(k in allowed for k in ("research", "travel", "web", "codebase")):
        scopes += [Scope.TOOLS_NETWORK.value, Scope.WEB_SEARCH.value, Scope.WEB_FETCH.value]
    if wide or "workflow" in allowed:
        scopes += [Scope.MCP_CALL.value, Scope.AGENT_SPAWN.value]
    # Destructive is permitted but stays behind the approval gate (policy step 8),
    # so granting the scope only prevents an identity-deny that would block the
    # confirmation UX.
    scopes.append(Scope.TOOLS_DESTRUCTIVE.value)
    return normalize_scopes(scopes)


def _build_stack(db_path: str | Path | None) -> Any | None:
    """Build the Viveka + Bhava + Karma Antahkarana stack (Sabha off), or ``None``."""
    if db_path is None:
        return None
    try:
        from brain.antahkarana.builder import build_stack
        from brain.antahkarana.config import AntahkaranaConfig

        path = Path(db_path)
        if path.is_dir():
            path = path / "antahkarana.db"
        config = AntahkaranaConfig(
            enabled=True,
            viveka_enabled=True,
            bhava_monitor_enabled=True,
            karma_enabled=True,
            prana_enabled=True,
            sabha_enabled=False,
        )
        return build_stack(path, config)
    except Exception:
        log.warning("governance: Antahkarana stack unavailable; deterministic gates only")
        return None
