"""Superpowers bridge status routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from brain.superpowers.harness_router import probe_extended, probe_harnesses
from brain.superpowers.sessions import SessionStore

from ..auth import require_auth
from ..services import ServeServices


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter()

    @router.get("/superpowers/status")
    def status(request: Request, extended: bool = True) -> dict[str, Any]:
        require_auth(request, auth_token)
        _ = services
        harnesses = probe_extended(include_probe_only=True) if extended else probe_harnesses()
        sessions = SessionStore().list()
        return {
            "harnesses": [h.to_dict() for h in harnesses],
            "sessions": [
                {
                    "bridge": row.bridge,
                    "name": row.name,
                    "session_id": row.session_id,
                    "work_dir": row.work_dir,
                    "created_at": row.created_at,
                    "last_used_at": row.last_used_at,
                    "metadata": row.metadata,
                }
                for row in sessions
            ],
            "commands": [
                "sb harness list --extended",
                'sb harness run "explain the current workspace"',
                "sb harness review brain/",
                "sb claude check",
                'sb claude run "summarize active open loops"',
                "sb codex check",
                'sb codex run "review the current workspace" --approval-mode suggest',
                "sb superpowers sessions list --json",
                "sb workspace-context status",
            ],
        }

    return router
