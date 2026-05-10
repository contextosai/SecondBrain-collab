from __future__ import annotations

from datetime import UTC, datetime

from brain.apple.models import LocalMailMessage, LocalPerson, ProviderHealth


def test_local_mail_message_model_defaults() -> None:
    msg = LocalMailMessage(
        message_id="msg_1",
        stable_ref="acc/inbox/msg_1",
        subject="Hello",
        sender=LocalPerson(email="a@example.com"),
        received_at=datetime(2026, 3, 8, tzinfo=UTC),
        source_mode="native",
    )
    assert msg.unread is False
    assert msg.flagged is False
    assert msg.body_preview == ""
    assert msg.sender.email == "a@example.com"


def test_provider_health_accepts_issues() -> None:
    health = ProviderHealth(provider="fallback", state="unavailable", issues=[])
    assert health.provider == "fallback"
    assert health.state == "unavailable"
