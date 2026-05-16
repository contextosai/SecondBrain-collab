"""Unified read-only capability inventory across existing registries."""

from __future__ import annotations

from pydantic import BaseModel, Field

from brain.config import Settings, get_settings


class CapabilityInventoryItem(BaseModel):
    """One discovered capability from an existing SecondBrain registry."""

    kind: str
    id: str
    title: str = ""
    description: str = ""
    source: str = ""
    tags: list[str] = Field(default_factory=list)
    refs: dict[str, str] = Field(default_factory=dict)
    metadata: dict[str, object] = Field(default_factory=dict)


class CapabilityInventory(BaseModel):
    """Inventory payload returned by `sb capabilities list`."""

    items: list[CapabilityInventoryItem] = Field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.items)

    def counts_by_kind(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for item in self.items:
            counts[item.kind] = counts.get(item.kind, 0) + 1
        return dict(sorted(counts.items()))

    def filter(
        self,
        *,
        kind: str | None = None,
        tag: str | None = None,
    ) -> "CapabilityInventory":
        items = list(self.items)
        if kind:
            needle = kind.strip().casefold()
            items = [item for item in items if item.kind.casefold() == needle]
        if tag:
            tag_needle = tag.strip().casefold()
            items = [
                item
                for item in items
                if tag_needle in {candidate.casefold() for candidate in item.tags}
            ]
        return CapabilityInventory(items=items)

    def find(self, item_id: str, *, kind: str | None = None) -> CapabilityInventoryItem | None:
        needle = item_id.strip()
        for item in self.filter(kind=kind).items:
            if item.id == needle:
                return item
        return None

    def to_dict(self) -> dict[str, object]:
        return {
            "count": self.count,
            "counts_by_kind": self.counts_by_kind(),
            "items": [item.model_dump(mode="json") for item in self.items],
        }


def build_capability_inventory(
    *,
    settings: Settings | None = None,
    include_disabled: bool = False,
    kinds: list[str] | None = None,
) -> CapabilityInventory:
    """Build a unified read-only view over workflows, agents, and plugins."""
    settings = settings or get_settings()
    requested = _normalize_kinds(kinds)
    items: list[CapabilityInventoryItem] = []
    if _include_kind(requested, "workflow"):
        items.extend(_workflow_items(settings=settings, include_disabled=include_disabled))
    if _include_kind(requested, "agent"):
        items.extend(_agent_items(settings=settings, include_disabled=include_disabled))
    if _include_plugin_kinds(requested):
        items.extend(_plugin_items())
    return CapabilityInventory(items=sorted(items, key=lambda item: (item.kind, item.id)))


def _normalize_kinds(kinds: list[str] | None) -> set[str]:
    return {item.strip().casefold() for item in kinds or [] if item.strip()}


def _include_kind(requested: set[str], kind: str) -> bool:
    return not requested or kind in requested


def _include_plugin_kinds(requested: set[str]) -> bool:
    return (
        not requested
        or "plugin" in requested
        or any(kind.startswith("plugin_") for kind in requested)
    )


def _workflow_items(
    *,
    settings: Settings,
    include_disabled: bool,
) -> list[CapabilityInventoryItem]:
    from brain.workflows import WorkflowRegistry

    rows = WorkflowRegistry(settings=settings).list_workflows(include_disabled=include_disabled)
    return [
        CapabilityInventoryItem(
            kind="workflow",
            id=row.spec.id,
            title=row.spec.title,
            description=row.spec.description,
            source=row.source_path,
            tags=row.spec.tags,
            refs={"version": row.spec.version, "owner": row.spec.owner or ""},
            metadata={
                "step_count": len(row.spec.steps),
                "validation_count": len(row.spec.validations),
                "output_count": len(row.spec.outputs),
            },
        )
        for row in rows
    ]


def _agent_items(
    *,
    settings: Settings,
    include_disabled: bool,
) -> list[CapabilityInventoryItem]:
    from brain.agent_builder.registry import AgentRegistry

    status = None if include_disabled else "active"
    agents = AgentRegistry.from_settings(settings).list_agents(status=status)
    return [
        CapabilityInventoryItem(
            kind="agent",
            id=agent.id,
            title=agent.name,
            description=agent.description,
            source=agent.entrypoint,
            tags=agent.capabilities.tags,
            refs={"slug": agent.slug, "version": agent.version},
            metadata={
                "intents": list(agent.capabilities.intents),
                "domains": list(agent.capabilities.domains),
                "patterns": list(agent.capabilities.patterns),
                "safety_profile": agent.capabilities.safety_profile,
                "tool_count": len(agent.tools.tool_allowlist),
                "mcp_server_count": len(agent.tools.mcp_servers),
                "eval_smoke_count": len(agent.eval.smoke),
                "eval_golden_count": len(agent.eval.golden_tests),
            },
        )
        for agent in agents
    ]


def _plugin_items() -> list[CapabilityInventoryItem]:
    from brain.plugins import get_default_plugin_registry

    registry = get_default_plugin_registry()
    items: list[CapabilityInventoryItem] = []
    for manifest in registry.list():
        items.append(
            CapabilityInventoryItem(
                kind="plugin",
                id=manifest.plugin_id,
                title=manifest.name,
                description=manifest.description,
                source=manifest.source,
                tags=manifest.categories,
                refs={"version": manifest.version, "provider": manifest.provider},
                metadata={
                    "capability_count": len(manifest.capabilities),
                    "external_write_count": manifest.external_write_count,
                },
            )
        )
        for capability in manifest.capabilities:
            items.append(
                CapabilityInventoryItem(
                    kind=f"plugin_{capability.kind.value}",
                    id=capability.capability_id,
                    title=capability.name,
                    description=capability.description,
                    source=manifest.plugin_id,
                    tags=manifest.categories,
                    refs={"tool_id": capability.tool_id},
                    metadata={
                        "safety_class": capability.safety_class.value,
                        "side_effect": capability.side_effect.value,
                        "approval_required": capability.approval_required,
                        "requires_env": list(capability.requires_env),
                    },
                )
            )
    return items
