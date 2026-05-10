"""Capability discovery across approved MCP servers."""

from __future__ import annotations

from brain.config import Settings

from .adapter import prompt_to_capability, resource_to_capability, tool_to_capability
from .cache import get_discovery, set_discovery
from .client import MCPClient, discovery_cache_key
from .models import CanonicalCapability, DiscoveryResult, SafetyMeta
from .policy import capability_allowed, requires_approval_override
from .registry import MCPServerRegistry


class MCPDiscoveryService:
    """Discover and normalize MCP tools/resources/prompts."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.registry = MCPServerRegistry.from_settings(settings)
        self.client = MCPClient(settings)

    def discover(
        self, *, server: str | None = None, refresh: bool = False
    ) -> list[CanonicalCapability]:
        results = self.discover_results(server=server, refresh=refresh)
        return [capability for result in results for capability in result.capabilities]

    def discover_results(
        self,
        *,
        server: str | None = None,
        refresh: bool = False,
    ) -> list[DiscoveryResult]:
        servers = (
            [self.registry.get(server)] if server else self.registry.list_servers(enabled_only=True)
        )
        results: list[DiscoveryResult] = []
        for item in servers:
            if item is None:
                continue
            results.append(self._discover_server(item.server_id, refresh=refresh))
        return results

    def find_capability(
        self,
        *,
        server: str,
        name: str,
        kind: str,
        refresh: bool = False,
    ) -> CanonicalCapability | None:
        for capability in self.discover(server=server, refresh=refresh):
            if capability.name == name and capability.kind.value == kind:
                return capability
        return None

    def _discover_server(self, server_id: str, *, refresh: bool) -> DiscoveryResult:
        cache_key = discovery_cache_key(self.settings, server_id)
        if not refresh:
            cached = get_discovery(cache_key)
            if cached is not None:
                return cached

        item = self.registry.get(server_id)
        if item is None or not item.enabled:
            result = DiscoveryResult(
                server_id=server_id, capabilities=(), errors=("server_disabled",)
            )
            set_discovery(cache_key, result)
            return result

        capabilities: list[CanonicalCapability] = []
        errors: list[str] = []

        try:
            for tool in self.client.list_tools(server=item.server_id).get(item.server_id, []):
                capability = tool_to_capability(item, tool)
                if not capability_allowed(item, capability):
                    continue
                if requires_approval_override(item, tool.name):
                    capability = CanonicalCapability(
                        provider=capability.provider,
                        server_id=capability.server_id,
                        name=capability.name,
                        kind=capability.kind,
                        title=capability.title,
                        description=capability.description,
                        input_schema=capability.input_schema,
                        output_schema=capability.output_schema,
                        auth=capability.auth,
                        cost=capability.cost,
                        tags=capability.tags,
                        raw_metadata=capability.raw_metadata,
                        safety=SafetyMeta(
                            read_only=False,
                            destructive=capability.safety.destructive,
                            idempotent=capability.safety.idempotent,
                            open_world=capability.safety.open_world,
                            external_side_effects=True,
                            requires_confirmation=True,
                        ),
                    )
                capabilities.append(capability)
        except Exception as exc:
            errors.append(f"tools:{exc}")

        try:
            for resource in self.client.list_resources(server=item.server_id).get(
                item.server_id, []
            ):
                capability = resource_to_capability(item, resource)
                if capability_allowed(item, capability):
                    capabilities.append(capability)
        except Exception as exc:
            errors.append(f"resources:{exc}")

        try:
            if item.prompt_exposure_allowed:
                for prompt in self.client.list_prompts(server=item.server_id).get(
                    item.server_id, []
                ):
                    capability = prompt_to_capability(item, prompt)
                    if capability_allowed(item, capability):
                        capabilities.append(capability)
        except Exception as exc:
            errors.append(f"prompts:{exc}")

        result = DiscoveryResult(
            server_id=item.server_id,
            capabilities=tuple(capabilities),
            errors=tuple(errors),
            cached=False,
        )
        set_discovery(cache_key, result)
        return result
