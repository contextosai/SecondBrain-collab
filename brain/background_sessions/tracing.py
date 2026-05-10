"""W3C Trace Context utilities for background sessions.

Implements the W3C Trace Context spec (https://www.w3.org/TR/trace-context/)
so every background session carries a stable trace_id and every child span
can be correlated back to its origin.

Does not require OpenTelemetry as a hard dependency — generates and parses
W3C-compatible traceparents using only stdlib.
"""

from __future__ import annotations

import os

_VERSION = "00"
_TRACE_FLAGS = "01"  # sampled


def generate_traceparent(
    *,
    trace_id: str | None = None,
    parent_id: str | None = None,
) -> str:
    """Generate a W3C traceparent string.

    Format: {version}-{trace-id 32hex}-{parent-id 16hex}-{flags}
    Example: 00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01
    """
    raw_trace = (trace_id or "").replace("-", "").lower()
    t = raw_trace.zfill(32)[:32] if raw_trace else os.urandom(16).hex()
    raw_parent = (parent_id or "").replace("-", "").lower()
    p = raw_parent.zfill(16)[:16] if raw_parent else os.urandom(8).hex()
    return f"{_VERSION}-{t}-{p}-{_TRACE_FLAGS}"


def child_traceparent(traceparent: str) -> str:
    """Create a child-span traceparent that shares the parent's trace_id.

    Used when spawning a worker process for an existing session so the
    worker's spans are correlated with the supervisor's trace.
    """
    parsed = parse_traceparent(traceparent)
    if parsed is None:
        return generate_traceparent()
    return generate_traceparent(trace_id=parsed["trace_id"])


def parse_traceparent(traceparent: str) -> dict[str, str] | None:
    """Parse a W3C traceparent into its four components.

    Returns None for any malformed input rather than raising.
    """
    parts = (traceparent or "").strip().split("-")
    if len(parts) < 4 or parts[0] != _VERSION:
        return None
    version, trace_id, parent_id, flags = parts[0], parts[1], parts[2], parts[3]
    if len(trace_id) != 32 or len(parent_id) != 16:
        return None
    return {
        "version": version,
        "trace_id": trace_id,
        "parent_id": parent_id,
        "trace_flags": flags,
    }


def traceparent_for_session(session_id: str) -> str:
    """Derive a deterministic traceparent from a session_id.

    The trace_id is seeded from the session_id so the same session always
    produces the same root traceparent, making log correlation stable across
    supervisor restarts.
    """
    import hashlib

    raw = hashlib.sha256(session_id.encode()).hexdigest()
    trace_id = raw[:32]
    parent_id = raw[32:48]
    return f"{_VERSION}-{trace_id}-{parent_id}-{_TRACE_FLAGS}"
