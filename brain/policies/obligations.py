"""Proof obligation checks for governed decisions/actions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .bundles import ProofObligation, match_policy_condition


@dataclass(frozen=True)
class ObligationCheckResult:
    passed: bool
    missing: tuple[str, ...]
    triggered_ids: tuple[str, ...]


def check_proof_obligations(
    obligations: list[ProofObligation] | tuple[ProofObligation, ...],
    *,
    context: dict[str, Any] | None = None,
    attached_refs: set[str] | list[str] | tuple[str, ...] | None = None,
) -> ObligationCheckResult:
    """Evaluate triggered proof obligations and detect missing evidence refs."""
    ctx = context or {}
    attached = set(attached_refs or ())

    missing: set[str] = set()
    triggered_ids: list[str] = []

    for obligation in obligations:
        if not match_policy_condition(obligation.when, ctx):
            continue
        triggered_ids.append(obligation.po_id)
        for ref in obligation.must_attach:
            if ref not in attached:
                missing.add(ref)

    return ObligationCheckResult(
        passed=not missing,
        missing=tuple(sorted(missing)),
        triggered_ids=tuple(triggered_ids),
    )
