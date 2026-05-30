"""Self-grading harness audit (Wave 5E).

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

Probes intentionally check *capability presence*, not per-run evidence: "does
this runtime have a Tool Gateway?" not "did run X go through it". Per-run
conformance is the job of trace review; this is the structural audit.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass, field
from enum import Enum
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
        _probe_partial(
            "brain.context_packs.schema_v2",
            "ContextPackV2",
            note="pack declares sources; no standalone freshness/TTL registry",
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
        _probe_partial(
            "brain.kernel.memory_provider",
            "MemoryRouter",
            note="read routing present; consent/freshness logging partial",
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
        _probe_partial(
            "brain.memory.store",
            "MemoryStore",
            note="supersession via soft-delete; no explicit conflict ledger",
        ),
    ),
    # --- Policy-governed ---
    ControlSpec(
        12,
        "Policy engine",
        _O.POLICY_GOVERNED,
        _S.P0,
        _probe_present("brain.kernel.execpolicy", "ExecPolicy"),
    ),
    ControlSpec(
        13,
        "Data classification",
        _O.POLICY_GOVERNED,
        _S.P1,
        _probe_partial(
            "brain.kernel.contracts",
            "SafetyClass",
            note="tool-level safety class; document-level PII labels partial",
        ),
    ),
    ControlSpec(
        14,
        "Privacy controls",
        _O.POLICY_GOVERNED,
        _S.P1,
        _probe_present("brain.kernel.secret_redactor", "SecretRedactor"),
    ),
    # --- Tool-controlled ---
    ControlSpec(
        1,
        "Agent charter",
        _O.TOOL_CONTROLLED,
        _S.P1,
        _probe_partial(
            "brain.kernel.agent_definition",
            "AgentDefinition",
            note="declarative bundle exists; no explicit allowed/denied-intent charter",
        ),
    ),
    ControlSpec(
        2,
        "Autonomy boundary",
        _O.TOOL_CONTROLLED,
        _S.P0,
        _probe_present("brain.kernel.autonomy", "AutonomyMode", "compute_autonomy"),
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
        _probe_present("brain.agent_identity", "RunIdentity"),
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
        _probe_present("brain.kernel.sandbox", "Sandbox"),
    ),
    ControlSpec(
        21,
        "Human approval",
        _O.TOOL_CONTROLLED,
        _S.P0,
        _probe_present("brain.kernel.approvals", "ApprovalRegistry"),
    ),
    ControlSpec(
        22,
        "Escalation path",
        _O.TOOL_CONTROLLED,
        _S.P1,
        _probe_present("brain.kernel.compensation", "CompensationDispatcher"),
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
        _probe_partial(
            "brain.security",
            "content_safety",
            note="content-safety scanner present; no standing prompt-injection/jailbreak suite",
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
        _probe_partial(
            "brain.kernel.run_state",
            "RunState",
            note="versioned snapshot/resume present; mid-tool checkpointing partial",
        ),
    ),
    ControlSpec(
        36,
        "Replayability",
        _O.REVERSIBLE,
        _S.P1,
        _probe_partial(
            "brain.kernel.reversibility",
            "MutationStore",
            note="mutation ledger + decision replay field; no byte-for-byte ReplayPacket yet",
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
        _probe_partial(
            "brain.kernel.tokenomics",
            "TokenomicsLedger",
            note="cost-per-trusted-outcome present; CSAT/revenue-by-intent not wired",
        ),
    ),
    # --- Continuously improving ---
    ControlSpec(
        35,
        "Release tuple",
        _O.CONTINUOUSLY_IMPROVING,
        _S.P1,
        _probe_partial(
            "brain.autotune.schemas",
            "PromotionBundle",
            note="promotion bundle pins tuple; full prompt+model+policy+context tuple partial",
        ),
    ),
    ControlSpec(
        38,
        "Incident response",
        _O.CONTINUOUSLY_IMPROVING,
        _S.P1,
        _probe_partial(
            "brain.kernel.autonomy",
            "DegradeTrigger",
            note="autonomy degradation triggers present; no severity matrix / kill-switch runbook",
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
