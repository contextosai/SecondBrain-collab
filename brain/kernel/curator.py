"""Curator — autonomous lifecycle management for agent-created artifacts.

Agents in SecondBrain create a steady stream of small artifacts:
procedural memories, ad-hoc skills, scratch sub-agent definitions,
saved prompts, reflection notes. Left unchecked the catalog grows
without bound: stale entries clutter retrieval, dead skills bloat
tool schemas, never-used prompts make the picker noisier.

A *curator* is the background sweep that keeps that catalog healthy
*without ever destroying user data*. It tracks per-artifact usage,
auto-transitions cold artifacts through ``active → stale → archived``,
and exposes them through filtered queries. Anything pinned by the user
bypasses transitions entirely. Nothing is ever deleted; ``archived``
items remain queryable so a user-facing ``unarchive`` action can
restore them at any time.

The curator is intentionally storage-pluggable: an in-memory
``DictUsageStore`` is provided for tests and ephemeral runs, and a
``JSONFileUsageStore`` persists the same shape to a single JSON file
suitable for ``~/.secondbrain/<kind>/.usage.json``. Other backends
(SQLite, EventLog projection, etc.) can implement
:class:`UsageStoreProtocol`.

Idle-triggered: :meth:`Curator.maybe_sweep` is intended to be called
from a lifecycle hook (e.g. on session end, or once per N tool calls)
and it short-circuits unless enough wall-clock has elapsed since the
last sweep. That makes it safe to call from hot paths without
worrying about overhead.
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Literal, Protocol, runtime_checkable

logger = logging.getLogger(__name__)


__all__ = [
    "ArtifactState",
    "ArtifactUsage",
    "Curator",
    "CuratorConfig",
    "DictUsageStore",
    "JSONFileUsageStore",
    "SweepReport",
    "UsageStoreProtocol",
]


ArtifactState = Literal["active", "stale", "archived"]
_VALID_STATES: tuple[ArtifactState, ...] = ("active", "stale", "archived")


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------


def _now_utc() -> float:
    return datetime.now(timezone.utc).timestamp()


@dataclass(slots=True)
class ArtifactUsage:
    """Per-artifact usage record.

    All timestamps are Unix seconds (float). ``created_at`` is set on
    first record; ``last_activity_at`` is updated on every ``mark_used``;
    ``transitioned_at`` is the wall-clock time of the most recent state
    transition (matters for chained transitions like active → stale
    → archived across multiple sweeps).
    """

    artifact_id: str
    use_count: int = 0
    created_at: float = field(default_factory=_now_utc)
    last_activity_at: float = field(default_factory=_now_utc)
    transitioned_at: float = field(default_factory=_now_utc)
    state: ArtifactState = "active"
    pinned: bool = False
    metadata: dict = field(default_factory=dict)


@dataclass(slots=True, frozen=True)
class CuratorConfig:
    """Knobs for :class:`Curator` transitions.

    Defaults match the hermes-derived convention (30d to stale, 90d to
    archived) but can be tuned per call site — e.g. a skills catalog
    might want faster archival than a procedural-memory catalog.
    """

    stale_after_s: float = 30 * 24 * 3600  # 30d
    archive_after_s: float = 90 * 24 * 3600  # 90d
    sweep_interval_s: float = 24 * 3600  # 1d between sweeps

    def __post_init__(self) -> None:
        if self.stale_after_s < 0 or self.archive_after_s < 0:
            raise ValueError("transition windows must be non-negative")
        if self.archive_after_s < self.stale_after_s:
            raise ValueError(
                "archive_after_s must be >= stale_after_s "
                f"(got archive={self.archive_after_s}, stale={self.stale_after_s})"
            )

    @classmethod
    def for_model(
        cls,
        provider_name: str,
        model_id: str,
        *,
        sweep_interval_s: float | None = None,
    ) -> "CuratorConfig":
        """Build a config tuned to a specific catalogued model.

        The two transition windows scale with the model's
        ``max_context_window`` — a 2M-token Gemini Pro session can
        keep artifacts active much longer than an 8K Haiku one
        because the model can still meaningfully load them on
        demand. Falls back to the class default when the model is
        unknown.

        This is a *gentle* heuristic: artifacts with a context
        window <= 32K archive 4x faster than the default 30d/90d
        baseline; windows >= 512K extend by 2x; everything in
        between uses the defaults. Tune in the call site if these
        bands don't fit your artifact kind.
        """

        from brain.kernel.provider_registry import get_default_registry

        defaults = cls()
        resolved = get_default_registry().resolve_model(provider_name, model_id)
        if resolved is None:
            return defaults
        _, model_info = resolved
        window = model_info.max_context_window
        if window <= 32_000:
            scale = 0.25
        elif window >= 512_000:
            scale = 2.0
        else:
            scale = 1.0
        return cls(
            stale_after_s=defaults.stale_after_s * scale,
            archive_after_s=defaults.archive_after_s * scale,
            sweep_interval_s=(
                sweep_interval_s if sweep_interval_s is not None else defaults.sweep_interval_s
            ),
        )


@dataclass(slots=True)
class SweepReport:
    """Outcome of a single :meth:`Curator.sweep` call."""

    swept_at: float
    examined: int = 0
    transitioned_to_stale: list[str] = field(default_factory=list)
    transitioned_to_archived: list[str] = field(default_factory=list)
    skipped_pinned: int = 0
    skipped_throttled: bool = False
    """True when :meth:`Curator.maybe_sweep` short-circuited."""


# ---------------------------------------------------------------------------
# Storage protocol + implementations
# ---------------------------------------------------------------------------


@runtime_checkable
class UsageStoreProtocol(Protocol):
    """Persistence seam for the curator.

    Implementations must be safe to read concurrently. Writes can be
    serialised externally (the curator holds a per-instance lock around
    bulk operations).
    """

    def get(self, artifact_id: str) -> ArtifactUsage | None: ...

    def put(self, usage: ArtifactUsage) -> None: ...

    def delete(self, artifact_id: str) -> bool:
        """Remove an artifact record. Used only by explicit user action.

        The curator itself never calls this — it transitions to
        ``archived`` instead. Provided so user-facing tooling can offer
        a "forget" action when the user really means it.
        """
        ...

    def all(self) -> Iterable[ArtifactUsage]: ...


class DictUsageStore:
    """In-memory ``UsageStoreProtocol`` implementation."""

    def __init__(self) -> None:
        self._rows: dict[str, ArtifactUsage] = {}
        self._lock = threading.Lock()

    def get(self, artifact_id: str) -> ArtifactUsage | None:
        with self._lock:
            row = self._rows.get(artifact_id)
            if row is None:
                return None
            # Defensive copy so callers can't mutate the stored row.
            return ArtifactUsage(**asdict(row))

    def put(self, usage: ArtifactUsage) -> None:
        with self._lock:
            self._rows[usage.artifact_id] = ArtifactUsage(**asdict(usage))

    def delete(self, artifact_id: str) -> bool:
        with self._lock:
            return self._rows.pop(artifact_id, None) is not None

    def all(self) -> Iterable[ArtifactUsage]:
        with self._lock:
            return [ArtifactUsage(**asdict(row)) for row in self._rows.values()]


class JSONFileUsageStore:
    """Single-file JSON ``UsageStoreProtocol`` implementation.

    The file format is ``{"artifacts": [<ArtifactUsage dict>, …]}``.
    Loads lazily on first access; saves atomically (temp file + rename)
    on every mutation. The file is created on first ``put`` if missing.
    Safe across threads in a single process; for multi-process safety
    layer an OS file lock on top.
    """

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._lock = threading.Lock()
        self._rows: dict[str, ArtifactUsage] | None = None

    def _load(self) -> dict[str, ArtifactUsage]:
        if self._rows is not None:
            return self._rows
        rows: dict[str, ArtifactUsage] = {}
        if self._path.exists():
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                logger.warning("curator: failed to read %s (%s); starting fresh", self._path, exc)
                raw = {}
            entries = raw.get("artifacts", []) if isinstance(raw, dict) else []
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                try:
                    row = ArtifactUsage(**entry)
                except TypeError as exc:
                    logger.debug("curator: skipping malformed row in %s: %s", self._path, exc)
                    continue
                rows[row.artifact_id] = row
        self._rows = rows
        return rows

    def _save(self) -> None:
        if self._rows is None:
            return
        payload = {"artifacts": [asdict(row) for row in self._rows.values()]}
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(self._path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, sort_keys=True, indent=2), encoding="utf-8")
        tmp.replace(self._path)

    def get(self, artifact_id: str) -> ArtifactUsage | None:
        with self._lock:
            rows = self._load()
            row = rows.get(artifact_id)
            return ArtifactUsage(**asdict(row)) if row is not None else None

    def put(self, usage: ArtifactUsage) -> None:
        with self._lock:
            rows = self._load()
            rows[usage.artifact_id] = ArtifactUsage(**asdict(usage))
            self._save()

    def delete(self, artifact_id: str) -> bool:
        with self._lock:
            rows = self._load()
            removed = rows.pop(artifact_id, None) is not None
            if removed:
                self._save()
            return removed

    def all(self) -> Iterable[ArtifactUsage]:
        with self._lock:
            rows = self._load()
            return [ArtifactUsage(**asdict(row)) for row in rows.values()]


# ---------------------------------------------------------------------------
# Curator
# ---------------------------------------------------------------------------


class Curator:
    """Track artifact usage and auto-transition cold artifacts.

    Typical wiring::

        store = JSONFileUsageStore("/var/run/secondbrain/skills/.usage.json")
        curator = Curator(store=store, config=CuratorConfig())

        # On every artifact use:
        curator.mark_used("skill:summarise-meeting")

        # On idle / session end:
        report = curator.maybe_sweep()
        if report.transitioned_to_archived:
            logger.info("archived: %s", report.transitioned_to_archived)

    Threading: ``Curator`` is safe for concurrent ``mark_used`` calls.
    ``sweep`` and ``maybe_sweep`` serialise across threads via an
    internal lock so two callers can't double-transition the same row.
    """

    def __init__(
        self,
        *,
        store: UsageStoreProtocol | None = None,
        config: CuratorConfig | None = None,
        clock: "callable | None" = None,
    ) -> None:
        self._store = store or DictUsageStore()
        self._config = config or CuratorConfig()
        self._clock = clock or _now_utc
        self._last_sweep_at: float = 0.0
        self._sweep_lock = threading.Lock()

    # ------------------------------------------------------------------
    # Tracking
    # ------------------------------------------------------------------

    def mark_used(
        self,
        artifact_id: str,
        *,
        revive: bool = True,
        metadata: dict | None = None,
    ) -> ArtifactUsage:
        """Bump ``use_count`` and ``last_activity_at`` for *artifact_id*.

        When *revive* is True (the default) a stale or archived artifact
        is moved back to ``active`` — using something is implicit
        evidence it isn't dead.
        """

        now = self._clock()
        existing = self._store.get(artifact_id)
        if existing is None:
            usage = ArtifactUsage(
                artifact_id=artifact_id,
                use_count=1,
                created_at=now,
                last_activity_at=now,
                transitioned_at=now,
                state="active",
                metadata=dict(metadata or {}),
            )
        else:
            usage = existing
            usage.use_count += 1
            usage.last_activity_at = now
            if metadata:
                usage.metadata.update(metadata)
            if revive and usage.state != "active" and not usage.pinned:
                usage.state = "active"
                usage.transitioned_at = now
        self._store.put(usage)
        return usage

    def pin(self, artifact_id: str, *, pinned: bool = True) -> ArtifactUsage:
        """Pin or unpin *artifact_id*. Pinned artifacts bypass sweeps."""

        existing = self._store.get(artifact_id) or ArtifactUsage(artifact_id=artifact_id)
        existing.pinned = bool(pinned)
        self._store.put(existing)
        return existing

    def set_state(self, artifact_id: str, state: ArtifactState) -> ArtifactUsage:
        """Force-set an artifact's state (e.g. user-driven archive/unarchive)."""

        if state not in _VALID_STATES:
            raise ValueError(f"unknown ArtifactState: {state!r}")
        existing = self._store.get(artifact_id) or ArtifactUsage(artifact_id=artifact_id)
        existing.state = state
        existing.transitioned_at = self._clock()
        self._store.put(existing)
        return existing

    def get(self, artifact_id: str) -> ArtifactUsage | None:
        return self._store.get(artifact_id)

    def list(
        self,
        *,
        state: ArtifactState | None = None,
        pinned: bool | None = None,
    ) -> list[ArtifactUsage]:
        rows = list(self._store.all())
        if state is not None:
            rows = [r for r in rows if r.state == state]
        if pinned is not None:
            rows = [r for r in rows if r.pinned is pinned]
        return rows

    # ------------------------------------------------------------------
    # Sweep
    # ------------------------------------------------------------------

    def maybe_sweep(self) -> SweepReport:
        """Run :meth:`sweep` only if ``sweep_interval_s`` has elapsed.

        Cheap to call from a hot path — short-circuits to a no-op
        ``SweepReport`` when throttled.
        """

        now = self._clock()
        if now - self._last_sweep_at < self._config.sweep_interval_s:
            return SweepReport(swept_at=now, skipped_throttled=True)
        return self.sweep()

    def sweep(self) -> SweepReport:
        """Examine every artifact and apply transitions where due."""

        with self._sweep_lock:
            now = self._clock()
            report = SweepReport(swept_at=now)
            for row in self._store.all():
                report.examined += 1
                if row.pinned:
                    report.skipped_pinned += 1
                    continue
                idle = now - row.last_activity_at
                # archive takes priority — it's the terminal state.
                if row.state in ("active", "stale") and idle >= self._config.archive_after_s:
                    row.state = "archived"
                    row.transitioned_at = now
                    self._store.put(row)
                    report.transitioned_to_archived.append(row.artifact_id)
                    continue
                if row.state == "active" and idle >= self._config.stale_after_s:
                    row.state = "stale"
                    row.transitioned_at = now
                    self._store.put(row)
                    report.transitioned_to_stale.append(row.artifact_id)
                    continue
            self._last_sweep_at = now
            return report
