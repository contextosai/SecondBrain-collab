"""Token resolution and diagnostics for Microsoft Teams Graph auth."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from typing import Any

from .teams_auth import (
    DEFAULT_CLIENT_ID_ENV,
    DEFAULT_DEVICE_SCOPES,
    DEFAULT_DEVICE_TENANT,
    refresh_access_token,
    refresh_token_env,
    resolve_client_id,
)

DEFAULT_GRAPH_BASE_URL = "https://graph.microsoft.com/v1.0"
DEFAULT_TOKEN_ENV = "TEAMS_GRAPH_TOKEN"
DEFAULT_AUTH_PROVIDER = "auto"
DEFAULT_AZURE_CLI_TIMEOUT_S = 15


@dataclass(frozen=True)
class TeamsTokenResolution:
    token: str
    source: str
    detail: str = ""
    # Lifetime in seconds as reported by the IdP (``expires_in``); 0 when
    # unknown or not applicable. Lets caching layers pick a sensible TTL
    # instead of guessing.
    expires_in_s: int = 0


def resolve_teams_token(
    *,
    token_env: str = DEFAULT_TOKEN_ENV,
    auth_provider: str = DEFAULT_AUTH_PROVIDER,
    azure_cli_timeout_s: int = DEFAULT_AZURE_CLI_TIMEOUT_S,
    oauth_client_id: str = "",
    oauth_client_id_env: str = DEFAULT_CLIENT_ID_ENV,
    oauth_tenant: str = DEFAULT_DEVICE_TENANT,
    oauth_scopes: list[str] | None = None,
    client_secret: str = "",
) -> TeamsTokenResolution:
    provider = normalize_auth_provider(auth_provider)
    token_env = token_env or DEFAULT_TOKEN_ENV

    if provider in {"auto", "keychain"}:
        value = os.environ.get(token_env, "").strip()
        if value:
            return TeamsTokenResolution(token=value, source="env")
        try:
            from brain.secrets import get_secret
        except Exception:
            secret_value = ""
        else:
            secret_value = (get_secret(token_env) or "").strip()
        if secret_value:
            return TeamsTokenResolution(token=secret_value, source="keychain")

    # App-only (client-credentials): tried when a client secret is configured.
    if provider in {"auto", "client_secret"} and client_secret:
        client_id = resolve_client_id(client_id=oauth_client_id, client_id_env=oauth_client_id_env)
        cc = fetch_client_credentials_token(
            client_id=client_id, client_secret=client_secret, tenant=oauth_tenant
        )
        if cc.token:
            return cc

    if provider in {"auto", "device_code"}:
        refreshed = _refresh_device_code_token(
            token_env=token_env,
            oauth_client_id=oauth_client_id,
            oauth_client_id_env=oauth_client_id_env,
            oauth_tenant=oauth_tenant,
            oauth_scopes=oauth_scopes,
        )
        if refreshed.token:
            return refreshed

    if provider in {"auto", "azure_cli"}:
        return fetch_azure_cli_graph_token(timeout_s=azure_cli_timeout_s)

    return TeamsTokenResolution(token="", source="missing")


def fetch_azure_cli_graph_token(
    *,
    timeout_s: int = DEFAULT_AZURE_CLI_TIMEOUT_S,
) -> TeamsTokenResolution:
    if shutil.which("az") is None:
        return TeamsTokenResolution(token="", source="missing", detail="az CLI not found")
    try:
        completed = subprocess.run(
            [
                "az",
                "account",
                "get-access-token",
                "--resource",
                "https://graph.microsoft.com/",
                "--output",
                "json",
            ],
            capture_output=True,
            text=True,
            timeout=max(1, int(timeout_s)),
            check=False,
        )
    except Exception as exc:
        return TeamsTokenResolution(token="", source="missing", detail=str(exc))
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        return TeamsTokenResolution(token="", source="missing", detail=detail)
    try:
        payload = json.loads(completed.stdout or "{}")
    except json.JSONDecodeError as exc:
        return TeamsTokenResolution(token="", source="missing", detail=str(exc))
    token = str(payload.get("accessToken") or "").strip()
    if not token:
        return TeamsTokenResolution(token="", source="missing", detail="az returned no accessToken")
    return TeamsTokenResolution(token=token, source="azure_cli")


def teams_status_snapshot(settings: Any | None = None) -> dict[str, Any]:
    connector_settings = getattr(getattr(settings, "connectors", None), "teams", None)
    details = _settings_details(connector_settings)
    resolved = resolve_teams_token(**details["resolve_args"])
    auth_configured = bool(resolved.token)
    return {
        "name": "teams",
        "enabled": details["enabled"],
        "auth_provider": details["auth_provider"],
        "token_env": details["token_env"],
        "base_url": details["base_url"],
        "oauth_client_id_configured": details["client_id_configured"],
        "oauth_client_id_env": details["oauth_client_id_env"],
        "oauth_tenant": details["oauth_tenant"],
        "auth_configured": auth_configured,
        "token_source": resolved.source,
        "mode": "graph",
        "ok": auth_configured,
        "detail": (
            f"token configured via {resolved.source}"
            if auth_configured
            else _missing_token_detail(details["token_env"], resolved.detail)
        ),
    }


def teams_auth_diagnostics(settings: Any | None = None) -> dict[str, Any]:
    connector_settings = getattr(getattr(settings, "connectors", None), "teams", None)
    details = _settings_details(connector_settings)
    resolved = resolve_teams_token(**details["resolve_args"])
    az_path = shutil.which("az")
    actions: list[str] = []
    auth_provider = details["auth_provider"]
    if not resolved.token:
        if auth_provider in {"auto", "azure_cli"} and not az_path:
            actions.append("Install Azure CLI.")
        if auth_provider in {"auto", "azure_cli"}:
            actions.append("Run `az login` with a work or school account.")
        if auth_provider in {"auto", "keychain"}:
            actions.append("Run `sb teams auth` or set the configured token environment variable.")
        if auth_provider in {"auto", "device_code"}:
            if details["client_id_configured"]:
                actions.append("Run `sb teams device-login` to cache Microsoft Graph tokens.")
            else:
                actions.append(
                    f"Set {details['oauth_client_id_env']} or "
                    "connectors.teams.oauth_client_id for device login."
                )
    return {
        "configured": bool(resolved.token),
        "auth_provider": auth_provider,
        "token_env": details["token_env"],
        "token_source": resolved.source,
        "refresh_token_env": refresh_token_env(details["token_env"]),
        "device_client_id_configured": details["client_id_configured"],
        "device_client_id_env": details["oauth_client_id_env"],
        "device_tenant": details["oauth_tenant"],
        "azure_cli_found": bool(az_path),
        "azure_cli_path": az_path or "",
        "detail": resolved.detail,
        "suggested_actions": actions,
    }


async def wait_for_token(
    request_id: str,
    *,
    timeout: float | None = None,
) -> dict[str, Any] | None:
    """Async wait on an OAuth flow registered with :class:`OAuthFlowManager`.

    Returns the token dict (the full IdP payload) on AUTHORIZED, ``None``
    on EXPIRED/DENIED/timeout. Raises :class:`KeyError` only for an
    unknown ``request_id``. Thin pass-through to
    :meth:`OAuthFlowManager.wait_for_token` so callers in the Teams /
    Microsoft 365 stack don't have to reach across modules to get the
    async OAuth wakeup behaviour.
    """

    from brain.connectors.oauth_flow import get_default_oauth_flow_manager

    return await get_default_oauth_flow_manager().wait_for_token(request_id, timeout=timeout)


def normalize_auth_provider(value: Any) -> str:
    provider = str(value or DEFAULT_AUTH_PROVIDER).strip().lower().replace("-", "_")
    if provider not in {"auto", "keychain", "azure_cli", "device_code", "client_secret"}:
        return DEFAULT_AUTH_PROVIDER
    return provider


def fetch_client_credentials_token(
    *,
    client_id: str,
    client_secret: str,
    tenant: str,
    timeout_s: int = 30,
) -> TeamsTokenResolution:
    """Mint an app-only Graph token via the client-credentials grant.

    Used for app registrations with admin-consented *application* permissions
    (e.g. ``Mail.Read``/``Calendars.Read``). Such tokens have no signed-in user,
    so callers must address mailboxes as ``/users/{upn}`` rather than ``/me``.
    """
    if not (client_id and client_secret and tenant):
        return TeamsTokenResolution(
            token="", source="missing", detail="client credentials incomplete"
        )
    import urllib.error
    import urllib.parse
    import urllib.request

    data = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "grant_type": "client_credentials",
            "scope": "https://graph.microsoft.com/.default",
        }
    ).encode()
    url = f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"
    try:
        with urllib.request.urlopen(
            urllib.request.Request(url, data=data), timeout=max(1, int(timeout_s))
        ) as resp:
            payload = json.load(resp)
    except urllib.error.HTTPError as exc:
        return TeamsTokenResolution(
            token="", source="missing", detail=f"client_credentials {exc.code}"
        )
    except Exception as exc:  # noqa: BLE001 - network/parse failures degrade to missing
        return TeamsTokenResolution(token="", source="missing", detail=str(exc))
    token = str(payload.get("access_token") or "").strip()
    if not token:
        return TeamsTokenResolution(token="", source="missing", detail="no access_token")
    try:
        expires_in = int(payload.get("expires_in") or 0)
    except (TypeError, ValueError):
        expires_in = 0
    return TeamsTokenResolution(token=token, source="client_secret", expires_in_s=expires_in)


def _settings_details(connector_settings: Any | None) -> dict[str, Any]:
    token_env = getattr(connector_settings, "token_env", DEFAULT_TOKEN_ENV)
    auth_provider = normalize_auth_provider(
        getattr(connector_settings, "auth_provider", DEFAULT_AUTH_PROVIDER)
    )
    oauth_client_id = getattr(connector_settings, "oauth_client_id", "")
    oauth_client_id_env = getattr(connector_settings, "oauth_client_id_env", DEFAULT_CLIENT_ID_ENV)
    client_id_configured = bool(
        resolve_client_id(client_id=oauth_client_id, client_id_env=oauth_client_id_env)
    )
    oauth_tenant = getattr(connector_settings, "oauth_tenant", DEFAULT_DEVICE_TENANT)
    oauth_scopes = getattr(connector_settings, "oauth_scopes", DEFAULT_DEVICE_SCOPES)
    return {
        "enabled": bool(getattr(connector_settings, "enabled", False)),
        "auth_provider": auth_provider,
        "token_env": token_env,
        "base_url": getattr(connector_settings, "base_url", DEFAULT_GRAPH_BASE_URL),
        "oauth_client_id_env": oauth_client_id_env,
        "oauth_tenant": oauth_tenant,
        "oauth_scopes": oauth_scopes,
        "client_id_configured": client_id_configured,
        "resolve_args": {
            "token_env": token_env,
            "auth_provider": auth_provider,
            "azure_cli_timeout_s": getattr(
                connector_settings,
                "azure_cli_timeout_s",
                DEFAULT_AZURE_CLI_TIMEOUT_S,
            ),
            "oauth_client_id": oauth_client_id,
            "oauth_client_id_env": oauth_client_id_env,
            "oauth_tenant": oauth_tenant,
            "oauth_scopes": oauth_scopes,
        },
    }


def _refresh_device_code_token(
    *,
    token_env: str,
    oauth_client_id: str = "",
    oauth_client_id_env: str = DEFAULT_CLIENT_ID_ENV,
    oauth_tenant: str = DEFAULT_DEVICE_TENANT,
    oauth_scopes: list[str] | None = None,
) -> TeamsTokenResolution:
    client_id = resolve_client_id(client_id=oauth_client_id, client_id_env=oauth_client_id_env)
    if not client_id:
        return TeamsTokenResolution(token="", source="missing", detail="device client ID not set")
    try:
        from brain.secrets import get_secret, set_secret
    except Exception as exc:
        return TeamsTokenResolution(token="", source="missing", detail=str(exc))
    refresh_token = (get_secret(refresh_token_env(token_env)) or "").strip()
    if not refresh_token:
        return TeamsTokenResolution(
            token="", source="missing", detail="device refresh token missing"
        )
    payload = refresh_access_token(
        client_id=client_id,
        refresh_token=refresh_token,
        tenant=oauth_tenant,
        scopes=oauth_scopes,
    )
    token = str(payload.get("access_token") or "").strip()
    if not token:
        return TeamsTokenResolution(token="", source="missing", detail="device refresh failed")
    try:
        set_secret(token_env, token)
        next_refresh = str(payload.get("refresh_token") or "").strip()
        if next_refresh:
            set_secret(refresh_token_env(token_env), next_refresh)
    except Exception:
        pass
    return TeamsTokenResolution(token=token, source="device_code")


def _missing_token_detail(token_env: str, detail: str = "") -> str:
    hint = f"{token_env} not set; run `az login`, `sb teams auth`, or `sb teams device-login`"
    return f"{hint} ({detail})" if detail else hint
