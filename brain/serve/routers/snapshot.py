"""Snapshot route."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from brain.sdk import SecondBrain
from brain.sdk.errors import SBError

from ..auth import require_auth
from ..models import SnapshotRequest
from ..services import ServeServices


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter()

    @router.post("/snapshot")
    def get_snapshot(request: Request, req: SnapshotRequest) -> dict[str, Any]:
        require_auth(request, auth_token)
        try:
            sb = SecondBrain.local(
                vault_path=services.settings.paths.vault,
                db_path=services.settings.paths.db_path,
                chroma_dir=services.settings.paths.chroma_dir,
                antahkarana_db_path=services.settings.paths.antahkarana_db_path,
            )
            resolved_include: list[str] | str = req.include if req.include else req.preset
            snap = sb.snapshot(
                as_of=req.as_of,
                include=resolved_include,
                schema_version=req.schema_version,
            )
            return snap.model_dump(mode="json")
        except SBError as exc:
            raise HTTPException(status_code=500, detail="Internal server error") from exc

    return router
