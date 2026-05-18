"""Capability contract metadata for adapter/tool validation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from brain.policies.approval_mode import ApprovalMode


@dataclass(frozen=True)
class RetryPolicy:
    max_retries: int = 0
    retryable: bool = False


@dataclass(frozen=True)
class CapabilityContract:
    """Declarative contract for a capability."""

    schema_version: str = "1.0.0"
    data_classes: tuple[str, ...] = ()
    approval_mode: ApprovalMode | str | None = None
    arg_constraints: dict[str, Any] = field(default_factory=dict)
    timeout_ms: int = 15_000
    retry_policy: RetryPolicy = field(default_factory=RetryPolicy)
    idempotency_required: bool = False
    error_codes: tuple[str, ...] = (
        "ARG_SCHEMA_VIOLATION",
        "POLICY_DENIED",
        "CONSENT_REQUIRED",
        "TOOL_EXECUTION_FAILED",
    )


def default_contract(*, read_only: bool = True) -> CapabilityContract:
    """Default conservative contract used when capability metadata is omitted."""
    return CapabilityContract(
        schema_version="1.0.0",
        data_classes=("INTERNAL",),
        approval_mode=ApprovalMode.READ_ONLY if read_only else ApprovalMode.LOCAL_WRITE,
        arg_constraints={},
        timeout_ms=10_000 if read_only else 20_000,
        retry_policy=RetryPolicy(max_retries=1 if read_only else 0, retryable=read_only),
        idempotency_required=not read_only,
    )
