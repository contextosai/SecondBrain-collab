"""Principal and delegation-chain contracts for agent identity."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

from brain.agent_identity.urn import AgentURN, parse_agent_urn


class PrincipalKind(str, Enum):
    USER = "user"
    SERVICE = "service"
    AGENT = "agent"
    AUTOMATION = "automation"


class Principal(BaseModel):
    """Actor in an on-behalf-of chain."""

    model_config = ConfigDict(frozen=True, str_strip_whitespace=True, use_enum_values=True)

    kind: PrincipalKind
    id: str
    tenant_id: str = ""
    display: str = ""

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        if not value:
            raise ValueError("Principal id is required.")
        return value

    @field_validator("tenant_id", "display")
    @classmethod
    def _strip_optional(cls, value: str) -> str:
        return value.strip()


def principal_from(value: Principal | Mapping[str, Any]) -> Principal:
    """Normalize a principal-like value into a Principal."""

    if isinstance(value, Principal):
        return value
    return Principal.model_validate(value)


def user_principal(user_sid: str, *, tenant_id: str = "", display: str = "") -> Principal:
    """Create a user principal from SecondBrain's current user id surface."""

    return Principal(
        kind=PrincipalKind.USER,
        id=user_sid,
        tenant_id=tenant_id,
        display=display,
    )


def service_principal(service_id: str, *, tenant_id: str = "", display: str = "") -> Principal:
    """Create a service principal for daemon, connector, and bridge processes."""

    return Principal(
        kind=PrincipalKind.SERVICE,
        id=service_id,
        tenant_id=tenant_id,
        display=display,
    )


def agent_principal(
    agent_urn: str | AgentURN,
    *,
    tenant_id: str = "",
    display: str = "",
) -> Principal:
    """Create an agent principal from a canonical agent URN."""

    return Principal(
        kind=PrincipalKind.AGENT,
        id=str(parse_agent_urn(agent_urn)),
        tenant_id=tenant_id,
        display=display,
    )


def automation_principal(
    automation_id: str,
    *,
    tenant_id: str = "",
    display: str = "",
) -> Principal:
    """Create an automation principal for scheduled and heartbeat work."""

    return Principal(
        kind=PrincipalKind.AUTOMATION,
        id=automation_id,
        tenant_id=tenant_id,
        display=display,
    )


def principal_chain_from_dicts(
    values: Iterable[Principal | Mapping[str, Any]],
) -> tuple[Principal, ...]:
    """Normalize serialized principal-chain values."""

    return tuple(principal_from(value) for value in values)


def principal_chain_to_dicts(values: Iterable[Principal]) -> list[dict[str, Any]]:
    """Serialize a principal chain in stable JSON-ready shape."""

    return [principal_from(value).model_dump(mode="json") for value in values]


def extend_principal_chain(
    chain: Iterable[Principal | Mapping[str, Any]],
    principal: Principal | Mapping[str, Any],
    *,
    max_depth: int = 8,
) -> tuple[Principal, ...]:
    """Append a principal while enforcing a delegation-depth ceiling."""

    if max_depth < 1:
        raise ValueError("max_depth must be at least 1.")
    current = principal_chain_from_dicts(chain)
    if len(current) + 1 > max_depth:
        raise ValueError("Principal chain exceeds maximum delegation depth.")
    return (*current, principal_from(principal))


def root_principal(chain: Iterable[Principal | Mapping[str, Any]]) -> Principal | None:
    """Return the first principal in an on-behalf-of chain."""

    normalized = principal_chain_from_dicts(chain)
    return normalized[0] if normalized else None


def active_principal(chain: Iterable[Principal | Mapping[str, Any]]) -> Principal | None:
    """Return the most recent principal in an on-behalf-of chain."""

    normalized = principal_chain_from_dicts(chain)
    return normalized[-1] if normalized else None
