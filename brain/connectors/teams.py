"""Microsoft Teams connector backed by Microsoft Graph."""

from __future__ import annotations

from typing import Any, Callable

from brain.connectors.teams_helpers import (
    bounded_limit,
    extract_etag,
    filter_graph_collection,
    message_body,
    odata_string,
    planner_task_body,
    planner_task_details_update_body,
    planner_task_update_body,
    quote_id,
    user_filter,
    with_auth_header,
)
from brain.runtime.auth_http import AuthProfile, http_request

from .teams_auth import (
    DEFAULT_CLIENT_ID_ENV,
    DEFAULT_DEVICE_SCOPES,
    DEFAULT_DEVICE_TENANT,
    normalize_scopes,
)
from .teams_tokens import (
    DEFAULT_AUTH_PROVIDER,
    DEFAULT_AZURE_CLI_TIMEOUT_S,
    DEFAULT_GRAPH_BASE_URL,
    DEFAULT_TOKEN_ENV,
    TeamsTokenResolution,
    fetch_azure_cli_graph_token,
    normalize_auth_provider,
    resolve_teams_token,
    teams_auth_diagnostics,
    teams_status_snapshot,
)

RequestFn = Callable[..., dict[str, Any]]

__all__ = [
    "DEFAULT_AUTH_PROVIDER",
    "DEFAULT_AZURE_CLI_TIMEOUT_S",
    "DEFAULT_GRAPH_BASE_URL",
    "DEFAULT_TOKEN_ENV",
    "TeamsAuthError",
    "TeamsConnector",
    "TeamsTokenResolution",
    "fetch_azure_cli_graph_token",
    "resolve_teams_token",
    "teams_auth_diagnostics",
    "teams_status_snapshot",
]


class TeamsAuthError(RuntimeError):
    """Raised when Teams credentials are not configured."""


class TeamsConnector:
    """Small Microsoft Graph client for Teams read/send operations."""

    def __init__(
        self,
        *,
        token_env: str = DEFAULT_TOKEN_ENV,
        base_url: str = DEFAULT_GRAPH_BASE_URL,
        auth_provider: str = DEFAULT_AUTH_PROVIDER,
        azure_cli_timeout_s: int = DEFAULT_AZURE_CLI_TIMEOUT_S,
        oauth_client_id: str = "",
        oauth_client_id_env: str = DEFAULT_CLIENT_ID_ENV,
        oauth_tenant: str = DEFAULT_DEVICE_TENANT,
        oauth_scopes: list[str] | None = None,
        request_fn: RequestFn | None = None,
    ) -> None:
        self.token_env = token_env or DEFAULT_TOKEN_ENV
        self.base_url = (base_url or DEFAULT_GRAPH_BASE_URL).rstrip("/")
        self.auth_provider = normalize_auth_provider(auth_provider)
        self.azure_cli_timeout_s = max(1, int(azure_cli_timeout_s or DEFAULT_AZURE_CLI_TIMEOUT_S))
        self.oauth_client_id = str(oauth_client_id or "").strip()
        self.oauth_client_id_env = str(oauth_client_id_env or DEFAULT_CLIENT_ID_ENV).strip()
        self.oauth_tenant = str(oauth_tenant or DEFAULT_DEVICE_TENANT).strip()
        self.oauth_scopes = normalize_scopes(oauth_scopes or DEFAULT_DEVICE_SCOPES)
        self._request_fn = request_fn or http_request

    @classmethod
    def from_settings(cls, settings: Any) -> "TeamsConnector":
        return cls(
            token_env=getattr(settings, "token_env", DEFAULT_TOKEN_ENV),
            base_url=getattr(settings, "base_url", DEFAULT_GRAPH_BASE_URL),
            auth_provider=getattr(settings, "auth_provider", DEFAULT_AUTH_PROVIDER),
            azure_cli_timeout_s=getattr(
                settings,
                "azure_cli_timeout_s",
                DEFAULT_AZURE_CLI_TIMEOUT_S,
            ),
            oauth_client_id=getattr(settings, "oauth_client_id", ""),
            oauth_client_id_env=getattr(settings, "oauth_client_id_env", DEFAULT_CLIENT_ID_ENV),
            oauth_tenant=getattr(settings, "oauth_tenant", DEFAULT_DEVICE_TENANT),
            oauth_scopes=getattr(settings, "oauth_scopes", DEFAULT_DEVICE_SCOPES),
        )

    @classmethod
    def from_env(cls) -> "TeamsConnector":
        return cls()

    def is_configured(self) -> bool:
        return bool(self._resolve_token().token)

    def get_profile(self) -> dict[str, Any]:
        return self._request("/me")

    def list_chats(
        self,
        *,
        limit: int = 20,
        all_pages: bool = False,
        max_pages: int = 5,
    ) -> dict[str, Any]:
        return self._request_maybe_all_pages(
            "/me/chats",
            query={"$top": bounded_limit(limit)},
            all_pages=all_pages,
            max_pages=max_pages,
        )

    def list_chat_messages(
        self,
        chat_id: str,
        *,
        limit: int = 20,
        all_pages: bool = False,
        max_pages: int = 5,
    ) -> dict[str, Any]:
        chat = quote_id(chat_id)
        return self._request_maybe_all_pages(
            f"/chats/{chat}/messages",
            query={"$top": bounded_limit(limit)},
            all_pages=all_pages,
            max_pages=max_pages,
        )

    def get_chat_message(self, chat_id: str, message_id: str) -> dict[str, Any]:
        chat = quote_id(chat_id)
        message = quote_id(message_id)
        return self._request(f"/chats/{chat}/messages/{message}")

    def send_chat_message(
        self,
        chat_id: str,
        text: str,
        *,
        content_type: str = "text",
        mentions: list[dict[str, str]] | None = None,
        attachments: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        chat = quote_id(chat_id)
        return self._request(
            f"/chats/{chat}/messages",
            method="POST",
            json_body=message_body(
                text,
                content_type=content_type,
                mentions=mentions,
                attachments=attachments,
            ),
        )

    def list_joined_teams(
        self,
        *,
        limit: int = 20,
        all_pages: bool = False,
        max_pages: int = 5,
    ) -> dict[str, Any]:
        return self._request_maybe_all_pages(
            "/me/joinedTeams",
            query={"$top": bounded_limit(limit)},
            all_pages=all_pages,
            max_pages=max_pages,
        )

    def list_channels(
        self,
        team_id: str,
        *,
        limit: int = 50,
        all_pages: bool = False,
        max_pages: int = 5,
    ) -> dict[str, Any]:
        team = quote_id(team_id)
        return self._request_maybe_all_pages(
            f"/teams/{team}/channels",
            query={"$top": bounded_limit(limit, 50)},
            all_pages=all_pages,
            max_pages=max_pages,
        )

    def list_channel_messages(
        self,
        team_id: str,
        channel_id: str,
        *,
        limit: int = 20,
        all_pages: bool = False,
        max_pages: int = 5,
    ) -> dict[str, Any]:
        team = quote_id(team_id)
        channel = quote_id(channel_id)
        return self._request_maybe_all_pages(
            f"/teams/{team}/channels/{channel}/messages",
            query={"$top": bounded_limit(limit)},
            all_pages=all_pages,
            max_pages=max_pages,
        )

    def get_channel_message(
        self,
        team_id: str,
        channel_id: str,
        message_id: str,
    ) -> dict[str, Any]:
        team = quote_id(team_id)
        channel = quote_id(channel_id)
        message = quote_id(message_id)
        return self._request(f"/teams/{team}/channels/{channel}/messages/{message}")

    def list_channel_message_replies(
        self,
        team_id: str,
        channel_id: str,
        message_id: str,
        *,
        limit: int = 20,
        all_pages: bool = False,
        max_pages: int = 5,
    ) -> dict[str, Any]:
        team = quote_id(team_id)
        channel = quote_id(channel_id)
        message = quote_id(message_id)
        return self._request_maybe_all_pages(
            f"/teams/{team}/channels/{channel}/messages/{message}/replies",
            query={"$top": bounded_limit(limit, maximum=50)},
            all_pages=all_pages,
            max_pages=max_pages,
        )

    def send_channel_message(
        self,
        team_id: str,
        channel_id: str,
        text: str,
        *,
        content_type: str = "text",
        mentions: list[dict[str, str]] | None = None,
        attachments: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        team = quote_id(team_id)
        channel = quote_id(channel_id)
        return self._request(
            f"/teams/{team}/channels/{channel}/messages",
            method="POST",
            json_body=message_body(
                text,
                content_type=content_type,
                mentions=mentions,
                attachments=attachments,
            ),
        )

    def reply_to_channel_message(
        self,
        team_id: str,
        channel_id: str,
        message_id: str,
        text: str,
        *,
        content_type: str = "text",
        mentions: list[dict[str, str]] | None = None,
        attachments: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        team = quote_id(team_id)
        channel = quote_id(channel_id)
        message = quote_id(message_id)
        return self._request(
            f"/teams/{team}/channels/{channel}/messages/{message}/replies",
            method="POST",
            json_body=message_body(
                text,
                content_type=content_type,
                mentions=mentions,
                attachments=attachments,
            ),
        )

    def list_planner_plans(self, group_id: str) -> dict[str, Any]:
        group = quote_id(group_id)
        return self._request(f"/groups/{group}/planner/plans")

    def list_planner_buckets(self, plan_id: str) -> dict[str, Any]:
        return self._request(
            "/planner/buckets",
            query={"$filter": f"planId eq {odata_string(plan_id)}"},
        )

    def list_planner_tasks(
        self,
        plan_id: str,
        *,
        all_pages: bool = False,
        max_pages: int = 5,
    ) -> dict[str, Any]:
        plan = quote_id(plan_id)
        return self._request_maybe_all_pages(
            f"/planner/plans/{plan}/tasks",
            all_pages=all_pages,
            max_pages=max_pages,
        )

    def get_planner_task(self, task_id: str) -> dict[str, Any]:
        task = quote_id(task_id)
        return self._request(f"/planner/tasks/{task}")

    def get_planner_task_details(self, task_id: str) -> dict[str, Any]:
        task = quote_id(task_id)
        return self._request(f"/planner/tasks/{task}/details")

    def create_planner_task(
        self,
        plan_id: str,
        bucket_id: str,
        title: str,
        *,
        due_date_time: str = "",
        start_date_time: str = "",
        assignee_user_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        return self._request(
            "/planner/tasks",
            method="POST",
            json_body=planner_task_body(
                plan_id=plan_id,
                bucket_id=bucket_id,
                title=title,
                due_date_time=due_date_time,
                start_date_time=start_date_time,
                assignee_user_ids=assignee_user_ids,
            ),
        )

    def update_planner_task(
        self,
        task_id: str,
        *,
        etag: str = "",
        title: str | None = None,
        bucket_id: str | None = None,
        due_date_time: str | None = None,
        start_date_time: str | None = None,
        percent_complete: int | None = None,
        priority: int | None = None,
        assignee_user_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        task = quote_id(task_id)
        resolved_etag = self._resolve_planner_task_etag(task_id, etag)
        return self._request(
            f"/planner/tasks/{task}",
            method="PATCH",
            headers={"If-Match": resolved_etag, "Prefer": "return=representation"},
            json_body=planner_task_update_body(
                title=title,
                bucket_id=bucket_id,
                due_date_time=due_date_time,
                start_date_time=start_date_time,
                percent_complete=percent_complete,
                priority=priority,
                assignee_user_ids=assignee_user_ids,
            ),
        )

    def delete_planner_task(self, task_id: str, *, etag: str = "") -> dict[str, Any]:
        task = quote_id(task_id)
        resolved_etag = self._resolve_planner_task_etag(task_id, etag)
        return self._request(
            f"/planner/tasks/{task}",
            method="DELETE",
            headers={"If-Match": resolved_etag},
        )

    def update_planner_task_details(
        self,
        task_id: str,
        *,
        etag: str = "",
        description: str | None = None,
        preview_type: str | None = None,
        checklist_items: list[str] | None = None,
        checklist: dict[str, Any] | None = None,
        references: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        task = quote_id(task_id)
        resolved_etag = self._resolve_planner_task_details_etag(task_id, etag)
        return self._request(
            f"/planner/tasks/{task}/details",
            method="PATCH",
            headers={"If-Match": resolved_etag, "Prefer": "return=representation"},
            json_body=planner_task_details_update_body(
                description=description,
                preview_type=preview_type,
                checklist_items=checklist_items,
                checklist=checklist,
                references=references,
            ),
        )

    def resolve_users(self, query: str, *, limit: int = 10) -> dict[str, Any]:
        needle = str(query or "").strip()
        if not needle:
            raise ValueError("User query must not be empty.")
        return self._request(
            "/users",
            query={
                "$top": bounded_limit(limit, default=10, maximum=50),
                "$select": "id,displayName,mail,userPrincipalName",
                "$filter": user_filter(needle),
            },
        )

    def resolve_joined_teams(self, query: str, *, limit: int = 100) -> dict[str, Any]:
        return filter_graph_collection(
            self.list_joined_teams(limit=limit),
            query=query,
            keys=("displayName", "description", "id"),
        )

    def resolve_channels(
        self,
        team_id: str,
        query: str,
        *,
        limit: int = 100,
    ) -> dict[str, Any]:
        return filter_graph_collection(
            self.list_channels(team_id, limit=limit),
            query=query,
            keys=("displayName", "description", "id"),
        )

    def resolve_chats(self, query: str, *, limit: int = 100) -> dict[str, Any]:
        return filter_graph_collection(
            self.list_chats(limit=limit),
            query=query,
            keys=("topic", "id", "chatType"),
        )

    def _resolve_planner_task_etag(self, task_id: str, etag: str = "") -> str:
        cleaned = str(etag or "").strip()
        if cleaned:
            return cleaned
        payload = self.get_planner_task(task_id)
        if payload.get("error"):
            raise RuntimeError(str(payload.get("error")))
        resolved = extract_etag(payload)
        if not resolved:
            raise ValueError("Planner task ETag missing; pass --etag explicitly.")
        return resolved

    def _resolve_planner_task_details_etag(self, task_id: str, etag: str = "") -> str:
        cleaned = str(etag or "").strip()
        if cleaned:
            return cleaned
        payload = self.get_planner_task_details(task_id)
        if payload.get("error"):
            raise RuntimeError(str(payload.get("error")))
        resolved = extract_etag(payload)
        if not resolved:
            raise ValueError("Planner task details ETag missing; pass --etag explicitly.")
        return resolved

    def _request_maybe_all_pages(
        self,
        path: str,
        *,
        query: dict[str, Any] | None = None,
        all_pages: bool = False,
        max_pages: int = 5,
    ) -> dict[str, Any]:
        payload = self._request(path, query=query)
        if not all_pages:
            return payload
        return self._collect_pages(payload, max_pages=max_pages)

    def _collect_pages(self, payload: dict[str, Any], *, max_pages: int = 5) -> dict[str, Any]:
        parsed = payload.get("json")
        if not isinstance(parsed, dict):
            return payload
        values = parsed.get("value")
        if not isinstance(values, list):
            return payload
        page_count = 1
        next_link = str(parsed.get("@odata.nextLink") or "").strip()
        merged = list(values)
        while next_link and page_count < max(1, int(max_pages or 1)):
            page = self._request(next_link)
            page_json = page.get("json")
            if not isinstance(page_json, dict):
                break
            page_values = page_json.get("value")
            if not isinstance(page_values, list):
                break
            merged.extend(page_values)
            next_link = str(page_json.get("@odata.nextLink") or "").strip()
            page_count += 1
        return {
            **payload,
            "json": {
                **parsed,
                "value": merged,
                "page_count": page_count,
                "next_link": next_link,
            },
        }

    def _request(
        self,
        path: str,
        *,
        method: str = "GET",
        query: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        resolved = self._resolve_token()
        if not resolved.token:
            raise TeamsAuthError(
                f"Teams Graph token is missing. Run `az login`, run `sb teams auth`, "
                f"or set {self.token_env}."
            )
        profile = AuthProfile(
            name="teams",
            base_url=self.base_url,
            token_env=self.token_env,
            auth_scheme="bearer",
            provider="teams",
        )
        return self._request_fn(
            profile=profile,
            path_or_url=path,
            method=method,
            query=query,
            headers=with_auth_header(headers, resolved.token),
            json_body=json_body,
        )

    def _token_value(self) -> str:
        return self._resolve_token().token

    def _resolve_token(self) -> TeamsTokenResolution:
        return resolve_teams_token(
            token_env=self.token_env,
            auth_provider=self.auth_provider,
            azure_cli_timeout_s=self.azure_cli_timeout_s,
            oauth_client_id=self.oauth_client_id,
            oauth_client_id_env=self.oauth_client_id_env,
            oauth_tenant=self.oauth_tenant,
            oauth_scopes=self.oauth_scopes,
        )
