"""Approval primitives — Phase 4 of the ContextOS harness.

The kernel's :class:`brain.kernel.tooling.permissions.PolicyAction` collapses
``REQUIRE_APPROVAL`` into a ``PERMISSION_DENIED`` :class:`ToolResult`.  The
harness adds a distinct ``gate_pending`` outcome so callers can park the run,
collect a human / programmatic approval, then resume.
"""

from __future__ import annotations

from enum import Enum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field

from brain.kernel.contracts import ToolResult


class ApprovalMode(str, Enum):
    """Per-call binding of how a tool may be invoked."""

    AUTO = "auto"  # call without prompting
    GATE = "gate"  # call only when an approval token is present
    HUMAN = "human"  # always require a human ack


class ApprovalOutcome(str, Enum):
    """Outcomes returned alongside a :class:`ToolResult`."""

    NOT_REQUIRED = "not_required"
    PENDING = "pending"
    GRANTED = "granted"
    DENIED = "denied"


class ApprovalGate(BaseModel):
    """A pending gate the harness has surfaced to the operator.

    Persisted independently of the run; the operator inspects ``payload``
    and either grants (returning a token) or denies it.
    """

    gate_id: str = Field(default_factory=lambda: f"gate_{uuid4().hex[:12]}")
    run_id: str = Field(default="")
    tool_id: str = Field(min_length=1)
    requested_args: dict[str, Any] = Field(default_factory=dict)
    rationale: str = ""
    side_effect_level: str = "unknown"
    requested_by: str = "agent"
    approval_mode: ApprovalMode = ApprovalMode.GATE
    outcome: ApprovalOutcome = ApprovalOutcome.PENDING
    approver: str = ""
    approval_token: str = ""

    def grant(self, approver: str, token: str = "") -> "ApprovalGate":
        return self.model_copy(
            update={
                "outcome": ApprovalOutcome.GRANTED,
                "approver": approver,
                "approval_token": token or f"tok_{uuid4().hex[:10]}",
            }
        )

    def deny(self, approver: str, reason: str = "") -> "ApprovalGate":
        return self.model_copy(
            update={
                "outcome": ApprovalOutcome.DENIED,
                "approver": approver,
                "rationale": (self.rationale or "") + ("\nDenied: " + reason if reason else ""),
            }
        )


def gate_pending_result(
    *,
    tool_id: str,
    gate: ApprovalGate,
    trace_id: str = "",
    span_id: str = "",
) -> ToolResult:
    """Build a :class:`ToolResult` that explicitly signals ``gate_pending``.

    Distinct from ``PERMISSION_DENIED``: a denied call is terminal, while a
    gate-pending call is parked and resumable once an approval is collected.
    The gate envelope is carried in ``data`` so callers can route it to an
    approval queue.
    """

    return ToolResult(
        tool_id=tool_id,
        success=False,
        data={
            "gate_pending": True,
            "gate": gate.model_dump(mode="json"),
        },
        # Reuse PERMISSION_DENIED's error_code surface to stay compatible with
        # existing callers, but mark the outcome via data["gate_pending"].
        error_code=None,
        error_message=f"gate_pending: tool {tool_id} requires approval ({gate.approval_mode.value})",
        latency_ms=0.0,
        trace_id=trace_id,
        span_id=span_id,
    )


__all__ = [
    "ApprovalGate",
    "ApprovalMode",
    "ApprovalOutcome",
    "gate_pending_result",
]
