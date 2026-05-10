from __future__ import annotations

from datetime import UTC, datetime

from brain.apple.index_store import AppleMailIndexStore
from brain.apple.models import LocalMailMessage, LocalPerson
from brain.config import get_settings


def test_apple_mail_index_store_upsert_and_search(test_env) -> None:
    settings = get_settings()
    store = AppleMailIndexStore(settings.paths.db_path)
    msg = LocalMailMessage(
        message_id="msg_1",
        stable_ref="acc/inbox/msg_1",
        account_name="Work Exchange",
        mailbox="Inbox",
        subject="Architecture review prep",
        sender=LocalPerson(email="pm@example.com", display_name="PM"),
        received_at=datetime(2026, 3, 8, tzinfo=UTC),
        unread=True,
        body_preview="Review the migration and rollout notes",
        body_text="Review the migration and rollout notes before the meeting.",
        source_mode="native",
    )
    assert store.upsert_messages([msg]) == 1
    results = store.search("migration", unread_only=True, limit=5)
    assert len(results) == 1
    assert results[0].message_id == "msg_1"
    status = store.status()
    assert int(status["total_messages"]) >= 1


def test_apple_mail_index_store_filters_flagged_messages(test_env) -> None:
    settings = get_settings()
    store = AppleMailIndexStore(settings.paths.db_path)
    flagged = LocalMailMessage(
        message_id="msg_flagged",
        stable_ref="acc/inbox/msg_flagged",
        account_name="Work Exchange",
        mailbox="Inbox",
        subject="Flagged prep",
        sender=LocalPerson(email="pm@example.com"),
        received_at=datetime(2026, 3, 9, tzinfo=UTC),
        flagged=True,
        body_preview="flagged message",
        source_mode="native",
    )
    unflagged = LocalMailMessage(
        message_id="msg_plain",
        stable_ref="acc/inbox/msg_plain",
        account_name="Work Exchange",
        mailbox="Inbox",
        subject="Plain prep",
        sender=LocalPerson(email="pm@example.com"),
        received_at=datetime(2026, 3, 9, tzinfo=UTC),
        flagged=False,
        body_preview="plain message",
        source_mode="native",
    )
    assert store.upsert_messages([flagged, unflagged]) == 2
    results = store.search("", flagged_only=True, limit=10)
    assert [item.message_id for item in results] == ["msg_flagged"]
