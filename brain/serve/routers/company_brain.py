"""FastAPI router exposing Company Brain over HTTP.

All endpoints delegate to :class:`brain.company_brain.adapters.CompanyBrainAdapter`,
which itself routes through the shared memory / decision / context-pack
substrate. No storage logic lives here.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from brain.company_brain.adapters import CompanyBrainAdapter
from brain.company_brain.policies import SourceAuthority
from brain.company_brain.workspace import (
    CompanyBrainWorkspaceConfig,
    CompanyBrainWorkspaceRegistry,
)

from ..auth import require_auth
from ..services import ServeServices


# ── request models ────────────────────────────────────────────────────────


class _WorkspaceUpsertRequest(BaseModel):
    workspace_id: str
    name: str
    root_path: str
    connectors: list[str] = Field(default_factory=list)
    sensitivity_floor: int = 1
    owner: str | None = None
    description: str | None = None


class _SearchRequest(BaseModel):
    workspace_id: str
    query: str
    top_k: int = 12
    min_authority: int | None = None
    category: str | None = None


class _IngestRequest(BaseModel):
    workspace_id: str
    source_ref: str
    source_kind: str
    content: str
    anchor: str = ""
    promote_to_memory: bool = True


class _ContextRequest(BaseModel):
    workspace_id: str
    intent: str
    top_k: int = 12


class _DecisionRequest(BaseModel):
    workspace_id: str
    decision_key: str
    title: str
    rationale: str | None = None
    alternatives: list[str] = Field(default_factory=list)
    impacted_entities: list[str] = Field(default_factory=list)


# ── router ────────────────────────────────────────────────────────────────


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter()
    state_dir = services.settings.paths.state_dir

    def _registry() -> CompanyBrainWorkspaceRegistry:
        return CompanyBrainWorkspaceRegistry(state_dir)

    def _adapter(workspace_id: str) -> CompanyBrainAdapter:
        try:
            return CompanyBrainAdapter.for_workspace(workspace_id, state_dir=state_dir)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from None

    # ── workspaces ───────────────────────────────────────────────────────

    @router.get("/company-brain/workspaces")
    def list_workspaces(request: Request) -> dict[str, Any]:
        require_auth(request, auth_token)
        workspaces = _registry().list()
        return {
            "workspaces": [
                {
                    "workspace_id": ws.workspace_id,
                    "name": ws.name,
                    "root_path": ws.root_path,
                    "connectors": list(ws.connectors),
                    "sensitivity_floor": int(ws.sensitivity_floor),
                    "owner": ws.owner,
                    "description": ws.description,
                }
                for ws in workspaces
            ]
        }

    @router.post("/company-brain/workspaces")
    def upsert_workspace(request: Request, body: _WorkspaceUpsertRequest) -> dict[str, Any]:
        require_auth(request, auth_token)
        try:
            workspace = CompanyBrainWorkspaceConfig.from_dict(body.model_dump())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        saved = _registry().upsert(workspace)
        return {"workspace": saved.to_dict()}

    @router.delete("/company-brain/workspaces/{workspace_id}")
    def delete_workspace(request: Request, workspace_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        removed = _registry().remove(workspace_id)
        if not removed:
            raise HTTPException(status_code=404, detail=f"unknown workspace: {workspace_id}")
        return {"removed": True, "workspace_id": workspace_id}

    # ── search ───────────────────────────────────────────────────────────

    @router.post("/company-brain/search")
    def search(request: Request, body: _SearchRequest) -> dict[str, Any]:
        require_auth(request, auth_token)
        adapter = _adapter(body.workspace_id)
        floor = SourceAuthority(int(body.min_authority)) if body.min_authority is not None else None
        hits = adapter.search(
            body.query,
            top_k=body.top_k,
            category=body.category,
            min_authority=floor,
        )
        return {
            "workspace_id": body.workspace_id,
            "query": body.query,
            "hits": [
                {
                    "memory_id": hit.memory_id,
                    "content": hit.content,
                    "category": hit.category,
                    "status": hit.status,
                    "raw_score": hit.raw_score,
                    "weighted_score": hit.weighted_score,
                    "authority": int(hit.authority),
                    "authority_label": hit.authority.name.lower(),
                    "reason": hit.reason,
                }
                for hit in hits
            ],
        }

    # ── ingest ───────────────────────────────────────────────────────────

    @router.post("/company-brain/ingest")
    def ingest(request: Request, body: _IngestRequest) -> dict[str, Any]:
        require_auth(request, auth_token)
        adapter = _adapter(body.workspace_id)
        try:
            result = adapter.ingest_source(
                source_ref=body.source_ref,
                source_kind=body.source_kind,
                content=body.content,
                anchor=body.anchor,
                promote_to_memory=body.promote_to_memory,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {
            "workspace_id": result.workspace_id,
            "source_ref": result.source_ref,
            "evidence_ids": list(result.evidence_ids),
            "memory_id": result.memory_id,
            "authority": int(result.authority),
            "authority_label": result.authority.name.lower(),
            "sensitivity": int(result.sensitivity),
            "sensitivity_label": result.sensitivity.name.lower(),
            "safe": result.safe,
            "dedup_hit": result.dedup_hit,
        }

    # ── context ──────────────────────────────────────────────────────────

    @router.post("/company-brain/context")
    def context_pack(request: Request, body: _ContextRequest) -> dict[str, Any]:
        require_auth(request, auth_token)
        adapter = _adapter(body.workspace_id)
        pack = adapter.build_context_pack(body.intent, top_k=body.top_k)
        if hasattr(pack, "model_dump"):
            return {
                "workspace_id": body.workspace_id,
                "intent": body.intent,
                "pack": pack.model_dump(mode="json"),
            }
        return {"workspace_id": body.workspace_id, "intent": body.intent, "pack": pack}

    # ── decisions ────────────────────────────────────────────────────────

    @router.post("/company-brain/decisions")
    def record_decision(request: Request, body: _DecisionRequest) -> dict[str, Any]:
        require_auth(request, auth_token)
        adapter = _adapter(body.workspace_id)
        try:
            record = adapter.record_decision(
                decision_key=body.decision_key,
                title=body.title,
                rationale=body.rationale,
                alternatives=body.alternatives,
                impacted_entities=body.impacted_entities,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {"workspace_id": body.workspace_id, "decision": record}

    @router.get("/company-brain/decisions")
    def list_decisions(request: Request, workspace_id: str, limit: int = 50) -> dict[str, Any]:
        require_auth(request, auth_token)
        adapter = _adapter(workspace_id)
        return {
            "workspace_id": workspace_id,
            "decisions": adapter.list_decisions(limit=limit),
        }

    return router
