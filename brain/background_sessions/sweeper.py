"""Orphan-session sweeper — mark stuck background sessions as failed.

Replicates the server-side sweeper pattern from the managed-agents umbrella
doc, scaled to SB's local-first shape: no distributed locking, one process,
idempotent over repeated invocations.

Thresholds (configurable):
* ``queued`` longer than ``queued_timeout_s`` → failed (stayed queued forever)
* ``running`` with a stale ``last_heartbeat_at`` beyond ``heartbeat_timeout_s``
  AND whose ``process_id`` is no longer alive → failed
* ``awaiting_approval`` / ``paused`` / ``recovering`` are left untouched —
  those are intentional blocked states a human or external system owns.

Sessions marked failed get an inline ``last_error`` explaining which guard
fired. An optional notification hook surfaces the event to the operator.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from brain.background_sessions.models import BackgroundSessionRecord
from brain.background_sessions.store import BackgroundSessionStore, process_is_alive


# Defaults mirror the managed-agents umbrella doc:
#   queued > 5 min → failed
#   running + heartbeat > 2.5 h (150 min) → failed
DEFAULT_QUEUED_TIMEOUT_S = 5 * 60
DEFAULT_HEARTBEAT_TIMEOUT_S = 150 * 60


@dataclass
class SweepDecision:
    """One sweeper decision for a single session."""

    session_id: str
    status_before: str
    reason: str
    stale_for_seconds: int


@dataclass
class SweepReport:
    """Outcome of a single sweeper pass."""

    scanned: int = 0
    swept: list[SweepDecision] = field(default_factory=list)
    skipped_alive: list[str] = field(default_factory=list)
    dry_run: bool = False

    @property
    def swept_count(self) -> int:
        return len(self.swept)

    def to_dict(self) -> dict[str, object]:
        return {
            "scanned": self.scanned,
            "swept_count": self.swept_count,
            "swept": [
                {
                    "session_id": s.session_id,
                    "status_before": s.status_before,
                    "reason": s.reason,
                    "stale_for_seconds": s.stale_for_seconds,
                }
                for s in self.swept
            ],
            "skipped_alive": list(self.skipped_alive),
            "dry_run": self.dry_run,
        }


def sweep_orphan_sessions(
    store: BackgroundSessionStore,
    *,
    queued_timeout_s: int = DEFAULT_QUEUED_TIMEOUT_S,
    heartbeat_timeout_s: int = DEFAULT_HEARTBEAT_TIMEOUT_S,
    dry_run: bool = False,
    now: datetime | None = None,
    notify: bool = False,
) -> SweepReport:
    """Mark orphaned background sessions as failed. Returns a report.

    Args:
        store: The :class:`BackgroundSessionStore` whose rows to inspect.
        queued_timeout_s: Kill ``queued`` rows older than this.
        heartbeat_timeout_s: Kill ``running`` rows with heartbeat older than
            this (when their ``process_id`` is also unreachable).
        dry_run: If True, just report — do not mutate any row.
        now: Override the wall clock (for tests).
        notify: If True, emit an ``session.swept`` operator notification per
            reaped row (default False — the sweeper is usually quiet).
    """
    report = SweepReport(dry_run=dry_run)
    clock = now or datetime.now(timezone.utc)

    queued_cutoff = clock - timedelta(seconds=queued_timeout_s)
    heartbeat_cutoff = clock - timedelta(seconds=heartbeat_timeout_s)

    for status in ("queued", "running"):
        rows = store.list(status=status, limit=500)
        report.scanned += len(rows)
        for record in rows:
            decision = _evaluate(
                record,
                status=status,
                queued_cutoff=queued_cutoff,
                heartbeat_cutoff=heartbeat_cutoff,
                clock=clock,
            )
            if decision is None:
                if status == "running":
                    report.skipped_alive.append(record.session_id)
                continue

            if not dry_run:
                try:
                    store.update(
                        record.session_id,
                        status="failed",
                        last_error=decision.reason,
                        ended_at=clock.isoformat(),
                    )
                except Exception:  # noqa: BLE001
                    # Log-and-continue — sweeper must be idempotent.
                    continue

                if notify:
                    _emit_sweep_notification(record, decision)

            report.swept.append(decision)

    return report


# ---------------------------------------------------------------------------
# internal helpers
# ---------------------------------------------------------------------------


def _evaluate(
    record: BackgroundSessionRecord,
    *,
    status: str,
    queued_cutoff: datetime,
    heartbeat_cutoff: datetime,
    clock: datetime,
) -> SweepDecision | None:
    if status == "queued":
        created = _parse_iso(record.created_at)
        if created is None or created > queued_cutoff:
            return None
        return SweepDecision(
            session_id=record.session_id,
            status_before=status,
            reason=(
                f"queued since {record.created_at} without being picked up "
                f"(threshold {(clock - queued_cutoff).total_seconds():.0f}s)"
            ),
            stale_for_seconds=int((clock - created).total_seconds()),
        )

    # status == "running"
    hb = _parse_iso(record.last_heartbeat_at) if record.last_heartbeat_at else None
    if hb is not None and hb > heartbeat_cutoff:
        return None  # heartbeat is recent → treat as alive
    # Heartbeat missing or stale. Before reaping, check if the OS process
    # is still alive — some long-running syncs legitimately go quiet.
    if record.process_id and process_is_alive(record.process_id):
        return None
    reference = hb or _parse_iso(record.started_at) or _parse_iso(record.created_at)
    stale_for = int((clock - reference).total_seconds()) if reference else -1
    return SweepDecision(
        session_id=record.session_id,
        status_before=status,
        reason=(
            "running without heartbeat; "
            f"last_heartbeat_at={record.last_heartbeat_at or '(never)'}; "
            f"pid={record.process_id} unreachable"
        ),
        stale_for_seconds=stale_for,
    )


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _emit_sweep_notification(
    record: BackgroundSessionRecord,
    decision: SweepDecision,
) -> None:
    """Post an ``session.swept`` notification (best-effort, never raises)."""
    try:
        from brain.notifications.emit import notify_user

        notify_user(
            "session.swept",
            subject=f"Session {record.session_id} swept ({decision.status_before})",
            body=decision.reason,
            severity="attention",
            subject_type="background_session",
            subject_id=record.session_id,
            metadata={
                "stale_for_seconds": decision.stale_for_seconds,
                "engine": record.engine,
                "goal": record.goal[:160],
            },
        )
    except Exception:  # noqa: BLE001
        return


def resolve_default_db_path() -> Path:
    """Return the runtime DB path where background-session rows live."""
    from brain.config import get_settings

    return Path(get_settings().paths.db_path)
