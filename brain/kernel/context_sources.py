"""Context source registry — owner, freshness, sensitivity, access mode (Wave 5E follow-on).

The context compiler (`brain/context_packs/`) decides *what a run sees*; this
registry is the source-of-truth for *what each source is*: who owns it, how
sensitive it is, whether it may be written, and how long its data stays fresh.
It closes harness-audit control #5 ("context source registry — owner, freshness,
sensitivity, access mode, TTL").

Keeping this metadata in one typed place lets the compiler answer two governance
questions deterministically before a source ever enters a context pack:

* **Freshness** — is this source's data still within its TTL? (`is_fresh`)
* **Eligibility** — is this source allowed at the run's sensitivity ceiling?
  (`eligible`)

Pure and dependency-free (kernel leaf): no retrieval, no I/O. Callers register
sources at startup and consult the registry during compilation.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, IntEnum

__all__ = [
    "AccessMode",
    "Sensitivity",
    "ContextSource",
    "ContextSourceRegistry",
]


class AccessMode(str, Enum):
    READ_ONLY = "read_only"
    READ_WRITE = "read_write"


class Sensitivity(IntEnum):
    """Data-sensitivity ladder, ordered so a ceiling comparison works directly."""

    PUBLIC = 0
    INTERNAL = 1
    CONFIDENTIAL = 2
    PII = 3
    PAYMENT = 4
    REGULATORY = 5

    @property
    def label(self) -> str:
        return self.name.lower()


@dataclass(frozen=True)
class ContextSource:
    """Registered metadata for one context source.

    ``ttl_s`` is the freshness window in seconds; ``None`` means "never goes
    stale" (e.g. an immutable snapshot). ``ttl_s == 0`` means "always stale"
    (must be re-fetched every use).
    """

    source_id: str
    owner: str = ""
    sensitivity: Sensitivity = Sensitivity.INTERNAL
    access_mode: AccessMode = AccessMode.READ_ONLY
    ttl_s: int | None = None
    description: str = ""

    def is_fresh(self, age_s: float) -> bool:
        """True if data of *age_s* seconds is still within this source's TTL."""
        if self.ttl_s is None:
            return True
        return age_s <= self.ttl_s

    def is_eligible_at(self, ceiling: Sensitivity) -> bool:
        """True if this source may be surfaced at a run's sensitivity *ceiling*."""
        return self.sensitivity <= ceiling


class ContextSourceRegistry:
    """A typed catalog of :class:`ContextSource`s.

    Strict on duplicate ``source_id`` at registration (silent shadowing of a
    governed source is a footgun). Lookups are by id; bulk queries support the
    compiler's freshness/eligibility gates.
    """

    def __init__(self) -> None:
        self._sources: dict[str, ContextSource] = {}

    def register(self, source: ContextSource, *, replace: bool = False) -> None:
        if not replace and source.source_id in self._sources:
            raise ValueError(f"context source {source.source_id!r} already registered")
        self._sources[source.source_id] = source

    def get(self, source_id: str) -> ContextSource | None:
        return self._sources.get(source_id)

    def list(self) -> list[ContextSource]:
        return list(self._sources.values())

    def __len__(self) -> int:
        return len(self._sources)

    def __contains__(self, source_id: object) -> bool:
        return source_id in self._sources

    # -- governance gates ---------------------------------------------------

    def is_fresh(self, source_id: str, age_s: float) -> bool:
        """Freshness gate. Unknown source ⇒ not fresh (fail closed)."""
        source = self._sources.get(source_id)
        return source.is_fresh(age_s) if source is not None else False

    def eligible(self, ceiling: Sensitivity) -> list[ContextSource]:
        """Every registered source allowed at *ceiling*, lowest-sensitivity first."""
        return sorted(
            (s for s in self._sources.values() if s.is_eligible_at(ceiling)),
            key=lambda s: int(s.sensitivity),
        )

    def writable(self) -> list[ContextSource]:
        return [s for s in self._sources.values() if s.access_mode is AccessMode.READ_WRITE]
