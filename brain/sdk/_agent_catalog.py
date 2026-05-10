"""Private helpers for SDK built-in agent catalog projections."""

from __future__ import annotations

from typing import Any

from brain.sdk._agent_models import (
    SDKBuiltinAgentDefinition,
    SDKBuiltinAgentRegistryEntry,
    SDKBuiltinCatalogRegistryStatus,
)
from brain.sdk._agent_runs import build_run_policy


def builtin_catalog_projections() -> list[SDKBuiltinAgentDefinition]:
    """Return SDK projections for shipped built-in catalog definitions."""

    from brain.agent_builder.catalog import iter_builtin_agent_definitions

    return [
        SDKBuiltinAgentDefinition.from_definition(definition)
        for definition in iter_builtin_agent_definitions()
    ]


def matches_builtin_filters(
    definition: SDKBuiltinAgentDefinition,
    *,
    domains: list[str] | None,
    patterns: list[str] | None,
    modalities: list[str] | None,
    safety_profiles: list[str] | None,
) -> bool:
    """Return whether one built-in definition matches additive SDK filters."""

    return (
        _matches_any(definition.domains, domains)
        and _matches_any(definition.patterns, patterns)
        and _matches_any(definition.modalities, modalities)
        and _matches_any(
            [definition.safety_profile] if definition.safety_profile else [],
            safety_profiles,
        )
    )


def build_catalog_registry_status(
    *,
    registry: Any,
    runtime: Any | None = None,
) -> SDKBuiltinCatalogRegistryStatus:
    """Return read-only registry coverage for the shipped built-in catalog."""

    entries: list[SDKBuiltinAgentRegistryEntry] = []
    for definition in builtin_catalog_projections():
        manifest = registry.get_agent(definition.agent_id) or registry.get_agent(definition.slug)
        pack_manifest = (
            registry.get_prompt_pack_for_agent(manifest.id) if manifest is not None else None
        )
        registered = manifest is not None
        prompt_pack_registered = pack_manifest is not None
        default_sdk_runnable = False
        if manifest is not None:
            default_sdk_runnable = build_run_policy(
                manifest,
                runtime=runtime,
            ).default_sdk_runnable

        issues: list[str] = []
        if not registered:
            issues.append("not registered")
        if registered and not prompt_pack_registered:
            issues.append("prompt pack missing")
        if (
            manifest is not None
            and manifest.prompts.pack_id
            and pack_manifest is not None
            and manifest.prompts.pack_id != pack_manifest.pack_id
        ):
            issues.append("manifest prompt pack id differs from registered prompt pack")

        entries.append(
            SDKBuiltinAgentRegistryEntry(
                ordinal=definition.ordinal,
                agent_id=definition.agent_id,
                slug=definition.slug,
                name=definition.name,
                registered=registered,
                prompt_pack_registered=prompt_pack_registered,
                default_sdk_runnable=default_sdk_runnable,
                definition_prompt_id=definition.prompt_id,
                manifest_version=manifest.version if manifest is not None else None,
                manifest_prompt_pack_id=(
                    manifest.prompts.pack_id if manifest is not None else None
                ),
                prompt_pack_id=(pack_manifest.pack_id if pack_manifest is not None else None),
                prompt_pack_version=(pack_manifest.version if pack_manifest is not None else None),
                issues=issues,
            )
        )

    return SDKBuiltinCatalogRegistryStatus(
        total=len(entries),
        registered_count=sum(1 for entry in entries if entry.registered),
        prompt_pack_count=sum(1 for entry in entries if entry.prompt_pack_registered),
        runnable_count=sum(1 for entry in entries if entry.default_sdk_runnable),
        missing_slugs=[entry.slug for entry in entries if not entry.registered],
        prompt_pack_missing_slugs=[
            entry.slug for entry in entries if entry.registered and not entry.prompt_pack_registered
        ],
        entries=entries,
    )


def _matches_any(values: list[str], requested: list[str] | None) -> bool:
    if not requested:
        return True
    return bool(set(values) & set(requested))
