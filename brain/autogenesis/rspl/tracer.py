"""SEPL trace bridge over SecondBrain's EventLog.

The paper's Tracer Module captures inputs, outputs, intermediate decisions
and tool interactions so SEPL's Reflect operator has something to reason
over. SB already persists an EventLog; we just *shape* events into the
protocol-level ``Trace`` objects defined in ``sepl.spaces``.
"""

from __future__ import annotations

import logging
import time
from dataclasses import asdict
from typing import Any

log = logging.getLogger(__name__)


class AGPTracer:
    """Light wrapper around :class:`brain.state.EventLog`.

    We avoid importing EventLog at module import time to keep the RSPL core
    dependency-free for tests.
    """

    def __init__(self, event_log: Any | None = None, *, namespace: str = "agp") -> None:
        self._event_log = event_log
        self._namespace = namespace
        self._buffer: list[dict[str, Any]] = []

    # ------------------------------------------------------------------

    def emit(self, event: str, payload: dict[str, Any]) -> None:
        record = {
            "ts": time.time(),
            "namespace": self._namespace,
            "event": event,
            "payload": dict(payload),
        }
        self._buffer.append(record)
        if self._event_log is not None:
            try:
                self._event_log.append(
                    kind=f"{self._namespace}.{event}",
                    payload=record["payload"],
                )
            except Exception:  # pragma: no cover - tracer must never crash caller
                log.debug("agp tracer: event_log append failed", exc_info=True)

    def snapshot(self) -> list[dict[str, Any]]:
        return list(self._buffer)

    def clear(self) -> None:
        self._buffer.clear()

    # ------------------------------------------------------------------
    # Convenience helpers for operators
    # ------------------------------------------------------------------

    def emit_dataclass(self, event: str, obj: Any) -> None:
        try:
            payload = asdict(obj)
        except TypeError:
            payload = dict(getattr(obj, "__dict__", {}))
        self.emit(event, payload)


__all__ = ["AGPTracer"]
