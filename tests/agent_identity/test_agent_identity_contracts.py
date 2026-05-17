from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from brain.agent_identity import (
    AgentURN,
    IdentityClaim,
    LocalIdentityKeyStore,
    LocalIdentityIssuer,
    PrincipalKind,
    Scope,
    agent_principal,
    agent_urn_from_manifest,
    identity_audit_log_kwargs,
    manifest_identity_scopes,
    mint_manifest_run_identity_from_key_store,
    mint_run_identity_from_key_store,
    extend_principal_chain,
    narrow_scopes,
    parse_agent_urn,
    permission_scope,
    principal_chain_for_context,
    principal_chain_from_dicts,
    principal_chain_to_dicts,
    user_principal,
)
from brain.agent_builder.models import AgentLifecycle, AgentManifest, OwnershipSpec
from brain.kernel.run_context import RunContext


def test_agent_urn_parses_and_builds_from_manifest() -> None:
    urn = parse_agent_urn("agent:secondbrain/research-planner@0.1.0")

    assert urn == AgentURN(namespace="secondbrain", slug="research-planner", version="0.1.0")
    assert str(urn) == "agent:secondbrain/research-planner@0.1.0"

    manifest = SimpleNamespace(name="Research Planner", slug="", version="1.2.3")
    assert str(agent_urn_from_manifest(manifest)) == "agent:secondbrain/research-planner@1.2.3"


def test_agent_urn_rejects_noncanonical_values() -> None:
    with pytest.raises(ValueError):
        parse_agent_urn("agent:SecondBrain/Research@0.1.0")


def test_principal_chain_round_trips_and_enforces_depth() -> None:
    user = user_principal("user-123", display="Me")
    agent = agent_principal("agent:secondbrain/planner@0.1.0")

    chain = extend_principal_chain((user,), agent, max_depth=2)
    serialized = principal_chain_to_dicts(chain)

    assert principal_chain_from_dicts(serialized) == chain
    with pytest.raises(ValueError):
        extend_principal_chain(chain, agent, max_depth=2)


def test_scope_narrowing_intersects_parent_request_and_ceiling() -> None:
    narrowed = narrow_scopes(
        [Scope.TOOLS_READ, Scope.TOOLS_WRITE, Scope.AGENT_SPAWN],
        [Scope.TOOLS_READ, Scope.TOOLS_NETWORK, Scope.AGENT_SPAWN],
        [Scope.TOOLS_READ, Scope.TOOLS_WRITE],
    )

    assert narrowed == ("tools:read",)


def test_permission_scope_prefixes_legacy_permission_names() -> None:
    assert permission_scope("calendar.read") == "permission:calendar.read"
    assert permission_scope("calendar:read") == "calendar:read"


def test_identity_claim_mints_verifies_and_rejects_tampering() -> None:
    issuer = LocalIdentityIssuer.from_secret("test-secret", key_id="test-key")
    now = datetime(2026, 5, 17, 10, 0, tzinfo=timezone.utc)

    claim = issuer.mint(
        subject="agent:secondbrain/planner@0.1.0",
        run_id="run_123",
        session_id="session_123",
        principal_chain=[user_principal("user-123")],
        scopes=[Scope.TOOLS_READ, "memory:read"],
        now=now,
        ttl_s=60,
        provider="openai",
        model="gpt-5",
        permission_mode="ask",
        policy_profile="default",
    )

    result = issuer.verify(claim, now=now + timedelta(seconds=30))
    assert result.ok
    assert claim.claim_hash.startswith("sha256:")
    assert claim.signature.startswith("hmac-sha256:")

    tampered = claim.model_copy(update={"model": "other-model"})
    assert not issuer.verify(tampered, now=now + timedelta(seconds=30)).ok


def test_identity_claim_rejects_expired_claims() -> None:
    issuer = LocalIdentityIssuer.from_secret("test-secret", key_id="test-key")
    now = datetime(2026, 5, 17, 10, 0, tzinfo=timezone.utc)
    claim = issuer.mint(
        subject="agent:secondbrain/planner@0.1.0",
        run_id="run_123",
        scopes=[Scope.TOOLS_READ],
        now=now,
        ttl_s=1,
    )

    result = issuer.verify(claim, now=now + timedelta(seconds=1))

    assert not result.ok
    assert result.expired


def test_child_claim_is_narrower_and_carries_parent_hash() -> None:
    issuer = LocalIdentityIssuer.from_secret("test-secret", key_id="test-key")
    now = datetime(2026, 5, 17, 10, 0, tzinfo=timezone.utc)
    parent = issuer.mint(
        subject="agent:secondbrain/planner@0.1.0",
        run_id="run_parent",
        principal_chain=[user_principal("user-123")],
        scopes=[Scope.TOOLS_READ, Scope.TOOLS_WRITE, Scope.AGENT_SPAWN],
        now=now,
        ttl_s=120,
    )

    child = issuer.mint_child(
        parent,
        subject="agent:secondbrain/researcher@0.1.0",
        run_id="run_child",
        requested_scopes=[Scope.TOOLS_READ, Scope.TOOLS_NETWORK],
        ceiling_scopes=[Scope.TOOLS_READ, Scope.TOOLS_WRITE],
        now=now + timedelta(seconds=10),
    )

    assert child.scopes == ("tools:read",)
    assert child.parent_claim_hash == parent.claim_hash
    assert child.delegation_depth == 1
    assert child.expires_at_datetime() <= parent.expires_at_datetime()
    assert issuer.verify(child, now=now + timedelta(seconds=20)).ok


def test_identity_claim_serializes_with_jwt_like_aliases() -> None:
    issuer = LocalIdentityIssuer.from_secret("test-secret", key_id="test-key")
    claim = issuer.mint(
        subject="agent:secondbrain/planner@0.1.0",
        run_id="run_123",
        scopes=[Scope.TOOLS_READ],
    )

    data = claim.model_dump(mode="json", by_alias=True)
    restored = IdentityClaim.model_validate(data)

    assert {"iss", "sub", "aud", "nbf", "exp", "kid", "sig"}.issubset(data)
    assert restored == claim


def test_local_identity_key_store_creates_reuses_and_restricts_permissions(tmp_path) -> None:
    store = LocalIdentityKeyStore(tmp_path)

    first = store.load_or_create()
    second = store.load_or_create()

    assert first == second
    assert store.key_path.exists()
    assert store.key_path.stat().st_mode & 0o777 == 0o600

    issuer = store.identity_issuer()
    claim = issuer.mint(
        subject="agent:secondbrain/planner@0.1.0",
        run_id="run_key_store",
        scopes=[Scope.TOOLS_READ],
    )
    assert issuer.verify(claim).ok


def test_local_identity_key_store_replaces_invalid_file(tmp_path) -> None:
    store = LocalIdentityKeyStore(tmp_path)
    store.key_path.write_text("{bad json", encoding="utf-8")

    material = store.load_or_create()
    payload = json.loads(store.key_path.read_text(encoding="utf-8"))

    assert material.key_id.startswith("kid_")
    assert payload["key_id"] == material.key_id


def test_local_identity_key_store_rotates_with_lineage(tmp_path) -> None:
    store = LocalIdentityKeyStore(tmp_path)
    first = store.load_or_create()
    old_claim = store.identity_issuer().mint(
        subject="agent:secondbrain/planner@0.1.0",
        run_id="run_before_rotation",
        scopes=[Scope.TOOLS_READ],
    )

    rotated = store.rotate()
    issuer = store.identity_issuer()

    assert rotated.key_id != first.key_id
    assert rotated.secret != first.secret
    assert rotated.rotated_from_key_id == first.key_id
    assert store.load() == rotated
    assert store.trusted_materials()[0].key_id == first.key_id
    assert issuer.verify(old_claim).ok

    new_claim = issuer.mint(
        subject="agent:secondbrain/planner@0.1.0",
        run_id="run_after_rotation",
        scopes=[Scope.TOOLS_READ],
    )
    assert issuer.verify(new_claim).ok


def test_principal_chain_for_context_prefers_automation_metadata() -> None:
    ctx = SimpleNamespace(
        user_sid="user-123",
        actor="agent",
        metadata={"automation_id": "auto_daily"},
    )

    chain = principal_chain_for_context(ctx)

    assert len(chain) == 1
    assert chain[0].kind == PrincipalKind.AUTOMATION.value
    assert chain[0].id == "auto_daily"


def test_principal_chain_for_context_prefers_explicit_chain() -> None:
    ctx = RunContext.create(
        user_sid="user-ignored",
        metadata={"automation_id": "auto_ignored"},
        principal_chain=[user_principal("user-explicit", tenant_id="tenant-a")],
    )

    chain = principal_chain_for_context(ctx)

    assert len(chain) == 1
    assert chain[0].id == "user-explicit"
    assert chain[0].tenant_id == "tenant-a"


def test_mint_run_identity_from_key_store_attaches_context_claim(tmp_path) -> None:
    ctx = RunContext(
        agent_name="Research Planner",
        run_id="run_identity",
        session_id="session_identity",
        user_sid="user-123",
        provider="openai",
        model="gpt-5",
        permission_mode="ask",
        policy_profile="default",
        metadata={"approval_mode": "human"},
    )

    claim = mint_run_identity_from_key_store(
        ctx,
        tmp_path,
        scopes=[Scope.TOOLS_READ],
        ttl_s=60,
    )
    issuer = LocalIdentityKeyStore(tmp_path).identity_issuer()

    assert claim.subject == "agent:secondbrain/research-planner@0.1.0"
    assert claim.run_id == ctx.run_id
    assert claim.session_id == ctx.session_id
    assert claim.provider == "openai"
    assert claim.model == "gpt-5"
    assert claim.permission_mode == "ask"
    assert claim.approval_mode == "human"
    assert claim.policy_profile == "default"
    assert claim.principal_chain[0].id == "user-123"
    assert ctx.agent_identity_summary()["claim_hash"] == claim.claim_hash
    assert issuer.verify(claim).ok


def test_identity_audit_log_kwargs_uses_run_context_identity(tmp_path) -> None:
    ctx = RunContext(
        agent_name="Audit Agent",
        run_id="run_audit",
        trace_id="trace_audit",
        session_id="session_audit",
        user_sid="user-123",
    )
    claim = mint_run_identity_from_key_store(ctx, tmp_path, scopes=[Scope.TOOLS_READ])

    audit = identity_audit_log_kwargs(
        ctx,
        actor="n8n",
        metadata={"adapter_kind": "n8n_inbound", "error_code": None},
    )

    assert audit["actor"] == "n8n"
    assert audit["session_id"] == "session_audit"
    assert audit["trace_id"] == "trace_audit"
    assert audit["metadata"]["adapter_kind"] == "n8n_inbound"
    assert audit["metadata"]["agent_identity_claim_hash"] == claim.claim_hash
    assert audit["metadata"]["agent_identity_subject"] == claim.subject
    assert "error_code" not in audit["metadata"]


def test_identity_audit_log_kwargs_uses_claim_when_no_context() -> None:
    issuer = LocalIdentityIssuer.from_secret("test-secret", key_id="test-key")
    claim = issuer.mint(
        subject="agent:secondbrain/audit-agent@0.1.0",
        run_id="run_claim_audit",
        session_id="session_claim_audit",
        principal_chain=[user_principal("user-123")],
        scopes=[Scope.TOOLS_READ],
    )

    audit = identity_audit_log_kwargs(
        claim,
        trace_id="trace_explicit",
        metadata={"on_behalf_of": [{"kind": "user", "id": "user-123"}]},
    )

    assert audit["actor"] == claim.subject
    assert audit["session_id"] == "session_claim_audit"
    assert audit["trace_id"] == "trace_explicit"
    assert audit["metadata"]["agent_identity_run_id"] == "run_claim_audit"
    assert audit["metadata"]["agent_identity_claim_hash"] == claim.claim_hash
    assert audit["metadata"]["on_behalf_of"] == [{"kind": "user", "id": "user-123"}]


def test_manifest_identity_scopes_narrow_requested_scopes() -> None:
    manifest = AgentManifest(
        name="Scoped Agent",
        identity_scopes=[Scope.TOOLS_READ, Scope.MEMORY_READ],
    )

    scopes = manifest_identity_scopes(
        manifest,
        [Scope.TOOLS_READ, Scope.TOOLS_NETWORK, Scope.MEMORY_READ],
    )

    assert scopes == ("memory:read", "tools:read")


def test_manifest_identity_scopes_empty_manifest_ceiling_preserves_requested() -> None:
    manifest = AgentManifest(name="Compat Agent")

    scopes = manifest_identity_scopes(manifest, [Scope.TOOLS_READ])

    assert scopes == ("tools:read",)


def test_mint_manifest_identity_refuses_revoked_manifest(tmp_path) -> None:
    ctx = RunContext(agent_name="revoked", run_id="run_revoked")
    manifest = AgentManifest(
        name="Revoked Agent",
        ownership=OwnershipSpec(
            owner_id="security",
            lifecycle=AgentLifecycle.REVOKED,
        ),
        identity_scopes=[Scope.TOOLS_READ],
    )

    with pytest.raises(ValueError, match="revoked"):
        mint_manifest_run_identity_from_key_store(
            ctx,
            tmp_path,
            manifest,
            requested_scopes=[Scope.TOOLS_READ],
        )


def test_mint_manifest_identity_uses_manifest_subject_and_scope_ceiling(tmp_path) -> None:
    ctx = RunContext(
        agent_name="runtime-name",
        run_id="run_manifest",
        user_sid="user-123",
    )
    manifest = AgentManifest(
        name="Manifest Agent",
        version="2.0.0",
        ownership=OwnershipSpec(owner_id="team-platform"),
        identity_scopes=[Scope.TOOLS_READ],
    )

    claim = mint_manifest_run_identity_from_key_store(
        ctx,
        tmp_path,
        manifest,
        requested_scopes=[Scope.TOOLS_READ, Scope.TOOLS_NETWORK],
    )

    assert claim.subject == "agent:secondbrain/manifest-agent@2.0.0"
    assert claim.scopes == ("tools:read",)
    assert claim.principal_chain[0].id == "user-123"
    assert ctx.agent_identity_summary()["subject"] == claim.subject
