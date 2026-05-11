"""Shared local-time policy for prompts and human-facing rendering."""

from __future__ import annotations

from datetime import UTC, datetime, tzinfo
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

TEMPORAL_PROMPT_MARKER = "[Temporal context]"


def effective_timezone(settings: Any) -> tzinfo:
    """Resolve the effective local timezone from config, system, or UTC fallback."""
    time_settings = getattr(settings, "time", None)
    timezone_name = getattr(time_settings, "timezone", None)
    if isinstance(timezone_name, str) and timezone_name.strip():
        try:
            return ZoneInfo(timezone_name.strip())
        except ZoneInfoNotFoundError:
            pass

    timezone_source = getattr(time_settings, "timezone_source", "system")
    if timezone_source == "utc":
        return UTC

    return _system_timezone()


def effective_timezone_name(settings: Any) -> str:
    """Return a stable display name for the effective timezone."""
    tz = effective_timezone(settings)
    key = getattr(tz, "key", None)
    if isinstance(key, str) and key:
        return key
    return datetime.now(tz).tzname() or str(tz)


def now_local(settings: Any) -> datetime:
    """Return the current time in the effective local timezone."""
    return datetime.now(effective_timezone(settings))


def localize_datetime(dt: datetime, settings: Any) -> datetime:
    """Render a datetime in the effective local timezone for human-facing use."""
    tz = effective_timezone(settings)
    assume_local = bool(
        getattr(getattr(settings, "time", None), "assume_naive_datetimes_are_local", True)
    )
    if dt.tzinfo is None:
        if assume_local:
            return dt.replace(tzinfo=tz)
        return dt.replace(tzinfo=UTC).astimezone(tz)
    return dt.astimezone(tz)


def parse_user_datetime(value: str | None, settings: Any) -> datetime | None:
    """Parse CLI/user datetime input using the configured local timezone for naive values."""
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return localize_datetime(parsed, settings)
    return parsed


def format_human_datetime(dt: datetime | None, settings: Any) -> str:
    """Format a datetime for human-facing output in the effective local timezone."""
    if dt is None:
        return "-"
    localized = localize_datetime(dt, settings)
    return localized.strftime("%Y-%m-%d %I:%M %p %Z")


def format_iso_local(dt: datetime | None, settings: Any) -> str:
    """Format a datetime as local ISO8601 for structured user-facing output."""
    if dt is None:
        return ""
    return localize_datetime(dt, settings).isoformat()


def temporal_prompt_block(settings: Any, *, now: datetime | None = None) -> str:
    """Return the shared prompt policy for local time interpretation."""
    current = localize_datetime(now, settings) if now is not None else now_local(settings)
    timezone_name = effective_timezone_name(settings)
    return (
        f"{TEMPORAL_PROMPT_MARKER}\n"
        f"- Effective local timezone: {timezone_name}\n"
        f"- Current local date: {current.date().isoformat()}\n"
        f"- Current local datetime: {current.strftime('%Y-%m-%d %I:%M %p %Z')}\n"
        "- Interpret relative dates and times like today, tomorrow, this morning, "
        "this evening, due today, next meeting, and latest email using the effective local timezone.\n"  # noqa: E501
        "- When source timestamps include an explicit offset or timezone, preserve the instant and reason about it in local time.\n"  # noqa: E501
        "- Treat naive user-facing datetimes as local time by default.\n"
        "- Do not present UTC unless the user explicitly asks for UTC."
    )


def inject_temporal_policy(
    messages: list[dict[str, Any]],
    settings: Any,
    *,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Prepend temporal prompt policy unless it is already present."""
    if not bool(getattr(getattr(settings, "time", None), "apply_local_timezone_to_prompts", True)):
        return [dict(message) for message in messages]

    normalized = [dict(message) for message in messages]
    if any(
        TEMPORAL_PROMPT_MARKER in str(message.get("content") or "")
        for message in normalized
        if isinstance(message, dict)
    ):
        return normalized
    return [{"role": "system", "content": temporal_prompt_block(settings, now=now)}, *normalized]


def _system_timezone() -> tzinfo:
    system_tz = datetime.now().astimezone().tzinfo
    if system_tz is None:
        return UTC
    key = getattr(system_tz, "key", None)
    if isinstance(key, str) and key:
        try:
            return ZoneInfo(key)
        except ZoneInfoNotFoundError:
            return system_tz
    return system_tz
