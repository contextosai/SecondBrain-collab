"""UserProfile — typed model loaded from vault/USER.md frontmatter."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

_USER_MD = "USER.md"


class UserProfile(BaseModel):
    """Personal profile loaded from vault/USER.md.

    All fields are optional — missing fields degrade gracefully.
    """

    name: str = Field(default="")
    email: str = Field(default="")
    timezone: str = Field(default="UTC")
    # Map of service name → account identifier, e.g. {"github": "myuser", "slack": "U01234"}
    accounts: dict[str, str] = Field(default_factory=dict)
    team: str = Field(default="")
    # Free-form preferences dict
    preferences: dict[str, Any] = Field(default_factory=dict)
    # Calendar IDs for Google Calendar (defaults to "primary")
    gcal_calendars: list[str] = Field(default_factory=lambda: ["primary"])
    # Slack channels to monitor by default
    slack_channels: list[str] = Field(default_factory=list)
    # Default Slack notification channel (for heartbeat briefings)
    slack_briefing_channel: str = Field(default="")

    @property
    def display_name(self) -> str:
        return self.name or self.email or "User"

    @property
    def gmail_address(self) -> str:
        return self.accounts.get("gmail", self.email)

    def iter_preference_items(self) -> list[tuple[str, str]]:
        """Return preferences as dotted-path key/value pairs for CLI display."""
        return _flatten_preferences(self.preferences)


def _flatten_preferences(
    preferences: dict[str, Any],
    *,
    prefix: str = "",
) -> list[tuple[str, str]]:
    items: list[tuple[str, str]] = []
    for key, value in preferences.items():
        path = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, dict):
            items.extend(_flatten_preferences(value, prefix=path))
            continue
        items.append((path, _stringify_preference_value(value)))
    return items


def _stringify_preference_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple, set)):
        if all(not isinstance(item, (dict, list, tuple, set)) for item in value):
            return ", ".join(str(item) for item in value)
        return json.dumps(list(value), ensure_ascii=True, sort_keys=True)
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=True, sort_keys=True)
    return str(value)


def load_profile(vault_root: Path | str | None = None) -> UserProfile:
    """Load UserProfile from vault/USER.md.

    Returns an empty default profile if the file is absent or malformed.
    """
    if vault_root is None:
        from brain.config import get_vault_dir

        vault_root = get_vault_dir()

    path = Path(vault_root) / _USER_MD
    if not path.exists():
        logger.debug("vault/USER.md not found — using default profile")
        return UserProfile()

    try:
        import frontmatter  # python-frontmatter

        post = frontmatter.load(str(path))
        data = dict(post.metadata)
        return UserProfile.model_validate(data)
    except Exception as exc:
        logger.warning("Failed to parse vault/USER.md: %s", exc)
        return UserProfile()
