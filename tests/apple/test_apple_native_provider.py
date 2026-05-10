from __future__ import annotations

from datetime import UTC, datetime

from brain.apple.providers.native import NativeAppleDataProvider


def test_native_provider_list_reminders_uses_eventkit_bridge(monkeypatch) -> None:
    calls: list[tuple[str, ...]] = []

    def _fake_bridge(*args: str):
        calls.append(args)
        return {
            "reminders": [
                {
                    "reminder_id": "rem_1",
                    "stable_ref": "Personal/rem_1",
                    "list_name": "Personal",
                    "title": "Ship reminder bridge",
                    "notes": "Move reminders off JXA",
                    "due_at": "2026-03-23T00:00:00+00:00",
                    "completed": False,
                    "completed_at": None,
                }
            ]
        }

    monkeypatch.setattr("brain.apple.providers.native._run_eventkit_bridge", _fake_bridge)
    provider = NativeAppleDataProvider()

    reminders = provider.list_reminders(
        list_names=["Personal"],
        include_completed=False,
        due_before=datetime(2026, 3, 31, tzinfo=UTC),
        limit=5,
    )

    assert len(reminders) == 1
    assert reminders[0].title == "Ship reminder bridge"
    assert calls == [
        (
            "list_reminders",
            "Personal",
            "false",
            "2026-03-31T00:00:00+00:00",
            "5",
        )
    ]


def test_native_provider_get_reminder_uses_eventkit_bridge(monkeypatch) -> None:
    calls: list[tuple[str, ...]] = []

    def _fake_bridge(*args: str):
        calls.append(args)
        return {
            "reminder": {
                "reminder_id": "rem_1",
                "stable_ref": "Personal/rem_1",
                "list_name": "Personal",
                "title": "Ship reminder bridge",
                "notes": "Move reminders off JXA",
                "due_at": "2026-03-23T00:00:00+00:00",
                "completed": False,
                "completed_at": None,
            }
        }

    monkeypatch.setattr("brain.apple.providers.native._run_eventkit_bridge", _fake_bridge)
    provider = NativeAppleDataProvider()

    reminder = provider.get_reminder("Personal/rem_1")

    assert reminder is not None
    assert reminder.reminder_id == "rem_1"
    assert calls == [("get_reminder", "Personal/rem_1")]
