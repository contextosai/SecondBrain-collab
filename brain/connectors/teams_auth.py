"""Microsoft identity helpers for Teams Graph authentication."""

from __future__ import annotations

import json
import os
import time
from typing import Any, Callable
from urllib import parse as urlparse

from brain.runtime.auth_http import AuthProfile, http_request

LOGIN_BASE_URL = "https://login.microsoftonline.com"
DEFAULT_DEVICE_TENANT = "organizations"
DEFAULT_CLIENT_ID_ENV = "TEAMS_GRAPH_CLIENT_ID"
DEFAULT_DEVICE_SCOPES = [
    "User.Read",
    "User.ReadBasic.All",
    "Team.ReadBasic.All",
    "ChannelMessage.Read.All",
    "ChannelMessage.Send",
    "Chat.ReadBasic",
    "Chat.ReadWrite",
    "Tasks.ReadWrite",
    "offline_access",
    "openid",
    "profile",
]

RequestFn = Callable[..., dict[str, Any]]


def refresh_token_env(token_env: str) -> str:
    return f"{str(token_env or '').strip() or 'TEAMS_GRAPH_TOKEN'}_REFRESH_TOKEN"


def resolve_client_id(*, client_id: str = "", client_id_env: str = DEFAULT_CLIENT_ID_ENV) -> str:
    direct = str(client_id or "").strip()
    if direct:
        return direct
    return os.environ.get(str(client_id_env or DEFAULT_CLIENT_ID_ENV), "").strip()


def normalize_tenant(value: str = "") -> str:
    tenant = str(value or DEFAULT_DEVICE_TENANT).strip().strip("/")
    return tenant or DEFAULT_DEVICE_TENANT


def normalize_scopes(scopes: list[str] | tuple[str, ...] | str | None = None) -> list[str]:
    if isinstance(scopes, str):
        raw = scopes.replace(",", " ").split()
    else:
        raw = [str(item).strip() for item in scopes or DEFAULT_DEVICE_SCOPES]
    seen: set[str] = set()
    normalized: list[str] = []
    for scope in raw:
        if not scope or scope in seen:
            continue
        seen.add(scope)
        normalized.append(scope)
    return normalized or list(DEFAULT_DEVICE_SCOPES)


def request_device_code(
    *,
    client_id: str,
    tenant: str = DEFAULT_DEVICE_TENANT,
    scopes: list[str] | tuple[str, ...] | str | None = None,
    request_fn: RequestFn | None = None,
) -> dict[str, Any]:
    if not client_id:
        raise ValueError("Teams device login requires a Microsoft Entra application client ID.")
    return _form_request(
        f"/{normalize_tenant(tenant)}/oauth2/v2.0/devicecode",
        {
            "client_id": client_id,
            "scope": " ".join(normalize_scopes(scopes)),
        },
        request_fn=request_fn,
    )


def poll_device_code_token(
    *,
    client_id: str,
    device_code: str,
    tenant: str = DEFAULT_DEVICE_TENANT,
    interval_s: int = 5,
    expires_in_s: int = 900,
    request_fn: RequestFn | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    deadline = time.monotonic() + max(1, int(expires_in_s))
    interval = max(1, int(interval_s or 5))
    while time.monotonic() < deadline:
        payload = _form_request(
            f"/{normalize_tenant(tenant)}/oauth2/v2.0/token",
            {
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                "client_id": client_id,
                "device_code": device_code,
            },
            request_fn=request_fn,
        )
        parsed = _payload_json(payload)
        if payload.get("status_code") == 200 and parsed.get("access_token"):
            return parsed
        error = str(parsed.get("error") or "").strip()
        if error == "authorization_pending":
            sleep_fn(interval)
            continue
        if error == "slow_down":
            interval += 5
            sleep_fn(interval)
            continue
        if error:
            raise RuntimeError(str(parsed.get("error_description") or error))
        raise RuntimeError(
            str(payload.get("error") or payload.get("body") or "Device login failed.")
        )
    raise TimeoutError("Teams device login expired before authentication completed.")


def refresh_access_token(
    *,
    client_id: str,
    refresh_token: str,
    tenant: str = DEFAULT_DEVICE_TENANT,
    scopes: list[str] | tuple[str, ...] | str | None = None,
    request_fn: RequestFn | None = None,
) -> dict[str, Any]:
    if not client_id or not refresh_token:
        return {}
    payload = _form_request(
        f"/{normalize_tenant(tenant)}/oauth2/v2.0/token",
        {
            "grant_type": "refresh_token",
            "client_id": client_id,
            "refresh_token": refresh_token,
            "scope": " ".join(normalize_scopes(scopes)),
        },
        request_fn=request_fn,
    )
    parsed = _payload_json(payload)
    if payload.get("status_code") == 200 and parsed.get("access_token"):
        return parsed
    return {}


def store_token_response(token_env: str, payload: dict[str, Any]) -> dict[str, Any]:
    access_token = str(payload.get("access_token") or "").strip()
    refresh_token = str(payload.get("refresh_token") or "").strip()
    if not access_token:
        raise ValueError("Microsoft identity token response did not include an access token.")
    from brain.secrets import set_secret

    set_secret(token_env, access_token)
    if refresh_token:
        set_secret(refresh_token_env(token_env), refresh_token)
    return {
        "stored": True,
        "token_env": token_env,
        "refresh_token_env": refresh_token_env(token_env) if refresh_token else "",
        "scope": str(payload.get("scope") or ""),
        "expires_in": int(payload.get("expires_in") or 0),
    }


def _form_request(
    path: str,
    form: dict[str, str],
    *,
    request_fn: RequestFn | None = None,
) -> dict[str, Any]:
    fn = request_fn or http_request
    return fn(
        profile=AuthProfile(name="microsoft-login", base_url=LOGIN_BASE_URL),
        path_or_url=path,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        body=urlparse.urlencode(form),
        timeout_s=30,
    )


def _payload_json(payload: dict[str, Any]) -> dict[str, Any]:
    parsed = payload.get("json")
    if isinstance(parsed, dict):
        return parsed
    body = str(payload.get("body") or "")
    if not body:
        return {}
    try:
        decoded = json.loads(body)
    except json.JSONDecodeError:
        return {}
    return decoded if isinstance(decoded, dict) else {}
