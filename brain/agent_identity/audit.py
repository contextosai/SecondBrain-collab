"""Audit-log helpers for run-scoped identity metadata."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from brain.agent_identity.claim import IdentityClaim
from brain.agent_identity.context import claim_audit_metadata, normalize_identity_claim


def identity_audit_log_kwargs(
    source: Any | None = None,
    *,
    actor: str | None = None,
    session_id: str | None = None,
    trace_id: str | None = None,
    metadata: Mapping[str, Any] | None = None,
    claim: IdentityClaim | Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return consistent ``EventLog.log_event`` identity kwargs.

    ``source`` may be a RunContext-like object or an IdentityClaim payload.
    Explicit actor/session/trace values win so adapter-facing event names can
    stay stable while session, trace, and identity metadata are filled from the
    run identity.
    """

    claim_payload = claim
    identity_metadata: dict[str, Any] = {}

    if _looks_like_identity_claim(source):
        claim_payload = source
    elif source is not None:
        if actor is None:
            actor = _non_empty_string(getattr(source, "actor", None))
        if session_id is None:
            session_id = _non_empty_string(getattr(source, "session_id", None))
        if trace_id is None:
            trace_id = _non_empty_string(getattr(source, "trace_id", None))

        audit_metadata = getattr(source, "agent_identity_audit_metadata", None)
        if callable(audit_metadata):
            identity_metadata.update(audit_metadata())
        elif claim_payload is None:
            context_claim = getattr(source, "agent_identity_claim", None)
            if context_claim:
                claim_payload = context_claim

    if claim_payload:
        normalized = normalize_identity_claim(claim_payload)
        identity_metadata.update(claim_audit_metadata(normalized))
        if actor is None:
            actor = normalized.subject
        if session_id is None:
            session_id = _non_empty_string(normalized.session_id)

    merged_metadata = {
        key: value
        for key, value in {
            **dict(metadata or {}),
            **identity_metadata,
        }.items()
        if value is not None
    }

    return {
        "actor": actor or "agent",
        "session_id": session_id or None,
        "trace_id": trace_id or None,
        "metadata": merged_metadata or None,
    }


def _looks_like_identity_claim(value: Any | None) -> bool:
    if isinstance(value, IdentityClaim):
        return True
    if not isinstance(value, Mapping):
        return False
    return bool({"sub", "subject", "claim_hash"} & set(value))


def _non_empty_string(value: Any | None) -> str | None:
    text = str(value or "").strip()
    return text or None
