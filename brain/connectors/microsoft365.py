"""Microsoft 365 connector backed by Microsoft Graph.

This is a pull-side connector for content the signed-in user can access in
Microsoft 365. It intentionally uses Microsoft Graph directly instead of trying
to read Microsoft 365 Copilot's private retrieval index.
"""

from __future__ import annotations

import hashlib
import html
import json
import mimetypes
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib import parse as urlparse
from urllib import request as urlrequest

import yaml

from brain.connectors.cache import ConnectorCache, ConnectorCacheKey
from brain.connectors.teams_auth import (
    DEFAULT_CLIENT_ID_ENV,
    DEFAULT_DEVICE_TENANT,
    normalize_scopes,
)
from brain.connectors.teams_helpers import bounded_limit, quote_id, with_auth_header
from brain.connectors.teams_tokens import (
    DEFAULT_AUTH_PROVIDER,
    DEFAULT_AZURE_CLI_TIMEOUT_S,
    DEFAULT_GRAPH_BASE_URL,
    TeamsTokenResolution,
    normalize_auth_provider,
    resolve_teams_token,
)
from brain.runtime.auth_http import AuthProfile, http_request

# Number of seconds of headroom we keep when caching an app-only access
# token: Graph commonly returns ``expires_in=3599`` so a 60 s margin keeps
# us from racing the IdP-side rotation.
_TOKEN_TTL_HEADROOM_S = 60
# Default TTL we fall back on when the IdP omits ``expires_in`` for an
# app-only token. Conservative — the token's *real* expiry is the limit.
_TOKEN_DEFAULT_TTL_S = 300

CONNECTOR_NAME = "microsoft365"
DEFAULT_TOKEN_ENV = "M365_GRAPH_TOKEN"
DEFAULT_CLIENT_SECRET_ENV = "M365_GRAPH_CLIENT_SECRET"
DEFAULT_MAILBOX_ENV = "M365_MAILBOX"
DEFAULT_FALLBACK_TOKEN_ENVS = ("TEAMS_GRAPH_TOKEN",)
DEFAULT_SOURCES = ("mail", "calendar", "files", "teams")
DEFAULT_SCOPES = [
    "User.Read",
    "Mail.Read",
    "Calendars.Read",
    "Files.Read",
    "Chat.Read",
    "Chat.ReadBasic",
    "Team.ReadBasic.All",
    "ChannelMessage.Read.All",
    "offline_access",
    "openid",
    "profile",
]
DEFAULT_DOWNLOAD_EXTENSIONS = [
    ".md",
    ".markdown",
    ".txt",
    ".html",
    ".htm",
    ".csv",
    ".pdf",
    ".docx",
    ".doc",
    ".pptx",
    ".ppt",
    ".xlsx",
    ".xls",
]


class Microsoft365AuthError(RuntimeError):
    """Raised when Microsoft 365 Graph credentials are unavailable."""


@dataclass(frozen=True)
class Microsoft365IngestItem:
    """A Microsoft 365 item ready to materialize into the vault."""

    title: str
    content: str
    source_id: str
    source_url: str
    source_kind: str
    metadata: dict[str, Any] = field(default_factory=dict)
    download_filename: str = ""
    download_content: bytes | None = None


@dataclass(frozen=True)
class Microsoft365SyncResult:
    """Result returned by Microsoft 365 pull sync."""

    items: list[Microsoft365IngestItem]
    counts: dict[str, int]
    errors: list[dict[str, str]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "count": len(self.items),
            "counts": dict(self.counts),
            "errors": list(self.errors),
        }


class Microsoft365Connector:
    """Small Microsoft Graph client for user-scoped Microsoft 365 reads."""

    def __init__(
        self,
        *,
        token_env: str = DEFAULT_TOKEN_ENV,
        fallback_token_envs: list[str] | tuple[str, ...] | None = None,
        base_url: str = DEFAULT_GRAPH_BASE_URL,
        auth_provider: str = DEFAULT_AUTH_PROVIDER,
        azure_cli_timeout_s: int = DEFAULT_AZURE_CLI_TIMEOUT_S,
        oauth_client_id: str = "",
        oauth_client_id_env: str = DEFAULT_CLIENT_ID_ENV,
        oauth_tenant: str = DEFAULT_DEVICE_TENANT,
        oauth_scopes: list[str] | None = None,
        client_secret: str = "",
        client_secret_env: str = DEFAULT_CLIENT_SECRET_ENV,
        mailbox: str = "",
        request_fn: Any | None = None,
        cache: ConnectorCache | None = None,
    ) -> None:
        self.token_env = str(token_env or DEFAULT_TOKEN_ENV).strip() or DEFAULT_TOKEN_ENV
        self.fallback_token_envs = [
            str(item).strip()
            for item in (fallback_token_envs or DEFAULT_FALLBACK_TOKEN_ENVS)
            if str(item).strip()
        ]
        self.base_url = (base_url or DEFAULT_GRAPH_BASE_URL).rstrip("/")
        self.auth_provider = normalize_auth_provider(auth_provider)
        self.azure_cli_timeout_s = max(1, int(azure_cli_timeout_s or DEFAULT_AZURE_CLI_TIMEOUT_S))
        self.oauth_client_id = str(oauth_client_id or "").strip()
        self.oauth_client_id_env = str(oauth_client_id_env or DEFAULT_CLIENT_ID_ENV).strip()
        self.oauth_tenant = str(oauth_tenant or DEFAULT_DEVICE_TENANT).strip()
        self.oauth_scopes = normalize_scopes(oauth_scopes or DEFAULT_SCOPES)
        # App-only (client-credentials) support is *opt-in and explicit*: it
        # activates only when a ``mailbox`` (UPN) is supplied, since app-only
        # tokens have no ``/me``. We never infer app-only from ambient env vars,
        # so a bare connector keeps its delegated ``/me`` behaviour unchanged.
        self.client_secret_env = str(client_secret_env or DEFAULT_CLIENT_SECRET_ENV).strip()
        self.mailbox = str(mailbox or "").strip()
        explicit_secret = str(client_secret or "").strip()
        if explicit_secret:
            self.client_secret = explicit_secret
        elif self.mailbox:
            self.client_secret = os.environ.get(self.client_secret_env, "").strip()
        else:
            self.client_secret = ""
        self._request_fn = request_fn or http_request
        # ConnectorCache is shared across instances when callers want
        # cross-call hits; default is process-local but disk-backed.
        self._cache = cache

    @property
    def cache(self) -> ConnectorCache:
        """Lazy connector cache (disk-backed). Used for token caching and
        directory-style lookups callers explicitly cache via
        :meth:`cached_directory_call`."""

        if self._cache is None:
            self._cache = ConnectorCache()
        return self._cache

    # ------------------------------------------------------------------
    # Cache keys
    # ------------------------------------------------------------------

    def _token_cache_key(self) -> ConnectorCacheKey | None:
        """Key under which we cache an app-only access token.

        Returns ``None`` when caching is not safe — e.g. delegated flows
        whose tokens live behind a refresh-token cycle we don't own, or
        when the caller hasn't pinned a mailbox.
        """

        if not (self.mailbox and self.client_secret):
            return None
        return ConnectorCacheKey(
            provider="m365_app_only",
            account_id=self.oauth_tenant or DEFAULT_DEVICE_TENANT,
            principal=self.mailbox,
        )

    def _user_root(self) -> str:
        """Graph root for the target principal: ``/users/{upn}`` app-only, else ``/me``."""
        if self.mailbox:
            return f"/users/{quote_id(self.mailbox)}"
        return "/me"

    @classmethod
    def from_settings(cls, settings: Any) -> "Microsoft365Connector":
        return cls(
            token_env=getattr(settings, "token_env", DEFAULT_TOKEN_ENV),
            fallback_token_envs=getattr(
                settings, "fallback_token_envs", DEFAULT_FALLBACK_TOKEN_ENVS
            ),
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
            oauth_scopes=getattr(settings, "oauth_scopes", DEFAULT_SCOPES),
            client_secret_env=getattr(settings, "client_secret_env", DEFAULT_CLIENT_SECRET_ENV),
            mailbox=getattr(settings, "mailbox", ""),
        )

    def is_configured(self) -> bool:
        return bool(self._resolve_token().token)

    def get_profile(self) -> dict[str, Any]:
        return self._graph_json(self._user_root())

    def sync(
        self,
        *,
        sources: tuple[str, ...] = DEFAULT_SOURCES,
        mail_folder_id: str = "inbox",
        mail_query: str = "",
        mail_limit: int = 25,
        calendar_days_back: int = 7,
        calendar_days_ahead: int = 30,
        calendar_limit: int = 50,
        drive_limit: int = 50,
        chats_limit: int = 10,
        chat_messages_per_chat: int = 10,
        team_channel_ids: tuple[str, ...] = (),
        channel_messages_per_channel: int = 20,
        download_files: bool = False,
        download_extensions: tuple[str, ...] = tuple(DEFAULT_DOWNLOAD_EXTENSIONS),
        max_file_bytes: int = 2_000_000,
        max_pages: int = 3,
    ) -> Microsoft365SyncResult:
        normalized_sources = _normalize_sources(sources)
        items: list[Microsoft365IngestItem] = []
        counts: dict[str, int] = {}
        errors: list[dict[str, str]] = []

        def _run(source: str, fn: Any) -> None:
            try:
                rows = fn()
            except Exception as exc:  # noqa: BLE001 - sync should report partial failures.
                errors.append({"source": source, "error": str(exc)})
                counts[source] = 0
                return
            counts[source] = len(rows)
            items.extend(rows)

        if "mail" in normalized_sources:
            _run(
                "mail",
                lambda: self.mail_items(
                    folder_id=mail_folder_id,
                    query=mail_query,
                    limit=mail_limit,
                    max_pages=max_pages,
                ),
            )
        if "calendar" in normalized_sources:
            _run(
                "calendar",
                lambda: self.calendar_items(
                    days_back=calendar_days_back,
                    days_ahead=calendar_days_ahead,
                    limit=calendar_limit,
                    max_pages=max_pages,
                ),
            )
        if "files" in normalized_sources:
            _run(
                "files",
                lambda: self.drive_items(
                    limit=drive_limit,
                    download_files=download_files,
                    download_extensions=download_extensions,
                    max_file_bytes=max_file_bytes,
                    max_pages=max_pages,
                ),
            )
        if "teams" in normalized_sources:
            _run(
                "teams",
                lambda: self.teams_items(
                    chats_limit=chats_limit,
                    chat_messages_per_chat=chat_messages_per_chat,
                    team_channel_ids=team_channel_ids,
                    channel_messages_per_channel=channel_messages_per_channel,
                    max_pages=max_pages,
                ),
            )

        return Microsoft365SyncResult(items=items, counts=counts, errors=errors)

    def mail_items(
        self,
        *,
        folder_id: str = "inbox",
        query: str = "",
        limit: int = 25,
        max_pages: int = 3,
        include_body: bool = True,
    ) -> list[Microsoft365IngestItem]:
        clean_folder = str(folder_id or "inbox").strip() or "inbox"
        # Full ``body`` is heavy; omitting it (``include_body=False``) keeps large
        # pulls under the HTTP response cap and is enough for triage/scan callers
        # that only need ``bodyPreview``.
        body_field = "body," if include_body else ""
        graph_query: dict[str, Any] = {
            "$top": bounded_limit(limit, default=25, maximum=100),
            "$select": (
                f"id,subject,bodyPreview,{body_field}from,sender,toRecipients,ccRecipients,"
                "receivedDateTime,sentDateTime,webLink,internetMessageId,categories,flag,"
                "importance,conversationId,hasAttachments,isRead"
            ),
        }
        clean_query = str(query or "").strip()
        if clean_query:
            graph_query["$search"] = f'"{clean_query.replace(chr(34), " ")}"'
        else:
            graph_query["$orderby"] = "receivedDateTime desc"
        rows = self._graph_values(
            f"{self._user_root()}/mailFolders/{quote_id(clean_folder)}/messages",
            query=graph_query,
            limit=limit,
            max_pages=max_pages,
            headers={"Prefer": 'outlook.body-content-type="text"'},
        )
        return [_mail_to_item(row, folder_id=clean_folder) for row in rows]

    def messages_by_conversation(
        self,
        conversation_id: str,
        *,
        limit: int = 15,
        max_pages: int = 2,
    ) -> list[Microsoft365IngestItem]:
        """Fetch all messages in a single Outlook conversation, oldest first.

        Used to ground a drafted reply in the actual thread bodies (the slim
        ``mail_items`` pull skips ``body``; here we want it). Safe even when
        the conversation has many forwards/replies — bounded by ``limit``.
        """
        cid = str(conversation_id or "").strip()
        if not cid:
            return []
        safe = cid.replace("'", "''")
        # Graph rejects ``$filter conversationId eq … + $orderby receivedDateTime``
        # as ``InefficientFilter`` (the combination isn't backed by an index).
        # We drop ``$orderby`` and sort client-side — fine for thread-sized lists.
        rows = self._graph_values(
            f"{self._user_root()}/messages",
            query={
                "$filter": f"conversationId eq '{safe}'",
                "$top": bounded_limit(limit, default=15, maximum=50),
                "$select": (
                    "id,subject,bodyPreview,body,from,sender,toRecipients,ccRecipients,"
                    "receivedDateTime,sentDateTime,webLink,internetMessageId,categories,flag,"
                    "importance,conversationId,hasAttachments,isRead"
                ),
            },
            limit=limit,
            max_pages=max_pages,
            headers={"Prefer": 'outlook.body-content-type="text"'},
        )
        return [_mail_to_item(row, folder_id="conversation") for row in rows]

    def calendar_items(
        self,
        *,
        days_back: int = 7,
        days_ahead: int = 30,
        limit: int = 50,
        max_pages: int = 3,
    ) -> list[Microsoft365IngestItem]:
        now = datetime.now(timezone.utc)
        start = now - timedelta(days=max(0, int(days_back or 0)))
        end = now + timedelta(days=max(1, int(days_ahead or 1)))
        rows = self._graph_values(
            f"{self._user_root()}/calendar/calendarView",
            query={
                "startDateTime": start.isoformat().replace("+00:00", "Z"),
                "endDateTime": end.isoformat().replace("+00:00", "Z"),
                "$top": bounded_limit(limit, default=50, maximum=100),
                "$orderby": "start/dateTime",
                "$select": (
                    "id,subject,bodyPreview,body,organizer,attendees,start,end,location,"
                    "webLink,lastModifiedDateTime,isOnlineMeeting,onlineMeetingUrl"
                ),
            },
            limit=limit,
            max_pages=max_pages,
            headers={"Prefer": 'outlook.body-content-type="text"'},
        )
        return [_calendar_to_item(row) for row in rows]

    def drive_items(
        self,
        *,
        limit: int = 50,
        download_files: bool = False,
        download_extensions: tuple[str, ...] = tuple(DEFAULT_DOWNLOAD_EXTENSIONS),
        max_file_bytes: int = 2_000_000,
        max_pages: int = 3,
    ) -> list[Microsoft365IngestItem]:
        rows = self._graph_values(
            f"{self._user_root()}/drive/root/delta",
            query={
                "$top": bounded_limit(limit, default=50, maximum=200),
                "$select": (
                    "id,name,webUrl,size,file,folder,lastModifiedDateTime,createdDateTime,"
                    "eTag,cTag,parentReference,@microsoft.graph.downloadUrl"
                ),
            },
            limit=limit,
            max_pages=max_pages,
        )
        items: list[Microsoft365IngestItem] = []
        allowed = {ext.casefold() for ext in download_extensions}
        for row in rows:
            if not isinstance(row, dict):
                continue
            if row.get("deleted") or not isinstance(row.get("file"), dict):
                continue
            item = _drive_to_item(row)
            if download_files and _download_allowed(
                row, allowed=allowed, max_file_bytes=max_file_bytes
            ):
                try:
                    content = self.download_drive_item(row)
                except Exception as exc:  # noqa: BLE001
                    item = _with_metadata(
                        item,
                        {"download_error": str(exc), "downloaded": False},
                    )
                else:
                    item = Microsoft365IngestItem(
                        title=item.title,
                        content=item.content,
                        source_id=item.source_id,
                        source_url=item.source_url,
                        source_kind=item.source_kind,
                        metadata={**item.metadata, "downloaded": True},
                        download_filename=str(row.get("name") or ""),
                        download_content=content,
                    )
            items.append(item)
        return items

    def teams_items(
        self,
        *,
        chats_limit: int = 10,
        chat_messages_per_chat: int = 10,
        team_channel_ids: tuple[str, ...] = (),
        channel_messages_per_channel: int = 20,
        max_pages: int = 3,
    ) -> list[Microsoft365IngestItem]:
        items: list[Microsoft365IngestItem] = []
        if chats_limit > 0 and chat_messages_per_chat > 0:
            chats = self._graph_values(
                f"{self._user_root()}/chats",
                query={"$top": bounded_limit(chats_limit, default=10, maximum=100)},
                limit=chats_limit,
                max_pages=max_pages,
            )
            for chat in chats:
                if not isinstance(chat, dict):
                    continue
                chat_id = str(chat.get("id") or "").strip()
                if not chat_id:
                    continue
                messages = self._graph_values(
                    f"/chats/{quote_id(chat_id)}/messages",
                    query={
                        "$top": bounded_limit(
                            chat_messages_per_chat,
                            default=10,
                            maximum=100,
                        )
                    },
                    limit=chat_messages_per_chat,
                    max_pages=max_pages,
                )
                for message in messages:
                    if isinstance(message, dict):
                        items.append(_teams_message_to_item(message, container=chat))
        if channel_messages_per_channel <= 0:
            return items
        for raw in team_channel_ids:
            team_id, channel_id = _parse_team_channel(raw)
            messages = self._graph_values(
                f"/teams/{quote_id(team_id)}/channels/{quote_id(channel_id)}/messages",
                query={
                    "$top": bounded_limit(
                        channel_messages_per_channel,
                        default=20,
                        maximum=100,
                    )
                },
                limit=channel_messages_per_channel,
                max_pages=max_pages,
            )
            container = {"id": channel_id, "team_id": team_id, "chatType": "channel"}
            for message in messages:
                if isinstance(message, dict):
                    items.append(_teams_message_to_item(message, container=container))
        return items

    def download_drive_item(self, item: dict[str, Any]) -> bytes:
        download_url = str(
            item.get("@microsoft.graph.downloadUrl") or item.get("@content.downloadUrl") or ""
        ).strip()
        if download_url:
            return self._download_bytes(download_url, token="")
        item_id = str(item.get("id") or "").strip()
        if not item_id:
            raise ValueError("Drive item is missing id.")
        parent = item.get("parentReference")
        drive_id = ""
        if isinstance(parent, dict):
            drive_id = str(parent.get("driveId") or "").strip()
        path = (
            f"/drives/{quote_id(drive_id)}/items/{quote_id(item_id)}/content"
            if drive_id
            else f"{self._user_root()}/drive/items/{quote_id(item_id)}/content"
        )
        return self._download_bytes(path, token=self._token_value())

    def _graph_values(
        self,
        path: str,
        *,
        query: dict[str, Any] | None = None,
        limit: int,
        max_pages: int = 3,
        headers: dict[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        payload = self._graph_json(path, query=query, headers=headers)
        rows = _payload_values(payload)
        next_link = str(payload.get("@odata.nextLink") or "").strip()
        page_count = 1
        while next_link and len(rows) < max(1, int(limit)) and page_count < max(1, int(max_pages)):
            payload = self._graph_json(next_link, headers=headers)
            rows.extend(_payload_values(payload))
            next_link = str(payload.get("@odata.nextLink") or "").strip()
            page_count += 1
        return rows[: max(1, int(limit))]

    def _graph_json(
        self,
        path: str,
        *,
        query: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        payload = self._request(path, query=query, headers=headers)
        status = int(payload.get("status_code") or 0)
        parsed = payload.get("json")
        if 200 <= status < 300 and isinstance(parsed, dict):
            return parsed
        detail = str(payload.get("body") or payload.get("error") or "Graph request failed")
        raise RuntimeError(f"Microsoft Graph request failed ({status or 'unknown'}): {detail}")

    def cached_directory_call(
        self,
        cache_label: str,
        *,
        path: str,
        query: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        ttl_s: float = 3600.0,
    ) -> dict[str, Any]:
        """Cached ``_graph_json`` for *directory-style* lookups.

        Use this for slow-changing metadata that callers want to reuse
        across calls (e.g. mailbox listings, subscription metadata, drive
        roots). Never use this for mail or calendar items themselves —
        stale data there would be a correctness bug, not a perf win.

        ``cache_label`` distinguishes different calls in the same
        provider/account/principal scope; choose a stable string per
        call-site (e.g. ``"mailboxes"``, ``"drive_roots"``).
        """

        key = ConnectorCacheKey(
            provider=f"m365:{cache_label}",
            account_id=self.oauth_tenant or DEFAULT_DEVICE_TENANT,
            principal=self.mailbox or None,
        )
        cached = self.cache.get(key)
        if isinstance(cached, dict):
            return cached
        payload = self._graph_json(path, query=query, headers=headers)
        self.cache.set(key, payload, ttl_s=ttl_s)
        return payload

    def _request(
        self,
        path: str,
        *,
        query: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        token = self._token_value()
        if not token:
            raise Microsoft365AuthError(
                f"Microsoft 365 Graph token is missing. Run `sb connectors m365-device-login`, "
                f"set {self.token_env}, or configure an Azure CLI Graph token."
            )
        profile = AuthProfile(
            name=CONNECTOR_NAME,
            base_url=self.base_url,
            token_env=self.token_env,
            auth_scheme="bearer",
            provider=CONNECTOR_NAME,
        )
        return self._request_fn(
            profile=profile,
            path_or_url=path,
            method="GET",
            query=query,
            headers=with_auth_header(headers, token),
        )

    def _download_bytes(self, path_or_url: str, *, token: str = "") -> bytes:
        if path_or_url.startswith("http://") or path_or_url.startswith("https://"):
            url = path_or_url
        else:
            url = urlparse.urljoin(self.base_url.rstrip("/") + "/", path_or_url.lstrip("/"))
        headers = with_auth_header({}, token) if token else {}
        req = urlrequest.Request(url, headers=headers, method="GET")
        with urlrequest.urlopen(req, timeout=60) as response:
            return response.read()

    def _token_value(self) -> str:
        return self._resolve_token().token

    def _resolve_token(self) -> TeamsTokenResolution:
        # App-only tokens are short-lived (≈1 h) and the IdP imposes a
        # nontrivial rate limit on the client-credentials grant, so we
        # cache them. Delegated flows resolve via env / keychain and have
        # their own refresh mechanism — no caching there.
        token_key = self._token_cache_key()
        if token_key is not None:
            cached = self.cache.get(token_key)
            if isinstance(cached, dict) and cached.get("token"):
                return TeamsTokenResolution(
                    token=str(cached["token"]),
                    source=str(cached.get("source") or "client_secret"),
                    detail=str(cached.get("detail") or ""),
                    expires_in_s=int(cached.get("expires_in_s") or 0),
                )

        primary = resolve_teams_token(
            token_env=self.token_env,
            auth_provider=self.auth_provider,
            azure_cli_timeout_s=self.azure_cli_timeout_s,
            oauth_client_id=self.oauth_client_id,
            oauth_client_id_env=self.oauth_client_id_env,
            oauth_tenant=self.oauth_tenant,
            oauth_scopes=self.oauth_scopes,
            client_secret=self.client_secret,
        )
        if primary.token:
            if token_key is not None and primary.source == "client_secret":
                ttl = (
                    max(int(primary.expires_in_s) - _TOKEN_TTL_HEADROOM_S, 60)
                    if primary.expires_in_s
                    else _TOKEN_DEFAULT_TTL_S
                )
                self.cache.set(
                    token_key,
                    {
                        "token": primary.token,
                        "source": primary.source,
                        "detail": primary.detail,
                        "expires_in_s": primary.expires_in_s,
                    },
                    ttl_s=float(ttl),
                )
            return primary
        for token_env in self.fallback_token_envs:
            fallback = resolve_teams_token(
                token_env=token_env,
                auth_provider="keychain"
                if self.auth_provider == "device_code"
                else self.auth_provider,
                azure_cli_timeout_s=self.azure_cli_timeout_s,
                oauth_client_id=self.oauth_client_id,
                oauth_client_id_env=self.oauth_client_id_env,
                oauth_tenant=self.oauth_tenant,
                oauth_scopes=self.oauth_scopes,
            )
            if fallback.token:
                return TeamsTokenResolution(
                    token=fallback.token,
                    source=f"{fallback.source}:{token_env}",
                    detail=fallback.detail,
                )
        return primary


def microsoft365_status_snapshot(settings: Any | None = None) -> dict[str, Any]:
    connector_settings = getattr(getattr(settings, "connectors", None), "microsoft365", None)
    connector = (
        Microsoft365Connector.from_settings(connector_settings)
        if connector_settings
        else Microsoft365Connector()
    )
    resolved = connector._resolve_token()
    ok = bool(resolved.token)
    return {
        "name": CONNECTOR_NAME,
        "enabled": bool(getattr(connector_settings, "enabled", False)),
        "auth_provider": connector.auth_provider,
        "token_env": connector.token_env,
        "fallback_token_envs": list(connector.fallback_token_envs),
        "base_url": connector.base_url,
        "oauth_client_id_env": connector.oauth_client_id_env,
        "oauth_client_id_configured": bool(connector.oauth_client_id),
        "oauth_tenant": connector.oauth_tenant,
        "scope_count": len(connector.oauth_scopes),
        "token_source": resolved.source,
        "auth_configured": ok,
        "ok": ok,
        "detail": (
            f"token configured via {resolved.source}"
            if ok
            else f"token missing; run `sb connectors m365-device-login` or set {connector.token_env}"
        ),
    }


def write_items_to_vault(
    items: list[Microsoft365IngestItem],
    vault_path: Path,
    *,
    output_dir: str = "02_sources/microsoft365",
) -> list[Path]:
    """Write Microsoft 365 items as vault artifacts and return written paths."""
    root = Path(vault_path) / output_dir
    paths: list[Path] = []
    synced_at = datetime.now(timezone.utc).isoformat()
    for item in items:
        kind_dir = root / _safe_slug(item.source_kind)
        record_id = _safe_slug(item.source_id)
        note_path = kind_dir / f"{record_id}.md"
        metadata = {
            "title": item.title,
            "source": item.source_url,
            "connector": CONNECTOR_NAME,
            "source_kind": item.source_kind,
            "source_id": item.source_id,
            "synced_at": synced_at,
            **item.metadata,
        }
        frontmatter = (
            "---\n"
            + yaml.dump(metadata, allow_unicode=False, default_flow_style=False, sort_keys=True)
            + "---\n\n"
        )
        note_path.parent.mkdir(parents=True, exist_ok=True)
        note_path.write_text(frontmatter + item.content, encoding="utf-8")
        paths.append(note_path)
        if item.download_content is not None and item.download_filename:
            file_path = kind_dir / "files" / f"{record_id}_{_safe_filename(item.download_filename)}"
            file_path.parent.mkdir(parents=True, exist_ok=True)
            file_path.write_bytes(item.download_content)
            paths.append(file_path)
    return paths


def _normalize_sources(sources: tuple[str, ...]) -> set[str]:
    values: set[str] = set()
    for source in sources or DEFAULT_SOURCES:
        for token in str(source or "").replace(",", " ").split():
            normalized = token.strip().casefold()
            if normalized == "onedrive":
                normalized = "files"
            if normalized in DEFAULT_SOURCES:
                values.add(normalized)
    return values or set(DEFAULT_SOURCES)


def _payload_values(payload: dict[str, Any]) -> list[dict[str, Any]]:
    values = payload.get("value")
    if not isinstance(values, list):
        return []
    return [item for item in values if isinstance(item, dict)]


def _safe_slug(value: str) -> str:
    compact = re.sub(r"[^a-zA-Z0-9._-]+", "_", value.strip())
    compact = compact.strip("_")
    return compact[:120] or "item"


def _safe_filename(value: str) -> str:
    name = Path(str(value or "download")).name
    compact = re.sub(r"[^a-zA-Z0-9._ -]+", "_", name).strip()
    return compact[:160] or "download"


def _body_content(raw: Any) -> str:
    if isinstance(raw, dict):
        return _plain_text(str(raw.get("content") or ""))
    return _plain_text(str(raw or ""))


def _plain_text(value: str) -> str:
    text = re.sub(r"<br\s*/?>", "\n", value, flags=re.IGNORECASE)
    text = re.sub(r"</p\s*>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(text).strip()


def _email_address(value: Any) -> str:
    if not isinstance(value, dict):
        return str(value or "").strip()
    email = value.get("emailAddress")
    if isinstance(email, dict):
        name = str(email.get("name") or "").strip()
        address = str(email.get("address") or "").strip()
        if name and address:
            return f"{name} <{address}>"
        return address or name
    return str(value.get("address") or value.get("name") or "").strip()


def _recipient_list(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    return [_email_address(item) for item in values if _email_address(item)]


def _mail_to_item(row: dict[str, Any], *, folder_id: str) -> Microsoft365IngestItem:
    subject = str(row.get("subject") or "Outlook message").strip()
    message_id = str(row.get("id") or row.get("internetMessageId") or "").strip()
    if not message_id:
        message_id = _stable_id("mail", row)
    sender = _email_address(row.get("from") or row.get("sender"))
    body = _body_content(row.get("body")) or _plain_text(str(row.get("bodyPreview") or ""))
    received = str(row.get("receivedDateTime") or row.get("sentDateTime") or "").strip()
    categories = row.get("categories") if isinstance(row.get("categories"), list) else []
    to_recipients = _recipient_list(row.get("toRecipients"))
    cc_recipients = _recipient_list(row.get("ccRecipients"))
    content = [
        f"# {subject}",
        "",
        f"From: {sender}" if sender else "",
        f"To: {', '.join(to_recipients)}" if to_recipients else "",
        f"Cc: {', '.join(cc_recipients)}" if cc_recipients else "",
        f"Received: {received}" if received else "",
        f"Categories: {', '.join(str(item) for item in categories)}" if categories else "",
        "",
        body,
        "",
        "## Raw Message",
        "",
        "```json",
        json.dumps(row, indent=2, ensure_ascii=True),
        "```",
        "",
    ]
    return Microsoft365IngestItem(
        title=subject,
        content="\n".join(content),
        source_id=f"mail_{message_id}",
        source_url=str(row.get("webLink") or ""),
        source_kind="mail",
        metadata={
            "folder_id": folder_id,
            "received_at": received,
            "sender": sender,
            "internet_message_id": str(row.get("internetMessageId") or ""),
            "conversation_id": str(row.get("conversationId") or ""),
            "importance": str(row.get("importance") or ""),
            "has_attachments": bool(row.get("hasAttachments", False)),
            "is_read": bool(row.get("isRead", True)),
            "flag_status": str((row.get("flag") or {}).get("flagStatus") or ""),
            "to_recipients": to_recipients,
            "web_link": str(row.get("webLink") or ""),
            "body_preview": _plain_text(str(row.get("bodyPreview") or ""))[:500],
            # Full plain-text body (present when ``$select`` included ``body``;
            # empty otherwise). The curator uses this for thread reasoning.
            "body_text": body,
        },
    )


def _calendar_to_item(row: dict[str, Any]) -> Microsoft365IngestItem:
    subject = str(row.get("subject") or "Calendar event").strip()
    event_id = str(row.get("id") or "").strip() or _stable_id("event", row)
    start = _date_obj(row.get("start"))
    end = _date_obj(row.get("end"))
    organizer = _email_address((row.get("organizer") or {}).get("emailAddress"))
    attendees = [
        _email_address(item.get("emailAddress"))
        for item in row.get("attendees") or []
        if isinstance(item, dict)
    ]
    location = ""
    if isinstance(row.get("location"), dict):
        location = str(row["location"].get("displayName") or "").strip()
    body = _body_content(row.get("body")) or _plain_text(str(row.get("bodyPreview") or ""))
    content = [
        f"# {subject}",
        "",
        f"Start: {start}" if start else "",
        f"End: {end}" if end else "",
        f"Organizer: {organizer}" if organizer else "",
        f"Attendees: {', '.join(attendees)}" if attendees else "",
        f"Location: {location}" if location else "",
        f"Online meeting: {row.get('onlineMeetingUrl')}" if row.get("onlineMeetingUrl") else "",
        "",
        body,
        "",
        "## Raw Event",
        "",
        "```json",
        json.dumps(row, indent=2, ensure_ascii=True),
        "```",
        "",
    ]
    return Microsoft365IngestItem(
        title=subject,
        content="\n".join(content),
        source_id=f"calendar_{event_id}",
        source_url=str(row.get("webLink") or ""),
        source_kind="calendar",
        metadata={
            "start": start,
            "end": end,
            "organizer": organizer,
            "attendee_count": len(attendees),
            "last_modified_at": str(row.get("lastModifiedDateTime") or ""),
            "is_online_meeting": bool(row.get("isOnlineMeeting", False)),
        },
    )


def _drive_to_item(row: dict[str, Any]) -> Microsoft365IngestItem:
    name = str(row.get("name") or "OneDrive file").strip()
    item_id = str(row.get("id") or "").strip() or _stable_id("drive", row)
    parent = row.get("parentReference") if isinstance(row.get("parentReference"), dict) else {}
    file_meta = row.get("file") if isinstance(row.get("file"), dict) else {}
    size = int(row.get("size") or 0)
    content = [
        f"# {name}",
        "",
        f"Modified: {row.get('lastModifiedDateTime') or ''}",
        f"Created: {row.get('createdDateTime') or ''}",
        f"Size: {size}",
        f"MIME type: {file_meta.get('mimeType') or mimetypes.guess_type(name)[0] or ''}",
        f"Path: {parent.get('path') or ''}" if parent else "",
        f"Web URL: {row.get('webUrl') or ''}" if row.get("webUrl") else "",
        "",
        "This note tracks a Microsoft 365 file. Use --download-files to also store a local copy "
        "that SecondBrain can parse when the file type is supported.",
        "",
        "## Raw Drive Item",
        "",
        "```json",
        json.dumps(row, indent=2, ensure_ascii=True),
        "```",
        "",
    ]
    return Microsoft365IngestItem(
        title=name,
        content="\n".join(content),
        source_id=f"file_{item_id}",
        source_url=str(row.get("webUrl") or ""),
        source_kind="files",
        metadata={
            "name": name,
            "size": size,
            "mime_type": str(file_meta.get("mimeType") or mimetypes.guess_type(name)[0] or ""),
            "last_modified_at": str(row.get("lastModifiedDateTime") or ""),
            "created_at": str(row.get("createdDateTime") or ""),
            "etag": str(row.get("eTag") or ""),
            "drive_id": str(parent.get("driveId") or "") if parent else "",
        },
    )


def _teams_message_to_item(
    row: dict[str, Any],
    *,
    container: dict[str, Any],
) -> Microsoft365IngestItem:
    message_id = str(row.get("id") or "").strip() or _stable_id("teams", row)
    body = _body_content(row.get("body"))
    sender = ""
    from_obj = row.get("from")
    if isinstance(from_obj, dict):
        user = from_obj.get("user")
        if isinstance(user, dict):
            sender = str(user.get("displayName") or user.get("id") or "").strip()
        application = from_obj.get("application")
        if not sender and isinstance(application, dict):
            sender = str(application.get("displayName") or application.get("id") or "").strip()
    created = str(row.get("createdDateTime") or "").strip()
    container_id = str(container.get("id") or "").strip()
    chat_type = str(container.get("chatType") or "chat").strip()
    topic = str(container.get("topic") or "").strip()
    title = f"Teams {chat_type} message"
    if topic:
        title = f"{title}: {topic}"
    elif sender:
        title = f"{title} from {sender}"
    content = [
        f"# {title}",
        "",
        f"Created: {created}" if created else "",
        f"From: {sender}" if sender else "",
        f"Container: {container_id}" if container_id else "",
        "",
        body,
        "",
        "## Raw Teams Message",
        "",
        "```json",
        json.dumps(row, indent=2, ensure_ascii=True),
        "```",
        "",
    ]
    return Microsoft365IngestItem(
        title=title,
        content="\n".join(content),
        source_id=f"teams_{container_id}_{message_id}",
        source_url=str(row.get("webUrl") or ""),
        source_kind="teams",
        metadata={
            "container_id": container_id,
            "chat_type": chat_type,
            "team_id": str(container.get("team_id") or ""),
            "created_at": created,
            "sender": sender,
            "importance": str(row.get("importance") or ""),
        },
    )


def _date_obj(value: Any) -> str:
    if isinstance(value, dict):
        date_time = str(value.get("dateTime") or "").strip()
        time_zone = str(value.get("timeZone") or "").strip()
        return f"{date_time} {time_zone}".strip()
    return str(value or "").strip()


def _download_allowed(
    row: dict[str, Any],
    *,
    allowed: set[str],
    max_file_bytes: int,
) -> bool:
    name = str(row.get("name") or "").strip()
    ext = Path(name).suffix.casefold()
    size = int(row.get("size") or 0)
    return bool(ext in allowed and 0 <= size <= max(1, int(max_file_bytes)))


def _with_metadata(
    item: Microsoft365IngestItem,
    metadata: dict[str, Any],
) -> Microsoft365IngestItem:
    return Microsoft365IngestItem(
        title=item.title,
        content=item.content,
        source_id=item.source_id,
        source_url=item.source_url,
        source_kind=item.source_kind,
        metadata={**item.metadata, **metadata},
        download_filename=item.download_filename,
        download_content=item.download_content,
    )


def _parse_team_channel(value: str) -> tuple[str, str]:
    raw = str(value or "").strip()
    for separator in ("|", "/"):
        if separator in raw:
            left, right = raw.split(separator, 1)
            if left.strip() and right.strip():
                return left.strip(), right.strip()
    raise ValueError("Team channel must use TEAM_ID/CHANNEL_ID or TEAM_ID|CHANNEL_ID.")


def _stable_id(prefix: str, payload: dict[str, Any]) -> str:
    digest = hashlib.sha1(
        json.dumps(payload, sort_keys=True, ensure_ascii=True).encode("utf-8")
    ).hexdigest()
    return f"{prefix}_{digest[:16]}"
