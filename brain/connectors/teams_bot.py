"""Microsoft Teams Bot Framework adapter helpers.

This module keeps Teams conversational plumbing separate from the Microsoft
Graph connector. Graph remains the background read/write API; Bot Framework
activity handling is the presentation adapter for interactive Teams turns.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any
from urllib import error, parse, request

DEFAULT_BOT_APP_ID_ENV = "TEAMS_BOT_APP_ID"
DEFAULT_BOT_APP_PASSWORD_ENV = "TEAMS_BOT_APP_PASSWORD"
BOT_CONNECTOR_TOKEN_URL = "https://login.microsoftonline.com/botframework.com/oauth2/v2.0/token"
BOT_CONNECTOR_SCOPE = "https://api.botframework.com/.default"


@dataclass(frozen=True)
class TeamsConversationReference:
    """Stable Bot Framework address for replies and proactive messages."""

    key: str
    channel_id: str
    service_url: str
    conversation_id: str
    tenant_id: str = ""
    user_id: str = ""
    user_name: str = ""
    bot_id: str = ""
    bot_name: str = ""
    activity_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, row: dict[str, Any]) -> "TeamsConversationReference":
        return cls(
            key=str(row.get("key") or ""),
            channel_id=str(row.get("channel_id") or ""),
            service_url=str(row.get("service_url") or ""),
            conversation_id=str(row.get("conversation_id") or ""),
            tenant_id=str(row.get("tenant_id") or ""),
            user_id=str(row.get("user_id") or ""),
            user_name=str(row.get("user_name") or ""),
            bot_id=str(row.get("bot_id") or ""),
            bot_name=str(row.get("bot_name") or ""),
            activity_id=str(row.get("activity_id") or ""),
        )


@dataclass(frozen=True)
class TeamsInboundTurn:
    """Normalized inbound Teams activity routed toward the agent runtime."""

    activity_id: str
    activity_type: str
    text: str
    text_format: str
    channel_id: str
    service_url: str
    conversation_id: str
    tenant_id: str
    user_id: str
    user_name: str
    conversation_reference: TeamsConversationReference
    raw_activity: dict[str, Any]
    headers: dict[str, str]

    @property
    def is_message(self) -> bool:
        return self.activity_type == "message"

    def session_id(self, *, prefix: str = "teams") -> str:
        return teams_session_id(self.conversation_reference, prefix=prefix)

    def to_dict(self) -> dict[str, Any]:
        return {
            "activity_id": self.activity_id,
            "activity_type": self.activity_type,
            "text": self.text,
            "text_format": self.text_format,
            "channel_id": self.channel_id,
            "service_url": self.service_url,
            "conversation_id": self.conversation_id,
            "tenant_id": self.tenant_id,
            "user_id": self.user_id,
            "user_name": self.user_name,
            "conversation_reference": self.conversation_reference.to_dict(),
            "headers": dict(self.headers),
        }


class TeamsConversationReferenceStore:
    """JSON-backed store for Bot Framework conversation references."""

    def __init__(self, state_dir: Path) -> None:
        self.path = Path(state_dir) / "teams" / "conversation_references.json"

    def upsert(self, reference: TeamsConversationReference) -> dict[str, Any]:
        payload = self._load()
        references = payload.setdefault("references", {})
        if not isinstance(references, dict):
            references = {}
            payload["references"] = references
        row = reference.to_dict()
        references[reference.key] = row
        self._save(payload)
        return row

    def get(self, key: str) -> dict[str, Any] | None:
        references = self._load().get("references")
        if not isinstance(references, dict):
            return None
        row = references.get(str(key or ""))
        return dict(row) if isinstance(row, dict) else None

    def resolve(self, peer_id: str) -> TeamsConversationReference | None:
        needle = str(peer_id or "").strip()
        if not needle:
            return None
        direct = self.get(needle)
        if direct is not None:
            return TeamsConversationReference.from_dict(direct)
        for row in self.list(limit=500):
            if needle in {
                str(row.get("conversation_id") or "").strip(),
                str(row.get("user_id") or "").strip(),
            }:
                return TeamsConversationReference.from_dict(row)
        return None

    def list(self, *, limit: int = 100) -> list[dict[str, Any]]:
        references = self._load().get("references")
        if not isinstance(references, dict):
            return []
        rows = [dict(row) for row in references.values() if isinstance(row, dict)]
        rows.sort(key=lambda item: str(item.get("key") or ""))
        return rows[: max(1, min(500, int(limit or 100)))]

    def _load(self) -> dict[str, Any]:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            return {"references": {}}
        return payload if isinstance(payload, dict) else {"references": {}}

    def _save(self, payload: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=True, sort_keys=True) + "\n",
            encoding="utf-8",
        )


def normalize_activity(
    activity: dict[str, Any],
    *,
    headers: dict[str, str] | None = None,
) -> TeamsInboundTurn:
    """Normalize one Bot Framework Activity into the adapter contract."""

    if not isinstance(activity, dict):
        raise ValueError("Teams activity payload must be a JSON object.")
    conversation = _dict(activity.get("conversation"))
    channel_data = _dict(activity.get("channelData"))
    tenant = _dict(channel_data.get("tenant"))
    sender = _dict(activity.get("from"))
    recipient = _dict(activity.get("recipient"))
    conversation_id = str(conversation.get("id") or "").strip()
    service_url = str(activity.get("serviceUrl") or "").strip()
    channel_id = str(activity.get("channelId") or "msteams").strip()
    tenant_id = str(tenant.get("id") or conversation.get("tenantId") or "").strip()
    user_id = str(sender.get("id") or "").strip()
    key_source = "|".join([tenant_id, channel_id, conversation_id, user_id])
    key = hashlib.sha256(key_source.encode("utf-8")).hexdigest()[:24]
    reference = TeamsConversationReference(
        key=key,
        channel_id=channel_id,
        service_url=service_url,
        conversation_id=conversation_id,
        tenant_id=tenant_id,
        user_id=user_id,
        user_name=str(sender.get("name") or "").strip(),
        bot_id=str(recipient.get("id") or "").strip(),
        bot_name=str(recipient.get("name") or "").strip(),
        activity_id=str(activity.get("id") or "").strip(),
    )
    return TeamsInboundTurn(
        activity_id=str(activity.get("id") or "").strip(),
        activity_type=str(activity.get("type") or "message").strip(),
        text=clean_teams_text(str(activity.get("text") or ""), activity=activity),
        text_format=str(activity.get("textFormat") or "plain").strip(),
        channel_id=channel_id,
        service_url=service_url,
        conversation_id=conversation_id,
        tenant_id=tenant_id,
        user_id=user_id,
        user_name=reference.user_name,
        conversation_reference=reference,
        raw_activity=activity,
        headers={str(k).lower(): str(v) for k, v in (headers or {}).items()},
    )


def clean_teams_text(text: str, *, activity: dict[str, Any] | None = None) -> str:
    """Remove Teams mention tags and normalize whitespace."""

    cleaned = str(text or "")
    for entity in _entities(activity):
        if entity.get("type") != "mention":
            continue
        mention_text = str(entity.get("text") or "").strip()
        if mention_text:
            cleaned = cleaned.replace(mention_text, " ")
    cleaned = re.sub(r"<at\b[^>]*>.*?</at>", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned.strip()


def teams_session_id(reference: TeamsConversationReference, *, prefix: str = "teams") -> str:
    cleaned_prefix = re.sub(r"[^A-Za-z0-9_]+", "_", str(prefix or "teams")).strip("_") or "teams"
    source = "|".join(
        [
            reference.tenant_id,
            reference.channel_id,
            reference.conversation_id,
            reference.user_id,
        ]
    )
    suffix = hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]
    return f"{cleaned_prefix}_{suffix}"


def build_reply_activity(
    text: str,
    *,
    reply_to_id: str = "",
    attachments: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "type": "message",
        "text": str(text or ""),
    }
    if reply_to_id:
        payload["replyToId"] = reply_to_id
    if attachments:
        payload["attachments"] = list(attachments)
    return payload


def split_reply_activities(
    text: str,
    *,
    attachments: list[dict[str, Any]] | None = None,
    reply_to_id: str = "",
) -> list[dict[str, Any]]:
    """Send text and attachments as distinct activities for Teams reliability."""

    rows: list[dict[str, Any]] = []
    cleaned = str(text or "").strip()
    if cleaned:
        rows.append(build_reply_activity(cleaned, reply_to_id=reply_to_id))
    for attachment in attachments or []:
        rows.append(build_reply_activity("", reply_to_id=reply_to_id, attachments=[attachment]))
    return rows


def bot_app_credentials(settings: Any) -> tuple[str, str]:
    teams = settings.connectors.teams
    app_id = str(getattr(teams, "bot_app_id", "") or "").strip()
    password = str(getattr(teams, "bot_app_password", "") or "").strip()
    app_id_env = str(getattr(teams, "bot_app_id_env", DEFAULT_BOT_APP_ID_ENV) or "")
    password_env = str(getattr(teams, "bot_app_password_env", DEFAULT_BOT_APP_PASSWORD_ENV) or "")
    return (
        app_id or os.environ.get(app_id_env, "").strip(),
        password or os.environ.get(password_env, "").strip(),
    )


def request_bot_connector_token(
    *,
    app_id: str,
    password: str,
    opener: Any | None = None,
    timeout_s: float = 20.0,
) -> str:
    """Mint a Bot Connector app token for proactive sends."""

    if not app_id or not password:
        raise RuntimeError(
            f"{DEFAULT_BOT_APP_ID_ENV} and {DEFAULT_BOT_APP_PASSWORD_ENV} are required "
            "for Teams proactive sends."
        )
    body = parse.urlencode(
        {
            "grant_type": "client_credentials",
            "client_id": app_id,
            "client_secret": password,
            "scope": BOT_CONNECTOR_SCOPE,
        }
    ).encode("utf-8")
    http_request = request.Request(
        BOT_CONNECTOR_TOKEN_URL,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    payload = _open_json(http_request, opener=opener, timeout_s=timeout_s)
    token = str(payload.get("access_token") or "").strip()
    if not token:
        raise RuntimeError("Bot Connector token response did not include access_token.")
    return token


def send_bot_connector_activity(
    reference: TeamsConversationReference,
    activity: dict[str, Any],
    *,
    token: str,
    opener: Any | None = None,
    timeout_s: float = 20.0,
) -> dict[str, Any]:
    """Post one Bot Framework Activity to a stored Teams conversation."""

    if not token:
        raise RuntimeError("Bot Connector token is required.")
    url = bot_connector_activity_url(reference)
    body = json.dumps(activity, ensure_ascii=True).encode("utf-8")
    http_request = request.Request(
        url,
        data=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    return _open_json(http_request, opener=opener, timeout_s=timeout_s)


def bot_connector_activity_url(reference: TeamsConversationReference) -> str:
    service_url = str(reference.service_url or "").strip().rstrip("/")
    conversation_id = str(reference.conversation_id or "").strip()
    if not service_url.startswith(("https://", "http://")):
        raise RuntimeError("Teams conversation reference is missing a valid service_url.")
    if not conversation_id:
        raise RuntimeError("Teams conversation reference is missing conversation_id.")
    encoded_conversation = parse.quote(conversation_id, safe="")
    return f"{service_url}/v3/conversations/{encoded_conversation}/activities"


def teams_manifest_template(
    *,
    app_id: str,
    name: str = "SecondBrain",
    description: str = "SecondBrain Teams agent adapter",
) -> dict[str, Any]:
    return {
        "$schema": "https://developer.microsoft.com/en-us/json-schemas/teams/v1.17/MicrosoftTeams.schema.json",
        "manifestVersion": "1.17",
        "version": "0.1.0",
        "id": app_id or "${TEAMS_BOT_APP_ID}",
        "developer": {
            "name": "SecondBrain",
            "websiteUrl": "https://example.com",
            "privacyUrl": "https://example.com/privacy",
            "termsOfUseUrl": "https://example.com/terms",
        },
        "name": {"short": name[:30], "full": name[:100]},
        "description": {"short": description[:80], "full": description[:4000]},
        "accentColor": "#2563EB",
        "bots": [
            {
                "botId": app_id or "${TEAMS_BOT_APP_ID}",
                "scopes": ["personal", "team", "groupchat"],
                "isNotificationOnly": False,
                "supportsCalling": False,
                "supportsVideo": False,
                "supportsFiles": False,
                "commandLists": [
                    {
                        "scopes": ["personal", "team", "groupchat"],
                        "commands": [
                            {
                                "title": "ask",
                                "description": "Ask the SecondBrain agent a question.",
                            }
                        ],
                    }
                ],
            }
        ],
        "permissions": ["identity", "messageTeamMembers"],
        "validDomains": ["token.botframework.com"],
    }


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _entities(activity: dict[str, Any] | None) -> list[dict[str, Any]]:
    entities = _dict(activity or {}).get("entities") or []
    return [item for item in entities if isinstance(item, dict)]


def _open_json(
    http_request: request.Request, *, opener: Any | None, timeout_s: float
) -> dict[str, Any]:
    open_fn = opener or request.urlopen
    try:
        response = open_fn(http_request, timeout=timeout_s)
        try:
            raw = response.read()
            status_code = int(getattr(response, "status", 200) or 200)
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                close()
    except error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="ignore")
        raise RuntimeError(f"Bot Connector HTTP {exc.code}: {body[:500]}") from exc
    except error.URLError as exc:
        raise RuntimeError(f"Bot Connector request failed: {exc}") from exc
    text = raw.decode("utf-8", errors="ignore")
    payload: dict[str, Any]
    try:
        loaded = json.loads(text or "{}")
    except json.JSONDecodeError:
        loaded = {}
    payload = loaded if isinstance(loaded, dict) else {}
    payload.setdefault("status_code", status_code)
    return payload
