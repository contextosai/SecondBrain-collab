"""Discord connector — send messages via webhook and listen via bot.

Two modes:
  Webhook (send only): POST to a Discord webhook URL — no bot token needed.
  Bot mode (send + listen): uses discord.py library with a bot token.

Usage (webhook)::

    connector = DiscordConnector.from_webhook(url="https://discord.com/api/webhooks/...")
    connector.send_message("Hello from SecondBrain!")

Usage (bot)::

    connector = DiscordConnector.from_bot_token("MTk4NjIw...")
    connector.listen(handler)
"""

from __future__ import annotations

import logging
import os
from typing import Any, Callable

logger = logging.getLogger(__name__)

CONNECTOR_NAME = "discord"

_MISSING_HTTPX = "Discord webhook requires httpx. Install with: pip install httpx"
_MISSING_DISCORD = (
    "Discord bot listener requires discord.py.\nInstall with:  pip install discord.py"
)

try:
    import httpx as _httpx

    _HTTPX_AVAILABLE = True
except ImportError:
    _HTTPX_AVAILABLE = False

try:
    import discord as _discord

    _DISCORD_AVAILABLE = True
except ImportError:
    _DISCORD_AVAILABLE = False


class DiscordAuthError(Exception):
    pass


class DiscordConnector:
    """Send Discord messages via webhook or bot token."""

    def __init__(
        self,
        webhook_url: str | None = None,
        bot_token: str | None = None,
    ) -> None:
        self._webhook_url = webhook_url or os.environ.get("DISCORD_WEBHOOK_URL", "")
        self._bot_token = bot_token or os.environ.get("DISCORD_BOT_TOKEN", "")

    @classmethod
    def from_webhook(cls, url: str | None = None) -> "DiscordConnector":
        return cls(webhook_url=url or os.environ.get("DISCORD_WEBHOOK_URL", ""))

    @classmethod
    def from_bot_token(cls, token: str | None = None) -> "DiscordConnector":
        return cls(bot_token=token or os.environ.get("DISCORD_BOT_TOKEN", ""))

    @classmethod
    def from_settings(cls, settings: Any) -> "DiscordConnector":
        webhook = os.environ.get(settings.webhook_env, "")
        token = os.environ.get(settings.bot_token_env, "")
        return cls(webhook_url=webhook, bot_token=token)

    # ------------------------------------------------------------------
    # Webhook send (httpx, no heavy deps)
    # ------------------------------------------------------------------

    def send_message(
        self,
        content: str,
        *,
        username: str = "SecondBrain",
        channel_id: str | None = None,
    ) -> dict[str, Any]:
        """Send a message.

        If a webhook URL is configured, uses that (simple, no bot needed).
        Otherwise falls back to bot token + channel_id.
        """
        if self._webhook_url:
            return self._send_webhook(content, username=username)
        if self._bot_token and channel_id:
            return self._send_bot(content, channel_id=channel_id)
        raise DiscordAuthError(
            "No Discord webhook URL or bot token configured.\n"
            "Set DISCORD_WEBHOOK_URL or DISCORD_BOT_TOKEN + channel_id."
        )

    def _send_webhook(self, content: str, *, username: str = "SecondBrain") -> dict[str, Any]:
        if not _HTTPX_AVAILABLE:
            raise ImportError(_MISSING_HTTPX)
        # Discord webhook limit is 2000 chars
        payload: dict[str, Any] = {"content": content[:2000], "username": username}
        resp = _httpx.post(self._webhook_url, json=payload, timeout=15)
        resp.raise_for_status()
        # Webhook returns 204 No Content on success
        return {"status": resp.status_code}

    def _send_bot(self, content: str, *, channel_id: str) -> dict[str, Any]:
        if not _HTTPX_AVAILABLE:
            raise ImportError(_MISSING_HTTPX)
        url = f"https://discord.com/api/v10/channels/{channel_id}/messages"
        headers = {"Authorization": f"Bot {self._bot_token}", "Content-Type": "application/json"}
        resp = _httpx.post(url, json={"content": content[:2000]}, headers=headers, timeout=15)
        resp.raise_for_status()
        return resp.json()

    # ------------------------------------------------------------------
    # Bot listen (discord.py, optional heavy dep)
    # ------------------------------------------------------------------

    def listen(self, handler: Callable[[dict[str, Any]], str | None]) -> None:
        """Start a Discord bot and listen for messages (blocking).

        The handler receives a message dict and optionally returns a reply string.
        Requires DISCORD_BOT_TOKEN and discord.py installed.
        """
        if not _DISCORD_AVAILABLE:
            raise ImportError(_MISSING_DISCORD)
        if not self._bot_token:
            raise DiscordAuthError(
                "Discord bot token missing.\nSet DISCORD_BOT_TOKEN or run: sb discord auth"
            )

        intents = _discord.Intents.default()
        intents.message_content = True
        client = _discord.Client(intents=intents)

        @client.event
        async def on_ready() -> None:
            logger.info("Discord bot ready as %s", client.user)

        @client.event
        async def on_message(message: Any) -> None:
            if message.author == client.user:
                return
            payload = {
                "content": message.content,
                "author": str(message.author),
                "channel_id": str(message.channel.id),
                "guild_id": str(message.guild.id) if message.guild else "",
            }
            reply = handler(payload)
            if reply:
                await message.channel.send(reply[:2000])

        logger.info("Starting Discord bot listener...")
        client.run(self._bot_token)

    def test_webhook(self) -> bool:
        """Send a test ping via webhook. Returns True on success."""
        try:
            self._send_webhook("✅ SecondBrain heartbeat connected.")
            return True
        except Exception as exc:
            logger.debug("Webhook test failed: %s", exc)
            return False
