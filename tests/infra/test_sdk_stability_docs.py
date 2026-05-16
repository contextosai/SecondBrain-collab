"""Checks for the SDK stability reference."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STABILITY_DOC = ROOT / "docs" / "reference" / "sdk-stability.md"
BUILDER_API_DOC = ROOT / "docs" / "reference" / "builder-apis.md"
MKDOCS_CONFIG = ROOT / "mkdocs.yml"


def test_sdk_stability_doc_covers_public_facades_and_policy_terms() -> None:
    text = STABILITY_DOC.read_text(encoding="utf-8")

    for facade in [
        "brain.sdk",
        "brain.patterns",
        "brain.agent_sdk",
        "brain.capabilities",
        "brain.runtime",
        "brain.agent_builder",
    ]:
        assert f"`{facade}`" in text

    for heading in [
        "## Stability Classes",
        "## Public Facade Matrix",
        "## Command Stability",
        "## Deprecation Workflow",
        "## Current Deprecations",
    ]:
        assert heading in text

    for term in ["Stable", "Experimental", "Internal", "DeprecationWarning"]:
        assert term in text

    assert "CognitiveClient" in text
    assert "CognitiveClient.local" in text
    assert "CognitiveConfig" in text
    assert "Antahkarana" in text
    assert "CognitiveLayerState" in text
    assert "CognitiveStackState" in text
    assert "policy_catalog" in text
    assert "decision_store" in text
    assert "memory_store" in text
    assert "llm_provider" in text
    assert "AgentDiscoveryClient" in text
    assert "AgentBuilder catalog, discovery, and invocation" in text
    assert "SDKBuiltinAgentDefinition" in text
    assert "SDKBuiltinAgentPrompt" in text
    assert "AgentRunPolicy" in text
    assert "AgentRunRequest" in text
    assert "SDK catalog/package source smoke" in text
    assert "Release SDK catalog/package source smoke" in text
    assert "SDK catalog/package artifact smoke" in text
    assert "Release SDK catalog/package artifact smoke" in text
    assert "tests/infra/test_builtin_agent_catalog.py" in text
    assert "tests/infra/test_package_data.py" in text
    assert "CapabilityBundle" in text
    assert "quality coverage summaries" in text


def test_sdk_stability_doc_is_linked_from_reference_nav_and_builder_inventory() -> None:
    mkdocs_text = MKDOCS_CONFIG.read_text(encoding="utf-8")
    builder_text = BUILDER_API_DOC.read_text(encoding="utf-8")
    stability_text = STABILITY_DOC.read_text(encoding="utf-8")

    assert "reference/sdk-stability.md" in mkdocs_text
    assert "sdk-stability.md" in builder_text
    assert "SDK component coverage" in builder_text
    assert "tests/infra/test_sdk_stability_docs.py" in stability_text
