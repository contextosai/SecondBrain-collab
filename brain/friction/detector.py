"""Friction scanner — orchestrates registered probes."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Callable, Iterable, Optional

from .types import FrictionFinding, FrictionReport, Severity


ProbeFn = Callable[["ProbeContext"], list[FrictionFinding]]


class ProbeContext:
    """Lightweight container shared with each probe.

    Probes pull only what they need from the context — keeps each probe
    independently testable. The context lazily resolves paths so tests
    can inject custom dirs without touching settings.
    """

    def __init__(
        self,
        *,
        state_dir: Optional[Path] = None,
        vault_dir: Optional[Path] = None,
        now: Optional[float] = None,
    ) -> None:
        self._state_dir = state_dir
        self._vault_dir = vault_dir
        self.now = now if now is not None else time.time()

    @property
    def state_dir(self) -> Path:
        if self._state_dir is None:
            from brain.config import get_state_dir

            self._state_dir = Path(get_state_dir())
        return self._state_dir

    @property
    def vault_dir(self) -> Path:
        if self._vault_dir is None:
            from brain.config import get_vault_dir

            self._vault_dir = Path(get_vault_dir())
        return self._vault_dir


# ── built-in probes ──────────────────────────────────────────────────


def probe_stale_bridge_tasks(ctx: ProbeContext) -> list[FrictionFinding]:
    """Pending bridge tasks that haven't been processed."""
    from brain.bridge import TaskBridge

    try:
        bridge = TaskBridge(ctx.state_dir)
    except Exception:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
        return []
    pending = bridge.list_pending()
    if not pending:
        return []
    findings: list[FrictionFinding] = []
    very_old: list[str] = []
    cutoff = ctx.now - 3600.0  # 1h
    for env in pending:
        task_path = bridge.paths.tasks / env.filename()
        try:
            if task_path.stat().st_mtime < cutoff:
                very_old.append(env.id)
        except OSError:  # silent-ok: fail-soft, surface via metric/log elsewhere
            continue
    findings.append(
        FrictionFinding(
            probe="bridge.pending",
            severity=Severity.WARNING if pending else Severity.INFO,
            summary=f"{len(pending)} bridge task(s) pending",
            count=len(pending),
            detail=", ".join(env.id for env in pending[:5]) + ("…" if len(pending) > 5 else ""),
            suggested_action="run `sb bridge list` and either complete or release them",
            metadata={"task_ids": [env.id for env in pending]},
        )
    )
    if very_old:
        findings.append(
            FrictionFinding(
                probe="bridge.stale",
                severity=Severity.HIGH,
                summary=f"{len(very_old)} bridge task(s) older than 1h",
                count=len(very_old),
                detail=", ".join(very_old[:10]),
                suggested_action="inspect or purge stuck tasks via `sb bridge show <id>`",
                metadata={"task_ids": very_old},
            )
        )
    return findings


def probe_stale_inprogress(ctx: ProbeContext) -> list[FrictionFinding]:
    """Tasks claimed by a worker but never completed."""
    from brain.bridge.store import BridgePaths

    paths = BridgePaths(ctx.state_dir / "bridge")
    if not paths.in_progress.exists():
        return []
    cutoff = ctx.now - 600.0  # 10 min
    stuck: list[str] = []
    for p in paths.in_progress.glob("*.task.json"):
        try:
            if p.stat().st_mtime < cutoff:
                stuck.append(p.stem.replace(".task", ""))
        except OSError:  # silent-ok: fail-soft, surface via metric/log elsewhere
            continue
    if not stuck:
        return []
    return [
        FrictionFinding(
            probe="bridge.stuck_inprogress",
            severity=Severity.HIGH,
            summary=f"{len(stuck)} bridge task(s) stuck in in_progress >10m",
            count=len(stuck),
            detail=", ".join(stuck[:5]),
            suggested_action="release via `sb bridge` or inspect the worker logs",
            metadata={"files": stuck},
        )
    ]


def probe_old_open_loops(ctx: ProbeContext) -> list[FrictionFinding]:
    """Open loops in the vault that have lingered for a long time."""
    try:
        from brain.open_loops import scan_open_loops
    except ImportError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return []
    if not ctx.vault_dir.exists():
        return []
    try:
        items = scan_open_loops(ctx.vault_dir, limit=500)
    except Exception:  # noqa: BLE001 — friction scan must never raise  # silent-ok: fail-soft, surface via metric/log elsewhere
        return []
    if not items:
        return []
    old_threshold_days = 14
    very_old = [i for i in items if int(i.get("mtime_days") or 0) >= old_threshold_days]
    findings = [
        FrictionFinding(
            probe="vault.open_loops",
            severity=Severity.INFO,
            summary=f"{len(items)} open loop(s) tracked in vault",
            count=len(items),
            suggested_action="`sb open-loops` to triage",
            metadata={"total": len(items)},
        )
    ]
    if very_old:
        findings.append(
            FrictionFinding(
                probe="vault.open_loops.aged",
                severity=Severity.WARNING,
                summary=f"{len(very_old)} open loop(s) older than {old_threshold_days}d",
                count=len(very_old),
                detail="oldest: " + (very_old[0].get("text", "")[:80] if very_old else ""),
                suggested_action="resolve or archive aged loops via `sb open-loops fix`",
                metadata={"sample_path": very_old[0].get("path", "") if very_old else ""},
            )
        )
    return findings


def probe_heartbeat_stale(ctx: ProbeContext) -> list[FrictionFinding]:
    """Heartbeat files that look stuck or stale (daemon may have crashed)."""
    from brain.runtime.heartbeat import (
        DEFAULT_STALE_AFTER_SECONDS,
        list_daemons,
    )

    daemons = list_daemons(
        ctx.state_dir,
        stale_after_seconds=DEFAULT_STALE_AFTER_SECONDS,
    )
    stale = [d for d in daemons if not d.alive]
    if not stale:
        return []
    return [
        FrictionFinding(
            probe="daemon.heartbeat_stale",
            severity=Severity.HIGH,
            summary=f"{len(stale)} daemon heartbeat(s) stale",
            count=len(stale),
            detail=", ".join(f"{d.host}({d.age_seconds:.0f}s)" for d in stale),
            suggested_action="restart the daemon with `sb daemon start` or `sb serve`",
            metadata={"hosts": [d.host for d in stale]},
        )
    ]


def probe_aged_pending_questions(ctx: ProbeContext) -> list[FrictionFinding]:
    """Deferred questions to the operator that have lingered too long."""
    try:
        from brain.runtime.pending_questions import aged_open_questions, open_questions
    except ImportError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return []
    warn_cutoff = 24 * 3600.0  # 24h
    high_cutoff = 72 * 3600.0  # 72h
    open_recs = open_questions(ctx.state_dir)
    if not open_recs:
        return []
    findings: list[FrictionFinding] = [
        FrictionFinding(
            probe="questions.open",
            severity=Severity.INFO,
            summary=f"{len(open_recs)} pending question(s) for the operator",
            count=len(open_recs),
            suggested_action="run `sb questions list` to triage",
        )
    ]
    aged_warn = aged_open_questions(ctx.state_dir, warn_cutoff)
    aged_high = aged_open_questions(ctx.state_dir, high_cutoff)
    if aged_high:
        findings.append(
            FrictionFinding(
                probe="questions.aged_high",
                severity=Severity.HIGH,
                summary=f"{len(aged_high)} question(s) unanswered >72h",
                count=len(aged_high),
                detail=", ".join(q.id for q in aged_high[:5]),
                suggested_action="answer or cancel via `sb questions answer|cancel`",
                metadata={"ids": [q.id for q in aged_high]},
            )
        )
    elif aged_warn:
        findings.append(
            FrictionFinding(
                probe="questions.aged_warn",
                severity=Severity.WARNING,
                summary=f"{len(aged_warn)} question(s) unanswered >24h",
                count=len(aged_warn),
                detail=", ".join(q.id for q in aged_warn[:5]),
                suggested_action="answer or cancel via `sb questions answer|cancel`",
                metadata={"ids": [q.id for q in aged_warn]},
            )
        )
    return findings


def probe_owner_silence(ctx: ProbeContext) -> list[FrictionFinding]:
    """The owner hasn't been seen in a long time on any channel."""
    try:
        from brain.runtime.owner_activity import read_last, seconds_since_last
    except ImportError:  # silent-ok: fail-soft, surface via metric/log elsewhere
        return []
    last = read_last(ctx.state_dir)
    if last is None:
        # No record at all is an "info" signal — interesting but not actionable.
        return [
            FrictionFinding(
                probe="activity.no_record",
                severity=Severity.INFO,
                summary="No owner activity recorded yet",
                count=0,
                suggested_action="`sb activity touch` once to seed the tracker",
            )
        ]
    age = seconds_since_last(ctx.state_dir, now=ctx.now)
    if age is None:
        return []
    if age < 24 * 3600.0:
        return []
    severity = Severity.HIGH if age >= 7 * 24 * 3600.0 else Severity.WARNING
    return [
        FrictionFinding(
            probe="activity.silence",
            severity=severity,
            summary=(f"no owner activity for {age / 3600.0:.1f}h (last via {last.channel})"),
            count=int(age),
            suggested_action=("suppress proactive announcements and digest into a single summary"),
            metadata={"last_channel": last.channel, "last_ts": last.ts},
        )
    ]


def probe_bridge_archive_size(ctx: ProbeContext) -> list[FrictionFinding]:
    """Bridge archive growing without purges."""
    from brain.bridge.store import BridgePaths

    paths = BridgePaths(ctx.state_dir / "bridge")
    if not paths.archive.exists():
        return []
    files = list(paths.archive.glob("*.task.json"))
    if len(files) < 500:
        return []
    return [
        FrictionFinding(
            probe="bridge.archive_growth",
            severity=Severity.WARNING,
            summary=f"bridge archive has {len(files)} files",
            count=len(files),
            suggested_action="`sb bridge purge-archive --older-than-hours 168`",
        )
    ]


_BUILTIN_PROBES: dict[str, ProbeFn] = {
    "bridge.pending": probe_stale_bridge_tasks,
    "bridge.stuck_inprogress": probe_stale_inprogress,
    "bridge.archive_growth": probe_bridge_archive_size,
    "vault.open_loops": probe_old_open_loops,
    "daemon.heartbeat_stale": probe_heartbeat_stale,
    "questions.aged": probe_aged_pending_questions,
    "activity.silence": probe_owner_silence,
}


def available_probes() -> list[str]:
    return sorted(_BUILTIN_PROBES.keys())


# ── scanner ──────────────────────────────────────────────────────────


class FrictionScanner:
    """Runs registered probes against a context. Custom probes can be added."""

    def __init__(
        self,
        *,
        probes: Optional[dict[str, ProbeFn]] = None,
    ) -> None:
        self._probes: dict[str, ProbeFn] = dict(probes or _BUILTIN_PROBES)

    def register(self, name: str, probe: ProbeFn) -> None:
        self._probes[name] = probe

    def run(
        self,
        ctx: Optional[ProbeContext] = None,
        *,
        only: Optional[Iterable[str]] = None,
    ) -> FrictionReport:
        ctx = ctx or ProbeContext()
        names = set(only) if only is not None else set(self._probes)
        findings: list[FrictionFinding] = []
        for name, probe in self._probes.items():
            if name not in names:
                continue
            try:
                findings.extend(probe(ctx))
            except Exception:  # noqa: BLE001 — one bad probe must not break others  # silent-ok: fail-soft, surface via metric/log elsewhere
                continue
        return FrictionReport(findings=findings)


def scan(
    *,
    state_dir: Optional[Path] = None,
    vault_dir: Optional[Path] = None,
    only: Optional[Iterable[str]] = None,
) -> FrictionReport:
    """Convenience entry point: build a default context and run all probes."""
    ctx = ProbeContext(state_dir=state_dir, vault_dir=vault_dir)
    return FrictionScanner().run(ctx, only=only)
