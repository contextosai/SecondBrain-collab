"""Slack connector — send messages and listen via Socket Mode.

Bot token stored via env var SLACK_BOT_TOKEN (or SLACK_APP_TOKEN for Socket Mode).
Tokens can also be persisted in ~/.config/secondbrain/keys.env.

Usage::

    connector = SlackConnector.from_env()
    connector.send_message("#general", "Hello from SecondBrain!")

    # Socket Mode listen (blocking)
    def handler(event):
        return "Got it: " + event.get("text", "")
    connector.listen(handler)
"""

from __future__ import annotations

import logging
import os
from typing import Any, Callable

logger = logging.getLogger(__name__)

_MISSING_SDK = "Slack connector requires slack-sdk.\nInstall with:  pip install slack-sdk"

try:
    from slack_sdk import WebClient

    _SLACK_AVAILABLE = True
except ImportError:
    _SLACK_AVAILABLE = False

try:
    from slack_sdk.socket_mode import SocketModeClient
    from slack_sdk.socket_mode.response import SocketModeResponse

    _SOCKET_MODE_AVAILABLE = True
except ImportError:
    _SOCKET_MODE_AVAILABLE = False


class SlackAuthError(Exception):
    """Raised when Slack authentication fails or token is missing."""


class SlackConnector:
    """Send and receive Slack messages via the Slack Web API + Socket Mode."""

    def __init__(
        self,
        bot_token: str | None = None,
        app_token: str | None = None,
    ) -> None:
        self._bot_token = bot_token or os.environ.get("SLACK_BOT_TOKEN", "")
        self._app_token = app_token or os.environ.get("SLACK_APP_TOKEN", "")
        self._client: Any = None

    @classmethod
    def from_settings(cls, settings: Any) -> "SlackConnector":
        bot_token = os.environ.get(settings.bot_token_env, "")
        app_token = os.environ.get(settings.app_token_env, "")
        return cls(bot_token=bot_token, app_token=app_token)

    @classmethod
    def from_env(cls) -> "SlackConnector":
        return cls()

    def _ensure_client(self) -> Any:
        if not _SLACK_AVAILABLE:
            raise ImportError(_MISSING_SDK)
        if not self._bot_token:
            raise SlackAuthError(
                "Slack bot token is missing.\n"
                "Set SLACK_BOT_TOKEN in your environment or run: sb slack auth"
            )
        if self._client is None:
            self._client = WebClient(token=self._bot_token)
        return self._client

    def send_message(self, channel: str, text: str) -> dict[str, Any]:
        """Post a message to a Slack channel or DM.

        NOTE: Requires ProactivityLevel >= ASSISTANT or explicit --force.
        """
        client = self._ensure_client()
        try:
            response = client.chat_postMessage(channel=channel, text=text)
            logger.info("Sent Slack message to %s", channel)
            return dict(response.data)
        except Exception as exc:
            if _SLACK_AVAILABLE:
                from slack_sdk.errors import SlackApiError as _E

                if isinstance(exc, _E):
                    raise SlackAuthError(f"Slack API error: {exc.response['error']}") from exc
            raise

    def get_channels(self, types: str = "public_channel,private_channel") -> list[dict[str, Any]]:
        """Return a list of channels the bot is in."""
        client = self._ensure_client()
        result = client.conversations_list(types=types)
        return result.get("channels", [])

    def get_messages(self, channel: str, limit: int = 20) -> list[dict[str, Any]]:
        """Fetch recent messages from a channel."""
        client = self._ensure_client()
        result = client.conversations_history(channel=channel, limit=limit)
        return result.get("messages", [])

    def listen(self, handler: Callable[[dict[str, Any]], str | None]) -> None:
        """Start Socket Mode listener (blocking).

        The handler receives a message payload dict and optionally returns
        a reply string. If it returns a string, the bot replies in the same channel.

        Requires SLACK_APP_TOKEN env var (xapp- token) for Socket Mode.
        """
        if not _SLACK_AVAILABLE or not _SOCKET_MODE_AVAILABLE:
            raise ImportError(_MISSING_SDK)
        if not self._app_token:
            raise SlackAuthError(
                "Slack app-level token (xapp-...) is missing for Socket Mode.\n"
                "Set SLACK_APP_TOKEN in your environment or run: sb slack auth"
            )
        web_client = self._ensure_client()
        sm_client = SocketModeClient(
            app_token=self._app_token,
            web_client=web_client,
        )

        def _on_event(client: Any, req: Any) -> None:
            if req.type == "events_api":
                # Acknowledge immediately
                client.send_socket_mode_response(SocketModeResponse(envelope_id=req.envelope_id))
                event = req.payload.get("event", {})
                if event.get("type") != "message" or event.get("subtype"):
                    return
                reply = handler(event)
                if reply:
                    channel = event.get("channel", "")
                    thread_ts = event.get("ts", "")
                    web_client.chat_postMessage(channel=channel, text=reply, thread_ts=thread_ts)

        sm_client.socket_mode_request_listeners.append(_on_event)
        logger.info("Starting Slack Socket Mode listener...")
        sm_client.connect()
        # Block forever
        import threading

        threading.Event().wait()
