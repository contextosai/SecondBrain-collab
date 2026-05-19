"""Tests for brain.connectors.gmail.GmailConnector (all mocked, no real API calls)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch


def test_parse_message():
    from brain.connectors.gmail import _parse_message

    raw = {
        "id": "abc123",
        "threadId": "thread1",
        "snippet": "Hello there",
        "labelIds": ["INBOX", "UNREAD"],
        "payload": {
            "headers": [
                {"name": "Subject", "value": "Test Subject"},
                {"name": "From", "value": "alice@example.com"},
                {"name": "To", "value": "bob@example.com"},
                {"name": "Date", "value": "Mon, 6 Apr 2026 09:00:00 +0000"},
            ],
            "mimeType": "text/plain",
            "body": {"data": "SGVsbG8gV29ybGQ="},  # "Hello World" base64
        },
    }
    msg = _parse_message(raw)
    assert msg.id == "abc123"
    assert msg.subject == "Test Subject"
    assert msg.sender == "alice@example.com"
    assert msg.snippet == "Hello there"
    assert "Hello World" in msg.body_text


def test_extract_body_nested():
    import base64

    from brain.connectors.gmail import _extract_body

    text = base64.urlsafe_b64encode(b"Nested body").decode()
    payload = {
        "mimeType": "multipart/alternative",
        "parts": [
            {
                "mimeType": "text/plain",
                "body": {"data": text},
            }
        ],
    }
    result = _extract_body(payload)
    assert "Nested body" in result


def test_extract_body_empty():
    from brain.connectors.gmail import _extract_body

    assert _extract_body({}) == ""


def test_connector_from_settings():
    from unittest.mock import MagicMock

    from brain.connectors.gmail import GmailConnector

    settings = MagicMock()
    settings.credentials_path = Path("/tmp/creds.json")
    settings.token_path = Path("/tmp/token.json")
    settings.scopes = ["https://www.googleapis.com/auth/gmail.readonly"]

    connector = GmailConnector.from_settings(settings)
    assert connector._credentials_path == Path("/tmp/creds.json")
    assert connector._token_path == Path("/tmp/token.json")


def test_list_messages_mocked(tmp_path):
    from brain.connectors.gmail import GmailConnector

    connector = GmailConnector(
        credentials_path=tmp_path / "creds.json",
        token_path=tmp_path / "token.json",
    )

    mock_service = MagicMock()
    mock_service.users().messages().list().execute.return_value = {
        "messages": [{"id": "msg1", "threadId": "t1"}, {"id": "msg2", "threadId": "t2"}]
    }
    connector._service = mock_service

    msgs = connector.list_messages(max_results=5)
    assert len(msgs) == 2
    assert msgs[0]["id"] == "msg1"


def test_list_labels_mocked(tmp_path):
    from brain.connectors.gmail import GmailConnector

    connector = GmailConnector(
        credentials_path=tmp_path / "creds.json",
        token_path=tmp_path / "token.json",
    )
    mock_service = MagicMock()
    mock_service.users().labels().list().execute.return_value = {
        "labels": [{"id": "INBOX", "name": "INBOX"}, {"id": "SENT", "name": "SENT"}]
    }
    connector._service = mock_service
    labels = connector.list_labels()
    assert len(labels) == 2


def test_import_error_without_sdk(tmp_path):
    """Connector raises ImportError if google-api-python-client not installed."""
    import importlib
    import sys

    # Temporarily hide googleapiclient
    with patch.dict(sys.modules, {"googleapiclient": None, "googleapiclient.discovery": None}):
        from brain.connectors import gmail as _gmail_mod

        importlib.reload(_gmail_mod)
        connector = _gmail_mod.GmailConnector(
            credentials_path=tmp_path / "creds.json",
            token_path=tmp_path / "token.json",
        )
        import pytest

        with pytest.raises(ImportError):
            connector._ensure_service()
