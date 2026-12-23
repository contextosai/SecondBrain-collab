"""Morning digest: the proactive surface for the second brain.

Walks the vault + artifact store + karma ledger and surfaces things the user
should look at *today* without having to ask:

  * Stale commitments — open loops whose source file is older than
    ``stale_days`` (default 14) and were never closed.
  * Karma next-actions — corrective actions the cognitive stack queued from
    regretted runs.
  * Capture pulse — how many notes landed in each vault folder during the
    last ``capture_window_days`` (default 7).

The output is a dataclass so the CLI renderer is dumb and tests don't need a
Typer runner.
"""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

from brain.utils.hidden_paths import is_hidden_path


@dataclass
class StaleCommitment:
    """A follow-up the vault claims is still open and is going cold."""

    body: str
    source_file: str
    age_days: int
    priority: str | None = None


@dataclass
class KarmaAction:
    """A next-action surfaced by the karma ledger."""

    id: str
    description: str
    source: str
    due_date: str | None = None


@dataclass
class CapturePulse:
    """Per-folder count of notes captured in the last window."""

    folder: str
    count: int


@dataclass
class MorningDigest:
    generated_at: str
    stale_commitments: list[StaleCommitment] = field(default_factory=list)
    karma_actions: list[KarmaAction] = field(default_factory=list)
    capture_pulse: list[CapturePulse] = field(default_factory=list)
    days_since_last_meeting: int | None = None

    def is_empty(self) -> bool:
        return not self.stale_commitments and not self.karma_actions and not self.capture_pulse


def build_morning_digest(
    vault_path: Path,
    *,
    now: float | None = None,
    stale_days: int = 14,
    capture_window_days: int = 7,
    top_n: int = 5,
    open_loops: Sequence[object] | None = None,
    karma_actions: Sequence[dict] | None = None,
    dedup_key_fn=None,
) -> MorningDigest:
    """Walk the vault and return the digest.

    Args:
        vault_path: Vault root.
        now: Override for ``time.time()``; tests pass a frozen clock.
        stale_days: A commitment is "stale" when its source file's mtime is
            older than this many days.
        capture_window_days: Window for capture pulse counts.
        top_n: Cap the stale-commitments list at this many entries.
        open_loops: Optional pre-fetched artifact-store open-loop records
            (each must expose ``.body`` and ``.evidence_refs``). Lets tests
            inject without standing up the real store.
        karma_actions: Optional pre-fetched karma next-action dicts (each
            must have ``id``, ``description``, ``source``, ``due_date``).
        dedup_key_fn: Optional callable ``body -> str`` for collapsing near-
            duplicate loops. Falls back to a no-op so unit tests don't have
            to import the CLI helper.
    """
    now = now if now is not None else time.time()
    vault_path = Path(vault_path)
    generated_at = datetime.now(timezone.utc).isoformat()

    if dedup_key_fn is None:
        dedup_key_fn = lambda body: body  # noqa: E731

    stale = _collect_stale_commitments(
        vault_path,
        open_loops or [],
        now=now,
        stale_days=stale_days,
        top_n=top_n,
        dedup_key_fn=dedup_key_fn,
    )
    karma = _adapt_karma_actions(karma_actions or [])
    pulse = _capture_pulse(vault_path, now=now, window_days=capture_window_days)
    days_since_last_meeting = _days_since_last_meeting(vault_path, now=now)

    return MorningDigest(
        generated_at=generated_at,
        stale_commitments=stale,
        karma_actions=karma,
        capture_pulse=pulse,
        days_since_last_meeting=days_since_last_meeting,
    )


def _collect_stale_commitments(
    vault_path: Path,
    open_loops: Sequence[object],
    *,
    now: float,
    stale_days: int,
    top_n: int,
    dedup_key_fn,
) -> list[StaleCommitment]:
    seen: set[str] = set()
    out: list[StaleCommitment] = []
    for loop in open_loops:
        body = getattr(loop, "body", "") or ""
        key = dedup_key_fn(body)
        if not key or key in seen:
            continue
        evidence_refs = getattr(loop, "evidence_refs", None) or []
        source = evidence_refs[0] if evidence_refs else ""
        age_days = _age_days_for_source(source, now=now)
        if age_days is None or age_days < stale_days:
            continue
        seen.add(key)
        out.append(
            StaleCommitment(
                body=body,
                source_file=source,
                age_days=age_days,
                priority=getattr(loop, "priority", None),
            )
        )
    # Oldest first — the longer something has sat, the more it deserves the
    # daily nudge.
    out.sort(key=lambda c: c.age_days, reverse=True)
    return out[:top_n]


def _adapt_karma_actions(actions: Sequence[dict]) -> list[KarmaAction]:
    return [
        KarmaAction(
            id=str(a.get("id", "")),
            description=str(a.get("description", "")),
            source=str(a.get("source", "")),
            due_date=a.get("due_date"),
        )
        for a in actions
        if a.get("description")
    ]


def _capture_pulse(vault_path: Path, *, now: float, window_days: int) -> list[CapturePulse]:
    if not vault_path.exists():
        return []
    cutoff = now - window_days * 86400
    counts: Counter[str] = Counter()
    for md_file in vault_path.rglob("*.md"):
        if is_hidden_path(md_file, vault_path):
            continue
        try:
            if md_file.stat().st_mtime < cutoff:
                continue
        except OSError:
            continue
        try:
            top = md_file.relative_to(vault_path).parts[0]
        except ValueError:
            continue
        counts[top] += 1
    return [CapturePulse(folder=f, count=c) for f, c in counts.most_common()]


def _days_since_last_meeting(vault_path: Path, *, now: float) -> int | None:
    meetings_dir = vault_path / "04_meetings"
    if not meetings_dir.exists():
        return None
    latest_mtime: float | None = None
    for md in meetings_dir.glob("*.md"):
        try:
            mtime = md.stat().st_mtime
        except OSError:
            continue
        if latest_mtime is None or mtime > latest_mtime:
            latest_mtime = mtime
    if latest_mtime is None:
        return None
    return max(0, int((now - latest_mtime) / 86400))


def _age_days_for_source(source: str, *, now: float) -> int | None:
    if not source:
        return None
    p = Path(source)
    if not p.exists():
        return None
    try:
        return max(0, int((now - p.stat().st_mtime) / 86400))
    except OSError:
        return None
