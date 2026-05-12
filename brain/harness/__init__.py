"""SecondBrain Harness — ContextOS-style governance primitives.

Fills the gaps the kernel does not own:

* :class:`IntentContract` — typed declaration of an intent's inputs,
  outputs, evidence, side-effect class, and approval tier (Phase 0).
* :class:`ApprovalMode` / :class:`ApprovalOutcome` /
  :func:`gate_pending_result` — replaces the today-collapsed
  ``PolicyAction.REQUIRE_APPROVAL → PERMISSION_DENIED`` with a distinct
  ``gate_pending`` ToolResult (Phase 4).
* :class:`ContextPackManifest` + :func:`diff_manifests` — version
  artefact for Pack ``5.1.0 → 5.2.0`` deltas (Phase 2).
* :func:`build_decision_receipt` — derive a typed
  :class:`RuntimeDecisionRecord` from any SDK run result (Phase 5).
* :func:`evaluate_run` — five-evaluator pass (policy / utility / latency
  / safety / economics) producing an :class:`EvalReport` (Phase 6).
* :class:`RolloutStage`, :class:`Rollout` — shadow → canary → full with
  a filesystem kill switch (Phase 7).
* :class:`TypedProposal` — typed improvement proposals from operator
  corrections (Phase 8).
* :func:`pre_side_effect_critic_hook` — SDK PreToolUse hook that blocks
  side-effecting tools until ``critic.verify`` has passed for the plan
  (Phase 3 enforcement).
"""

from __future__ import annotations

from .approval import (
    ApprovalGate,
    ApprovalMode,
    ApprovalOutcome,
    gate_pending_result,
)
from .decision_receipt import build_decision_receipt
from .evaluators import EvalReport, EvalVerdict, evaluate_run
from .intent_contract import IntentContract, SideEffectLevel
from .manifest import ContextPackManifest, ManifestDelta, diff_manifests
from .proposals import ProposalKind, TypedProposal
from .rollout import KillSwitch, Rollout, RolloutStage
from .sdk_hooks import pre_side_effect_critic_hook, verify_marker_hook

__all__ = [
    # Phase 0 — intent
    "IntentContract",
    "SideEffectLevel",
    # Phase 2 — pack manifest
    "ContextPackManifest",
    "ManifestDelta",
    "diff_manifests",
    # Phase 3 — pre-side-effect critic gate
    "pre_side_effect_critic_hook",
    "verify_marker_hook",
    # Phase 4 — approval gate
    "ApprovalGate",
    "ApprovalMode",
    "ApprovalOutcome",
    "gate_pending_result",
    # Phase 5 — decision receipt
    "build_decision_receipt",
    # Phase 6 — evaluators
    "EvalReport",
    "EvalVerdict",
    "evaluate_run",
    # Phase 7 — rollout
    "KillSwitch",
    "Rollout",
    "RolloutStage",
    # Phase 8 — improvement proposals
    "ProposalKind",
    "TypedProposal",
]
