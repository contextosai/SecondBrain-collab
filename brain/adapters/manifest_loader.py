"""Loader for normalized adapter manifests across MCP, GitHub, bridges, and artifact tools."""

from __future__ import annotations

from typing import Any

from brain.connectors.github import CONNECTOR_NAME
from brain.mcp.registry import MCPServerRegistry
from brain.superpowers.codex_bridge import CodexBridge

from .models import AdapterCapability, AdapterManifest


def load_adapter_manifests(settings: Any) -> list[AdapterManifest]:
    manifests: list[AdapterManifest] = []
    manifests.extend(_mcp_manifests(settings))
    manifests.append(_github_manifest())
    manifests.append(_codex_manifest())
    manifests.append(_artifact_manifest())
    return sorted(manifests, key=lambda item: (item.kind, item.adapter_id))


def _mcp_manifests(settings: Any) -> list[AdapterManifest]:
    registry = MCPServerRegistry.from_settings(settings)
    rows: list[AdapterManifest] = []
    for server in registry.list_servers():
        capability_names = (
            list(server.allowed_capabilities)
            or list(server.allowed_tools)
            or list(server.allowed_resources)
            or list(server.allowed_prompts)
        )
        capabilities = tuple(
            AdapterCapability(
                name=name,
                description="Configured MCP capability allowlist entry",
                read_only=name not in set(server.require_approval),
                metadata={"server_id": server.server_id},
            )
            for name in capability_names
        )
        rows.append(
            AdapterManifest(
                adapter_id=server.server_id,
                kind="mcp_server",
                title=server.server_id,
                description=f"MCP server via {server.transport}",
                transport=server.transport,
                enabled=server.enabled,
                tags=tuple(server.tags),
                capabilities=capabilities,
                metadata={
                    "policy_profile": server.policy_profile,
                    "trust_tier": server.trust_tier,
                    "data_sensitivity": server.data_sensitivity,
                    "network_zone": server.network_zone,
                },
            )
        )
    return rows


def _github_manifest() -> AdapterManifest:
    return AdapterManifest(
        adapter_id=CONNECTOR_NAME,
        kind="github",
        title="GitHub",
        description="GitHub connector sync plus auth-profile live tools.",
        transport="https",
        tags=("github", "connector"),
        capabilities=(
            AdapterCapability(
                name="github.sync_issues",
                description="Incremental GitHub issue sync into the ingest pipeline.",
                read_only=False,
                metadata={"source": "brain.connectors.github"},
            ),
            AdapterCapability(
                name="github.list_pull_requests",
                description="List GitHub pull requests using a saved auth profile.",
                read_only=True,
                metadata={"source": "brain.agent.toolsets.connectors_ext"},
            ),
            AdapterCapability(
                name="github.list_issues",
                description="List GitHub issues using a saved auth profile.",
                read_only=True,
                metadata={"source": "brain.agent.toolsets.connectors_ext"},
            ),
        ),
    )


def _codex_manifest() -> AdapterManifest:
    bridge = CodexBridge()
    return AdapterManifest(
        adapter_id="codex_cli",
        kind="chatgpt_app",
        title="Codex CLI",
        description="OpenAI Codex bridge for delegated coding and review tasks.",
        transport="cli",
        enabled=bridge.available(),
        tags=("openai", "codex", "bridge"),
        capabilities=(
            AdapterCapability(
                name="codex.run",
                description="Run a delegated coding task through codex exec.",
                read_only=False,
            ),
            AdapterCapability(
                name="codex.review",
                description="Run a delegated review task through codex exec.",
                read_only=True,
            ),
        ),
        metadata={"available": bridge.available(), "version": bridge.version()},
    )


def _artifact_manifest() -> AdapterManifest:
    return AdapterManifest(
        adapter_id="artifact_tools",
        kind="artifact_tool",
        title="Artifact Tools",
        description="Local tools that produce inspectable file artifacts.",
        transport="local",
        tags=("artifacts", "sandbox"),
        capabilities=(
            AdapterCapability(
                name="sandbox_run_code",
                description="Execute code in an isolated directory and capture artifacts.",
                read_only=False,
                produces_artifacts=True,
                metadata={"source": "brain.agent.toolsets.sandbox"},
            ),
        ),
    )
