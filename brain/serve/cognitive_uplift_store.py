"""Durable, time-indexed event log for cognitive uplift counters.

The Prometheus counters in :mod:`brain.serve.metrics` are
process-cumulative — they count from process start, and reset on every
restart. That's fine for /metrics (Prometheus servers handle counter
resets via rate()), but it makes ``/v1/cognitive/uplift`` two things at
once:

  1. **A scoreboard** for the current process. Honest, but useless once
     adopters want to compare *this week* to *last week*.
  2. **An audit trail** of self-improvement work done by the
     Antahkarana stack + Autotune. Honest only if it survives restarts.

This module is the second one: an append-only SQLite log of every
cognitive event, indexed by timestamp and workspace, so
``/v1/cognitive/uplift?since=7d`` actually means *the last 7 days*
across process boundaries.

Layout::

    cognitive_events
      id INTEGER PRIMARY KEY
      layer TEXT NOT NULL          -- "chitta_synthesis" / "manas_preload" / ...
      label TEXT NOT NULL          -- the layer-specific category/outcome/reason
      workspace TEXT NOT NULL      -- "_default" in single-tenant
      count INTEGER NOT NULL       -- usually 1; chitta records cluster size
      ts INTEGER NOT NULL          -- unix-millis at write time

Indexes: ``(ts, workspace)`` and ``(layer, ts)`` so ``aggregate(...)``
hits an index for every supported filter combination.

Cardinality bound: workspaces are registered, layer names are five
fixed values, label values are bounded enums (per-layer). The DB is
write-heavy and read-cheap; expected volume is ~tens of writes/second
under a busy adopter, well within SQLite's comfort zone.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)


# Five known cognitive layers — used by ``aggregate`` to always return
# every key (so adopter dashboards don't have to defend against missing
# layers). Mirrored in ``brain/serve/metrics.py`` and the uplift route.
_KNOWN_LAYERS = (
    "chitta_synthesis",
    "manas_preload",
    "viveka_block",
    "karma_outcome",
    "autotune_mutation",
)


_SCHEMA = """
CREATE TABLE IF NOT EXISTS cognitive_events (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    layer     TEXT    NOT NULL,
    label     TEXT    NOT NULL,
    workspace TEXT    NOT NULL,
    count     INTEGER NOT NULL,
    ts        INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_cognitive_ts_workspace
    ON cognitive_events (ts, workspace);

CREATE INDEX IF NOT EXISTS idx_cognitive_layer_ts
    ON cognitive_events (layer, ts);
"""


class CognitiveUpliftStore:
    """Append-only event log for the cognitive uplift counters.

    A single store instance is shared across the process. Methods are
    thread-safe via an internal lock around the connection. Writes are
    autocommit + WAL so a crash mid-write loses at most the in-flight
    record, never the whole log.
    """

    def __init__(self, db_path: Path | str) -> None:
        self._db_path = str(db_path)
        Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(
            self._db_path,
            check_same_thread=False,
            isolation_level=None,  # autocommit
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA synchronous=NORMAL;")
        with self._lock:
            self._conn.executescript(_SCHEMA)

    # ── writes ──────────────────────────────────────────────────────────

    def record(
        self,
        *,
        layer: str,
        label: str,
        count: int = 1,
        workspace: str = "_default",
        at: Optional[datetime] = None,
    ) -> None:
        """Append one event. Best-effort — exceptions are caught and
        logged at debug level. Never raises into the caller's path."""
        if count <= 0:
            return
        ts = int((at or datetime.now(timezone.utc)).timestamp() * 1000)
        try:
            with self._lock:
                self._conn.execute(
                    "INSERT INTO cognitive_events (layer, label, workspace, count, ts) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        str(layer),
                        str(label),
                        str(workspace) or "_default",
                        int(count),
                        ts,
                    ),
                )
        except sqlite3.Error:
            log.debug("CognitiveUpliftStore.record failed", exc_info=True)

    # ── reads ──────────────────────────────────────────────────────────

    def aggregate(
        self,
        *,
        since: Optional[datetime] = None,
        until: Optional[datetime] = None,
        workspace: Optional[str] = None,
    ) -> dict[str, dict[str, dict[str, int]]]:
        """Aggregate events into ``{layer: {"by_label": {...}, "by_workspace": {...}, "total": N}}``.

        ``since``/``until`` filter by event timestamp; either or both
        may be ``None``. ``workspace`` filters to one tenant when set.

        Always returns every known layer (with zeros if no events) so
        adopters don't have to defend against missing keys.
        """
        clauses: list[str] = []
        args: list[object] = []
        if since is not None:
            clauses.append("ts >= ?")
            args.append(int(since.timestamp() * 1000))
        if until is not None:
            clauses.append("ts < ?")
            args.append(int(until.timestamp() * 1000))
        if workspace:
            clauses.append("workspace = ?")
            args.append(workspace)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""

        sql = (
            f"SELECT layer, label, workspace, SUM(count) AS n "  # noqa: S608
            f"FROM cognitive_events {where} "
            f"GROUP BY layer, label, workspace"
        )

        out: dict[str, dict[str, dict[str, int]]] = {
            layer: {"by_label": {}, "by_workspace": {}, "total": 0}
            for layer in _KNOWN_LAYERS
        }

        try:
            with self._lock:
                rows = self._conn.execute(sql, args).fetchall()
        except sqlite3.Error:
            log.debug("CognitiveUpliftStore.aggregate failed", exc_info=True)
            return out

        for row in rows:
            layer = row["layer"]
            label = row["label"]
            ws = row["workspace"] or "_default"
            n = int(row["n"] or 0)
            slot = out.setdefault(
                layer, {"by_label": {}, "by_workspace": {}, "total": 0}
            )
            by_label = slot["by_label"]
            by_workspace = slot["by_workspace"]
            by_label[label] = int(by_label.get(label, 0)) + n
            by_workspace[ws] = int(by_workspace.get(ws, 0)) + n
            slot["total"] = int(slot["total"]) + n

        return out

    def total_events(self) -> int:
        """Number of rows currently in the log. Used by health checks
        and tests; not part of the route surface."""
        try:
            with self._lock:
                row = self._conn.execute(
                    "SELECT COUNT(*) AS n FROM cognitive_events"
                ).fetchone()
            return int(row["n"] if row else 0)
        except sqlite3.Error:
            return 0

    def cleanup(self, *, older_than: datetime) -> int:
        """Drop rows older than ``older_than``. Returns rows removed.
        Call from a periodic task; a missed run just keeps more history."""
        cutoff = int(older_than.timestamp() * 1000)
        try:
            with self._lock:
                cur = self._conn.execute(
                    "DELETE FROM cognitive_events WHERE ts < ?", (cutoff,)
                )
                return int(cur.rowcount or 0)
        except sqlite3.Error:
            return 0

    def close(self) -> None:
        try:
            with self._lock:
                self._conn.close()
        except sqlite3.Error:
            pass


# ── per-tenant store cache ─────────────────────────────────────────────────
#
# Under ``SB_MULTI_TENANT=1`` each workspace gets its own SQLite file so
# tenants are physically separated, not just logically by ``workspace``
# column. In single-tenant mode there's a single store at the legacy
# path. The cache is keyed by workspace_id (or ``"_default"``) so
# repeated calls return the same instance.

_store_cache: dict[str, CognitiveUpliftStore] = {}
_store_cache_lock = threading.Lock()


import re  # noqa: E402

_SAFE_WORKSPACE_RE = re.compile(r"[^A-Za-z0-9_.-]+")


def _safe_workspace_segment(workspace_id: str) -> str:
    """Sanitize a workspace_id for use as a path component. Bounded
    blast radius — any character outside ``[A-Za-z0-9._-]`` becomes
    ``_``. Empty or all-unsafe inputs collapse to ``_default``."""
    cleaned = _SAFE_WORKSPACE_RE.sub("_", workspace_id or "")
    return cleaned or "_default"


def _resolve_db_path(workspace_id: str | None) -> Path | None:
    """Resolve the DB path for a workspace.

    * ``workspace_id is None`` (single-tenant mode): legacy path
      ``state/cognitive/events.db`` — preserved exactly so existing
      single-tenant deployments keep their data.
    * ``workspace_id is set``: per-tenant path
      ``state/cognitive/<sanitized>/events.db`` so each tenant's data
      lives in its own file.

    Returns ``None`` if settings aren't initialized.
    """
    try:
        from brain.config import get_settings

        state_dir = Path(get_settings().paths.state_dir)
    except Exception:  # noqa: BLE001
        return None
    base = state_dir / "cognitive"
    if workspace_id is None:
        return base / "events.db"
    return base / _safe_workspace_segment(workspace_id) / "events.db"


def _resolve_active_workspace() -> str | None:
    """Read the multi-tenant ContextVar; ``None`` when single-tenant."""
    try:
        from brain.workspaces.middleware import current_workspace_id

        return current_workspace_id()
    except Exception:  # noqa: BLE001
        return None


def get_uplift_store(*, workspace: str | None = None) -> CognitiveUpliftStore | None:
    """Return the uplift store for the active (or specified) workspace.

    ``workspace`` arg overrides the ContextVar resolver — useful when a
    caller wants to read another tenant's history (CLI tooling) or when
    the request is outside an HTTP context.

    Returns ``None`` if settings aren't initialized or if the store
    couldn't be opened. Callers MUST tolerate ``None`` — observability
    is best-effort, never load-bearing.
    """
    ws = workspace if workspace is not None else _resolve_active_workspace()
    cache_key = ws if ws is not None else "_single_tenant"

    cached = _store_cache.get(cache_key)
    if cached is not None:
        return cached

    with _store_cache_lock:
        cached = _store_cache.get(cache_key)
        if cached is not None:
            return cached
        path = _resolve_db_path(ws)
        if path is None:
            return None
        try:
            store = CognitiveUpliftStore(path)
        except Exception:  # noqa: BLE001
            log.debug("Could not open CognitiveUpliftStore at %s", path, exc_info=True)
            return None
        _store_cache[cache_key] = store
    return store


def reset_uplift_store_for_tests(
    store: CognitiveUpliftStore | None = None,
    *,
    workspace: str | None = None,
) -> None:
    """Test hook: replace (or clear) the cache entry for one workspace.

    ``workspace=None`` targets the single-tenant slot. Pass
    ``store=None`` to drop the entry. Production code never calls this.
    """
    cache_key = workspace if workspace is not None else "_single_tenant"
    with _store_cache_lock:
        existing = _store_cache.get(cache_key)
        if existing is not None and store is not existing:
            try:
                existing.close()
            except Exception:  # noqa: BLE001
                pass
        if store is None:
            _store_cache.pop(cache_key, None)
        else:
            _store_cache[cache_key] = store


def reset_all_uplift_stores_for_tests() -> None:
    """Drop every cached store. Use between test classes that swap out
    the settings-resolved path."""
    with _store_cache_lock:
        for store in list(_store_cache.values()):
            try:
                store.close()
            except Exception:  # noqa: BLE001
                pass
        _store_cache.clear()


# ── since= parser shared by route and CLI ──────────────────────────────────


def parse_since(raw: str) -> datetime:
    """Parse a ``?since=`` query parameter.

    Accepts either:
      * an ISO 8601 datetime (``2026-05-01T00:00:00Z`` or
        ``2026-05-01``), interpreted as UTC if naive, OR
      * a duration like ``7d``, ``24h``, ``60m``, ``3600s``,
        interpreted as ``now - <duration>``.

    Raises ``ValueError`` on garbage input. Route callers map that to a
    400 response.
    """
    raw = (raw or "").strip()
    if not raw:
        raise ValueError("since must not be empty")

    if raw and raw[-1].lower() in {"d", "h", "m", "s"} and raw[:-1].replace(".", "", 1).isdigit():
        amount = float(raw[:-1])
        unit = raw[-1].lower()
        seconds_per = {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]
        delta_seconds = amount * seconds_per
        return datetime.now(timezone.utc) - timedelta(seconds=delta_seconds)

    iso = raw.replace("Z", "+00:00") if raw.endswith("Z") else raw
    parsed = datetime.fromisoformat(iso)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


__all__ = [
    "CognitiveUpliftStore",
    "get_uplift_store",
    "reset_uplift_store_for_tests",
    "reset_all_uplift_stores_for_tests",
    "parse_since",
]
