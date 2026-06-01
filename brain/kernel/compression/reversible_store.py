"""Reversible compression store — never destroy, always retrievable.

Lossy compression of tool outputs and retrieved content is only safe when it is
*reversible*: the model (or an operator) must be able to ask for the original
bytes when the compressed digest is not enough. This module is the linchpin
that makes that guarantee concrete.

The contract:

1. A compressor that drops information calls :meth:`ReversibleStore.stash` with
   the original payload. It gets back a short content hash and embeds a
   **restore marker** of the form ``<<restore:HASH note>>`` into the compressed
   output so the model can see that something was elided and how to get it back.
2. When the model needs the original, the runtime resolves the marker (or the
   bare hash) via :meth:`ReversibleStore.retrieve`.

Design notes:

- **In-process, TTL-bounded.** Entries expire after ``ttl_seconds`` (default
  30 min). There is no max-entries cap — the TTL is the natural bound, and
  memory grows proportional to compressible content seen within one window.
  This mirrors the working-memory lifetime of a single agent run; it is not a
  durable archive (the SecondBrain event log already records the full,
  uncompressed tool result for audit — this store only serves the live turn).
- **Content-addressed.** The key is ``sha256(original)[:12]``. Identical
  payloads collapse to one entry, so re-stashing is idempotent.
- **Thread-safe.** A single lock guards the dict; lookups are O(1).
- **Fail-loud on misuse, fail-safe on absence.** ``retrieve`` returns ``None``
  for an unknown/expired hash rather than raising — the caller decides how to
  surface a miss. ``stash`` validates its input and raises on a non-string
  payload, because silently storing the wrong type would make a later retrieve
  return something the model can't use.

The store is deliberately free of any dependency on the rest of the kernel so
it stays a leaf primitive other layers can build on.
"""

from __future__ import annotations

import hashlib
import threading
import time
from dataclasses import dataclass

# ─── Restore-marker grammar ───────────────────────────────────────────────
#
# A marker is a fixed, easy-to-scan token embedded in compressed output:
#
#     <<restore:HASH note>>
#
# where HASH is 12 lowercase hex chars and ``note`` is optional free text the
# compressor uses to tell the model what was dropped (e.g.
# "412 rows omitted"). The grammar is intentionally regex-free to parse so a
# downstream scanner can extract hashes with a cheap substring walk and never
# trip over adversarial content. The token is distinct from the ``[[memory:]]``
# markers the streaming scrubber already handles, so the two never collide.

_MARKER_PREFIX = "<<restore:"
_MARKER_SUFFIX = ">>"
_HASH_LEN = 12
_HEX = "0123456789abcdef"


def make_restore_marker(content_hash: str, note: str = "") -> str:
    """Build a ``<<restore:HASH note>>`` marker for ``content_hash``.

    ``note`` is squeezed to a single line so the marker never spans newlines
    (which would break the substring scanner and the model's reading of it).
    """
    clean = content_hash.strip().lower()
    if not _is_valid_hash(clean):
        raise ValueError(f"invalid content hash for restore marker: {content_hash!r}")
    note = " ".join(note.split())
    body = f"{clean} {note}".rstrip()
    return f"{_MARKER_PREFIX}{body}{_MARKER_SUFFIX}"


def extract_restore_hashes(text: str) -> list[str]:
    """Return every distinct restore hash embedded in ``text``, in order.

    Pure substring scan — no regex. Tolerates arbitrary surrounding content
    and ignores malformed ``<<restore:`` openers that aren't followed by a
    valid hash.
    """
    hashes: list[str] = []
    seen: set[str] = set()
    idx = 0
    n = len(text)
    while True:
        start = text.find(_MARKER_PREFIX, idx)
        if start == -1:
            return hashes
        cursor = start + len(_MARKER_PREFIX)
        end = cursor
        while end < n and end - cursor < _HASH_LEN and text[end] in _HEX:
            end += 1
        candidate = text[cursor:end]
        if len(candidate) == _HASH_LEN and candidate not in seen:
            seen.add(candidate)
            hashes.append(candidate)
        idx = end if end > cursor else cursor
    # unreachable


def _is_valid_hash(value: str) -> bool:
    return len(value) == _HASH_LEN and all(c in _HEX for c in value)


@dataclass
class _Entry:
    original: str
    stored_at: float
    note: str
    hits: int = 0


class ReversibleStore:
    """In-process, TTL-bounded, content-addressed store of original payloads.

    See the module docstring for the full contract. Construct your own
    instance for isolated use, or call :func:`get_reversible_store` for the
    process-wide singleton that compressors share by default.
    """

    def __init__(self, ttl_seconds: float = 1800.0) -> None:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be > 0")
        self._ttl = float(ttl_seconds)
        self._entries: dict[str, _Entry] = {}
        self._lock = threading.Lock()
        # Observability counters — cheap to keep, useful for harness audits.
        self._stash_count = 0
        self._hit_count = 0
        self._miss_count = 0

    @staticmethod
    def hash_for(original: str) -> str:
        """Return the 12-char content hash used as a key for ``original``."""
        return hashlib.sha256(original.encode("utf-8")).hexdigest()[:_HASH_LEN]

    def stash(self, original: str, note: str = "") -> str:
        """Store ``original`` and return its content hash.

        Idempotent: re-stashing identical content refreshes the timestamp and
        returns the same hash. Raises ``TypeError`` if ``original`` is not a
        string — storing the wrong type would corrupt a later retrieve.
        """
        if not isinstance(original, str):
            raise TypeError(f"ReversibleStore.stash expects str, got {type(original).__name__}")
        key = self.hash_for(original)
        now = time.monotonic()
        with self._lock:
            self._entries[key] = _Entry(original=original, stored_at=now, note=note)
            self._stash_count += 1
            self._maybe_sweep(now)
        return key

    def retrieve(self, hash_or_marker: str) -> str | None:
        """Return the original for a hash or a ``<<restore:HASH ...>>`` marker.

        Returns ``None`` for an unknown or expired entry (a miss is a normal,
        non-exceptional outcome the caller surfaces however it likes).
        """
        key = self._coerce_key(hash_or_marker)
        if key is None:
            return None
        now = time.monotonic()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                self._miss_count += 1
                return None
            if (now - entry.stored_at) >= self._ttl:
                del self._entries[key]
                self._miss_count += 1
                return None
            entry.hits += 1
            self._hit_count += 1
            return entry.original

    def __contains__(self, hash_or_marker: str) -> bool:
        return self.retrieve(hash_or_marker) is not None

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    @property
    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "entries": len(self._entries),
                "stash_count": self._stash_count,
                "hit_count": self._hit_count,
                "miss_count": self._miss_count,
            }

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    # ─── internals ────────────────────────────────────────────────────────

    def _coerce_key(self, hash_or_marker: str) -> str | None:
        if not isinstance(hash_or_marker, str):
            return None
        value = hash_or_marker.strip()
        if value.startswith(_MARKER_PREFIX):
            found = extract_restore_hashes(value)
            return found[0] if found else None
        value = value.lower()
        return value if _is_valid_hash(value) else None

    def _maybe_sweep(self, now: float) -> None:
        """Drop expired entries. Caller must hold the lock.

        Throttled to run at most once per TTL window to keep ``stash`` O(1)
        amortised; the cost is bounded by entries created within one window.
        """
        if not hasattr(self, "_last_sweep"):
            self._last_sweep = now
        if (now - self._last_sweep) < self._ttl:
            return
        self._last_sweep = now
        expired = [k for k, e in self._entries.items() if (now - e.stored_at) >= self._ttl]
        for k in expired:
            del self._entries[k]


_default_store: ReversibleStore | None = None
_default_lock = threading.Lock()


def get_reversible_store() -> ReversibleStore:
    """Return the process-wide :class:`ReversibleStore` singleton.

    Compressors default to this store so a marker emitted anywhere in the
    process resolves anywhere else in the same process. Tests that need
    isolation should construct their own :class:`ReversibleStore`.
    """
    global _default_store
    if _default_store is not None:
        return _default_store
    with _default_lock:
        if _default_store is None:
            _default_store = ReversibleStore()
        return _default_store


__all__ = [
    "ReversibleStore",
    "get_reversible_store",
    "make_restore_marker",
    "extract_restore_hashes",
]
