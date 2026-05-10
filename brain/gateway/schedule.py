"""Heartbeat schedule parsing helpers."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

try:  # pragma: no cover - optional dependency path
    from apscheduler.triggers.cron import CronTrigger
    from apscheduler.triggers.interval import IntervalTrigger
except Exception:  # pragma: no cover - optional dependency path
    CronTrigger = None  # type: ignore[assignment]
    IntervalTrigger = None  # type: ignore[assignment]


def _parse_interval_seconds(schedule: str) -> int | None:
    if not schedule.startswith("interval:"):
        return None
    raw = schedule.split(":", 1)[1].strip()
    try:
        return max(1, int(raw))
    except ValueError:
        return None


def _parse_cron_expression(schedule: str) -> str | None:
    if not schedule.startswith("cron:"):
        return None
    expr = schedule.split(":", 1)[1].strip()
    return expr or None


def is_valid_heartbeat_schedule(schedule: str) -> bool:
    if _parse_interval_seconds(schedule) is not None:
        return True

    expr = _parse_cron_expression(schedule)
    if expr is None:
        return False

    if CronTrigger is None:
        return len(expr.split()) == 5

    try:
        CronTrigger.from_crontab(expr)
    except ValueError:
        return False
    return True


def build_heartbeat_trigger(schedule: str) -> Any | None:
    seconds = _parse_interval_seconds(schedule)
    if seconds is not None and IntervalTrigger is not None:
        return IntervalTrigger(seconds=seconds)

    expr = _parse_cron_expression(schedule)
    if expr is not None and CronTrigger is not None:
        try:
            return CronTrigger.from_crontab(expr)
        except ValueError:
            return None
    return None


def next_schedule_time(schedule: str, *, after: datetime | None = None) -> datetime:
    """Return the next fire time for an interval/cron schedule."""
    reference = after or datetime.now(timezone.utc)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=timezone.utc)
    reference = reference.astimezone(timezone.utc)

    seconds = _parse_interval_seconds(schedule)
    if seconds is not None:
        return reference + timedelta(seconds=seconds)

    expr = _parse_cron_expression(schedule)
    if expr is None:
        raise ValueError(f"Invalid schedule: {schedule}")

    if CronTrigger is None:
        raise ValueError("cron schedule support requires APScheduler")

    trigger = CronTrigger.from_crontab(expr, timezone=timezone.utc)
    next_fire = trigger.get_next_fire_time(None, reference)
    if next_fire is None:
        raise ValueError(f"Unable to compute next fire time for schedule: {schedule}")
    if next_fire.tzinfo is None:
        next_fire = next_fire.replace(tzinfo=timezone.utc)
    return next_fire.astimezone(timezone.utc)
