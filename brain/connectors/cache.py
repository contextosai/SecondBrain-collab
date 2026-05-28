"""Two-tier cache for connector directory listings + token introspection.

This is a purpose-built cache for connector adapters (Microsoft 365, Google,
Slack, ...). It is *not* a generic key/value cache and intentionally has no
overlap with :mod:`brain.mcp.cache` (which caches MCP discovery state) or
``brain.kernel`` caches. Concerns are kept separate because the lifecycle,
invalidation rules, and storage layout differ.

Layered design:

* in-memory TTL — first hop, monotonic-clock expiry, per-process.
* on-disk JSON — survives process restarts; lazy-hydrates the memory tier.

The cache key encodes ``provider``, ``account_id`` (tenant / workspace),
and an optional ``principal`` (UPN / user id). Different principals therefore
get different entries even on the same tenant — important for app-only flows
where one process may target multiple mailboxes.

Disk layout::

    <cache_dir>/<provider>/<sha256-of-key>.json

Atomic writes via :func:`os.replace`. No fsync — that would be overkill for
a cache that callers must always treat as best-effort.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from threading import Lock
from typing import Any

logger = logging.getLogger(__name__)

__all__ = [
    "CachedConnectorEntry",
    "ConnectorCache",
    "ConnectorCacheKey",
    "default_connector_cache_dir",
]


# ---------------------------------------------------------------------------
# Keys / entries
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ConnectorCacheKey:
    """Stable identity for a cached connector lookup.

    ``provider`` is the connector adapter name (``"m365_app_only"``,
    ``"slack"``, ...). ``account_id`` scopes the entry to a single tenant
    or workspace. ``principal`` distinguishes per-user lookups (delegated
    flows); leave it ``None`` for app-only / workspace-global entries.
    """

    provider: str
    account_id: str
    principal: str | None = None

    def __post_init__(self) -> None:  # noqa: D401 — validates immutable shape
        if not str(self.provider).strip():
            raise ValueError("ConnectorCacheKey.provider must be non-empty")
        if not str(self.account_id).strip():
            raise ValueError("ConnectorCacheKey.account_id must be non-empty")

    def _fingerprint(self) -> str:
        # Stable hash across processes (repr() order is fixed for frozen
        # dataclasses with primitive fields).
        return hashlib.sha256(repr(self).encode("utf-8")).hexdigest()[:32]


@dataclass
class CachedConnectorEntry:
    """One cache row — key + payload + monotonic timestamp + TTL."""

    key: ConnectorCacheKey
    payload: Any
    cached_at: float  # monotonic clock
    ttl_s: float

    def is_expired(self, *, now: float | None = None) -> bool:
        now_v = time.monotonic() if now is None else now
        return self.cached_at + self.ttl_s < now_v


# ---------------------------------------------------------------------------
# Default location
# ---------------------------------------------------------------------------


def default_connector_cache_dir() -> Path:
    """Resolve the default cache root, preferring the kernel's profile home.

    Falls back to ``~/.secondbrain/connector_cache`` when the kernel module
    is unavailable (keeps this module importable in minimal environments).
    """

    try:
        from brain.kernel import current_kernel_home
    except Exception:  # pragma: no cover — defensive: keep cache usable
        return (Path.home() / ".secondbrain" / "connector_cache").resolve()
    home = current_kernel_home()
    return (home.cache_dir / "connector_cache").resolve()


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------


class ConnectorCache:
    """In-memory TTL + on-disk JSON two-tier cache.

    Disk reads/writes are best-effort: an unreadable or malformed file is
    treated as a miss (and silently removed). The cache never raises on
    storage faults — callers may rely on it to degrade to a transparent
    miss when the filesystem is unhappy.
    """

    def __init__(
        self,
        *,
        cache_dir: Path | str | None = None,
        default_ttl_s: float = 3600.0,
    ) -> None:
        self.cache_dir = Path(cache_dir or default_connector_cache_dir()).resolve()
        if default_ttl_s <= 0:
            raise ValueError("default_ttl_s must be > 0")
        self.default_ttl_s = float(default_ttl_s)
        self._memory: dict[ConnectorCacheKey, CachedConnectorEntry] = {}
        self._lock = Lock()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def get(self, key: ConnectorCacheKey) -> Any | None:
        """Return the payload for *key* or ``None`` if missing/expired."""

        with self._lock:
            entry = self._memory.get(key)
            if entry is not None:
                if not entry.is_expired():
                    return entry.payload
                self._memory.pop(key, None)

        # Memory miss — try disk.
        disk_entry = self._read_disk(key)
        if disk_entry is None:
            return None
        if disk_entry.is_expired():
            # Garbage-collect a stale on-disk row eagerly.
            self._unlink_disk(key)
            return None
        with self._lock:
            self._memory[key] = disk_entry
        return disk_entry.payload

    def set(
        self,
        key: ConnectorCacheKey,
        payload: Any,
        *,
        ttl_s: float | None = None,
    ) -> None:
        """Store *payload* under *key*; promotes to both memory and disk."""

        ttl = float(ttl_s) if ttl_s is not None else self.default_ttl_s
        if ttl <= 0:
            raise ValueError("ttl_s must be > 0")
        entry = CachedConnectorEntry(
            key=key, payload=payload, cached_at=time.monotonic(), ttl_s=ttl
        )
        with self._lock:
            self._memory[key] = entry
        self._write_disk(entry)

    def invalidate(self, key: ConnectorCacheKey) -> None:
        """Drop *key* from memory and disk. Idempotent."""

        with self._lock:
            self._memory.pop(key, None)
        self._unlink_disk(key)

    def invalidate_provider(self, provider: str) -> int:
        """Drop every entry for *provider*. Returns the count removed."""

        provider = str(provider).strip()
        if not provider:
            return 0
        removed = 0
        with self._lock:
            for k in [k for k in self._memory if k.provider == provider]:
                self._memory.pop(k, None)
                removed += 1
        # Disk side: blow away the per-provider subdirectory.
        provider_dir = self._provider_dir(provider)
        if provider_dir.is_dir():
            for child in provider_dir.iterdir():
                if child.suffix == ".json":
                    try:
                        child.unlink()
                        removed += 1
                    except OSError:
                        pass
        return removed

    def clear(self) -> None:
        """Drop *all* entries (memory + disk). Mostly for tests."""

        with self._lock:
            self._memory.clear()
        if self.cache_dir.is_dir():
            for child in self.cache_dir.glob("*/*.json"):
                try:
                    child.unlink()
                except OSError:
                    pass

    # ------------------------------------------------------------------
    # Disk helpers
    # ------------------------------------------------------------------

    def _provider_dir(self, provider: str) -> Path:
        return self.cache_dir / provider

    def _disk_path(self, key: ConnectorCacheKey) -> Path:
        return self._provider_dir(key.provider) / f"{key._fingerprint()}.json"

    def _read_disk(self, key: ConnectorCacheKey) -> CachedConnectorEntry | None:
        path = self._disk_path(key)
        if not path.exists():
            return None
        try:
            raw = path.read_text(encoding="utf-8")
            data = json.loads(raw)
        except (OSError, json.JSONDecodeError) as exc:
            logger.debug("connector_cache: discarding unreadable %s (%s)", path, exc)
            try:
                path.unlink()
            except OSError:
                pass
            return None

        # Validate shape; treat anything weird as a miss.
        try:
            stored_key = ConnectorCacheKey(
                provider=str(data["key"]["provider"]),
                account_id=str(data["key"]["account_id"]),
                principal=(
                    None if data["key"].get("principal") is None else str(data["key"]["principal"])
                ),
            )
            if stored_key != key:
                # Hash collision is essentially impossible at sha256-32, but
                # be defensive — never serve someone else's payload.
                return None
            ttl = float(data["ttl_s"])
            wallclock_cached_at = float(data["cached_at_wallclock"])
        except (KeyError, TypeError, ValueError):
            return None

        # Disk uses wall-clock time (monotonic doesn't survive a process
        # restart). Convert back to a monotonic-equivalent timestamp:
        # subtract the elapsed wall-clock seconds from "now".
        elapsed = max(0.0, time.time() - wallclock_cached_at)
        cached_at_monotonic = time.monotonic() - elapsed
        return CachedConnectorEntry(
            key=stored_key,
            payload=data.get("payload"),
            cached_at=cached_at_monotonic,
            ttl_s=ttl,
        )

    def _write_disk(self, entry: CachedConnectorEntry) -> None:
        path = self._disk_path(entry.key)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logger.debug("connector_cache: cannot mkdir %s (%s)", path.parent, exc)
            return
        body = {
            "key": asdict(entry.key),
            "payload": entry.payload,
            "ttl_s": entry.ttl_s,
            # We persist wall-clock time; monotonic resets across processes.
            "cached_at_wallclock": time.time(),
        }
        try:
            payload_bytes = json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")
        except (TypeError, ValueError) as exc:
            logger.debug(
                "connector_cache: payload for %s is not JSON-serialisable (%s)",
                entry.key,
                exc,
            )
            return
        # Atomic replace via NamedTemporaryFile in the same dir, then os.replace.
        tmp_fd = tempfile.NamedTemporaryFile(
            mode="wb", dir=str(path.parent), delete=False, suffix=".tmp"
        )
        try:
            with tmp_fd as fh:
                fh.write(payload_bytes)
            os.replace(tmp_fd.name, path)
        except OSError as exc:
            logger.debug("connector_cache: failed to write %s (%s)", path, exc)
            # NamedTemporaryFile may still exist if the rename failed mid-way.
            try:
                os.unlink(tmp_fd.name)
            except OSError:
                pass

    def _unlink_disk(self, key: ConnectorCacheKey) -> None:
        path = self._disk_path(key)
        try:
            path.unlink()
        except FileNotFoundError:
            return
        except OSError as exc:
            logger.debug("connector_cache: failed to unlink %s (%s)", path, exc)
