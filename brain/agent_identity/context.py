"""Runtime attachment helpers for agent identity claims."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from brain.agent_identity.claim import IdentityClaim


def normalize_identity_claim(claim: IdentityClaim | Mapping[str, Any]) -> IdentityClaim:
    """Normalize a claim object or serialized claim mapping."""

    if isinstance(claim, IdentityClaim):
        return claim
    return IdentityClaim.model_validate(claim)


def claim_to_dict(claim: IdentityClaim | Mapping[str, Any]) -> dict[str, Any]:
    """Serialize a claim using its stable wire aliases."""

    return normalize_identity_claim(claim).model_dump(mode="json", by_alias=True)


def claim_summary(claim: IdentityClaim | Mapping[str, Any]) -> dict[str, Any]:
    """Return non-secret claim fields useful for runtime state and traces."""

    normalized = normalize_identity_claim(claim)
    return {
        "present": True,
        "version": normalized.version,
        "issuer": normalized.issuer,
        "subject": normalized.subject,
        "audience": normalized.audience,
        "run_id": normalized.run_id,
        "session_id": normalized.session_id,
        "claim_hash": normalized.claim_hash,
        "key_id": normalized.key_id,
        "scopes": list(normalized.scopes),
        "delegation_depth": normalized.delegation_depth,
        "parent_claim_hash": normalized.parent_claim_hash,
        "expires_at": normalized.expires_at,
        "principal_chain": [
            principal.model_dump(mode="json") for principal in normalized.principal_chain
        ],
    }


def claim_scopes(claim: IdentityClaim | Mapping[str, Any]) -> tuple[str, ...]:
    """Return normalized scopes from an identity claim."""

    return normalize_identity_claim(claim).scopes


def claim_audit_metadata(claim: IdentityClaim | Mapping[str, Any]) -> dict[str, Any]:
    """Return event-log metadata keys with an agent_identity_ prefix."""

    return {
        f"agent_identity_{key}": value
        for key, value in claim_summary(claim).items()
        if value not in ("", [], None)
    }
