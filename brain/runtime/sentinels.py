"""Sentinel files — workspace-level pause / suppress signals.

A sentinel is a tiny JSON file whose presence (and optionally TTL) gates
autonomous or proactive behavior. They are intentionally simple: any
process can drop one to say "stop touching X until further notice"
without coordinating through a shared lock or database.

Three first-party sentinels are defined here:

``pause``
    The autonomous maintenance loop should sit idle. Used during demos,
    debug sessions, or whenever the operator wants to freeze background
    work without stopping the daemon.

``dnd`` (do-not-disturb)
    No proactive notifications, summaries, or wake-ups should be sent
    to the user. The maintenance loop may still run housekeeping.

``presenter``
    The operator is presenting / screen-sharing. Both proactive work
    and unsolicited messaging are suppressed.

Each sentinel may carry:

- ``reason``       — short freeform explanation
- ``until``        — ISO timestamp after which the sentinel is treated
                     as expired (auto-cleared on read).
- ``set_by``       — process / user identifier (defaults to hostname).
- ``set_at``       — ISO timestamp written by the creator.

Layout: ``<state_dir>/sentinels/<name>.json``

Why JSON files and not a flag in settings?
- They survive daemon restarts and crashes.
- Any tool (CLI, hook, external script) can set or clear them with
  ``echo {} > path`` semantics.
- An ``ls sentinels/`` answers "what is suppressing the system right
  now?" without parsing settings.
"""

from __future__ import annotations

import json
import socket
from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Optional

from brain.utils.atomic_write import atomic_write_json

# Canonical names. Callers can use arbitrary names too, but these three
# are recognized by the maintenance loop and other built-in consumers.
PAUSE = "pause"
DND = "dnd"
PRESENTER = "presenter"

KNOWN_SENTINELS: tuple[str, ...] = (PAUSE, DND, PRESENTER)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now().isoformat()


def sentinels_dir(state_dir: Path) -> Path:
    return Path(state_dir) / "sentinels"


def sentinel_path(state_dir: Path, name: str) -> Path:
    return sentinels_dir(state_dir) / f"{_normalize(name)}.json"


def _normalize(name: str) -> str:
    return str(name).strip().lower().replace(" ", "-")


@dataclass(slots=True)
class Sentinel:
    name: str
    reason: str = ""
    until: Optional[str] = None
    set_by: str = ""
    set_at: str = field(default_factory=_now_iso)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Sentinel":
        return cls(
            name=_normalize(str(data.get("name", ""))),
            reason=str(data.get("reason", "")),
            until=(data.get("until") or None),
            set_by=str(data.get("set_by", "")),
            set_at=str(data.get("set_at") or _now_iso()),
        )

    def is_expired(self, *, now: Optional[datetime] = None) -> bool:
        if not self.until:
            return False
        try:
            deadline = datetime.fromisoformat(self.until)
        except ValueError:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return False
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=timezone.utc)
        return (now or _now()) >= deadline


def set_sentinel(
    state_dir: Path,
    name: str,
    *,
    reason: str = "",
    duration_seconds: Optional[float] = None,
    until: Optional[datetime | str] = None,
    set_by: Optional[str] = None,
) -> Sentinel:
    """Create or refresh a sentinel.

    Either ``duration_seconds`` (relative TTL) or ``until`` (absolute)
    may be supplied; if both are given, ``until`` wins.
    """
    deadline_iso: Optional[str] = None
    if isinstance(until, datetime):
        deadline_iso = (until if until.tzinfo else until.replace(tzinfo=timezone.utc)).isoformat()
    elif isinstance(until, str) and until:
        deadline_iso = until
    elif duration_seconds is not None and duration_seconds > 0:
        deadline_iso = (_now() + timedelta(seconds=duration_seconds)).isoformat()

    sentinel = Sentinel(
        name=_normalize(name),
        reason=reason,
        until=deadline_iso,
        set_by=set_by or socket.gethostname(),
    )
    path = sentinel_path(state_dir, sentinel.name)
    atomic_write_json(path, sentinel.to_dict(), mode=0o644)
    return sentinel


def clear_sentinel(state_dir: Path, name: str) -> bool:
    """Remove a sentinel by name. Returns True if a file was deleted."""
    path = sentinel_path(state_dir, name)
    try:
        path.unlink()
        return True
    except FileNotFoundError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return False
    except OSError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return False


def read_sentinel(state_dir: Path, name: str) -> Optional[Sentinel]:
    """Read a sentinel file. Auto-clears (and returns ``None``) if expired."""
    path = sentinel_path(state_dir, name)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
        return None
    sentinel = Sentinel.from_dict(data)
    if sentinel.is_expired():
        # Self-healing: delete the file so future readers don't keep
        # paying the JSON-parse cost for a stale sentinel.
        try:
            path.unlink()
        except OSError:  # silent-ok: fail-soft, surface via metric/log elsewhere
            pass
        return None
    return sentinel


def is_active(state_dir: Path, name: str) -> bool:
    """Convenience: ``True`` iff a non-expired sentinel of ``name`` exists."""
    return read_sentinel(state_dir, name) is not None


def list_sentinels(state_dir: Path) -> list[Sentinel]:
    """Return all live (non-expired) sentinels in ``state_dir``."""
    root = sentinels_dir(state_dir)
    if not root.exists():
        return []
    sentinels: list[Sentinel] = []
    for p in sorted(root.glob("*.json")):
        s = read_sentinel(state_dir, p.stem)
        if s is not None:
            sentinels.append(s)
    return sentinels


def any_active(state_dir: Path, names: Iterable[str]) -> Optional[str]:
    """Return the first active sentinel name from ``names``, else ``None``."""
    for name in names:
        if is_active(state_dir, name):
            return _normalize(name)
    return None


__all__ = [
    "PAUSE",
    "DND",
    "PRESENTER",
    "KNOWN_SENTINELS",
    "Sentinel",
    "sentinels_dir",
    "sentinel_path",
    "set_sentinel",
    "clear_sentinel",
    "read_sentinel",
    "is_active",
    "list_sentinels",
    "any_active",
]
