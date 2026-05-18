"""Handler registry + built-in handlers for the task bridge.

A ``handler`` is a small callable that turns a :class:`TaskEnvelope`
into a :class:`ResultEnvelope`. Handlers are registered by name; the
worker resolves an envelope to a handler by, in order:

1. The explicit ``handler`` key inside ``envelope.metadata``.
2. A registered alias for ``envelope.source`` (e.g. ``cli`` →
   ``echo``).
3. The ``"default"`` handler if registered.
4. The fallback ``echo`` handler.

This is deliberately tiny — the bridge is the substrate; "smart"
routing belongs in callers that compose handlers, not in this module.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from .envelope import ResultEnvelope, TaskEnvelope


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(slots=True)
class HandlerContext:
    """State shared with every handler invocation."""

    state_dir: Path
    event_log: Any = None
    extra: dict[str, Any] = field(default_factory=dict)


HandlerFn = Callable[[TaskEnvelope, HandlerContext], ResultEnvelope]


# ── registry ────────────────────────────────────────────────────────


class HandlerRegistry:
    """Name → handler map + source aliases.

    Concurrency note: the registry is mutated only at module-load time
    (and in tests). It is NOT designed for hot reconfiguration from
    multiple threads — wrap with a lock if you need that.
    """

    def __init__(self) -> None:
        self._handlers: dict[str, HandlerFn] = {}
        self._source_aliases: dict[str, str] = {}

    def register(self, name: str, fn: HandlerFn) -> None:
        if not name:
            raise ValueError("handler name must be non-empty")
        self._handlers[name] = fn

    def alias_source(self, source: str, handler_name: str) -> None:
        """Map an envelope source label to a handler name."""
        if handler_name not in self._handlers:
            raise KeyError(f"unknown handler: {handler_name!r}")
        self._source_aliases[source] = handler_name

    def names(self) -> list[str]:
        return sorted(self._handlers)

    def source_aliases(self) -> dict[str, str]:
        return dict(self._source_aliases)

    def get(self, name: str) -> Optional[HandlerFn]:
        return self._handlers.get(name)

    def resolve(self, envelope: TaskEnvelope) -> tuple[str, HandlerFn]:
        """Find the handler for ``envelope``.

        Returns ``(handler_name, fn)``. Always succeeds — ``echo`` is
        the last-resort fallback.
        """
        meta_name = str((envelope.metadata or {}).get("handler") or "").strip()
        if meta_name and meta_name in self._handlers:
            return meta_name, self._handlers[meta_name]

        alias = self._source_aliases.get(envelope.source)
        if alias and alias in self._handlers:
            return alias, self._handlers[alias]

        if "default" in self._handlers:
            return "default", self._handlers["default"]

        # Always fall back to echo so the worker never silently drops work.
        return "echo", echo_handler


# ── built-in handlers ───────────────────────────────────────────────


def echo_handler(envelope: TaskEnvelope, ctx: HandlerContext) -> ResultEnvelope:
    """Trivial handler: return the task text verbatim.

    Useful as a sanity check, as a default, and for HTTP smoke tests.
    """
    return ResultEnvelope(
        task_id=envelope.id,
        body=envelope.task,
        status="completed",
        metadata={"handler": "echo"},
    )


def noop_handler(envelope: TaskEnvelope, ctx: HandlerContext) -> ResultEnvelope:
    """Mark a task as handled without sending anything back.

    Pairs with the ``[no-send]`` result marker so the delivery layer
    knows not to ping the user.
    """
    return ResultEnvelope(
        task_id=envelope.id,
        body="[no-send]",
        status="skipped",
        metadata={"handler": "noop"},
    )


def friction_scan_handler(envelope: TaskEnvelope, ctx: HandlerContext) -> ResultEnvelope:
    """Run a friction scan and return the JSON report as the result body."""
    from brain.friction import scan

    t0 = time.perf_counter()
    report = scan(state_dir=ctx.state_dir)
    duration_ms = (time.perf_counter() - t0) * 1000.0
    body = json.dumps(report.to_dict(), indent=2)
    return ResultEnvelope(
        task_id=envelope.id,
        body=body,
        status="completed",
        metadata={
            "handler": "friction.scan",
            "duration_ms": round(duration_ms, 3),
            "findings": report.count,
        },
    )


def fail_handler(envelope: TaskEnvelope, ctx: HandlerContext) -> ResultEnvelope:
    """Intentional-failure handler. Useful in tests and dry-run drills."""
    return ResultEnvelope(
        task_id=envelope.id,
        body="",
        status="failed",
        error=str((envelope.metadata or {}).get("error") or "forced failure"),
        metadata={"handler": "fail"},
    )


# ── default registry ────────────────────────────────────────────────


def get_default_registry() -> HandlerRegistry:
    """Build the canonical registry with built-in handlers wired in."""
    reg = HandlerRegistry()
    reg.register("echo", echo_handler)
    reg.register("noop", noop_handler)
    reg.register("friction.scan", friction_scan_handler)
    reg.register("fail", fail_handler)
    reg.register("default", echo_handler)
    return reg


__all__ = [
    "HandlerContext",
    "HandlerFn",
    "HandlerRegistry",
    "echo_handler",
    "noop_handler",
    "friction_scan_handler",
    "fail_handler",
    "get_default_registry",
]
