"""Tests for brain.profile.model.UserProfile and load_profile."""

from __future__ import annotations

from pathlib import Path


def _write_user_md(vault: Path, content: str) -> None:
    path = vault / "USER.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


_FULL_PROFILE = """\
---
name: Alice Smith
email: alice@example.com
timezone: America/Los_Angeles
team: Engineering
accounts:
  github: alicesmith
  gmail: alice@gmail.com
  slack: U01234
gcal_calendars:
  - primary
  - work
slack_channels:
  - general
slack_briefing_channel: general
preferences:
  communication:
    answer_style: concise
    output_format: bullets
  heartbeat:
    include_sections:
      - calendar
      - tasks
      - priorities
    priorities_first: true
---

# About Alice
"""


def test_load_full_profile(tmp_path):
    from brain.profile.model import load_profile

    _write_user_md(tmp_path, _FULL_PROFILE)
    profile = load_profile(tmp_path)
    assert profile.name == "Alice Smith"
    assert profile.email == "alice@example.com"
    assert profile.timezone == "America/Los_Angeles"
    assert profile.team == "Engineering"
    assert profile.accounts["github"] == "alicesmith"
    assert "primary" in profile.gcal_calendars
    assert "work" in profile.gcal_calendars
    assert profile.slack_briefing_channel == "general"
    assert profile.preferences["communication"]["answer_style"] == "concise"
    assert profile.preferences["heartbeat"]["include_sections"] == [
        "calendar",
        "tasks",
        "priorities",
    ]


def test_load_missing_file_returns_default(tmp_path):
    from brain.profile.model import load_profile

    profile = load_profile(tmp_path)
    assert profile.name == ""
    assert profile.email == ""
    assert profile.timezone == "UTC"
    assert profile.accounts == {}


def test_display_name_uses_name(tmp_path):
    from brain.profile.model import load_profile

    _write_user_md(tmp_path, _FULL_PROFILE)
    profile = load_profile(tmp_path)
    assert profile.display_name == "Alice Smith"


def test_display_name_falls_back_to_email(tmp_path):
    from brain.profile.model import UserProfile

    profile = UserProfile(email="test@example.com")
    assert profile.display_name == "test@example.com"


def test_display_name_fallback_to_user(tmp_path):
    from brain.profile.model import UserProfile

    profile = UserProfile()
    assert profile.display_name == "User"


def test_gmail_address_from_accounts(tmp_path):
    from brain.profile.model import load_profile

    _write_user_md(tmp_path, _FULL_PROFILE)
    profile = load_profile(tmp_path)
    assert profile.gmail_address == "alice@gmail.com"


def test_gmail_address_falls_back_to_email(tmp_path):
    from brain.profile.model import UserProfile

    profile = UserProfile(email="fallback@example.com")
    assert profile.gmail_address == "fallback@example.com"


def test_malformed_frontmatter_returns_default(tmp_path):
    from brain.profile.model import load_profile

    _write_user_md(tmp_path, "this is not valid frontmatter\njust plain text")
    profile = load_profile(tmp_path)
    assert profile.name == ""


def test_partial_profile(tmp_path):
    from brain.profile.model import load_profile

    _write_user_md(
        tmp_path,
        "---\nname: Bob\n---\n\n# Bob",
    )
    profile = load_profile(tmp_path)
    assert profile.name == "Bob"
    assert profile.timezone == "UTC"
    assert profile.gcal_calendars == ["primary"]


def test_iter_preference_items_flattens_nested_preferences():
    from brain.profile.model import UserProfile

    profile = UserProfile(
        preferences={
            "communication": {
                "answer_style": "concise",
                "output_format": "bullets",
            },
            "heartbeat": {
                "include_sections": ["calendar", "tasks"],
                "priorities_first": True,
            },
        }
    )

    assert profile.iter_preference_items() == [
        ("communication.answer_style", "concise"),
        ("communication.output_format", "bullets"),
        ("heartbeat.include_sections", "calendar, tasks"),
        ("heartbeat.priorities_first", "true"),
    ]
