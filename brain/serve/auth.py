"""Auth token and request auth helpers for the local serve daemon."""

from __future__ import annotations

import secrets

from fastapi import HTTPException, Request

from .tokens import (
    AUTH_FILE_NAME,
    GENERATED_AUTH_TOKEN_BYTES,
    INVALID_PERSISTED_AUTH_TOKENS,
    ensure_local_auth_token,
    generate_auth_token,
    normalize_auth_token_value,
    persisted_auth_token_usable,
)

__all__ = [
    "AUTH_FILE_NAME",
    "GENERATED_AUTH_TOKEN_BYTES",
    "INVALID_PERSISTED_AUTH_TOKENS",
    "ensure_local_auth_token",
    "generate_auth_token",
    "normalize_auth_token_value",
    "persisted_auth_token_usable",
    "require_auth",
    "require_auth_or_automation_invoke",
    "request_actor_id",
    "unauthorized_http_exception",
]


def unauthorized_http_exception() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail="Unauthorized.",
    )


def _normalize_auth_token_value(value: str | None) -> str:
    return normalize_auth_token_value(value)


def _usable_persisted_auth_token(token: str) -> bool:
    return persisted_auth_token_usable(token)


def _extract_bearer_or_sb_token(request: Request) -> str:
    auth_header = str(request.headers.get("authorization", "")).strip()
    token = ""
    if auth_header.lower().startswith("bearer "):
        token = _normalize_auth_token_value(auth_header[7:])
    if not token:
        token = _normalize_auth_token_value(str(request.headers.get("x-sb-token", "")))
    return token


def require_auth(request: Request, auth_token: str | None) -> None:
    if not auth_token:
        return

    token = _extract_bearer_or_sb_token(request)
    if not secrets.compare_digest(token, auth_token):
        raise unauthorized_http_exception()


def request_actor_id(request: Request) -> str:
    """Return the local actor id used for workspace access checks."""
    for header in (
        "x-sb-person-id",
        "x-sb-actor-id",
        "x-sb-user-email",
        "x-sb-user",
    ):
        value = str(request.headers.get(header, "")).strip()
        if value:
            return value
    return "local_ui"


def require_auth_or_automation_invoke(
    request: Request,
    auth_token: str | None,
    invoke_token_sha256: str | None,
) -> None:
    """
    Allow either the global serve token (Bearer / x-sb-token) or a per-automation
    `X-SB-Automation-Invoke` header matching the stored SHA-256 digest.

    If neither global auth nor per-automation invoke is configured, the request
    is allowed (local open daemon). If only one side is configured, it must match.
    """
    from brain.automation_tokens import verify_automation_invoke_token

    bearer = _extract_bearer_or_sb_token(request)
    if auth_token and secrets.compare_digest(bearer, auth_token):
        return

    invoke_plain = str(request.headers.get("x-sb-automation-invoke", "")).strip()
    if (
        invoke_token_sha256
        and invoke_plain
        and verify_automation_invoke_token(invoke_plain, invoke_token_sha256)
    ):
        return

    if not auth_token and not invoke_token_sha256:
        return

    raise unauthorized_http_exception()
