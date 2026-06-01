"""Content-aware compression router — the public entry point.

:func:`compress_content` is the one call most code needs. It detects what a
payload is, routes it to the compressor that understands that shape, and returns
the reduced text plus metrics and a restore hash. Compression that doesn't pay
for itself (too small, or the digest isn't meaningfully smaller) is rejected and
the original is returned untouched — so calling this is always safe.

Reversibility is preserved end to end: any compressor that drops information
stashed the original in a shared :class:`ReversibleStore`, and the embedded
``<<restore:HASH ...>>`` marker (plus :func:`retrieve`) brings it back.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

from .compressors import (
    StrategyResult,
    compress_json_array,
    compress_logs,
    compress_plain_text,
    compress_search_results,
)
from .detect import ContentType, detect_content_type
from .metrics import CompressionMetrics, get_compression_metrics
from .reversible_store import ReversibleStore, get_reversible_store

logger = logging.getLogger(__name__)


def estimate_tokens(text: str) -> int:
    """Char/4 token estimate — matches the kernel-wide heuristic (no tokenizer)."""
    return max(1, (len(text) + 8) // 4)


@dataclass
class CompressionResult:
    """Outcome of :func:`compress_content`."""

    compressed: str
    original: str
    content_type: ContentType
    strategy: str
    tokens_before: int
    tokens_after: int
    restore_hash: str | None = None
    metadata: dict[str, object] = field(default_factory=dict)

    @property
    def tokens_saved(self) -> int:
        return max(0, self.tokens_before - self.tokens_after)

    @property
    def ratio(self) -> float:
        """Fraction of tokens removed (0.0 = none, 1.0 = everything)."""
        if self.tokens_before <= 0:
            return 0.0
        return self.tokens_saved / self.tokens_before

    @property
    def changed(self) -> bool:
        return self.strategy != "passthrough"


@dataclass
class RouterConfig:
    """Tunables for :class:`ContentCompressionRouter`."""

    min_chars: int = 600
    """Below this, routing/detection overhead outweighs any savings — pass through."""
    min_savings_ratio: float = 0.15
    """Reject a compression that doesn't remove at least this fraction of tokens.
    Keeps the original rather than paying marker overhead for a marginal win."""
    bias: float = 1.0
    """Global keep/drop bias forwarded to compressors (>1 keep more, <1 fewer)."""
    text_max_chars: int = 4000
    """Plain-text head/tail budget before truncation kicks in."""
    cache_ttl_seconds: float = 1800.0
    """Lifetime of the skip-set / result cache entries."""


class ContentCompressionRouter:
    """Detect content type, route to the right compressor, enforce a savings gate.

    A two-tier cache keeps the hot path cheap: a *skip set* of content hashes
    known not to compress (instant reject) and a *result cache* of prior
    compressions (instant reuse). Both are TTL-bounded.
    """

    def __init__(
        self,
        config: RouterConfig | None = None,
        *,
        store: ReversibleStore | None = None,
        metrics: CompressionMetrics | None = None,
    ) -> None:
        self.config = config or RouterConfig()
        self._store = get_reversible_store() if store is None else store
        self._metrics = get_compression_metrics() if metrics is None else metrics
        self._skip: dict[int, float] = {}
        self._results: dict[int, tuple[CompressionResult, float]] = {}

    def compress(self, content: str, *, query: str = "") -> CompressionResult:
        """Compress ``content``, returning the original on any non-win.

        ``query`` (the active user intent, if known) lets the search/JSON
        compressors bias toward relevant rows.
        """
        if not isinstance(content, str) or len(content) < self.config.min_chars:
            return self._passthrough(content, ContentType.PLAIN_TEXT)

        detection = detect_content_type(content)
        key = hash(content)
        now = time.monotonic()
        if self._is_skipped(key, now):
            return self._passthrough(content, detection.content_type)
        cached = self._cached(key, now)
        if cached is not None:
            return cached

        try:
            strat = self._dispatch(content, detection.content_type, query)
        except Exception as exc:  # fail-visible: never corrupt on a compressor bug
            logger.warning(
                "compression failed for %s payload (%d chars); passing through: %s",
                detection.content_type.value,
                len(content),
                exc,
            )
            self._skip[key] = now
            return self._passthrough(content, detection.content_type)

        result = self._finalize(content, detection.content_type, strat)
        if result.changed and result.ratio >= self.config.min_savings_ratio:
            self._metrics.record(
                strategy=result.strategy,
                tokens_before=result.tokens_before,
                tokens_after=result.tokens_after,
            )
            self._results[key] = (result, now)
            return result

        # Attempted but not worth it: record a no-savings outcome so the
        # aggregate shows how often compression was considered and declined.
        self._metrics.record(
            strategy="passthrough",
            tokens_before=result.tokens_before,
            tokens_after=result.tokens_before,
        )
        self._skip[key] = now
        return self._passthrough(content, detection.content_type)

    def retrieve(self, hash_or_marker: str) -> str | None:
        """Resolve a restore hash or ``<<restore:HASH ...>>`` marker to the original."""
        return self._store.retrieve(hash_or_marker)

    # ─── internals ────────────────────────────────────────────────────────

    def _dispatch(self, content: str, ct: ContentType, query: str) -> StrategyResult:
        if ct is ContentType.JSON_ARRAY:
            return compress_json_array(content, store=self._store, bias=self.config.bias)
        if ct is ContentType.SEARCH_RESULTS:
            return compress_search_results(
                content, store=self._store, bias=self.config.bias, query=query
            )
        if ct is ContentType.LOG_OUTPUT:
            return compress_logs(content, store=self._store, bias=self.config.bias)
        # GIT_DIFF and PLAIN_TEXT both fall back to structural head/tail text
        # truncation — a diff's signal is front-loaded (headers, first hunks).
        return compress_plain_text(content, store=self._store, max_chars=self.config.text_max_chars)

    def _finalize(self, content: str, ct: ContentType, strat: StrategyResult) -> CompressionResult:
        before = estimate_tokens(content)
        after = estimate_tokens(strat.compressed)
        return CompressionResult(
            compressed=strat.compressed,
            original=content,
            content_type=ct,
            strategy=strat.strategy,
            tokens_before=before,
            tokens_after=after,
            restore_hash=strat.restore_hash,
            metadata={
                "original_units": strat.original_units,
                "kept_units": strat.kept_units,
                **strat.metadata,
            },
        )

    def _passthrough(self, content: str, ct: ContentType) -> CompressionResult:
        tokens = estimate_tokens(content) if isinstance(content, str) else 0
        return CompressionResult(
            compressed=content,
            original=content,
            content_type=ct,
            strategy="passthrough",
            tokens_before=tokens,
            tokens_after=tokens,
        )

    def _is_skipped(self, key: int, now: float) -> bool:
        ts = self._skip.get(key)
        if ts is None:
            return False
        if (now - ts) < self.config.cache_ttl_seconds:
            return True
        del self._skip[key]
        return False

    def _cached(self, key: int, now: float) -> CompressionResult | None:
        entry = self._results.get(key)
        if entry is None:
            return None
        result, ts = entry
        if (now - ts) < self.config.cache_ttl_seconds:
            return result
        del self._results[key]
        return None


_default_router: ContentCompressionRouter | None = None


def _get_default_router() -> ContentCompressionRouter:
    global _default_router
    if _default_router is None:
        _default_router = ContentCompressionRouter()
    return _default_router


def compress_content(content: str, *, query: str = "") -> CompressionResult:
    """Compress any content with the process-wide router. Safe on any input."""
    return _get_default_router().compress(content, query=query)


def retrieve_original(hash_or_marker: str) -> str | None:
    """Resolve a restore hash/marker to its stashed original (or ``None``)."""
    return get_reversible_store().retrieve(hash_or_marker)


__all__ = [
    "CompressionResult",
    "RouterConfig",
    "ContentCompressionRouter",
    "compress_content",
    "retrieve_original",
    "estimate_tokens",
]
