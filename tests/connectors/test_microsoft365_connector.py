"""Tests for the Microsoft 365 Graph connector."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from brain.connectors.microsoft365 import (
    Microsoft365Connector,
    microsoft365_status_snapshot,
    write_items_to_vault,
)


def test_microsoft365_sync_normalizes_graph_sources(monkeypatch) -> None:
    monkeypatch.setenv("TEST_M365_TOKEN", "token")
    calls: list[dict[str, Any]] = []

    def fake_request(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        path = kwargs["path_or_url"]
        if path == "/me/mailFolders/inbox/messages":
            return {
                "status_code": 200,
                "json": {
                    "value": [
                        {
                            "id": "msg1",
                            "subject": "Roadmap decision",
                            "bodyPreview": "Ship the connector.",
                            "receivedDateTime": "2026-05-20T10:00:00Z",
                            "from": {
                                "emailAddress": {
                                    "name": "PM",
                                    "address": "pm@example.com",
                                }
                            },
                            "webLink": "https://outlook.office.com/mail/msg1",
                        }
                    ]
                },
            }
        if path == "/me/calendar/calendarView":
            return {
                "status_code": 200,
                "json": {
                    "value": [
                        {
                            "id": "evt1",
                            "subject": "Planning sync",
                            "bodyPreview": "Discuss rollout.",
                            "start": {"dateTime": "2026-05-21T09:00:00", "timeZone": "UTC"},
                            "end": {"dateTime": "2026-05-21T09:30:00", "timeZone": "UTC"},
                            "webLink": "https://outlook.office.com/calendar/evt1",
                        }
                    ]
                },
            }
        if path == "/me/drive/root/delta":
            return {
                "status_code": 200,
                "json": {
                    "value": [
                        {
                            "id": "file1",
                            "name": "Spec.docx",
                            "size": 100,
                            "file": {"mimeType": "application/vnd.openxmlformats"},
                            "webUrl": "https://contoso.sharepoint.com/spec",
                        },
                        {"id": "folder1", "name": "Archive", "folder": {}},
                    ]
                },
            }
        if path == "/me/chats":
            return {
                "status_code": 200,
                "json": {"value": [{"id": "chat1", "topic": "Launch", "chatType": "group"}]},
            }
        if path == "/chats/chat1/messages":
            return {
                "status_code": 200,
                "json": {
                    "value": [
                        {
                            "id": "chatmsg1",
                            "createdDateTime": "2026-05-21T10:00:00Z",
                            "body": {"content": "<p>Ready for review</p>"},
                            "from": {"user": {"displayName": "Ada"}},
                        }
                    ]
                },
            }
        if path == "/teams/team1/channels/channel1/messages":
            return {
                "status_code": 200,
                "json": {
                    "value": [
                        {
                            "id": "chanmsg1",
                            "createdDateTime": "2026-05-21T11:00:00Z",
                            "body": {"content": "Channel update"},
                        }
                    ]
                },
            }
        return {"status_code": 404, "json": {"error": "unexpected"}}

    connector = Microsoft365Connector(token_env="TEST_M365_TOKEN", request_fn=fake_request)
    result = connector.sync(
        sources=("mail", "calendar", "files", "teams"),
        mail_limit=5,
        calendar_limit=5,
        drive_limit=5,
        chats_limit=1,
        chat_messages_per_chat=1,
        team_channel_ids=("team1/channel1",),
        channel_messages_per_channel=1,
    )

    assert result.errors == []
    assert result.counts == {"mail": 1, "calendar": 1, "files": 1, "teams": 2}
    assert [item.source_kind for item in result.items] == [
        "mail",
        "calendar",
        "files",
        "teams",
        "teams",
    ]
    assert "Bearer token" == calls[0]["headers"]["Authorization"]
    assert "Ship the connector" in result.items[0].content
    assert "Spec.docx" in result.items[2].content
    assert "Ready for review" in result.items[3].content


def test_microsoft365_write_items_to_vault(tmp_path: Path) -> None:
    paths = write_items_to_vault(
        [
            _item(
                title="Roadmap decision",
                content="# Roadmap decision\n\nShip it.",
                source_id="mail_msg1",
                source_kind="mail",
            )
        ],
        tmp_path,
    )

    assert len(paths) == 1
    text = paths[0].read_text(encoding="utf-8")
    assert "connector: microsoft365" in text
    assert "Roadmap decision" in text


def test_microsoft365_status_uses_configured_token(monkeypatch) -> None:
    monkeypatch.setenv("M365_GRAPH_TOKEN", "token")

    snapshot = microsoft365_status_snapshot()

    assert snapshot["ok"] is True
    assert snapshot["token_env"] == "M365_GRAPH_TOKEN"
    assert snapshot["token_source"] == "env"


def _item(
    *,
    title: str,
    content: str,
    source_id: str,
    source_kind: str,
):
    from brain.connectors.microsoft365 import Microsoft365IngestItem

    return Microsoft365IngestItem(
        title=title,
        content=content,
        source_id=source_id,
        source_url="https://example.com",
        source_kind=source_kind,
    )
