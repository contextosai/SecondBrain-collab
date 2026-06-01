"""Content-aware, reversible compression of large payloads.

Tool outputs, retrieved chunks, logs, and search dumps routinely dwarf the
content that actually carries signal. This subpackage shrinks them before they
reach the model — 60–95% on redundant payloads — while keeping the reduction
*reversible*: every dropped span is stashed and reachable through a
``<<restore:HASH ...>>`` marker, so a lossy digest never becomes a lossy memory.

Quick start::

    from brain.kernel.compression import compress_content, retrieve_original

    result = compress_content(huge_tool_output, query="what failed in CI?")
    result.compressed       # reduced text to send to the model
    result.tokens_saved     # how much smaller
    result.restore_hash     # set when information was dropped

    # later, if the model needs the full payload back:
    original = retrieve_original(result.restore_hash)

The pieces, lowest-level first:

- :mod:`reversible_store` — TTL-bounded, content-addressed original store + marker grammar.
- :mod:`detect` — content-type classifier that picks the lane.
- :mod:`adaptive` — information-saturation sizing (how many items to keep).
- :mod:`compressors` — per-type reducers (JSON / logs / search / text).
- :mod:`router` — detection → routing → savings gate → :class:`CompressionResult`.
"""

from __future__ import annotations

from .detect import ContentType, Detection, detect_content_type
from .metrics import CompressionMetrics, StrategyStat, get_compression_metrics
from .reversible_store import (
    ReversibleStore,
    extract_restore_hashes,
    get_reversible_store,
    make_restore_marker,
)
from .router import (
    CompressionResult,
    ContentCompressionRouter,
    RouterConfig,
    compress_content,
    estimate_tokens,
    retrieve_original,
)

__all__ = [
    # router / public API
    "compress_content",
    "retrieve_original",
    "CompressionResult",
    "ContentCompressionRouter",
    "RouterConfig",
    "estimate_tokens",
    # detection
    "detect_content_type",
    "ContentType",
    "Detection",
    # reversible store
    "ReversibleStore",
    "get_reversible_store",
    "make_restore_marker",
    "extract_restore_hashes",
    # metrics
    "CompressionMetrics",
    "StrategyStat",
    "get_compression_metrics",
]
