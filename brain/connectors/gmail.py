"""Gmail connector — read and send Gmail via Google OAuth2.

Usage::

    connector = GmailConnector.from_settings(settings.connectors.gmail)
    messages = connector.list_messages(max_results=10, query="is:unread")
    msg = connector.get_message(messages[0]["id"])
"""

from __future__ import annotations

import base64
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from brain.connectors.google_auth import ensure_credentials

logger = logging.getLogger(__name__)

_MISSING_SDK = (
    "Google connector requires google-auth libraries.\n"
    "Install with:  pip install google-auth google-auth-oauthlib google-api-python-client"
)

_DEFAULT_SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
]

try:
    from googleapiclient.discovery import build as _build_service

    _API_AVAILABLE = True
except ImportError:
    _API_AVAILABLE = False


@dataclass
class GmailMessage:
    """Simplified Gmail message."""

    id: str
    thread_id: str
    subject: str
    sender: str
    recipient: str
    date: str
    snippet: str
    body_text: str
    labels: list[str]


class GmailConnector:
    """Interact with Gmail via the Google API.

    Authentication is handled by ``brain.connectors.google_auth``.
    """

    def __init__(
        self,
        credentials_path: Path,
        token_path: Path,
        scopes: list[str] | None = None,
    ) -> None:
        self._credentials_path = Path(credentials_path)
        self._token_path = Path(token_path)
        self._scopes = scopes or _DEFAULT_SCOPES
        self._service: Any = None

    @classmethod
    def from_settings(cls, settings: Any) -> "GmailConnector":
        return cls(
            credentials_path=settings.credentials_path,
            token_path=settings.token_path,
            scopes=list(settings.scopes),
        )

    def _ensure_service(self) -> Any:
        if self._service is not None:
            return self._service
        if not _API_AVAILABLE:
            raise ImportError(_MISSING_SDK)
        creds = ensure_credentials(self._credentials_path, self._token_path, self._scopes)
        self._service = _build_service("gmail", "v1", credentials=creds)
        return self._service

    def authenticate(self, no_browser: bool = False) -> None:
        """Run the OAuth2 flow explicitly."""
        if not _API_AVAILABLE:
            raise ImportError(_MISSING_SDK)
        ensure_credentials(
            self._credentials_path,
            self._token_path,
            self._scopes,
            no_browser=no_browser,
        )
        # Reset cached service to pick up new credentials
        self._service = None

    def list_messages(
        self,
        max_results: int = 20,
        query: str = "",
        label_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """List Gmail messages matching a query.

        Returns lightweight message dicts with id and threadId only.
        Use get_message() for full details.
        """
        svc = self._ensure_service()
        params: dict[str, Any] = {"userId": "me", "maxResults": max_results}
        if query:
            params["q"] = query
        if label_ids:
            params["labelIds"] = label_ids

        result = svc.users().messages().list(**params).execute()
        return result.get("messages", [])

    def get_message(self, message_id: str) -> GmailMessage:
        """Fetch full message details for a given message ID."""
        svc = self._ensure_service()
        msg = svc.users().messages().get(userId="me", id=message_id, format="full").execute()
        return _parse_message(msg)

    def get_thread(self, thread_id: str) -> list[GmailMessage]:
        """Fetch the messages in a Gmail thread."""
        svc = self._ensure_service()
        thread = svc.users().threads().get(userId="me", id=thread_id, format="full").execute()
        return [_parse_message(item) for item in thread.get("messages", [])]

    def list_labels(self) -> list[dict[str, Any]]:
        """Return all Gmail labels for the authenticated account."""
        svc = self._ensure_service()
        result = svc.users().labels().list(userId="me").execute()
        return result.get("labels", [])

    def send_message(
        self, to: str, subject: str, body: str, *, sender: str = "me"
    ) -> dict[str, Any]:
        """Send a plain-text email.

        NOTE: Requires gmail.send scope and ProactivityLevel >= ASSISTANT or explicit --force.
        """
        import email.mime.text

        svc = self._ensure_service()
        mime_msg = email.mime.text.MIMEText(body)
        mime_msg["to"] = to
        mime_msg["from"] = sender
        mime_msg["subject"] = subject
        raw = base64.urlsafe_b64encode(mime_msg.as_bytes()).decode()
        result = svc.users().messages().send(userId="me", body={"raw": raw}).execute()
        logger.info("Sent message to %s, id=%s", to, result.get("id"))
        return result

    def get_profile(self) -> dict[str, Any]:
        """Return the authenticated user's Gmail profile."""
        svc = self._ensure_service()
        return svc.users().getProfile(userId="me").execute()


def _parse_message(raw: dict[str, Any]) -> GmailMessage:
    """Parse a full Gmail API message into a GmailMessage."""
    headers = {h["name"].lower(): h["value"] for h in raw.get("payload", {}).get("headers", [])}
    body_text = _extract_body(raw.get("payload", {}))
    return GmailMessage(
        id=raw.get("id", ""),
        thread_id=raw.get("threadId", ""),
        subject=headers.get("subject", "(no subject)"),
        sender=headers.get("from", ""),
        recipient=headers.get("to", ""),
        date=headers.get("date", ""),
        snippet=raw.get("snippet", ""),
        body_text=body_text,
        labels=raw.get("labelIds", []),
    )


def _extract_body(payload: dict[str, Any]) -> str:
    """Recursively extract plain-text body from a Gmail message payload."""
    mime_type = payload.get("mimeType", "")

    if mime_type == "text/plain":
        data = payload.get("body", {}).get("data", "")
        if data:
            return base64.urlsafe_b64decode(data + "==").decode("utf-8", errors="replace")

    for part in payload.get("parts", []):
        text = _extract_body(part)
        if text:
            return text

    return ""
