"""Tests for the built-in advisory agent catalog."""

from __future__ import annotations
import pytest

import json
from types import SimpleNamespace
from unittest.mock import Mock

from typer.testing import CliRunner

from brain.a2a.models import A2AMessage
from brain.agent.tools import AgentToolRegistry
from brain.agent_builder import (
    AgentManifest,
    CapabilitiesSpec,
    MCPServerRef,
    ToolsSpec,
    build_builtin_agent_manifest,
    get_builtin_agent_definition,
    iter_builtin_agent_definitions,
    validate_agent_registration,
)
from brain.agent_builder.catalog import (
    ADVISORY_READ_ONLY_BLOCKED_TOOLS,
    ADVISORY_READ_ONLY_TAG,
    CAPABILITY_CATALOG_TAG,
)
from brain.agent_builder._catalog_tools import READ_ONLY_TOOL_POLICIES
from brain.agent_builder.executor import LocalA2AAgentExecutor
from brain.agent_builder.registry import AgentRegistry
from brain.cli import app
from brain.config import get_settings
from brain.contracts import FunctionToolSpec as ToolSpec
from brain.prompts import PromptStore

pytestmark = [pytest.mark.integration]


runner = CliRunner()


def _payload(stdout: str):
    return json.loads(stdout.strip())


def test_catalog_has_30_deterministic_read_only_definitions() -> None:
    definitions = iter_builtin_agent_definitions()

    assert len(definitions) == 30
    assert [definition.ordinal for definition in definitions] == list(range(1, 31))
    assert len({definition.agent_id for definition in definitions}) == 30
    assert len({definition.slug for definition in definitions}) == 30
    assert len({definition.prompt_id for definition in definitions}) == 30

    all_intents = [intent for definition in definitions for intent in definition.intents]
    assert len(all_intents) == len(set(all_intents))

    for definition in definitions:
        assert definition.agent_id == f"agent-builtin-catalog-{definition.slug}"
        assert definition.prompt_id.startswith("agents.catalog.")
        assert definition.tool_allowlist
        assert not (set(definition.tool_allowlist) & ADVISORY_READ_ONLY_BLOCKED_TOOLS)
        assert all(isinstance(note, str) and len(note) > 20 for note in definition.safety_notes)
        assert get_builtin_agent_definition(definition.agent_id) is definition
        assert get_builtin_agent_definition(definition.slug) is definition

    high_impact_slugs = {
        "healthcare-intelligence",
        "financial-advisory",
        "legal-intelligence",
    }
    for definition in definitions:
        if definition.slug in high_impact_slugs:
            assert any("qualified professional" in note for note in definition.safety_notes)


def test_catalog_manifests_validate_and_carry_capability_metadata() -> None:
    for definition in iter_builtin_agent_definitions():
        manifest = build_builtin_agent_manifest(definition)
        round_tripped = AgentManifest.model_validate(manifest.model_dump(mode="json"))
        validation = validate_agent_registration(manifest)

        assert validation.ok, validation.to_dict()
        assert round_tripped == manifest
        assert manifest.entrypoint == "template_runtime"
        assert CAPABILITY_CATALOG_TAG in manifest.capabilities.tags
        assert ADVISORY_READ_ONLY_TAG in manifest.capabilities.tags
        assert manifest.capabilities.domains == list(definition.profile.domains)
        assert manifest.capabilities.patterns == list(definition.profile.patterns)
        assert manifest.capabilities.modalities == list(definition.profile.modalities)
        assert manifest.capabilities.safety_profile == "advisory_read_only"
        assert manifest.capabilities.io_contract.inputs
        assert manifest.capabilities.io_contract.outputs
        assert manifest.tools.tool_policies["advisory_read_only"] is True
        assert manifest.tools.tool_policies["aliases"] == list(definition.tool_policies)
        assert manifest.tools.tool_policies["blocked_tools"] == sorted(
            ADVISORY_READ_ONLY_BLOCKED_TOOLS
        )
        assert manifest.tools.tool_policies["safety_notes"] == list(definition.safety_notes)
        assert manifest.eval.smoke
        assert manifest.eval.golden_tests


def test_advisory_read_only_validation_blocks_write_tools() -> None:
    manifest = AgentManifest(
        name="UnsafeCatalogAgent",
        capabilities=CapabilitiesSpec(
            intents=["unsafe_catalog_test"],
            tags=[CAPABILITY_CATALOG_TAG, ADVISORY_READ_ONLY_TAG],
            safety_profile="advisory_read_only",
        ),
        tools=ToolsSpec(
            mcp_servers=[MCPServerRef(server_name="connector", tools=["connector.update"])],
            tool_allowlist=[
                "local_search",
                "write_file",
                "tasks.create",
                "calendar.book",
                "slack.send_message",
            ],
        ),
    )

    validation = validate_agent_registration(manifest)

    assert not validation.ok
    blocked_issue = next(
        issue
        for issue in validation.errors
        if issue.code == "tools.advisory_read_only.blocked_tool"
    )
    assert blocked_issue.details["blocked_tools"] == [
        "calendar.book",
        "connector.update",
        "slack.send_message",
        "tasks.create",
        "write_file",
    ]


def test_all_read_only_tool_policy_aliases_are_used_by_valid_catalog_manifests() -> None:
    definitions = iter_builtin_agent_definitions()
    used_aliases = {policy for definition in definitions for policy in definition.tool_policies}

    assert used_aliases == set(READ_ONLY_TOOL_POLICIES)

    for alias, expected_tools in READ_ONLY_TOOL_POLICIES.items():
        assert expected_tools
        assert not (set(expected_tools) & ADVISORY_READ_ONLY_BLOCKED_TOOLS)

        definitions_for_alias = [
            definition for definition in definitions if alias in definition.tool_policies
        ]
        assert definitions_for_alias, alias

        for definition in definitions_for_alias:
            manifest = build_builtin_agent_manifest(definition)
            validation = validate_agent_registration(manifest)
            expected_allowlist: list[str] = []
            for policy in definition.tool_policies:
                expected_allowlist.extend(READ_ONLY_TOOL_POLICIES[policy])

            assert validation.ok, validation.to_dict()
            assert manifest.tools.tool_allowlist == list(dict.fromkeys(expected_allowlist))
            assert not (set(manifest.tools.tool_allowlist) & ADVISORY_READ_ONLY_BLOCKED_TOOLS)


def test_catalog_prompt_specs_resolve_with_system_and_instructions() -> None:
    store = PromptStore(allow_overrides=False)

    for definition in iter_builtin_agent_definitions():
        template = store.resolve(definition.prompt_id)
        manifest = build_builtin_agent_manifest(definition)
        validation = validate_agent_registration(manifest)

        assert validation.ok, validation.to_dict()
        assert manifest.capabilities.safety_profile == "advisory_read_only"
        assert manifest.tools.tool_allowlist
        assert template.prompt_id == definition.prompt_id
        assert len(template.messages) >= 2
        assert template.messages[0].role == "system"
        assert template.messages[0].content.strip()
        assert template.messages[1].content.strip()


def test_catalog_prompt_specs_include_read_only_and_high_impact_constraints() -> None:
    store = PromptStore(allow_overrides=False)
    expected_phrases = {
        "healthcare-intelligence": ("do not diagnose", "replace clinician judgment"),
        "financial-advisory": ("investment advice", "execute trades"),
        "legal-intelligence": ("legal determinations", "licensed counsel"),
        "security-hardened": ("do not exploit systems", "offensive instructions"),
        "code-generation": ("do not write files", "commit"),
        "physical-world-sensing": ("do not control devices", "external systems"),
        "embodied-intelligence": ("do not control devices", "external systems"),
    }

    for definition in iter_builtin_agent_definitions():
        system = store.resolve(definition.prompt_id).messages[0].content.lower()
        assert "advisory" in system
        assert "read-only" in system
        for phrase in expected_phrases.get(definition.slug, ()):
            assert phrase in system


def test_registry_seed_registers_catalog_agents(test_env) -> None:
    _ = test_env

    seeded = runner.invoke(app, ["agents", "registry-seed", "--force", "--json"])
    assert seeded.exit_code == 0, seeded.stdout
    seeded_payload = _payload(seeded.stdout)
    assert seeded_payload["seeded"] >= 30

    listed = runner.invoke(
        app,
        ["agents", "registry-list", "--tag", CAPABILITY_CATALOG_TAG, "--json"],
    )
    assert listed.exit_code == 0, listed.stdout
    rows = _payload(listed.stdout)

    assert len(rows) == 30
    slugs = {row["slug"] for row in rows}
    assert "planning" in slugs
    assert "healthcare-intelligence" in slugs
    for row in rows:
        assert row["entrypoint"] == "template_runtime"
        assert row["capabilities"]["safety_profile"] == "advisory_read_only"
        assert row["tools"]["tool_allowlist"]

    healthcare = runner.invoke(
        app,
        [
            "agents",
            "registry-list",
            "--tag",
            CAPABILITY_CATALOG_TAG,
            "--domain",
            "healthcare",
            "--json",
        ],
    )
    assert healthcare.exit_code == 0, healthcare.stdout
    assert [row["slug"] for row in _payload(healthcare.stdout)] == ["healthcare-intelligence"]

    perception = runner.invoke(
        app,
        ["agents", "registry-list", "--pattern", "perception", "--json"],
    )
    assert perception.exit_code == 0, perception.stdout
    assert [row["slug"] for row in _payload(perception.stdout)] == ["embodied-intelligence"]

    images = runner.invoke(
        app,
        ["agents", "registry-list", "--modality", "image", "--json"],
    )
    assert images.exit_code == 0, images.stdout
    assert {row["slug"] for row in _payload(images.stdout)} == {
        "embodied-intelligence",
        "physical-world-sensing",
        "vision-language",
    }

    advisory = runner.invoke(
        app,
        ["agents", "registry-list", "--safety-profile", "advisory_read_only", "--json"],
    )
    assert advisory.exit_code == 0, advisory.stdout
    assert len(_payload(advisory.stdout)) == 30

    info = runner.invoke(app, ["agents", "registry-info", "planning", "--json"])
    assert info.exit_code == 0, info.stdout
    info_payload = _payload(info.stdout)
    assert info_payload["slug"] == "planning"
    assert info_payload["prompts"]["files"]["system"] == "prompts/system.md"
    assert info_payload["tools"]["tool_policies"]["advisory_read_only"] is True

    prompts = runner.invoke(app, ["agents", "registry-prompts", "planning"])
    assert prompts.exit_code == 0, prompts.stdout
    assert "Prompt Pack: prompts.planning" in prompts.stdout
    assert "PlanningAgent" in prompts.stdout


def test_perception_tools_are_read_only_and_mockable(test_env, monkeypatch) -> None:
    _ = test_env
    registry = AgentToolRegistry(
        settings=get_settings(),
        retriever=Mock(),
        event_log=Mock(),
        vector_store=Mock(),
        file_hash_store=Mock(),
        web_search_client=Mock(),
        enabled_tool_sets=["perception"],
    )

    monkeypatch.setattr(
        "brain.kernel.tools.vision.vision_analyze",
        lambda path, question="Describe this image.": {
            "analysis": f"{question}: ok",
            "image_path": path,
        },
    )
    image = registry.run("analyze_image", {"path": "/tmp/example.png", "question": "What?"})
    assert image["analysis"] == "What?: ok"

    monkeypatch.setattr(
        "brain.kernel.tools.vision.vision_analyze",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("vision unavailable")),
    )
    image_error = registry.run("analyze_image", {"path": "/tmp/example.png"})
    assert image_error == {"error": "vision unavailable"}

    fake_capture = SimpleNamespace(
        title_hint="voice",
        source_ref="/tmp/voice.wav",
        mime_type="audio/wav",
        raw_text="Transcript: hello",
        metadata={"duration_s": 1.0},
        attachment_paths=["/tmp/voice.wav"],
    )
    monkeypatch.setattr(
        "brain.ingest.adapters.media.capture_from_voice_note",
        lambda *args, **kwargs: fake_capture,
    )
    audio = registry.run("transcribe_voice_note", {"path": "/tmp/voice.wav"})
    assert audio["text"] == "Transcript: hello"
    assert audio["metadata"]["duration_s"] == 1.0

    fake_indriya = SimpleNamespace(
        health=lambda: {"enabled": True, "source_count": 2},
        recent_context=lambda **kwargs: {"window_hours": kwargs["hours"], "items": []},
    )
    monkeypatch.setattr("brain.cli._factory.get_indriya_service", lambda: fake_indriya)
    assert registry.run("indriya_health", {})["source_count"] == 2
    recent = registry.run("indriya_recent_context", {"hours": 4, "limit": 3})
    assert recent["window_hours"] == 4

    for name in (
        "analyze_image",
        "transcribe_voice_note",
        "indriya_health",
        "indriya_recent_context",
    ):
        assert registry._tool_surface_kind(name) == "read"


def test_local_executor_restricts_deferred_tools_to_manifest_allowlist() -> None:
    manifest = AgentManifest(
        name="AllowlistAgent",
        capabilities=CapabilitiesSpec(intents=["allowlist_test"]),
        tools=ToolsSpec(tool_allowlist=["local_search", "extract_document"]),
    )
    tools = SimpleNamespace(
        tools={
            "local_search": ToolSpec(
                name="local_search",
                description="search",
                parameters={"type": "object", "properties": {}},
                fn=lambda args: {},
            ),
            "tool_search": ToolSpec(
                name="tool_search",
                description="tool search",
                parameters={"type": "object", "properties": {}},
                fn=lambda args: {},
            ),
        },
        _deferred_tools={
            "extract_document": ToolSpec(
                name="extract_document",
                description="extract",
                parameters={"type": "object", "properties": {}},
                fn=lambda args: {},
            ),
            "write_file": ToolSpec(
                name="write_file",
                description="write",
                parameters={"type": "object", "properties": {}},
                fn=lambda args: {},
            ),
        },
    )

    LocalA2AAgentExecutor._apply_tool_allowlist(tools, manifest)

    assert set(tools.tools) == {"local_search", "extract_document"}
    assert tools._deferred_tools == {}


def test_catalog_agents_execute_through_template_runtime_smoke(test_env, monkeypatch) -> None:
    settings = get_settings()
    db_path = settings.paths.db_path
    registry = AgentRegistry.from_settings(settings)

    created_toolsets = []

    class FakeToolRegistry:
        def __init__(self, **kwargs):
            self.tools = {
                "local_search": ToolSpec(
                    name="local_search",
                    description="search",
                    parameters={"type": "object", "properties": {}},
                    fn=lambda args: {},
                ),
                "tool_search": ToolSpec(
                    name="tool_search",
                    description="tool search",
                    parameters={"type": "object", "properties": {}},
                    fn=lambda args: {},
                ),
            }
            self._deferred_tools = {
                "extract_document": ToolSpec(
                    name="extract_document",
                    description="extract",
                    parameters={"type": "object", "properties": {}},
                    fn=lambda args: {},
                ),
                "run_query": ToolSpec(
                    name="run_query",
                    description="query",
                    parameters={"type": "object", "properties": {}},
                    fn=lambda args: {},
                ),
                "read_file": ToolSpec(
                    name="read_file",
                    description="read",
                    parameters={"type": "object", "properties": {}},
                    fn=lambda args: {},
                ),
                "analyze_image": ToolSpec(
                    name="analyze_image",
                    description="image",
                    parameters={"type": "object", "properties": {}},
                    fn=lambda args: {},
                ),
                "web_search": ToolSpec(
                    name="web_search",
                    description="web",
                    parameters={"type": "object", "properties": {}},
                    fn=lambda args: {},
                ),
                "web_fetch": ToolSpec(
                    name="web_fetch",
                    description="fetch",
                    parameters={"type": "object", "properties": {}},
                    fn=lambda args: {},
                ),
            }
            created_toolsets.append(self)

    class FakeHarness:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def run_turn(self, **kwargs):
            return SimpleNamespace(
                text=f"ok {kwargs['user_message'][:20]}",
                local_citations=[],
                web_citations=[],
                rendered_content_paths=[],
                terminal_reason="stop",
                elapsed_ms=1,
                input_tokens=1,
                output_tokens=1,
                cache_read_tokens=0,
                cache_creation_tokens=0,
            )

    monkeypatch.setattr("brain.agent_builder.executor.AgentToolRegistry", FakeToolRegistry)
    monkeypatch.setattr("brain.agent_builder.executor.AgentHarness", FakeHarness)
    monkeypatch.setattr("brain.agent_builder.executor.make_provider", lambda **kwargs: Mock())
    monkeypatch.setattr("brain.agent_builder.executor.ADKSearchClient", lambda **kwargs: Mock())
    monkeypatch.setattr(
        "brain.cli._factory.get_retriever",
        lambda: SimpleNamespace(vector_store=Mock()),
    )
    monkeypatch.setattr("brain.cli._factory.get_file_hash_store", lambda: Mock())
    monkeypatch.setattr("brain.cli._factory.get_memory_retriever", lambda: None)
    monkeypatch.setattr("brain.cli._factory.get_memory_extractor", lambda: None)
    monkeypatch.setattr(
        "brain.cli._factory.get_autonomous_research_learner",
        lambda **kwargs: None,
    )
    monkeypatch.setattr(
        LocalA2AAgentExecutor,
        "_build_system_prompt",
        lambda self, manifest, tools: f"system {manifest.name}",
    )

    slugs = [
        "planning",
        "document-intelligence",
        "data-analysis",
        "code-generation",
        "vision-language",
        "healthcare-intelligence",
    ]
    executor = LocalA2AAgentExecutor(db_path=db_path, event_log=Mock())
    for slug in slugs:
        definition = get_builtin_agent_definition(slug)
        assert definition is not None
        manifest = build_builtin_agent_manifest(definition)
        registry.register_agent(manifest)
        result = executor.execute(
            manifest,
            A2AMessage(
                from_agent="tester",
                to_agent=manifest.id,
                task=f"Run {slug}",
                payload={"question": "What should we inspect?"},
            ),
        )
        assert result["agent_id"] == manifest.id
        assert result["text"].startswith("ok")
        assert not (set(created_toolsets[-1].tools) & ADVISORY_READ_ONLY_BLOCKED_TOOLS)
