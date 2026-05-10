"""Auth/header resolution for MCP servers."""

from __future__ import annotations

import os

from .models import RegisteredMCPServer


def resolve_server_headers(server: RegisteredMCPServer) -> dict[str, str]:
    headers = dict(server.headers)
    token = os.environ.get(server.auth_token_env, "").strip() if server.auth_token_env else ""
    if token and not any(key.lower() == "authorization" for key in headers):
        headers["Authorization"] = f"Bearer {token}"
    return headers


def auth_readiness(server: RegisteredMCPServer) -> tuple[bool, str]:
    if server.auth_mode in {"none", ""}:
        return True, "no_auth_required"
    if server.auth_token_env:
        if os.environ.get(server.auth_token_env, "").strip():
            return True, f"env:{server.auth_token_env}"
        return False, f"missing_env:{server.auth_token_env}"
    if server.secret_refs:
        return True, "secret_refs_configured"
    return server.auth_mode == "custom", f"auth_mode:{server.auth_mode}"
