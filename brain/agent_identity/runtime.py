"""Helpers for minting and attaching run-scoped agent identity claims."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from brain.agent_identity.claim import DEFAULT_AUDIENCE, DEFAULT_CLAIM_TTL_S, IdentityClaim
from brain.agent_identity.keys import LocalIdentityKeyStore
from brain.agent_identity.principal import (
    Principal,
    automation_principal,
    principal_chain_from_dicts,
    service_principal,
    user_principal,
)
from brain.agent_identity.scopes import Scope, narrow_scopes, normalize_scopes
from brain.agent_identity.urn import (
    DEFAULT_AGENT_NAMESPACE,
    DEFAULT_AGENT_VERSION,
    AgentURN,
    parse_agent_urn,
    slugify_agent_name,
)


def agent_subject_for_context(
    ctx: Any,
    *,
    namespace: str = DEFAULT_AGENT_NAMESPACE,
    version: str = DEFAULT_AGENT_VERSION,
) -> AgentURN:
    """Build a default agent subject from a RunContext-like object."""

    agent_name = str(getattr(ctx, "agent_name", "") or "default").strip()
    if agent_name.startswith("agent:"):
        return parse_agent_urn(agent_name)
    return AgentURN(namespace=namespace, slug=slugify_agent_name(agent_name), version=version)


def agent_subject_for_manifest(manifest: Any) -> AgentURN:
    """Build a default agent subject from an AgentManifest-like object."""

    from brain.agent_identity.urn import agent_urn_from_manifest

    return agent_urn_from_manifest(manifest)


def manifest_identity_scopes(
    manifest: Any,
    requested_scopes: Iterable[Scope | str],
) -> tuple[str, ...]:
    """Return requested scopes narrowed to a manifest's optional grant ceiling."""

    requested = normalize_scopes(requested_scopes)
    ceiling = normalize_scopes(getattr(manifest, "identity_scopes", ()) or ())
    if not ceiling:
        return requested
    return narrow_scopes(ceiling, requested)


def ensure_manifest_can_mint_identity(manifest: Any) -> None:
    """Raise if a manifest lifecycle forbids minting an identity claim."""

    ownership = getattr(manifest, "ownership", None)
    raw_lifecycle = getattr(ownership, "lifecycle", "") or "active"
    lifecycle = str(getattr(raw_lifecycle, "value", raw_lifecycle))
    if lifecycle == "revoked":
        subject = agent_subject_for_manifest(manifest)
        raise ValueError(f"Agent manifest {subject} is revoked and cannot mint identity claims.")


def principal_chain_for_context(ctx: Any) -> tuple[Principal, ...]:
    """Infer a root principal chain from a RunContext-like object."""

    identity = getattr(ctx, "identity", None)
    if identity is not None and hasattr(identity, "principal_chain_values"):
        chain = identity.principal_chain_values()
        if chain:
            return chain

    explicit_chain = getattr(ctx, "principal_chain", ()) or ()
    if explicit_chain:
        return principal_chain_from_dicts(explicit_chain)

    metadata = getattr(ctx, "metadata", {}) or {}
    automation_id = str(metadata.get("automation_id", "")).strip()
    if automation_id:
        return (automation_principal(automation_id),)

    user_sid = str(getattr(ctx, "user_sid", "") or "").strip()
    if user_sid:
        return (user_principal(user_sid),)

    actor = str(getattr(ctx, "actor", "") or "runtime").strip()
    return (service_principal(f"secondbrain.{actor}"),)


def mint_run_identity(
    ctx: Any,
    issuer: Any,
    *,
    subject: str | AgentURN | None = None,
    scopes: Iterable[Scope | str] = (),
    principal_chain: Iterable[Principal | Mapping[str, Any]] | None = None,
    audience: str = DEFAULT_AUDIENCE,
    ttl_s: int = DEFAULT_CLAIM_TTL_S,
    attach: bool = True,
) -> IdentityClaim:
    """Mint a run-scoped identity claim and optionally attach it to the context."""

    metadata = getattr(ctx, "metadata", {}) or {}
    claim = issuer.mint(
        subject=subject or agent_subject_for_context(ctx),
        run_id=str(getattr(ctx, "run_id", "")),
        session_id=str(getattr(ctx, "session_id", "") or ""),
        principal_chain=principal_chain
        if principal_chain is not None
        else principal_chain_for_context(ctx),
        scopes=scopes,
        audience=audience,
        ttl_s=ttl_s,
        provider=str(getattr(ctx, "provider", "") or ""),
        model=str(getattr(ctx, "model", "") or ""),
        permission_mode=str(getattr(ctx, "permission_mode", "") or ""),
        approval_mode=str(
            getattr(ctx, "approval_mode", "") or metadata.get("approval_mode", "") or ""
        ),
        policy_profile=str(getattr(ctx, "policy_profile", "") or ""),
    )
    if attach and hasattr(ctx, "attach_agent_identity"):
        ctx.attach_agent_identity(claim)
    return claim


def mint_manifest_run_identity(
    ctx: Any,
    issuer: Any,
    manifest: Any,
    *,
    requested_scopes: Iterable[Scope | str] = (),
    principal_chain: Iterable[Principal | Mapping[str, Any]] | None = None,
    audience: str = DEFAULT_AUDIENCE,
    ttl_s: int = DEFAULT_CLAIM_TTL_S,
    attach: bool = True,
) -> IdentityClaim:
    """Mint a run claim for a manifest, honoring lifecycle and scope ceiling."""

    ensure_manifest_can_mint_identity(manifest)
    return mint_run_identity(
        ctx,
        issuer,
        subject=agent_subject_for_manifest(manifest),
        scopes=manifest_identity_scopes(manifest, requested_scopes),
        principal_chain=principal_chain,
        audience=audience,
        ttl_s=ttl_s,
        attach=attach,
    )


def mint_run_identity_from_key_store(
    ctx: Any,
    state_dir: Path | str,
    *,
    subject: str | AgentURN | None = None,
    scopes: Iterable[Scope | str] = (),
    principal_chain: Iterable[Principal | Mapping[str, Any]] | None = None,
    audience: str = DEFAULT_AUDIENCE,
    ttl_s: int = DEFAULT_CLAIM_TTL_S,
    attach: bool = True,
) -> IdentityClaim:
    """Mint a run identity claim using persisted local key material."""

    issuer = LocalIdentityKeyStore(Path(state_dir)).identity_issuer()
    return mint_run_identity(
        ctx,
        issuer,
        subject=subject,
        scopes=scopes,
        principal_chain=principal_chain,
        audience=audience,
        ttl_s=ttl_s,
        attach=attach,
    )


def mint_manifest_run_identity_from_key_store(
    ctx: Any,
    state_dir: Path | str,
    manifest: Any,
    *,
    requested_scopes: Iterable[Scope | str] = (),
    principal_chain: Iterable[Principal | Mapping[str, Any]] | None = None,
    audience: str = DEFAULT_AUDIENCE,
    ttl_s: int = DEFAULT_CLAIM_TTL_S,
    attach: bool = True,
) -> IdentityClaim:
    """Mint a manifest-backed run identity claim using persisted local key material."""

    issuer = LocalIdentityKeyStore(Path(state_dir)).identity_issuer()
    return mint_manifest_run_identity(
        ctx,
        issuer,
        manifest,
        requested_scopes=requested_scopes,
        principal_chain=principal_chain,
        audience=audience,
        ttl_s=ttl_s,
        attach=attach,
    )
