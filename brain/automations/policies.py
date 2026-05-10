"""Concurrency + execution-mode policies for autopilot-style automations.

These types encode the managed-agents umbrella doc's autopilot contract at
the SB automation layer — they don't own scheduling (SB's routines/session
automations still do) but they give callers a uniform way to ask *"given a
new trigger firing, what should happen to the in-flight run?"* and *"is
this run supposed to leave a decision/paper trail or just execute?"*

Stateless, pure-Python, no IO. Tested as a small contract.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class ConcurrencyPolicy(str, Enum):
    """What to do when a new trigger fires while a run is still in flight.

    * ``SKIP`` — silently drop the new trigger (idempotent work,
      "another run just does the same thing so once is enough")
    * ``QUEUE`` — wait for the running one to finish, then run
    * ``REPLACE`` — cancel the active run and start a new one (fresh data
      wins; common for metric trackers)
    """

    SKIP = "skip"
    QUEUE = "queue"
    REPLACE = "replace"


class ConcurrencyAction(str, Enum):
    """What :func:`decide_concurrency` recommends to the scheduler."""

    RUN = "run"
    SKIP = "skip"
    QUEUE = "queue"
    CANCEL_ACTIVE_THEN_RUN = "cancel_active_then_run"


class ExecutionMode(str, Enum):
    """Whether the run should produce a first-class artefact.

    * ``EMIT_DECISION`` — the run writes a :class:`RuntimeDecisionRecord`
      (or equivalent ticket) with full audit trail. Good for ongoing work.
    * ``RUN_ONLY`` — execute and log but don't persist a decision. Good
      for hourly/polling work where each run is ephemeral.
    """

    EMIT_DECISION = "emit_decision"
    RUN_ONLY = "run_only"


@dataclass(frozen=True)
class OriginTrace:
    """Back-reference placed on artefacts spawned by an automation.

    Attach to decisions, sessions, or tasks that a cron/webhook autopilot
    produces so later tooling can answer *"which autopilot spawned this?"*
    and *"from which trigger run?"*
    """

    origin_type: str = ""  # e.g. "autopilot", "schedule", "webhook"
    origin_id: str = ""  # id of the autopilot definition
    origin_run_id: str = ""  # id of the specific run/trigger event

    def to_dict(self) -> dict[str, str]:
        return {
            "origin_type": self.origin_type,
            "origin_id": self.origin_id,
            "origin_run_id": self.origin_run_id,
        }

    def as_metadata(self) -> dict[str, Any]:
        """Return a metadata-ready dict suitable to merge into decision metadata."""
        payload = {k: v for k, v in self.to_dict().items() if v}
        return {"origin": payload} if payload else {}


@dataclass(frozen=True)
class ConcurrencyDecision:
    """Outcome of :func:`decide_concurrency`."""

    action: ConcurrencyAction
    reason: str = ""
    active_runs_to_cancel: list[str] = field(default_factory=list)


def decide_concurrency(
    policy: ConcurrencyPolicy,
    *,
    active_run_ids: list[str],
) -> ConcurrencyDecision:
    """Apply the policy to a new-trigger event.

    Args:
        policy: The :class:`ConcurrencyPolicy` configured on the autopilot.
        active_run_ids: IDs of runs that are currently in flight for this
            autopilot definition (already started, not yet completed).

    Returns:
        A :class:`ConcurrencyDecision` the scheduler can act on directly.
    """
    if not active_run_ids:
        return ConcurrencyDecision(
            action=ConcurrencyAction.RUN,
            reason="no active runs",
        )

    if policy == ConcurrencyPolicy.SKIP:
        return ConcurrencyDecision(
            action=ConcurrencyAction.SKIP,
            reason=(
                f"policy=skip; {len(active_run_ids)} active run(s) still "
                "in flight so this trigger is dropped"
            ),
        )

    if policy == ConcurrencyPolicy.QUEUE:
        return ConcurrencyDecision(
            action=ConcurrencyAction.QUEUE,
            reason=(
                f"policy=queue; {len(active_run_ids)} active run(s) — "
                "waiting to dispatch after they complete"
            ),
        )

    if policy == ConcurrencyPolicy.REPLACE:
        return ConcurrencyDecision(
            action=ConcurrencyAction.CANCEL_ACTIVE_THEN_RUN,
            reason=(
                f"policy=replace; cancelling {len(active_run_ids)} active "
                "run(s) and starting a fresh one"
            ),
            active_runs_to_cancel=list(active_run_ids),
        )

    # Enum guards above should have exhausted the options
    raise ValueError(f"Unknown ConcurrencyPolicy: {policy!r}")


# ---------------------------------------------------------------------------
# Coercion helpers — accept either enum values or strings
# ---------------------------------------------------------------------------


def coerce_concurrency_policy(value: str | ConcurrencyPolicy) -> ConcurrencyPolicy:
    if isinstance(value, ConcurrencyPolicy):
        return value
    try:
        return ConcurrencyPolicy(str(value).lower())
    except ValueError as exc:
        raise ValueError(
            f"Unknown concurrency policy {value!r}; "
            f"expected one of {[p.value for p in ConcurrencyPolicy]}"
        ) from exc


def coerce_execution_mode(value: str | ExecutionMode) -> ExecutionMode:
    if isinstance(value, ExecutionMode):
        return value
    try:
        return ExecutionMode(str(value).lower())
    except ValueError as exc:
        raise ValueError(
            f"Unknown execution mode {value!r}; expected one of {[m.value for m in ExecutionMode]}"
        ) from exc
