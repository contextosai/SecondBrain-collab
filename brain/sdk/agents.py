"""Read-only SDK facade for AgentBuilder registry discovery.

This module is the public SDK boundary for listing registered agents and
loading their prompt packs. It intentionally exposes inspection-only behavior:
no registration, archive, file write, task creation, or execution APIs live
behind this facade.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from brain.sdk._agent_catalog import (
    build_catalog_registry_status,
    builtin_catalog_projections,
    matches_builtin_filters,
)
from brain.sdk._agent_models import (
    AgentListFilters,
    AgentRunPolicy,
    AgentRunRequest,
    AgentRunResult,
    SDKBuiltinAgentDefinition,
    SDKBuiltinAgentPrompt,
    SDKBuiltinAgentRegistryEntry,
    SDKBuiltinCatalogRegistryStatus,
    SDKAgentPromptPack,
    SDKAgentSummary,
)
from brain.sdk._agent_runs import build_run_policy, run_result_from_call
from brain.sdk.errors import SBConnectionError
from brain.sdk.utils.paths import resolve_state_dir


__all__ = [
    "AgentDiscoveryClient",
    "AgentListFilters",
    "AgentRunPolicy",
    "AgentRunRequest",
    "AgentRunResult",
    "SDKBuiltinAgentDefinition",
    "SDKBuiltinAgentPrompt",
    "SDKBuiltinAgentRegistryEntry",
    "SDKBuiltinCatalogRegistryStatus",
    "SDKAgentPromptPack",
    "SDKAgentSummary",
]


class AgentDiscoveryClient:
    """Read-only SDK client for registered agents and prompt packs."""

    def __init__(
        self,
        *,
        db_path: str | Path | None = None,
        state_dir: str | Path | None = None,
        http_base_url: str | None = None,
        http_auth_token: str | None = None,
    ) -> None:
        self._state_dir = resolve_state_dir(state_dir)
        self._db_path = Path(db_path).expanduser().resolve() if db_path is not None else None
        self._http_base_url = http_base_url.rstrip("/") if http_base_url else None
        self._http_auth_token = http_auth_token

    @classmethod
    def local(
        cls,
        *,
        db_path: str | Path | None = None,
        state_dir: str | Path | None = None,
    ) -> "AgentDiscoveryClient":
        """Build a local registry discovery client."""

        return cls(db_path=db_path, state_dir=state_dir)

    @classmethod
    def connect(cls, base_url: str, *, auth_token: str | None = None) -> "AgentDiscoveryClient":
        """Build an HTTP discovery client for a running ``sb serve`` daemon."""

        return cls(http_base_url=base_url, http_auth_token=auth_token)

    def list(
        self,
        filters: AgentListFilters | None = None,
        *,
        tags: list[str] | None = None,
        intents: list[str] | None = None,
        domains: list[str] | None = None,
        patterns: list[str] | None = None,
        modalities: list[str] | None = None,
        safety_profiles: list[str] | None = None,
        all_status: bool = False,
        status: str | None = None,
    ) -> list[SDKAgentSummary]:
        """List registered agents using additive capability filters."""

        flt = filters or AgentListFilters(
            tags=tags or [],
            intents=intents or [],
            domains=domains or [],
            patterns=patterns or [],
            modalities=modalities or [],
            safety_profiles=safety_profiles or [],
            all_status=all_status,
            status=status,
        )
        if self._http_base_url:
            query = urlencode(flt.to_query_items())
            path = "/sdk/agents" + (f"?{query}" if query else "")
            raw = self._http_json("GET", path)
            return [SDKAgentSummary.model_validate(item) for item in raw.get("agents", [])]

        agents = self._registry().list_agents(
            tags=flt.tags or None,
            intents=flt.intents or None,
            domains=flt.domains or None,
            patterns=flt.patterns or None,
            modalities=flt.modalities or None,
            safety_profiles=flt.safety_profiles or None,
            status=flt.registry_status(),
        )
        return [SDKAgentSummary.from_manifest(agent) for agent in agents]

    def get(self, id_or_slug_or_name: str) -> SDKAgentSummary | None:
        """Return one registered agent by id, slug, or exact name."""

        if self._http_base_url:
            raw = self._http_json(
                "GET",
                f"/sdk/agents/{quote(id_or_slug_or_name, safe='')}",
                allow_missing=True,
            )
            return SDKAgentSummary.model_validate(raw) if raw is not None else None

        manifest = self._get_manifest_local(id_or_slug_or_name)
        return SDKAgentSummary.from_manifest(manifest) if manifest is not None else None

    def prompts(self, id_or_slug_or_name: str) -> SDKAgentPromptPack | None:
        """Load the resolved prompt pack for one registered agent."""

        if self._http_base_url:
            raw = self._http_json(
                "GET",
                f"/sdk/agents/{quote(id_or_slug_or_name, safe='')}/prompts",
                allow_missing=True,
            )
            return SDKAgentPromptPack.model_validate(raw) if raw is not None else None

        manifest = self._get_manifest_local(id_or_slug_or_name)
        if manifest is None:
            return None

        registry = self._registry()
        pack_manifest = registry.get_prompt_pack_for_agent(manifest.id)
        if pack_manifest is None:
            return None

        from brain.agent_builder.prompt_pack import load_prompt_pack

        pack = load_prompt_pack(pack_manifest, self._agents_dir())
        return SDKAgentPromptPack.from_pack(
            pack,
            files={
                "system": pack_manifest.system_path,
                "instructions": pack_manifest.instructions_path,
                "examples": pack_manifest.examples_path,
                "tool_guides": pack_manifest.tool_guides_path,
            },
        )

    def builtin_catalog(
        self,
        *,
        domains: list[str] | None = None,
        patterns: list[str] | None = None,
        modalities: list[str] | None = None,
        safety_profiles: list[str] | None = None,
    ) -> list[SDKBuiltinAgentDefinition]:
        """Return shipped built-in catalog definitions without requiring seeding."""

        if self._http_base_url:
            query_items: list[tuple[str, str]] = []
            for field_name, values in [
                ("domain", domains or []),
                ("pattern", patterns or []),
                ("modality", modalities or []),
                ("safety_profile", safety_profiles or []),
            ]:
                query_items.extend((field_name, value) for value in values)
            query = urlencode(query_items)
            raw = self._http_json(
                "GET",
                "/sdk/agents/builtin-catalog" + (f"?{query}" if query else ""),
            )
            return [
                SDKBuiltinAgentDefinition.model_validate(item)
                for item in raw.get("definitions", [])
            ]

        return [
            projection
            for projection in builtin_catalog_projections()
            if matches_builtin_filters(
                projection,
                domains=domains,
                patterns=patterns,
                modalities=modalities,
                safety_profiles=safety_profiles,
            )
        ]

    def builtin_definition(self, id_or_slug_or_name: str) -> SDKBuiltinAgentDefinition | None:
        """Resolve one shipped built-in catalog definition."""

        if self._http_base_url:
            raw = self._http_json(
                "GET",
                f"/sdk/agents/builtin-catalog/{quote(id_or_slug_or_name, safe='')}",
                allow_missing=True,
            )
            return SDKBuiltinAgentDefinition.model_validate(raw) if raw is not None else None

        from brain.agent_builder.catalog import get_builtin_agent_definition

        definition = get_builtin_agent_definition(id_or_slug_or_name)
        return (
            SDKBuiltinAgentDefinition.from_definition(definition)
            if definition is not None
            else None
        )

    def builtin_prompt(self, id_or_slug_or_name: str) -> SDKBuiltinAgentPrompt | None:
        """Resolve prompt content for one shipped built-in catalog definition."""

        if self._http_base_url:
            raw = self._http_json(
                "GET",
                f"/sdk/agents/builtin-catalog/{quote(id_or_slug_or_name, safe='')}/prompt",
                allow_missing=True,
            )
            return SDKBuiltinAgentPrompt.model_validate(raw) if raw is not None else None

        from brain.agent_builder.catalog import get_builtin_agent_definition

        definition = get_builtin_agent_definition(id_or_slug_or_name)
        return SDKBuiltinAgentPrompt.from_definition(definition) if definition is not None else None

    def builtin_catalog_status(self) -> SDKBuiltinCatalogRegistryStatus:
        """Return registry coverage for the shipped built-in catalog."""

        if self._http_base_url:
            raw = self._http_json("GET", "/sdk/agents/builtin-catalog/status")
            return SDKBuiltinCatalogRegistryStatus.model_validate(raw)

        return build_catalog_registry_status(registry=self._registry(), runtime=self._runtime())

    def run_policy(self, id_or_slug_or_name: str, *, intent: str | None = None) -> AgentRunPolicy:
        """Explain whether an agent is eligible for default SDK runs."""

        if self._http_base_url:
            query = urlencode({"intent": intent}) if intent else ""
            path = f"/sdk/agents/{quote(id_or_slug_or_name, safe='')}/run-policy"
            raw = self._http_json("GET", path + (f"?{query}" if query else ""))
            return AgentRunPolicy.model_validate(raw)

        manifest = self._resolve_manifest_for_run(id_or_slug_or_name, intent)
        if manifest is None:
            return AgentRunPolicy(
                agent_id=id_or_slug_or_name,
                exists=False,
                reasons=[f"Agent not found: {id_or_slug_or_name}"],
            )
        return build_run_policy(manifest, runtime=self._runtime())

    def run(
        self,
        id_or_slug_or_name: str,
        request: AgentRunRequest | str,
        *,
        intent: str | None = None,
        payload: dict[str, Any] | None = None,
        conversation_id: str | None = None,
        require_advisory_read_only: bool = True,
    ) -> AgentRunResult:
        """Run one registered agent through the blocking template-runtime path.

        The default guard only permits advisory/read-only catalog agents. This
        keeps SDK invocation aligned with the v1 catalog safety contract.
        """

        req = (
            request
            if isinstance(request, AgentRunRequest)
            else AgentRunRequest(
                query=request,
                intent=intent,
                payload=payload or {},
                conversation_id=conversation_id,
                require_advisory_read_only=require_advisory_read_only,
            )
        )
        if self._http_base_url:
            raw = self._http_json(
                "POST",
                f"/sdk/agents/{quote(id_or_slug_or_name, safe='')}/run",
                req.model_dump(mode="json"),
            )
            return AgentRunResult.model_validate(raw)

        manifest = self._resolve_manifest_for_run(id_or_slug_or_name, req.intent)
        if manifest is None:
            return AgentRunResult(
                agent_id=id_or_slug_or_name,
                intent=req.intent or "",
                status="error",
                error=f"Agent not found: {id_or_slug_or_name}",
            )
        runtime = self._runtime()
        policy = build_run_policy(manifest, runtime=runtime)
        if req.require_advisory_read_only and not policy.default_sdk_runnable:
            return AgentRunResult(
                agent_id=manifest.id,
                agent_slug=manifest.slug,
                agent_name=manifest.name,
                intent=req.intent or "",
                status="error",
                error=(
                    "SDK agent runs are restricted to advisory/read-only agents by default: "
                    + "; ".join(policy.reasons)
                ),
            )

        resolved_intent = (
            req.intent
            or (manifest.capabilities.intents[0] if manifest.capabilities.intents else None)
            or "sdk_agent_run"
        )
        run_payload = dict(req.payload)
        run_payload.setdefault("query", req.query)
        run_payload.setdefault("question", req.query)

        call = runtime.call_agent(
            manifest.id,
            resolved_intent,
            run_payload,
            conversation_id=req.conversation_id,
            execute_local=True,
        )
        return run_result_from_call(
            manifest=manifest,
            intent=resolved_intent,
            call=call,
        )

    def _get_manifest_local(self, id_or_slug_or_name: str) -> Any | None:
        registry = self._registry()
        manifest = registry.get_agent(id_or_slug_or_name)
        if manifest is not None:
            return manifest
        for candidate in registry.list_agents(status=None):
            if candidate.name == id_or_slug_or_name:
                return candidate
        return None

    def _registry(self) -> Any:
        from brain.agent_builder.registry import AgentRegistry

        return AgentRegistry(db_path=self._db_path or self._state_dir)

    def _runtime(self) -> Any:
        from brain.agent_builder.runtime import AgentRuntime

        return AgentRuntime(
            db_path=self._db_path or self._state_dir,
            from_agent_id="sdk",
        )

    def _resolve_manifest_for_run(self, id_or_slug_or_name: str, intent: str | None) -> Any | None:
        registry = self._registry()
        manifest = registry.get_agent(id_or_slug_or_name)
        if manifest is not None:
            return manifest
        if id_or_slug_or_name == "*" and intent:
            candidates = registry.resolve_by_intent(intent)
            if candidates:
                return candidates[0]
        if intent:
            candidates = registry.resolve_by_intent(intent)
            if candidates:
                return candidates[0]
        return self._get_manifest_local(id_or_slug_or_name)

    def _agents_dir(self) -> Path:
        return self._state_dir / "agents"

    def _http_json(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        allow_missing: bool = False,
    ) -> dict[str, Any] | None:
        if not self._http_base_url:
            raise SBConnectionError("AgentDiscoveryClient is not configured for HTTP mode.")

        body = json.dumps(payload or {}).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"}
        if self._http_auth_token:
            headers["Authorization"] = f"Bearer {self._http_auth_token}"
        request = Request(
            self._http_base_url + path,
            data=body,
            headers=headers,
            method=method,
        )
        try:
            with urlopen(request, timeout=30) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            if allow_missing and exc.code == 404:
                return None
            raise SBConnectionError(
                f"Cannot call SecondBrain agent discovery endpoint {path}: {exc}",
                hint="Start `sb serve` or use AgentDiscoveryClient.local().",
            ) from exc
        except Exception as exc:
            raise SBConnectionError(
                f"Cannot call SecondBrain agent discovery endpoint {path}: {exc}",
                hint="Start `sb serve` or use AgentDiscoveryClient.local().",
            ) from exc
