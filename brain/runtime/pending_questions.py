"""Pending-questions queue.

A small, owner-facing deferred Q&A store: any module that needs a
decision from the operator but can't (or shouldn't) block writes a
question here and continues working. The CLI surfaces them on demand
(``sb questions list``) and the proactive loop can periodically remind
the owner when they're idle.

Layout: one JSON file per question under ``<state_dir>/questions/<id>.json``.
``id`` is monotone-ish (epoch-ms + 4-hex) so ``sorted()`` yields
oldest-first.

A question has four lifecycle states:

  ``pending``    — fresh, awaiting answer
  ``answered``   — has an answer text + ``answered_at``
  ``cancelled``  — operator declined to answer / question went stale
  ``expired``    — TTL elapsed (auto-set when listing)

Each record::

    {
      "id": "q-<epoch_ms>-<rand>",
      "ts": "ISO-8601",
      "prompt": "...",
      "status": "pending|answered|cancelled|expired",
      "source": "maintenance" | "bridge" | "chat" | ...,
      "channel_id": "",
      "user_id": "",
      "answer": "",
      "answered_at": "",
      "expires_at": "" | ISO-8601,
      "metadata": {...},
      "schema_version": 1
    }

Why per-file rather than a single JSONL? Atomic single-record updates
are simpler with one file each, and the read cost is negligible at
operator-scale volumes (hundreds, not thousands).
"""

from __future__ import annotations

import json
import re
import secrets
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from brain.utils.atomic_write import atomic_write_json

SCHEMA_VERSION = 1

PENDING = "pending"
ANSWERED = "answered"
CANCELLED = "cancelled"
EXPIRED = "expired"

VALID_STATUSES = frozenset({PENDING, ANSWERED, CANCELLED, EXPIRED})

_ID_RE = re.compile(r"^q-\d+-[0-9a-f]+$")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now().isoformat()


def _new_id() -> str:
    return f"q-{int(time.time() * 1000)}-{secrets.token_hex(2)}"


def questions_dir(state_dir: Path) -> Path:
    return Path(state_dir) / "questions"


def question_path(state_dir: Path, qid: str) -> Path:
    if not _ID_RE.match(qid):
        # Permit callers to pass either short or full id but always normalize.
        qid = qid.strip()
    return questions_dir(state_dir) / f"{qid}.json"


@dataclass(slots=True)
class PendingQuestion:
    id: str
    ts: str
    prompt: str
    status: str = PENDING
    source: str = "unknown"
    channel_id: str = ""
    user_id: str = ""
    answer: str = ""
    answered_at: str = ""
    expires_at: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    schema_version: int = SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PendingQuestion":
        status = str(data.get("status") or PENDING).strip().lower()
        if status not in VALID_STATUSES:
            status = PENDING
        return cls(
            id=str(data["id"]),
            ts=str(data.get("ts") or _now_iso()),
            prompt=str(data.get("prompt", "")),
            status=status,
            source=str(data.get("source", "unknown")),
            channel_id=str(data.get("channel_id", "")),
            user_id=str(data.get("user_id", "")),
            answer=str(data.get("answer", "")),
            answered_at=str(data.get("answered_at", "")),
            expires_at=str(data.get("expires_at", "")),
            metadata=dict(data.get("metadata") or {}),
            schema_version=int(data.get("schema_version", SCHEMA_VERSION)),
        )

    @property
    def is_open(self) -> bool:
        return self.status == PENDING

    def is_expired(self, *, now: Optional[datetime] = None) -> bool:
        if self.status != PENDING or not self.expires_at:
            return False
        try:
            deadline = datetime.fromisoformat(self.expires_at)
        except ValueError:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return False
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=timezone.utc)
        return (now or _now()) >= deadline


# ── CRUD ────────────────────────────────────────────────────────────


def ask(
    state_dir: Path,
    prompt: str,
    *,
    source: str = "unknown",
    channel_id: str = "",
    user_id: str = "",
    ttl_seconds: Optional[float] = None,
    expires_at: Optional[datetime | str] = None,
    metadata: Optional[dict[str, Any]] = None,
    qid: Optional[str] = None,
) -> PendingQuestion:
    """Record a new pending question. Returns the saved record."""
    expiry_iso = ""
    if isinstance(expires_at, datetime):
        expiry_iso = (
            expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
        ).isoformat()
    elif isinstance(expires_at, str) and expires_at:
        expiry_iso = expires_at
    elif ttl_seconds is not None and ttl_seconds > 0:
        expiry_iso = (_now() + timedelta(seconds=ttl_seconds)).isoformat()

    record = PendingQuestion(
        id=qid or _new_id(),
        ts=_now_iso(),
        prompt=prompt,
        source=source,
        channel_id=channel_id,
        user_id=user_id,
        expires_at=expiry_iso,
        metadata=dict(metadata or {}),
    )
    atomic_write_json(question_path(state_dir, record.id), record.to_dict(), mode=0o644)
    return record


def read(state_dir: Path, qid: str) -> Optional[PendingQuestion]:
    return _read_record(question_path(state_dir, qid))


def answer(state_dir: Path, qid: str, text: str) -> Optional[PendingQuestion]:
    """Attach an answer to a pending question. Returns the updated record."""
    record = read(state_dir, qid)
    if record is None or record.status != PENDING:
        return None
    record.status = ANSWERED
    record.answer = text
    record.answered_at = _now_iso()
    atomic_write_json(question_path(state_dir, record.id), record.to_dict(), mode=0o644)
    return record


def cancel(state_dir: Path, qid: str, *, reason: str = "") -> Optional[PendingQuestion]:
    """Mark a question as cancelled. Returns the updated record."""
    record = read(state_dir, qid)
    if record is None or record.status != PENDING:
        return None
    record.status = CANCELLED
    if reason:
        record.metadata["cancel_reason"] = reason
    record.answered_at = _now_iso()
    atomic_write_json(question_path(state_dir, record.id), record.to_dict(), mode=0o644)
    return record


def list_questions(
    state_dir: Path,
    *,
    status: Optional[str] = None,
    include_expired: bool = False,
) -> list[PendingQuestion]:
    """List questions, optionally filtered by status.

    When a pending record's TTL has elapsed, the file is rewritten with
    ``status=expired`` on read. Subsequent calls see the persisted
    state without rerunning the expiry check.
    """
    root = questions_dir(state_dir)
    if not root.exists():
        return []
    records: list[PendingQuestion] = []
    now = _now()
    for p in sorted(root.glob("q-*.json")):
        record = _read_record(p)
        if record is None:
            continue
        if record.status == PENDING and record.is_expired(now=now):
            record.status = EXPIRED
            try:
                atomic_write_json(p, record.to_dict(), mode=0o644)
            except OSError:  # silent-ok: fail-soft, surface via metric/log elsewhere
                pass
        if status is not None and record.status != status:
            continue
        if not include_expired and record.status == EXPIRED:
            continue
        records.append(record)
    return records


def open_questions(state_dir: Path) -> list[PendingQuestion]:
    """Shortcut: only pending questions, expired auto-filtered."""
    return list_questions(state_dir, status=PENDING)


def aged_open_questions(state_dir: Path, older_than_seconds: float) -> list[PendingQuestion]:
    """Open questions whose ``ts`` is older than ``older_than_seconds``.

    Used by the friction probe to flag accumulating decision debt.
    """
    cutoff = _now() - timedelta(seconds=max(0.0, older_than_seconds))
    aged: list[PendingQuestion] = []
    for record in open_questions(state_dir):
        try:
            ts = datetime.fromisoformat(record.ts)
        except ValueError:  # silent-ok: fail-soft, surface via metric/log elsewhere
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        if ts <= cutoff:
            aged.append(record)
    return aged


def purge_resolved(state_dir: Path, *, older_than_seconds: float = 30 * 24 * 3600) -> int:
    """Delete answered/cancelled/expired questions older than the cutoff.

    Returns the number of files removed. Pending records are never purged.
    """
    cutoff = time.time() - max(0.0, older_than_seconds)
    removed = 0
    root = questions_dir(state_dir)
    if not root.exists():
        return 0
    for p in root.glob("q-*.json"):
        record = _read_record(p)
        if record is None or record.status == PENDING:
            continue
        try:
            if p.stat().st_mtime < cutoff:
                p.unlink()
                removed += 1
        except OSError:  # silent-ok: fail-soft, surface via metric/log elsewhere
            continue
    return removed


def iter_ids(state_dir: Path) -> Iterable[str]:
    root = questions_dir(state_dir)
    if not root.exists():
        return []
    return [p.stem for p in sorted(root.glob("q-*.json"))]


def _read_record(path: Path) -> Optional[PendingQuestion]:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):  # silent-ok: fail-soft, surface via metric/log elsewhere
        return None
    try:
        return PendingQuestion.from_dict(data)
    except (
        KeyError,
        TypeError,
        ValueError,
    ):  # silent-ok: fail-soft, surface via metric/log elsewhere
        return None


__all__ = [
    "SCHEMA_VERSION",
    "PENDING",
    "ANSWERED",
    "CANCELLED",
    "EXPIRED",
    "VALID_STATUSES",
    "PendingQuestion",
    "questions_dir",
    "question_path",
    "ask",
    "read",
    "answer",
    "cancel",
    "list_questions",
    "open_questions",
    "aged_open_questions",
    "purge_resolved",
    "iter_ids",
]
