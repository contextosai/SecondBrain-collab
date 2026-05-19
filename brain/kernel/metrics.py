"""Kernel-owned observability hooks.

The kernel cannot import service-layer metrics directly. Upper layers may
register best-effort recorders here so kernel primitives can emit observations
without depending on Prometheus, FastAPI, or any UI package.
"""

from __future__ import annotations

from collections.abc import Callable

ToolCallRecorder = Callable[[str, str], None]

_tool_call_recorder: ToolCallRecorder | None = None


def set_tool_call_recorder(recorder: ToolCallRecorder | None) -> None:
    """Install the process-wide tool call recorder.

    Passing ``None`` resets recording to the default no-op behavior. Recorders
    must be best-effort; failures are swallowed by :func:`record_tool_call`.
    """
    global _tool_call_recorder
    _tool_call_recorder = recorder


def record_tool_call(tool_id: str, status: str) -> None:
    """Record a kernel tool-call outcome through the registered hook."""
    if _tool_call_recorder is None:
        return
    try:
        _tool_call_recorder(tool_id, status)
    except Exception:  # noqa: BLE001 - observability must not affect execution  # silent-ok: fail-soft, surface via metric/log elsewhere
        return
