"""Unit tests for AgentRegistry — CRUD + intent resolution."""

from __future__ import annotations

from pathlib import Path

import pytest

from brain.agent_builder.models import (
    AgentLifecycle,
    AgentManifest,
    AgentRef,
    CapabilitiesSpec,
    MCPServerRef,
    OwnershipSpec,
    PromptPackManifest,
    ToolsSpec,
)
from brain.agent_builder.registry import AgentRegistry
from brain.agent_builder.validation import AgentValidationError
from brain.state.db import get_connection


@pytest.fixture
def registry(db_path: Path) -> AgentRegistry:
    return AgentRegistry(db_path=db_path)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_manifest(
    name: str = "TestAgent",
    intents: list[str] | None = None,
    tags: list[str] | None = None,
    domains: list[str] | None = None,
    patterns: list[str] | None = None,
    modalities: list[str] | None = None,
    safety_profile: str = "",
    mcp_servers: list[str] | None = None,
    tool_allowlist: list[str] | None = None,
) -> AgentManifest:
    return AgentManifest(
        name=name,
        description=f"Test agent: {name}",
        capabilities=CapabilitiesSpec(
            intents=intents or [],
            tags=tags or [],
            domains=domains or [],
            patterns=patterns or [],
            modalities=modalities or [],
            safety_profile=safety_profile,
        ),
        tools=ToolsSpec(
            mcp_servers=[MCPServerRef(server_name=s) for s in (mcp_servers or [])],
            tool_allowlist=tool_allowlist or [],
        ),
    )


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------


def test_register_and_get_by_id(registry: AgentRegistry):
    m = _make_manifest("Alpha")
    registry.register_agent(m)
    fetched = registry.get_agent(m.id)
    assert fetched is not None
    assert fetched.id == m.id
    assert fetched.name == "Alpha"


def test_register_and_get_by_slug(registry: AgentRegistry):
    m = _make_manifest("BetaAgent")
    registry.register_agent(m)
    fetched = registry.get_agent(m.slug)
    assert fetched is not None
    assert fetched.slug == m.slug


def test_get_nonexistent_returns_none(registry: AgentRegistry):
    assert registry.get_agent("ghost-agent-9999") is None


def test_update_agent(registry: AgentRegistry):
    m = _make_manifest("Gamma")
    registry.register_agent(m)

    # Update with new version
    m2 = m.model_copy(update={"version": "0.2.0", "description": "Updated"})
    registry.update_agent(m2)

    fetched = registry.get_agent(m.id)
    assert fetched is not None
    assert fetched.version == "0.2.0"
    assert fetched.description == "Updated"


def test_upsert_idempotent(registry: AgentRegistry):
    m = _make_manifest("Delta")
    registry.register_agent(m)
    registry.register_agent(m)  # second call should not error
    results = registry.list_agents()
    assert len(results) == 1


# ---------------------------------------------------------------------------
# Prompt pack
# ---------------------------------------------------------------------------


def test_register_with_prompt_pack(registry: AgentRegistry):
    m = _make_manifest("PackedAgent")
    pack = PromptPackManifest(
        pack_id=f"prompts.{m.slug}",
        agent_id=m.id,
        system_path="prompts/system.md",
    )
    registry.register_agent(m, pack)

    fetched_pack = registry.get_prompt_pack(pack.pack_id)
    assert fetched_pack is not None
    assert fetched_pack.pack_id == pack.pack_id
    assert fetched_pack.system_path == "prompts/system.md"


def test_get_prompt_pack_for_agent(registry: AgentRegistry):
    m = _make_manifest("PackAgentByID")
    pack = PromptPackManifest(
        pack_id=f"prompts.{m.slug}",
        agent_id=m.id,
        instructions_path="prompts/instructions.md",
    )
    registry.register_agent(m, pack)

    fetched = registry.get_prompt_pack_for_agent(m.id)
    assert fetched is not None
    assert fetched.agent_id == m.id


# ---------------------------------------------------------------------------
# list_agents with filters
# ---------------------------------------------------------------------------


def test_list_agents_empty(registry: AgentRegistry):
    assert registry.list_agents() == []


def test_list_agents_all(registry: AgentRegistry):
    for name in ["AgentA", "AgentB", "AgentC"]:
        registry.register_agent(_make_manifest(name))
    results = registry.list_agents()
    assert len(results) == 3


def test_list_agents_by_tag(registry: AgentRegistry):
    registry.register_agent(_make_manifest("TaggedOps", tags=["ops", "alerts"]))
    registry.register_agent(_make_manifest("TaggedTravel", tags=["travel"]))
    registry.register_agent(_make_manifest("NoTags"))

    results = registry.list_agents(tags=["ops"])
    assert len(results) == 1
    assert results[0].name == "TaggedOps"


def test_list_agents_by_intent(registry: AgentRegistry):
    registry.register_agent(_make_manifest("IntentA", intents=["check_stock", "reorder"]))
    registry.register_agent(_make_manifest("IntentB", intents=["plan_trip"]))

    results = registry.list_agents(intents=["check_stock"])
    assert len(results) == 1
    assert results[0].name == "IntentA"


def test_list_agents_by_catalog_capability_dimensions(registry: AgentRegistry):
    registry.register_agent(
        _make_manifest(
            "VisionResearch",
            tags=["capability-catalog"],
            domains=["vision", "research"],
            patterns=["rag", "react"],
            modalities=["text", "image"],
            safety_profile="advisory_read_only",
            tool_allowlist=["local_search"],
        )
    )
    registry.register_agent(
        _make_manifest(
            "FinanceResearch",
            tags=["capability-catalog"],
            domains=["finance"],
            patterns=["rag"],
            modalities=["text"],
            safety_profile="advisory_read_only",
            tool_allowlist=["local_search"],
        )
    )
    registry.register_agent(
        _make_manifest(
            "MutableVision",
            domains=["vision"],
            patterns=["react"],
            modalities=["image"],
            safety_profile="operator",
        )
    )

    results = registry.list_agents(
        domains=["vision"],
        patterns=["rag"],
        modalities=["image"],
        safety_profiles=["advisory_read_only"],
    )

    assert [agent.name for agent in results] == ["VisionResearch"]


def test_register_agent_persists_catalog_capability_dimensions(registry: AgentRegistry):
    manifest = _make_manifest(
        "CatalogIndexed",
        domains=["healthcare"],
        patterns=["reflexion"],
        modalities=["text"],
        safety_profile="advisory_read_only",
        tool_allowlist=["local_search"],
    )
    registry.register_agent(manifest)

    with get_connection(registry.db_path) as conn:
        rows = conn.execute(
            "SELECT kind, value FROM agent_capabilities WHERE agent_id = ?",
            (manifest.id,),
        ).fetchall()

    assert {
        ("domain", "healthcare"),
        ("pattern", "reflexion"),
        ("modality", "text"),
        ("safety_profile", "advisory_read_only"),
    } <= {tuple(row) for row in rows}


def test_list_agents_respects_status(registry: AgentRegistry):
    m = _make_manifest("ArchivedAgent")
    registry.register_agent(m)
    registry.set_status(m.id, "archived")

    active = registry.list_agents(status="active")
    assert all(r.name != "ArchivedAgent" for r in active)

    archived = registry.list_agents(status="archived")
    assert any(r.name == "ArchivedAgent" for r in archived)


def test_list_agents_excludes_revoked_lifecycle_from_active_results(
    registry: AgentRegistry,
):
    active = _make_manifest("LifecycleActive", intents=["audit_identity"])
    revoked = _make_manifest("LifecycleRevoked", intents=["audit_identity"]).model_copy(
        update={
            "ownership": OwnershipSpec(
                owner_id="security",
                lifecycle=AgentLifecycle.REVOKED,
            )
        }
    )
    registry.register_agent(active)
    registry.register_agent(revoked)

    assert [agent.name for agent in registry.list_agents()] == ["LifecycleActive"]

    all_statuses = registry.list_agents(status="")
    assert {agent.name for agent in all_statuses} == {"LifecycleActive", "LifecycleRevoked"}


# ---------------------------------------------------------------------------
# resolve_by_intent
# ---------------------------------------------------------------------------


def test_resolve_by_intent_exact(registry: AgentRegistry):
    m = _make_manifest("ExactMatch", intents=["check_inventory", "reorder"])
    registry.register_agent(m)

    results = registry.resolve_by_intent("check_inventory")
    assert len(results) >= 1
    assert results[0].name == "ExactMatch"


def test_resolve_by_intent_partial(registry: AgentRegistry):
    m = _make_manifest("PartialMatch", intents=["inventory_check_full"])
    registry.register_agent(m)

    results = registry.resolve_by_intent("inventory")
    assert any(r.name == "PartialMatch" for r in results)


def test_resolve_by_intent_no_match(registry: AgentRegistry):
    registry.register_agent(_make_manifest("UnrelatedAgent", intents=["trip_plan"]))
    results = registry.resolve_by_intent("zzz_nonexistent_intent")
    assert results == []


def test_resolve_by_intent_exact_ranked_first(registry: AgentRegistry):
    registry.register_agent(_make_manifest("ExactFirst", intents=["ship_order"]))
    registry.register_agent(_make_manifest("PartialSecond", intents=["ship_order_bulk"]))

    results = registry.resolve_by_intent("ship_order")
    assert results[0].name == "ExactFirst"


def test_resolve_by_intent_excludes_revoked_lifecycle(registry: AgentRegistry):
    active = _make_manifest("IntentActive", intents=["delegated_identity"])
    revoked = _make_manifest("IntentRevoked", intents=["delegated_identity"]).model_copy(
        update={
            "ownership": OwnershipSpec(
                owner_id="security",
                lifecycle=AgentLifecycle.REVOKED,
            )
        }
    )
    registry.register_agent(revoked)
    registry.register_agent(active)

    results = registry.resolve_by_intent("delegated_identity")

    assert [agent.name for agent in results] == ["IntentActive"]


# ---------------------------------------------------------------------------
# Subagents
# ---------------------------------------------------------------------------


def test_register_with_subagents(registry: AgentRegistry):
    child = _make_manifest("ChildAgent")
    registry.register_agent(child)

    parent = _make_manifest("ParentAgent")
    parent.subagents.children.append(
        AgentRef(agent_id=child.id, role="Helper", when_to_call="Always")
    )
    registry.register_agent(parent)

    fetched = registry.get_agent(parent.id)
    assert fetched is not None
    assert len(fetched.subagents.children) == 1
    assert fetched.subagents.children[0].agent_id == child.id


def test_register_rejects_unresolved_subagent(registry: AgentRegistry):
    parent = _make_manifest("BrokenParentAgent")
    parent.subagents.children.append(
        AgentRef(agent_id="missing-child-agent", role="Helper", when_to_call="Always")
    )

    with pytest.raises(AgentValidationError) as exc_info:
        registry.register_agent(parent)

    assert exc_info.value.errors[0].code == "subagents.child.not_found"
    assert registry.get_agent(parent.id) is None


def test_register_rejects_revoked_subagent(registry: AgentRegistry):
    child = _make_manifest("RevokedChild").model_copy(
        update={
            "ownership": OwnershipSpec(
                owner_id="security",
                lifecycle=AgentLifecycle.REVOKED,
            )
        }
    )
    registry.register_agent(child)
    parent = _make_manifest("ParentWithRevokedChild")
    parent.subagents.children.append(
        AgentRef(agent_id=child.id, role="Helper", when_to_call="Never")
    )

    with pytest.raises(AgentValidationError) as exc_info:
        registry.register_agent(parent)

    assert exc_info.value.errors[0].code == "subagents.child.revoked"
    assert registry.get_agent(parent.id) is None


def test_register_rejects_prompt_pack_agent_mismatch(registry: AgentRegistry):
    manifest = _make_manifest("MismatchedPackAgent")
    pack = PromptPackManifest(
        pack_id="prompts.mismatch",
        agent_id="different-agent",
        system_path="prompts/system.md",
    )

    with pytest.raises(AgentValidationError) as exc_info:
        registry.register_agent(manifest, pack)

    assert exc_info.value.to_dict()["errors"][0]["code"] == "prompt_pack.agent_id.mismatch"
    assert registry.get_agent(manifest.id) is None


def test_register_rejects_unsafe_prompt_pack_path(registry: AgentRegistry):
    manifest = _make_manifest("UnsafePackAgent")
    pack = PromptPackManifest(
        pack_id="prompts.unsafe",
        agent_id=manifest.id,
        system_path="../system.md",
    )

    with pytest.raises(AgentValidationError) as exc_info:
        registry.register_agent(manifest, pack)

    codes = {issue.code for issue in exc_info.value.errors}
    assert "path.unsafe" in codes
    assert registry.get_agent(manifest.id) is None


def test_register_accepts_file_scheme_prompt_pack_path(registry: AgentRegistry):
    manifest = _make_manifest("FileSchemePackAgent")
    pack = PromptPackManifest(
        pack_id="prompts.filescheme",
        agent_id=manifest.id,
        system_path="file://prompts/system.md",
        instructions_path="repo://brain/prompts/specs/context/context.compaction.summarize.v1.yaml",
    )

    registry.register_agent(manifest, pack)

    fetched_pack = registry.get_prompt_pack_for_agent(manifest.id)
    assert fetched_pack is not None
    assert fetched_pack.system_path == "file://prompts/system.md"


def test_register_rejects_unsupported_prompt_pack_scheme(registry: AgentRegistry):
    manifest = _make_manifest("UnsupportedSchemePackAgent")
    pack = PromptPackManifest(
        pack_id="prompts.unsupported",
        agent_id=manifest.id,
        system_path="https://example.com/system.md",
    )

    with pytest.raises(AgentValidationError) as exc_info:
        registry.register_agent(manifest, pack)

    codes = {issue.code for issue in exc_info.value.errors}
    assert "path.scheme.unsupported" in codes


def test_register_rejects_empty_prompt_pack_scheme_ref(registry: AgentRegistry):
    manifest = _make_manifest("EmptySchemePackAgent")
    pack = PromptPackManifest(
        pack_id="prompts.empty_scheme",
        agent_id=manifest.id,
        system_path="file://",
    )

    with pytest.raises(AgentValidationError) as exc_info:
        registry.register_agent(manifest, pack)

    codes = {issue.code for issue in exc_info.value.errors}
    assert "path.empty" in codes


# ---------------------------------------------------------------------------
# validate_registry_integrity
# ---------------------------------------------------------------------------


def test_integrity_clean(registry: AgentRegistry):
    registry.register_agent(_make_manifest("CleanAgent", intents=["do_thing"]))
    issues = registry.validate_registry_integrity()
    assert issues == []


def test_integrity_no_orphans_after_register(registry: AgentRegistry, db_path: Path):
    m = _make_manifest("IntegrityAgent", intents=["a", "b"], tags=["x"])
    pack = PromptPackManifest(pack_id="prompts.ia", agent_id=m.id)
    registry.register_agent(m, pack)
    issues = registry.validate_registry_integrity()
    assert issues == []


def test_integrity_reports_missing_subagent(registry: AgentRegistry):
    child = _make_manifest("IntegrityChild")
    parent = _make_manifest("IntegrityParent")
    parent.subagents.children.append(AgentRef(agent_id=child.id, role="Helper"))
    registry.register_agent(child)
    registry.register_agent(parent)

    with get_connection(registry.db_path) as conn:
        conn.execute("DELETE FROM agent_manifests WHERE id = ?", (child.id,))

    issues = registry.validate_registry_integrity()
    assert any("Missing subagent manifest" in issue for issue in issues)
