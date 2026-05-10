"""Shared schedule parsing and next-run calculation for automations.

The workflow and background-session automation stores both accept the same
operator-facing schedule syntax:

* ``interval:<seconds>``
* ``cron:<5-field crontab>``

This module keeps those semantics in one place and provides a small cron
fallback when APScheduler is unavailable, so cron automations can still be
validated and advanced in offline/minimal installs.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum

try:  # pragma: no cover - optional dependency path
    from apscheduler.triggers.cron import CronTrigger
except Exception:  # pragma: no cover - optional dependency path
    CronTrigger = None  # type: ignore[assignment]


class ScheduleKind(str, Enum):
    INTERVAL = "interval"
    CRON = "cron"


@dataclass(frozen=True)
class AutomationSchedule:
    """Parsed automation schedule with next-fire calculation."""

    raw: str
    kind: ScheduleKind
    interval_seconds: int | None = None
    cron_expression: str | None = None

    @classmethod
    def parse(cls, schedule: str) -> AutomationSchedule:
        value = str(schedule or "").strip()
        if not value:
            raise ValueError("schedule is required")

        seconds = parse_interval_seconds(value)
        if seconds is not None:
            return cls(raw=value, kind=ScheduleKind.INTERVAL, interval_seconds=seconds)

        expr = parse_cron_expression(value)
        if expr is not None:
            validate_cron_expression(expr)
            return cls(raw=value, kind=ScheduleKind.CRON, cron_expression=expr)

        raise ValueError(
            "schedule must use 'interval:<seconds>' or 'cron:<5-field-crontab>' syntax"
        )

    def next_after(self, after: datetime) -> datetime:
        reference = ensure_utc(after)
        if self.kind == ScheduleKind.INTERVAL:
            seconds = self.interval_seconds
            if seconds is None:
                raise ValueError(f"Interval schedule missing seconds: {self.raw}")
            return reference + timedelta(seconds=seconds)

        expr = self.cron_expression
        if expr is None:
            raise ValueError(f"Cron schedule missing expression: {self.raw}")
        return next_cron_time(expr, after=reference)

    def due(
        self, next_run_at: str | datetime | None, *, as_of: str | datetime | None = None
    ) -> bool:
        next_ts = parse_ts(next_run_at)
        if next_ts is None:
            return False
        cutoff = parse_ts(as_of) or utc_now()
        return next_ts <= cutoff


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def utc_iso(value: datetime) -> str:
    return ensure_utc(value).isoformat()


def parse_ts(value: str | datetime | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return ensure_utc(value)
    if not str(value).strip():
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return ensure_utc(parsed)


def parse_interval_seconds(schedule: str) -> int | None:
    value = str(schedule or "").strip()
    if not value.startswith("interval:"):
        return None
    try:
        return max(1, int(value.split(":", 1)[1].strip()))
    except ValueError:
        return None


def parse_cron_expression(schedule: str) -> str | None:
    value = str(schedule or "").strip()
    if not value.startswith("cron:"):
        return None
    expr = value.split(":", 1)[1].strip()
    return expr or None


def is_valid_schedule(schedule: str) -> bool:
    try:
        AutomationSchedule.parse(schedule)
    except ValueError:
        return False
    return True


def next_schedule_time(schedule: str, *, after: datetime) -> datetime:
    return AutomationSchedule.parse(schedule).next_after(after)


def validate_cron_expression(expr: str) -> None:
    fields = str(expr or "").split()
    if len(fields) != 5:
        raise ValueError("cron schedule must contain exactly 5 fields")

    if CronTrigger is not None:
        try:
            CronTrigger.from_crontab(expr, timezone=timezone.utc)
        except ValueError as exc:
            raise ValueError(f"invalid cron schedule: {expr}") from exc
        return

    _parse_cron_field(fields[0], minimum=0, maximum=59)
    _parse_cron_field(fields[1], minimum=0, maximum=23)
    _parse_cron_field(fields[2], minimum=1, maximum=31)
    _parse_cron_field(fields[3], minimum=1, maximum=12)
    _parse_cron_field(fields[4], minimum=0, maximum=7)


def next_cron_time(expr: str, *, after: datetime) -> datetime:
    reference = ensure_utc(after)
    if CronTrigger is not None:
        trigger = CronTrigger.from_crontab(expr, timezone=timezone.utc)
        next_fire = trigger.get_next_fire_time(None, reference)
        if next_fire is None:
            raise ValueError(f"Unable to compute next run for cron schedule: {expr}")
        return ensure_utc(next_fire)

    fields = str(expr or "").split()
    if len(fields) != 5:
        raise ValueError("cron schedule must contain exactly 5 fields")
    minutes = _parse_cron_field(fields[0], minimum=0, maximum=59)
    hours = _parse_cron_field(fields[1], minimum=0, maximum=23)
    days = _parse_cron_field(fields[2], minimum=1, maximum=31)
    months = _parse_cron_field(fields[3], minimum=1, maximum=12)
    weekdays = _parse_cron_field(fields[4], minimum=0, maximum=7)
    if 7 in weekdays:
        weekdays = {0 if value == 7 else value for value in weekdays}

    candidate = reference.replace(second=0, microsecond=0) + timedelta(minutes=1)
    deadline = reference + timedelta(days=366)
    while candidate <= deadline:
        # Python Monday is 0; cron fallback uses Sunday=0 or 7. Convert to Sunday=0.
        cron_weekday = (candidate.weekday() + 1) % 7
        if (
            candidate.minute in minutes
            and candidate.hour in hours
            and candidate.day in days
            and candidate.month in months
            and cron_weekday in weekdays
        ):
            return candidate
        candidate += timedelta(minutes=1)
    raise ValueError(f"Unable to compute next run for cron schedule: {expr}")


def _parse_cron_field(field: str, *, minimum: int, maximum: int) -> set[int]:
    values: set[int] = set()
    raw = str(field or "").strip()
    if not raw:
        raise ValueError("empty cron field")

    for part in raw.split(","):
        token = part.strip()
        if not token:
            raise ValueError(f"invalid cron field: {field}")

        base = token
        step = 1
        if "/" in token:
            base, step_raw = token.split("/", 1)
            try:
                step = int(step_raw)
            except ValueError as exc:
                raise ValueError(f"invalid cron step: {token}") from exc
            if step < 1:
                raise ValueError(f"invalid cron step: {token}")

        if base == "*":
            start, end = minimum, maximum
        elif "-" in base:
            start_raw, end_raw = base.split("-", 1)
            start = _parse_int(start_raw, token)
            end = _parse_int(end_raw, token)
        else:
            start = end = _parse_int(base, token)

        if start < minimum or end > maximum or start > end:
            raise ValueError(f"cron value out of range: {token}")
        values.update(range(start, end + 1, step))

    if not values:
        raise ValueError(f"cron field has no values: {field}")
    return values


def _parse_int(value: str, token: str) -> int:
    try:
        return int(value)
    except ValueError as exc:
        raise ValueError(f"invalid cron value: {token}") from exc


__all__ = [
    "AutomationSchedule",
    "ScheduleKind",
    "ensure_utc",
    "is_valid_schedule",
    "next_cron_time",
    "next_schedule_time",
    "parse_cron_expression",
    "parse_interval_seconds",
    "parse_ts",
    "utc_iso",
    "utc_now",
    "validate_cron_expression",
]
