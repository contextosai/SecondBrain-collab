"""Task / result envelope dataclasses + filename helpers."""

from __future__ import annotations

import re
import secrets
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Any, Optional

from .priority import TaskPriority

ENVELOPE_SCHEMA_VERSION = 1
_VALID_ACCESS_TIERS = frozenset({"owner", "team", "other"})


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _new_task_id() -> str:
    # Short, sortable-by-time id: epoch ms + 4 random hex.
    return f"task-{int(time.time() * 1000)}-{secrets.token_hex(2)}"


@dataclass(slots=True)
class TaskEnvelope:
    """A unit of work submitted via the bridge.

    The envelope intentionally carries ``access_tier`` so the consumer
    can route non-owner tasks through a sandbox without re-querying
    permission state.
    """

    id: str
    task: str
    source: str
    priority: TaskPriority
    timestamp: str = field(default_factory=_now_iso)
    channel_id: str = ""
    user_id: str = ""
    access_tier: str = "owner"
    metadata: dict[str, Any] = field(default_factory=dict)
    schema_version: int = ENVELOPE_SCHEMA_VERSION

    @classmethod
    def new(
        cls,
        task: str,
        *,
        source: str,
        priority: TaskPriority | str | None = None,
        channel_id: str = "",
        user_id: str = "",
        access_tier: str = "owner",
        metadata: Optional[dict[str, Any]] = None,
        task_id: Optional[str] = None,
    ) -> "TaskEnvelope":
        if not isinstance(priority, TaskPriority):
            from .priority import default_priority_for_source

            priority = TaskPriority.parse(priority, default=default_priority_for_source(source))
        tier = str(access_tier or "owner").strip().lower()
        if tier not in _VALID_ACCESS_TIERS:
            tier = "other"
        return cls(
            id=task_id or _new_task_id(),
            task=task,
            source=source,
            priority=priority,
            channel_id=channel_id,
            user_id=user_id,
            access_tier=tier,
            metadata=dict(metadata or {}),
        )

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["priority"] = self.priority.value
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TaskEnvelope":
        priority = TaskPriority.parse(data.get("priority"))
        tier = str(data.get("access_tier") or "owner").strip().lower()
        if tier not in _VALID_ACCESS_TIERS:
            tier = "other"
        return cls(
            id=str(data["id"]),
            task=str(data.get("task", "")),
            source=str(data.get("source", "unknown")),
            priority=priority,
            timestamp=str(data.get("timestamp") or _now_iso()),
            channel_id=str(data.get("channel_id", "")),
            user_id=str(data.get("user_id", "")),
            access_tier=tier,
            metadata=dict(data.get("metadata") or {}),
            schema_version=int(data.get("schema_version", ENVELOPE_SCHEMA_VERSION)),
        )

    def filename(self) -> str:
        return f"{self.priority.sort_prefix}-{self.id}.task.json"


@dataclass(slots=True)
class ResultEnvelope:
    """The result produced by processing a task."""

    task_id: str
    body: str
    status: str = "completed"  # completed | failed | deduped | skipped
    error: str = ""
    timestamp: str = field(default_factory=_now_iso)
    metadata: dict[str, Any] = field(default_factory=dict)
    schema_version: int = ENVELOPE_SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ResultEnvelope":
        return cls(
            task_id=str(data["task_id"]),
            body=str(data.get("body", "")),
            status=str(data.get("status", "completed")),
            error=str(data.get("error", "")),
            timestamp=str(data.get("timestamp") or _now_iso()),
            metadata=dict(data.get("metadata") or {}),
            schema_version=int(data.get("schema_version", ENVELOPE_SCHEMA_VERSION)),
        )

    def filename(self) -> str:
        return f"{self.task_id}.result.json"


_FILENAME_RE = re.compile(r"^(?P<prefix>\d-[a-z]+)-(?P<id>task-\d+-[0-9a-f]+)\.task\.json$")


def parse_task_filename(name: str) -> Optional[tuple[str, str]]:
    """Parse a task filename → (priority_prefix, task_id) or ``None``."""
    m = _FILENAME_RE.match(name)
    if not m:
        return None
    return m.group("prefix"), m.group("id")
