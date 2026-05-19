"""Owner-activity tracker.

A small atomic-write store that records "when did the owner last
interact with this install, and through which channel?". Proactive
behavior (announcements, summaries, autonomous loops) uses this to
decide whether to pivot loudly or sit quietly.

Layout (under ``<state_dir>``):

  ``activity/last.json``           — most-recent activity across channels
  ``activity/by_channel/<ch>.json`` — most-recent activity per channel

Two reasons for the per-channel files:

1. A "no Discord activity in 6 hours" check is cheaper than scanning a
   global event log.
2. The owner may be active on one channel (e.g. CLI) while another
   (e.g. Telegram) has gone quiet for days — we want both views.

Records are tiny:

    {
      "channel": "cli",
      "ts": "2026-05-18T...",
      "summary": "ran `sb pack`",
      "user_id": "",
      "metadata": {...},
      "schema_version": 1
    }

The store is NOT a chronological history. Only the latest record per
channel + a global "last" snapshot are kept. The event log carries the
chronological view.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from brain.utils.atomic_write import atomic_write_json

SCHEMA_VERSION = 1

# Channels are arbitrary strings, but we normalize to safe filenames.
_SAFE_CH_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now().isoformat()


def _normalize_channel(channel: str) -> str:
    cleaned = _SAFE_CH_RE.sub("-", str(channel).strip()).strip("-")
    return cleaned or "unknown"


def activity_dir(state_dir: Path) -> Path:
    return Path(state_dir) / "activity"


def channel_dir(state_dir: Path) -> Path:
    return activity_dir(state_dir) / "by_channel"


def last_path(state_dir: Path) -> Path:
    return activity_dir(state_dir) / "last.json"


def channel_path(state_dir: Path, channel: str) -> Path:
    return channel_dir(state_dir) / f"{_normalize_channel(channel)}.json"


@dataclass(slots=True)
class OwnerActivity:
    channel: str
    ts: str
    summary: str = ""
    user_id: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    schema_version: int = SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "OwnerActivity":
        return cls(
            channel=_normalize_channel(str(data.get("channel", "unknown"))),
            ts=str(data.get("ts") or _now_iso()),
            summary=str(data.get("summary", "")),
            user_id=str(data.get("user_id", "")),
            metadata=dict(data.get("metadata") or {}),
            schema_version=int(data.get("schema_version", SCHEMA_VERSION)),
        )


def record_activity(
    state_dir: Path,
    channel: str,
    *,
    summary: str = "",
    user_id: str = "",
    metadata: Optional[dict[str, Any]] = None,
    ts: Optional[datetime | str] = None,
) -> OwnerActivity:
    """Persist a new activity record. Always updates both the per-channel
    file and the global ``last.json``.

    ``ts`` is normalized to ISO-8601 UTC. Tests pass an explicit value
    so they don't have to mock the clock.
    """
    if ts is None:
        ts_str = _now_iso()
    elif isinstance(ts, datetime):
        ts_str = (ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)).isoformat()
    else:
        ts_str = str(ts)
    record = OwnerActivity(
        channel=_normalize_channel(channel),
        ts=ts_str,
        summary=summary,
        user_id=user_id,
        metadata=dict(metadata or {}),
    )
    payload = record.to_dict()
    atomic_write_json(channel_path(state_dir, record.channel), payload, mode=0o644)
    atomic_write_json(last_path(state_dir), payload, mode=0o644)
    return record


def read_last(state_dir: Path) -> Optional[OwnerActivity]:
    """Return the most-recent activity across all channels (or ``None``)."""
    return _read_record(last_path(state_dir))


def read_channel(state_dir: Path, channel: str) -> Optional[OwnerActivity]:
    """Return the most-recent activity for ``channel`` (or ``None``)."""
    return _read_record(channel_path(state_dir, channel))


def list_channels(state_dir: Path) -> list[OwnerActivity]:
    """Return one record per channel (latest), newest first."""
    root = channel_dir(state_dir)
    if not root.exists():
        return []
    records: list[OwnerActivity] = []
    for p in root.glob("*.json"):
        rec = _read_record(p)
        if rec is not None:
            records.append(rec)
    records.sort(key=lambda r: r.ts, reverse=True)
    return records


def seconds_since_last(
    state_dir: Path,
    channel: Optional[str] = None,
    *,
    now: Optional[float] = None,
) -> Optional[float]:
    """How long since the latest activity? ``None`` if no record yet.

    When ``channel`` is supplied, only that channel's record is read.
    """
    record = read_channel(state_dir, channel) if channel else read_last(state_dir)
    if record is None:
        return None
    try:
        ts = datetime.fromisoformat(record.ts)
    except ValueError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    now_ts = now if now is not None else time.time()
    return now_ts - ts.timestamp()


def is_active_within(
    state_dir: Path,
    window_seconds: float,
    *,
    channel: Optional[str] = None,
) -> bool:
    """Convenience: ``True`` iff the owner has been active in the last N seconds."""
    age = seconds_since_last(state_dir, channel)
    if age is None:
        return False
    return age <= max(0.0, window_seconds)


def _read_record(path: Path) -> Optional[OwnerActivity]:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
        return None
    return OwnerActivity.from_dict(data)


__all__ = [
    "SCHEMA_VERSION",
    "OwnerActivity",
    "activity_dir",
    "channel_dir",
    "last_path",
    "channel_path",
    "record_activity",
    "read_last",
    "read_channel",
    "list_channels",
    "seconds_since_last",
    "is_active_within",
]
