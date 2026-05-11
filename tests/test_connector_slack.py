"""Tests for brain.connectors.slack.SlackConnector (all mocked)."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest


def test_from_env_picks_up_token(monkeypatch):
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test-token")
    from brain.connectors.slack import SlackConnector

    connector = SlackConnector.from_env()
    assert connector._bot_token == "xoxb-test-token"


def test_from_settings():
    from brain.connectors.slack import SlackConnector

    settings = MagicMock()
    settings.bot_token_env = "SLACK_BOT_TOKEN"
    settings.app_token_env = "SLACK_APP_TOKEN"

    import os

    with patch.dict(os.environ, {"SLACK_BOT_TOKEN": "xoxb-bot", "SLACK_APP_TOKEN": "xapp-app"}):
        connector = SlackConnector.from_settings(settings)
    assert connector._bot_token == "xoxb-bot"
    assert connector._app_token == "xapp-app"


def test_send_message_mocked(monkeypatch):
    """Test send_message when slack-sdk is available (mocked)."""
    from brain.connectors import slack as slack_mod

    mock_client_cls = MagicMock()
    mock_client_instance = MagicMock()
    mock_client_instance.chat_postMessage.return_value.data = {"ts": "12345", "ok": True}
    mock_client_cls.return_value = mock_client_instance

    with (
        patch.object(slack_mod, "_SLACK_AVAILABLE", True),
        patch.object(slack_mod, "WebClient", mock_client_cls, create=True),
    ):
        connector = slack_mod.SlackConnector(bot_token="xoxb-test")
        connector.send_message("#general", "Hello!")
        mock_client_instance.chat_postMessage.assert_called_once_with(
            channel="#general", text="Hello!"
        )


def test_missing_token_raises_auth_error():
    from brain.connectors import slack as slack_mod
    from brain.connectors.slack import SlackAuthError

    mock_client_cls = MagicMock()

    with (
        patch.object(slack_mod, "_SLACK_AVAILABLE", True),
        patch.object(slack_mod, "WebClient", mock_client_cls, create=True),
    ):
        connector = slack_mod.SlackConnector(bot_token="")
        with pytest.raises(SlackAuthError, match="bot token is missing"):
            connector._ensure_client()


def test_get_channels_mocked():
    from brain.connectors import slack as slack_mod

    mock_client_cls = MagicMock()
    mock_client_instance = MagicMock()
    mock_client_instance.conversations_list.return_value = {
        "channels": [
            {"id": "C001", "name": "general", "num_members": 50},
            {"id": "C002", "name": "random", "num_members": 10},
        ]
    }
    mock_client_cls.return_value = mock_client_instance

    with (
        patch.object(slack_mod, "_SLACK_AVAILABLE", True),
        patch.object(slack_mod, "WebClient", mock_client_cls, create=True),
    ):
        connector = slack_mod.SlackConnector(bot_token="xoxb-test")
        chs = connector.get_channels()
        assert len(chs) == 2
        assert chs[0]["name"] == "general"


def test_get_messages_mocked():
    from brain.connectors import slack as slack_mod

    mock_client_cls = MagicMock()
    mock_client_instance = MagicMock()
    mock_client_instance.conversations_history.return_value = {
        "messages": [
            {"ts": "1", "text": "Hello"},
            {"ts": "2", "text": "World"},
        ]
    }
    mock_client_cls.return_value = mock_client_instance

    with (
        patch.object(slack_mod, "_SLACK_AVAILABLE", True),
        patch.object(slack_mod, "WebClient", mock_client_cls, create=True),
    ):
        connector = slack_mod.SlackConnector(bot_token="xoxb-test")
        msgs = connector.get_messages("C001", limit=10)
        assert len(msgs) == 2


def test_import_error_without_sdk():
    """Connector raises ImportError if slack-sdk is not installed."""
    from brain.connectors import slack as slack_mod

    with patch.object(slack_mod, "_SLACK_AVAILABLE", False):
        connector = slack_mod.SlackConnector(bot_token="xoxb-test")
        with pytest.raises(ImportError):
            connector._ensure_client()
