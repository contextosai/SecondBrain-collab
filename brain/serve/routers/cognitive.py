"""SDK cognitive routes for Antahkarana health, processing, and traces."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from brain.sdk import CognitiveRunRequest, SecondBrain
from brain.sdk.errors import SBError

from ..auth import require_auth
from ..services import ServeServices


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter()

    def _client() -> SecondBrain:
        return SecondBrain.local(
            vault_path=services.settings.paths.vault,
            db_path=services.settings.paths.db_path,
            chroma_dir=services.settings.paths.chroma_dir,
            antahkarana_db_path=services.settings.paths.antahkarana_db_path,
        )

    @router.get("/sdk/cognitive/health")
    def cognitive_health(request: Request) -> dict[str, Any]:
        require_auth(request, auth_token)
        try:
            return _client().cognitive_health().model_dump(mode="json")
        except SBError as exc:
            raise HTTPException(status_code=500, detail="Cognitive health failed") from exc

    @router.get("/sdk/cognitive/snapshot")
    def cognitive_snapshot(
        request: Request,
        trace_limit: int = Query(5, ge=1, le=100),
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        try:
            return _client().cognitive_snapshot(trace_limit=trace_limit).model_dump(mode="json")
        except SBError as exc:
            raise HTTPException(status_code=500, detail="Cognitive snapshot failed") from exc

    @router.get("/sdk/cognitive/layers")
    def cognitive_layers(request: Request) -> dict[str, Any]:
        require_auth(request, auth_token)
        try:
            layers = _client().cognitive_layers()
            return {"layers": [layer.model_dump(mode="json") for layer in layers]}
        except SBError as exc:
            raise HTTPException(status_code=500, detail="Cognitive layers failed") from exc

    @router.get("/sdk/cognitive/layers/{layer_id}")
    def cognitive_layer_state(
        request: Request,
        layer_id: str,
        limit: int = Query(10, ge=1, le=100),
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        try:
            return _client().cognitive_layer_state(layer_id, limit=limit).model_dump(mode="json")
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except SBError as exc:
            raise HTTPException(status_code=500, detail="Cognitive layer state failed") from exc

    @router.get("/sdk/cognitive/state")
    def cognitive_stack_state(
        request: Request,
        limit: int = Query(10, ge=1, le=100),
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        try:
            return _client().cognitive_stack_state(limit=limit).model_dump(mode="json")
        except SBError as exc:
            raise HTTPException(status_code=500, detail="Cognitive stack state failed") from exc

    @router.get("/sdk/cognitive/goals")
    def cognitive_goals(
        request: Request,
        limit: int = Query(20, ge=1, le=100),
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        return _client().cognitive_goals(limit=limit)

    @router.get("/sdk/cognitive/karma")
    def cognitive_karma(
        request: Request,
        limit: int = Query(20, ge=1, le=100),
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        return _client().cognitive_karma(limit=limit)

    @router.get("/sdk/cognitive/chitta")
    def cognitive_chitta(
        request: Request,
        limit: int = Query(20, ge=1, le=100),
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        return _client().cognitive_chitta(limit=limit)

    @router.get("/sdk/cognitive/identity")
    def cognitive_identity(
        request: Request,
        limit: int = Query(20, ge=1, le=100),
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        return _client().cognitive_identity(limit=limit)

    @router.get("/sdk/cognitive/functional-state")
    def cognitive_functional_state(
        request: Request,
        limit: int = Query(20, ge=1, le=100),
    ) -> dict[str, Any]:
        require_auth(request, auth_token)
        return _client().cognitive_functional_state(limit=limit)

    @router.post("/sdk/cognitive/process")
    def cognitive_process(request: Request, req: CognitiveRunRequest) -> dict[str, Any]:
        require_auth(request, auth_token)
        try:
            return _client().cognitive().process(req).model_dump(mode="json")
        except SBError as exc:
            raise HTTPException(status_code=500, detail="Cognitive processing failed") from exc

    @router.get("/sdk/cognitive/traces/{trace_id}")
    def cognitive_trace(request: Request, trace_id: str) -> dict[str, Any]:
        require_auth(request, auth_token)
        try:
            return _client().cognitive_trace(trace_id).model_dump(mode="json")
        except SBError as exc:
            raise HTTPException(status_code=500, detail="Cognitive trace failed") from exc

    return router
