"""SDK agent discovery routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from brain.sdk.agents import AgentDiscoveryClient, AgentListFilters, AgentRunRequest

from ..auth import require_auth
from ..services import ServeServices


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter()

    def _client() -> AgentDiscoveryClient:
        return AgentDiscoveryClient.local(
            db_path=services.settings.paths.db_path,
            state_dir=services.settings.paths.state_dir,
        )

    @router.get("/sdk/agents")
    def list_agents(
        request: Request,
        tag: list[str] | None = Query(None),
        intent: list[str] | None = Query(None),
        domain: list[str] | None = Query(None),
        pattern: list[str] | None = Query(None),
        modality: list[str] | None = Query(None),
        safety_profile: list[str] | None = Query(None),
        all_status: bool = False,
        status: str | None = None,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        filters = AgentListFilters(
            tags=tag or [],
            intents=intent or [],
            domains=domain or [],
            patterns=pattern or [],
            modalities=modality or [],
            safety_profiles=safety_profile or [],
            all_status=all_status,
            status=status,
        )
        agents = _client().list(filters)
        return {"agents": [agent.model_dump(mode="json") for agent in agents]}

    @router.get("/sdk/agents/builtin-catalog")
    def builtin_catalog(
        request: Request,
        domain: list[str] | None = Query(None),
        pattern: list[str] | None = Query(None),
        modality: list[str] | None = Query(None),
        safety_profile: list[str] | None = Query(None),
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        definitions = _client().builtin_catalog(
            domains=domain,
            patterns=pattern,
            modalities=modality,
            safety_profiles=safety_profile,
        )
        return {"definitions": [definition.model_dump(mode="json") for definition in definitions]}

    @router.get("/sdk/agents/builtin-catalog/status")
    def builtin_catalog_status(request: Request) -> dict[str, Any]:
        require_auth(request, auth_token)
        return _client().builtin_catalog_status().model_dump(mode="json")

    @router.get("/sdk/agents/builtin-catalog/{id_or_slug_or_name}")
    def builtin_definition(request: Request, id_or_slug_or_name: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        definition = _client().builtin_definition(id_or_slug_or_name)
        if definition is None:
            raise HTTPException(status_code=404, detail="Built-in agent definition not found")
        return definition.model_dump(mode="json")

    @router.get("/sdk/agents/builtin-catalog/{id_or_slug_or_name}/prompt")
    def builtin_prompt(request: Request, id_or_slug_or_name: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        prompt = _client().builtin_prompt(id_or_slug_or_name)
        if prompt is None:
            raise HTTPException(status_code=404, detail="Built-in agent prompt not found")
        return prompt.model_dump(mode="json")

    @router.get("/sdk/agents/{id_or_slug_or_name}/prompts")
    def agent_prompts(request: Request, id_or_slug_or_name: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        pack = _client().prompts(id_or_slug_or_name)
        if pack is None:
            raise HTTPException(status_code=404, detail="Agent prompt pack not found")
        return pack.model_dump(mode="json")

    @router.post("/sdk/agents/{id_or_slug_or_name}/run")
    def run_agent(
        request: Request,
        id_or_slug_or_name: str,
        run_request: AgentRunRequest,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        result = _client().run(id_or_slug_or_name, run_request)
        if result.status == "error":
            raise HTTPException(status_code=400, detail=result.error or "Agent run failed")
        return result.model_dump(mode="json")

    @router.get("/sdk/agents/{id_or_slug_or_name}/run-policy")
    def agent_run_policy(
        request: Request,
        id_or_slug_or_name: str,
        intent: str | None = None,
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        policy = _client().run_policy(id_or_slug_or_name, intent=intent)
        if not policy.exists:
            raise HTTPException(status_code=404, detail=policy.reasons[0])
        return policy.model_dump(mode="json")

    @router.get("/sdk/agents/{id_or_slug_or_name}")
    def get_agent(request: Request, id_or_slug_or_name: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        agent = _client().get(id_or_slug_or_name)
        if agent is None:
            raise HTTPException(status_code=404, detail="Agent not found")
        return agent.model_dump(mode="json")

    return router
