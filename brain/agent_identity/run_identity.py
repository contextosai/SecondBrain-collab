"""Run-local identity state for SecondBrain execution contexts."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from brain.agent_identity.claim import IdentityClaim
from brain.agent_identity.context import (
    claim_audit_metadata,
    claim_scopes,
    claim_summary,
    claim_to_dict,
)
from brain.agent_identity.principal import (
    Principal,
    active_principal,
    automation_principal,
    principal_chain_from_dicts,
    principal_chain_to_dicts,
    service_principal,
    user_principal,
)


@dataclass
class RunIdentity:
    """Canonical identity state for one run.

    This is the single source of truth for who the run acts as and on behalf
    of. Legacy caller hints such as ``user_sid`` and ``actor`` are accepted at
    construction boundaries, normalized into a principal chain, and not stored
    as parallel authority.
    """

    principal_chain: list[dict[str, Any]] = field(default_factory=list)
    claim: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_inputs(
        cls,
        *,
        user_sid: str = "",
        automation_id: str = "",
        actor: str = "agent",
        principal_chain: Iterable[Principal | Mapping[str, Any]] | None = None,
        claim: IdentityClaim | Mapping[str, Any] | None = None,
    ) -> "RunIdentity":
        identity = cls()
        if principal_chain is not None:
            identity.set_principal_chain(principal_chain)
        if claim is not None:
            identity.attach_claim(claim)
        if not identity.principal_chain:
            identity.set_principal_chain(
                _principal_chain_from_boundary(user_sid, automation_id, actor)
            )
        return identity

    def copy(self) -> "RunIdentity":
        return RunIdentity(
            principal_chain=[dict(item) for item in self.principal_chain],
            claim=dict(self.claim),
        )

    def set_principal_chain(
        self,
        chain: Iterable[Principal | Mapping[str, Any]],
    ) -> None:
        normalized = principal_chain_to_dicts(principal_chain_from_dicts(chain))
        claim_chain = self.claim.get("principal_chain")
        if claim_chain:
            normalized_claim_chain = principal_chain_to_dicts(
                principal_chain_from_dicts(claim_chain)
            )
            if normalized != normalized_claim_chain:
                raise ValueError("Principal chain does not match attached identity claim.")
        self.principal_chain = normalized

    def principal_chain_values(self) -> tuple[Principal, ...]:
        if not self.principal_chain:
            return ()
        return principal_chain_from_dicts(self.principal_chain)

    def attach_claim(self, claim: IdentityClaim | Mapping[str, Any]) -> None:
        claim_dict = claim_to_dict(claim)
        claim_chain = claim_dict.get("principal_chain")
        if claim_chain:
            normalized_claim_chain = principal_chain_to_dicts(
                principal_chain_from_dicts(claim_chain)
            )
            if self.principal_chain and self.principal_chain != normalized_claim_chain:
                raise ValueError("Identity claim principal chain does not match run identity.")
            self.principal_chain = normalized_claim_chain
        self.claim = claim_dict

    def clear_claim(self) -> None:
        self.claim = {}

    @property
    def user_sid(self) -> str:
        for principal in self.principal_chain_values():
            if principal.kind == "user":
                return principal.id
        return ""

    @property
    def actor(self) -> str:
        principal = active_principal(self.principal_chain_values())
        if principal is None:
            return "agent"
        if principal.display:
            return principal.display
        if principal.kind == "service" and principal.id.startswith("secondbrain."):
            return principal.id.removeprefix("secondbrain.")
        return str(principal.kind)

    def claim_summary(self) -> dict[str, Any]:
        if not self.claim:
            return {}
        return claim_summary(self.claim)

    def claim_audit_metadata(self) -> dict[str, Any]:
        if not self.claim:
            return {}
        return claim_audit_metadata(self.claim)

    def claim_scopes(self) -> tuple[str, ...]:
        if not self.claim:
            return ()
        return claim_scopes(self.claim)

    def to_dict(self) -> dict[str, Any]:
        return {
            "active_actor": self.actor,
            "root_user_id": self.user_sid,
            "principal_chain": [dict(item) for item in self.principal_chain],
            "claim": self.claim_summary(),
        }


def _principal_chain_from_boundary(
    user_sid: str,
    automation_id: str,
    actor: str,
) -> tuple[Principal, ...]:
    automation = automation_id.strip()
    if automation:
        return (automation_principal(automation),)
    user_id = user_sid.strip()
    actor_label = actor.strip() or "agent"
    if user_id:
        display = "" if actor_label in {"agent", "user"} else actor_label
        return (user_principal(user_id, display=display),)
    service_id = _service_id_from_actor(actor_label)
    return (service_principal(service_id, display=actor_label),)


def _service_id_from_actor(actor: str) -> str:
    suffix = re.sub(r"[^a-zA-Z0-9_.-]+", "-", actor.strip()).strip("-").lower()
    return f"secondbrain.{suffix or 'agent'}"
