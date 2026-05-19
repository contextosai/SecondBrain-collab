"""Tests for brain.connectors.discord.DiscordConnector (all mocked)."""

from __future__ import annotations

import os
from unittest.mock import MagicMock, patch

import pytest

pytestmark = [pytest.mark.slow]


# ---------------------------------------------------------------------------
# DiscordConnector init / from_* constructors
# ---------------------------------------------------------------------------


def test_from_webhook_explicit_url():
    from brain.connectors.discord import DiscordConnector

    c = DiscordConnector.from_webhook(url="https://discord.com/api/webhooks/123/abc")
    assert c._webhook_url == "https://discord.com/api/webhooks/123/abc"


def test_from_webhook_env(monkeypatch):
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://discord.com/api/webhooks/env/token")
    from brain.connectors.discord import DiscordConnector

    c = DiscordConnector.from_webhook()
    assert c._webhook_url == "https://discord.com/api/webhooks/env/token"


def test_from_bot_token_explicit():
    from brain.connectors.discord import DiscordConnector

    c = DiscordConnector.from_bot_token(token="my-bot-token")
    assert c._bot_token == "my-bot-token"


def test_from_bot_token_env(monkeypatch):
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "env-bot-token")
    from brain.connectors.discord import DiscordConnector

    c = DiscordConnector.from_bot_token()
    assert c._bot_token == "env-bot-token"


def test_from_settings():
    from brain.connectors.discord import DiscordConnector

    settings = MagicMock()
    settings.webhook_env = "DISCORD_WEBHOOK_URL"
    settings.bot_token_env = "DISCORD_BOT_TOKEN"

    with patch.dict(
        os.environ, {"DISCORD_WEBHOOK_URL": "https://wh/1", "DISCORD_BOT_TOKEN": "bt-123"}
    ):
        c = DiscordConnector.from_settings(settings)
    assert c._webhook_url == "https://wh/1"
    assert c._bot_token == "bt-123"


# ---------------------------------------------------------------------------
# send_message — webhook path
# ---------------------------------------------------------------------------


def test_send_message_webhook_success():
    from brain.connectors import discord as discord_mod

    mock_httpx = MagicMock()
    mock_resp = MagicMock()
    mock_resp.status_code = 204
    mock_httpx.post.return_value = mock_resp

    with (
        patch.object(discord_mod, "_HTTPX_AVAILABLE", True),
        patch.object(discord_mod, "_httpx", mock_httpx, create=True),
    ):
        c = discord_mod.DiscordConnector(webhook_url="https://discord.com/api/webhooks/x/y")
        result = c.send_message("Hello!")
        mock_httpx.post.assert_called_once()
        call_kwargs = mock_httpx.post.call_args
        assert call_kwargs[1]["json"]["content"] == "Hello!"
        assert result == {"status": 204}


def test_send_message_truncates_to_2000():
    from brain.connectors import discord as discord_mod

    mock_httpx = MagicMock()
    mock_resp = MagicMock()
    mock_resp.status_code = 204
    mock_httpx.post.return_value = mock_resp

    with (
        patch.object(discord_mod, "_HTTPX_AVAILABLE", True),
        patch.object(discord_mod, "_httpx", mock_httpx, create=True),
    ):
        c = discord_mod.DiscordConnector(webhook_url="https://discord.com/api/webhooks/x/y")
        long_msg = "A" * 3000
        c.send_message(long_msg)
        sent = mock_httpx.post.call_args[1]["json"]["content"]
        assert len(sent) == 2000


def test_send_message_no_creds_raises():
    from brain.connectors.discord import DiscordAuthError, DiscordConnector

    c = DiscordConnector(webhook_url="", bot_token="")
    with pytest.raises(DiscordAuthError):
        c.send_message("test")


def test_send_message_missing_httpx_raises():
    from brain.connectors import discord as discord_mod

    with patch.object(discord_mod, "_HTTPX_AVAILABLE", False):
        c = discord_mod.DiscordConnector(webhook_url="https://wh/1")
        with pytest.raises(ImportError, match="httpx"):
            c.send_message("test")


# ---------------------------------------------------------------------------
# send_message — bot path
# ---------------------------------------------------------------------------


def test_send_bot_success():
    from brain.connectors import discord as discord_mod

    mock_httpx = MagicMock()
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"id": "msg-123"}
    mock_httpx.post.return_value = mock_resp

    with (
        patch.object(discord_mod, "_HTTPX_AVAILABLE", True),
        patch.object(discord_mod, "_httpx", mock_httpx, create=True),
    ):
        c = discord_mod.DiscordConnector(webhook_url="", bot_token="bot-tok")
        result = c.send_message("Hello!", channel_id="999")
        assert result == {"id": "msg-123"}
        url = mock_httpx.post.call_args[0][0]
        assert "999" in url


# ---------------------------------------------------------------------------
# test_webhook
# ---------------------------------------------------------------------------


def test_test_webhook_success():
    from brain.connectors import discord as discord_mod

    mock_httpx = MagicMock()
    mock_resp = MagicMock()
    mock_resp.status_code = 204
    mock_httpx.post.return_value = mock_resp

    with (
        patch.object(discord_mod, "_HTTPX_AVAILABLE", True),
        patch.object(discord_mod, "_httpx", mock_httpx, create=True),
    ):
        c = discord_mod.DiscordConnector(webhook_url="https://wh/1")
        assert c.test_webhook() is True


def test_test_webhook_failure():
    from brain.connectors import discord as discord_mod

    mock_httpx = MagicMock()
    mock_httpx.post.side_effect = Exception("network error")

    with (
        patch.object(discord_mod, "_HTTPX_AVAILABLE", True),
        patch.object(discord_mod, "_httpx", mock_httpx, create=True),
    ):
        c = discord_mod.DiscordConnector(webhook_url="https://wh/1")
        assert c.test_webhook() is False


# ---------------------------------------------------------------------------
# listen — discord.py path
# ---------------------------------------------------------------------------


def test_listen_missing_library_raises():
    from brain.connectors import discord as discord_mod

    with patch.object(discord_mod, "_DISCORD_AVAILABLE", False):
        c = discord_mod.DiscordConnector(bot_token="tok")
        with pytest.raises(ImportError, match="discord.py"):
            c.listen(lambda evt: None)


def test_listen_no_token_raises():
    from brain.connectors import discord as discord_mod
    from brain.connectors.discord import DiscordAuthError

    with patch.object(discord_mod, "_DISCORD_AVAILABLE", True):
        c = discord_mod.DiscordConnector(bot_token="")
        with pytest.raises(DiscordAuthError, match="bot token"):
            c.listen(lambda evt: None)
