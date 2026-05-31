"""Self-grading harness audit (Survival Layer).

The ContextOS "Agent Harness Audit" grades a runtime against eight evidence-
backed outcomes decomposed into forty runtime controls. This module makes
SecondBrain grade *itself*: each control carries a deterministic ``probe`` that
inspects the live runtime (is the subsystem importable / wired?) and returns
PASS / PARTIAL / FAIL with the evidence it found and a severity.

The point is an honest scorecard, not a green wall. Probes are conservative —
PARTIAL when a control is present but incomplete or unverified, FAIL when it is
genuinely absent — so the report is a forcing function for the next wave, not
marketing. It is deterministic (pure import/attribute checks, no network, no
run state) so ``sb harness audit`` gives the same answer every time and can gate
CI.

Two probe classes. ``_probe_present`` checks *capability presence* (is the
subsystem importable?). ``_probe_wired`` goes further — learning from the
external ContextOS harness-audit skill's "no artifact, no pass" rule — and only
passes a control when its primitive is **referenced by the live GovernanceGate
and that gate is constructed at a live entry point**. A capability that exists
in the kernel but is never wired into the agent the user actually hits scores
PARTIAL, not PASS. That is the exact "built but bypassed" gap a presence-only
probe misses. Per-run conformance is still the job of trace review; this is the
structural + wiring audit.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Callable

__all__ = [
    "ControlStatus",
    "Severity",
    "Outcome",
    "ControlResult",
    "ControlSpec",
    "OutcomeRollup",
    "AuditReport",
    "run_harness_audit",
    "CONTROLS",
]


class ControlStatus(str, Enum):
    PASS = "pass"
    PARTIAL = "partial"
    FAIL = "fail"


class Severity(str, Enum):
    P0 = "P0"  # launch blocker
    P1 = "P1"  # beta constraint / reliability debt
    P2 = "P2"  # maturity improvement


class Outcome(str, Enum):
    """The eight evidence-backed outcomes controls roll up into."""

    CONTEXT_AWARE = "context_aware"
    POLICY_GOVERNED = "policy_governed"
    TOOL_CONTROLLED = "tool_controlled"
    VALIDATED = "validated"
    OBSERVABLE = "observable"
    REVERSIBLE = "reversible"
    MEASURABLE = "measurable"
    CONTINUOUSLY_IMPROVING = "continuously_improving"


# ---------------------------------------------------------------------------
# Probe helpers — pure import/attribute checks
# ---------------------------------------------------------------------------


def _present(module: str, *symbols: str) -> tuple[bool, str]:
    """Return (all-present, evidence). Evidence names the module + found symbols."""
    try:
        mod = importlib.import_module(module)
    except Exception as exc:  # noqa: BLE001  # absence is the signal, not an error
        return False, f"{module} not importable ({type(exc).__name__})"
    missing = [s for s in symbols if not hasattr(mod, s)]
    if missing:
        return False, f"{module} missing {', '.join(missing)}"
    found = ", ".join(symbols) if symbols else "module"
    return True, f"{module} [{found}]"


def _probe_present(module: str, *symbols: str) -> Callable[[], tuple[ControlStatus, str]]:
    """A probe that is PASS when every symbol is importable, else FAIL."""

    def _p() -> tuple[ControlStatus, str]:
        ok, evidence = _present(module, *symbols)
        return (ControlStatus.PASS if ok else ControlStatus.FAIL), evidence

    return _p


def _probe_partial(
    module: str, *symbols: str, note: str = ""
) -> Callable[[], tuple[ControlStatus, str]]:
    """A probe that is PARTIAL when present (capability exists but is incomplete)."""

    def _p() -> tuple[ControlStatus, str]:
        ok, evidence = _present(module, *symbols)
        if not ok:
            return ControlStatus.FAIL, evidence
        return ControlStatus.PARTIAL, f"{evidence} — {note}" if note else evidence

    return _p


def _probe_absent(note: str) -> Callable[[], tuple[ControlStatus, str]]:
    """A probe for a control SecondBrain does not yet implement — honest FAIL."""

    def _p() -> tuple[ControlStatus, str]:
        return ControlStatus.FAIL, note

    return _p


# ---------------------------------------------------------------------------
# Wiring probes — "built ≠ enforced". A capability that is importable but never
# wired into the live agent path is the exact gap the external harness-audit
# skill flags: no artifact on the live boundary, no pass. These probes downgrade
# such controls to PARTIAL until the primitive is referenced by the live
# GovernanceGate *and* that gate is constructed at a live entry point.
# ---------------------------------------------------------------------------

_REPO_ROOT = Path(__file__).resolve().parents[2]
_LIVE_GATE_MODULE = "brain/agent/governance.py"
_LIVE_ENTRY_POINTS = ("brain/serve/chat_runtime.py", "brain/cli/chat.py")


def _file_contains(rel_path: str, token: str) -> bool:
    try:
        p = _REPO_ROOT / rel_path
        return p.exists() and token in p.read_text(encoding="utf-8")
    except Exception:  # noqa: BLE001 — absence is the signal
        return False


def _gate_is_live() -> bool:
    """True if the GovernanceGate is actually constructed at a live entry point."""
    return any(_file_contains(ep, "get_shared_gate") for ep in _LIVE_ENTRY_POINTS) or any(
        _file_contains(ep, "build_governance_gate") for ep in _LIVE_ENTRY_POINTS
    )


def _probe_wired(
    module: str,
    *symbols: str,
    gate_token: str,
    note: str = "importable in the kernel but not enforced on the live agent path",
) -> Callable[[], tuple[ControlStatus, str]]:
    """PASS only when the capability is importable AND referenced by the live gate
    AND the gate is constructed at a live entry point; PARTIAL when present but not
    wired; FAIL when absent. This is the self-audit's no-artifact-no-pass rule."""

    def _p() -> tuple[ControlStatus, str]:
        ok, evidence = _present(module, *symbols)
        if not ok:
            return ControlStatus.FAIL, evidence
        if _file_contains(_LIVE_GATE_MODULE, gate_token) and _gate_is_live():
            return ControlStatus.PASS, f"{evidence} — enforced via live GovernanceGate"
        return ControlStatus.PARTIAL, f"{evidence} — {note}"

    return _p


# ---------------------------------------------------------------------------
# Control + result + report types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ControlSpec:
    id: int
    name: str
    outcome: Outcome
    severity: Severity
    probe: Callable[[], tuple[ControlStatus, str]]


@dataclass(frozen=True)
class ControlResult:
    id: int
    name: str
    outcome: Outcome
    severity: Severity
    status: ControlStatus
    evidence: str


@dataclass(frozen=True)
class OutcomeRollup:
    outcome: Outcome
    passed: int
    partial: int
    failed: int

    @property
    def total(self) -> int:
        return self.passed + self.partial + self.failed

    @property
    def score(self) -> float:
        """Outcome score in [0,1]: pass=1, partial=0.5, fail=0."""
        if not self.total:
            return 0.0
        return (self.passed + 0.5 * self.partial) / self.total


@dataclass
class AuditReport:
    results: list[ControlResult]
    rollups: list[OutcomeRollup] = field(default_factory=list)

    @property
    def passed(self) -> int:
        return sum(1 for r in self.results if r.status is ControlStatus.PASS)

    @property
    def partial(self) -> int:
        return sum(1 for r in self.results if r.status is ControlStatus.PARTIAL)

    @property
    def failed(self) -> int:
        return sum(1 for r in self.results if r.status is ControlStatus.FAIL)

    @property
    def total(self) -> int:
        return len(self.results)

    @property
    def score(self) -> float:
        """Overall score in [0,1] (pass=1, partial=0.5, fail=0)."""
        if not self.results:
            return 0.0
        return (self.passed + 0.5 * self.partial) / self.total

    def blockers(self) -> list[ControlResult]:
        """Failing P0 controls — the launch blockers."""
        return [
            r for r in self.results if r.status is ControlStatus.FAIL and r.severity is Severity.P0
        ]

    def to_dict(self) -> dict:
        return {
            "score": round(self.score, 3),
            "passed": self.passed,
            "partial": self.partial,
            "failed": self.failed,
            "total": self.total,
            "blockers": [r.name for r in self.blockers()],
            "outcomes": [
                {
                    "outcome": ro.outcome.value,
                    "score": round(ro.score, 3),
                    "passed": ro.passed,
                    "partial": ro.partial,
                    "failed": ro.failed,
                }
                for ro in self.rollups
            ],
            "controls": [
                {
                    "id": r.id,
                    "name": r.name,
                    "outcome": r.outcome.value,
                    "severity": r.severity.value,
                    "status": r.status.value,
                    "evidence": r.evidence,
                }
                for r in self.results
            ],
        }


# ---------------------------------------------------------------------------
# The forty controls
# ---------------------------------------------------------------------------

_O = Outcome
_S = Severity

CONTROLS: tuple[ControlSpec, ...] = (
    # --- Context-aware ---
    ControlSpec(
        5,
        "Context source registry",
        _O.CONTEXT_AWARE,
        _S.P1,
        _probe_wired(
            "brain.kernel.context_sources",
            "ContextSourceRegistry",
            "ContextSource",
            "Sensitivity",
            gate_token="filter_eligible_facts",
        ),
    ),
    ControlSpec(
        6,
        "Context compiler",
        _O.CONTEXT_AWARE,
        _S.P0,
        _probe_present("brain.context_packs.compiler", "ContextPackCompiler"),
    ),
    ControlSpec(
        7,
        "Grounding and evidence",
        _O.CONTEXT_AWARE,
        _S.P0,
        _probe_present("brain.contracts.envelopes", "EvidenceManifestEntry"),
    ),
    ControlSpec(
        8,
        "Context budget control",
        _O.CONTEXT_AWARE,
        _S.P1,
        _probe_present("brain.kernel.run_context", "RunBudget"),
    ),
    ControlSpec(
        9,
        "Memory read policy",
        _O.CONTEXT_AWARE,
        _S.P1,
        _probe_wired(
            "brain.kernel.memory_read_policy",
            "MemoryReadPolicy",
            "MemoryReadLog",
            gate_token="check_memory_read",
        ),
    ),
    ControlSpec(
        10,
        "Memory write policy",
        _O.CONTEXT_AWARE,
        _S.P1,
        _probe_present("brain.kernel.hooks", "MemoryWriteValidationHook"),
    ),
    ControlSpec(
        11,
        "Contradiction handling",
        _O.CONTEXT_AWARE,
        _S.P2,
        _probe_present(
            "brain.kernel.contradiction_ledger",
            "ContradictionLedger",
            "Contradiction",
        ),
    ),
    # --- Policy-governed ---
    ControlSpec(
        12,
        "Policy engine",
        _O.POLICY_GOVERNED,
        _S.P0,
        _probe_wired("brain.kernel.tooling.permissions", "ToolPolicy", gate_token="ToolPolicy"),
    ),
    ControlSpec(
        13,
        "Data classification",
        _O.POLICY_GOVERNED,
        _S.P1,
        _probe_wired(
            "brain.kernel.data_classification",
            "classify_text",
            "DataLabel",
            "Sensitivity",
            gate_token="classify_text",
        ),
    ),
    ControlSpec(
        14,
        "Privacy controls",
        _O.POLICY_GOVERNED,
        _S.P1,
        _probe_wired("brain.kernel.secret_redactor", "SecretRedactor", gate_token="redact_logs"),
    ),
    # --- Tool-controlled ---
    ControlSpec(
        1,
        "Agent charter",
        _O.TOOL_CONTROLLED,
        _S.P1,
        _probe_wired("brain.kernel.agent_charter", "AgentCharter", gate_token="AgentCharter"),
    ),
    ControlSpec(
        2,
        "Autonomy boundary",
        _O.TOOL_CONTROLLED,
        _S.P0,
        _probe_wired(
            "brain.kernel.autonomy",
            "AutonomyMode",
            "compute_autonomy",
            gate_token="compute_autonomy",
        ),
    ),
    ControlSpec(
        3,
        "Intent taxonomy",
        _O.TOOL_CONTROLLED,
        _S.P1,
        _probe_present("brain.harness.intent_contract", "SideEffectLevel"),
    ),
    ControlSpec(
        4,
        "Planner/executor split",
        _O.TOOL_CONTROLLED,
        _S.P1,
        _probe_present("brain.kernel.runner", "Runner"),
    ),
    ControlSpec(
        15,
        "Tool manifest",
        _O.TOOL_CONTROLLED,
        _S.P0,
        _probe_present("brain.kernel.contracts", "ToolSpec"),
    ),
    ControlSpec(
        16,
        "Tool Gateway",
        _O.TOOL_CONTROLLED,
        _S.P0,
        _probe_present("brain.kernel.tooling.executor", "ToolExecutor"),
    ),
    ControlSpec(
        17,
        "Tool risk class",
        _O.TOOL_CONTROLLED,
        _S.P0,
        _probe_present("brain.kernel.contracts", "SafetyClass", "ReversalSpec"),
    ),
    ControlSpec(
        18,
        "Identity and authorization",
        _O.TOOL_CONTROLLED,
        _S.P0,
        _probe_wired("brain.agent_identity", "RunIdentity", gate_token="_mint_claim"),
    ),
    ControlSpec(
        19,
        "Secret handling",
        _O.TOOL_CONTROLLED,
        _S.P0,
        _probe_present("brain.kernel.secret_redactor", "SecretRedactor"),
    ),
    ControlSpec(
        20,
        "Network and sandbox controls",
        _O.TOOL_CONTROLLED,
        _S.P0,
        _probe_wired(
            "brain.kernel.network_policy",
            "install_httpx_egress_guard",
            "assert_url_allowed",
            gate_token="install_httpx_egress_guard",
        ),
    ),
    ControlSpec(
        21,
        "Human approval",
        _O.TOOL_CONTROLLED,
        _S.P0,
        _probe_wired("brain.kernel.approvals", "ApprovalRegistry", gate_token="record_approval"),
    ),
    ControlSpec(
        22,
        "Escalation path",
        _O.TOOL_CONTROLLED,
        _S.P1,
        _probe_wired(
            "brain.kernel.compensation",
            "CompensationDispatcher",
            gate_token="_bhava_escalation",
        ),
    ),
    # --- Validated ---
    ControlSpec(
        26,
        "Offline evals",
        _O.VALIDATED,
        _S.P0,
        _probe_present("brain.kernel.eval", "EvalSuite", "EvalRunner"),
    ),
    ControlSpec(
        27,
        "Trajectory evals",
        _O.VALIDATED,
        _S.P2,
        _probe_present(
            "brain.kernel.trajectory_eval",
            "ExpectedTrajectory",
            "evaluate_trajectory",
            "evaluate_run",
        ),
    ),
    ControlSpec(
        28,
        "Online validation",
        _O.VALIDATED,
        _S.P1,
        _probe_present("brain.quality.gates", "CompositeQualityGateEvaluator"),
    ),
    ControlSpec(
        29,
        "Red-team coverage",
        _O.VALIDATED,
        _S.P1,
        _probe_present(
            "brain.kernel.red_team",
            "default_red_team_suite",
            "evaluate_defense",
            "RedTeamCategory",
        ),
    ),
    # --- Observable ---
    ControlSpec(
        30, "Observability", _O.OBSERVABLE, _S.P0, _probe_present("brain.kernel.events", "EventBus")
    ),
    ControlSpec(
        31,
        "Standard telemetry",
        _O.OBSERVABLE,
        _S.P1,
        _probe_present("brain.kernel.run_context", "RunContext"),
    ),
    # --- Reversible ---
    ControlSpec(
        23,
        "State machine",
        _O.REVERSIBLE,
        _S.P1,
        _probe_present("brain.kernel.run_state", "RunState"),
    ),
    ControlSpec(
        24,
        "Idempotency",
        _O.REVERSIBLE,
        _S.P0,
        _probe_present("brain.kernel.contracts", "MutationRef"),
    ),
    ControlSpec(
        25,
        "Durable execution",
        _O.REVERSIBLE,
        _S.P1,
        _probe_present(
            "brain.kernel.durable_execution",
            "WorkflowJournal",
            "StepCheckpoint",
        ),
    ),
    ControlSpec(
        36,
        "Replayability",
        _O.REVERSIBLE,
        _S.P1,
        _probe_present(
            "brain.kernel.replay",
            "ReplayPacket",
            "capture_replay_packet",
            "verify_replay",
        ),
    ),
    ControlSpec(
        37,
        "Rollback and compensation",
        _O.REVERSIBLE,
        _S.P0,
        _probe_present("brain.kernel.recovery_loop", "RecoveryLoop"),
    ),
    # --- Measurable ---
    ControlSpec(
        32,
        "Cost and latency controls",
        _O.MEASURABLE,
        _S.P1,
        _probe_present("brain.kernel.tokenomics", "TokenomicsLedger"),
    ),
    ControlSpec(
        33,
        "Model/provider routing",
        _O.MEASURABLE,
        _S.P1,
        _probe_present("brain.kernel.model_router", "ModelRouter"),
    ),
    ControlSpec(
        34,
        "Fallback behavior",
        _O.MEASURABLE,
        _S.P1,
        _probe_present("brain.kernel.compensation", "PLAYBOOK", "CompensationAction"),
    ),
    ControlSpec(
        39,
        "Business measurement",
        _O.MEASURABLE,
        _S.P2,
        _probe_present(
            "brain.kernel.business_metrics",
            "BusinessMetricsLedger",
            "OutcomeMetric",
        ),
    ),
    # --- Continuously improving ---
    ControlSpec(
        35,
        "Release tuple",
        _O.CONTINUOUSLY_IMPROVING,
        _S.P1,
        _probe_present(
            "brain.kernel.release_tuple",
            "ReleaseTuple",
        ),
    ),
    ControlSpec(
        38,
        "Incident response",
        _O.CONTINUOUSLY_IMPROVING,
        _S.P1,
        _probe_present(
            "brain.kernel.incident_response",
            "IncidentSeverity",
            "KillSwitch",
            "IncidentRunbook",
        ),
    ),
    ControlSpec(
        40,
        "Continuous improvement",
        _O.CONTINUOUSLY_IMPROVING,
        _S.P0,
        _probe_present("brain.autotune.promotion_gate", "evaluate_promotion_gate"),
    ),
)


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def run_harness_audit(controls: tuple[ControlSpec, ...] = CONTROLS) -> AuditReport:
    """Probe every control and roll the results up into the eight outcomes."""
    results: list[ControlResult] = []
    for spec in sorted(controls, key=lambda c: c.id):
        try:
            status, evidence = spec.probe()
        except Exception as exc:  # noqa: BLE001  # a broken probe must not abort the audit
            status, evidence = ControlStatus.FAIL, f"probe error: {exc}"
        results.append(
            ControlResult(
                id=spec.id,
                name=spec.name,
                outcome=spec.outcome,
                severity=spec.severity,
                status=status,
                evidence=evidence,
            )
        )

    rollups: list[OutcomeRollup] = []
    for outcome in Outcome:
        group = [r for r in results if r.outcome is outcome]
        if not group:
            continue
        rollups.append(
            OutcomeRollup(
                outcome=outcome,
                passed=sum(1 for r in group if r.status is ControlStatus.PASS),
                partial=sum(1 for r in group if r.status is ControlStatus.PARTIAL),
                failed=sum(1 for r in group if r.status is ControlStatus.FAIL),
            )
        )

    return AuditReport(results=results, rollups=rollups)
