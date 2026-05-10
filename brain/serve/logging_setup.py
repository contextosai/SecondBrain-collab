"""Structured JSON logging with ``trace_id`` correlation.

The default ``logging.basicConfig`` emits human-readable lines that are
fine for dev but useless for production aggregation. This module adds
two pieces of plumbing:

  1. **JSON formatter** — every log record is one line of JSON with a
     stable schema (``ts``, ``level``, ``logger``, ``msg``, ``trace_id``,
     plus any ``extra`` the caller supplied). Opt-in via
     ``SB_LOG_FORMAT=json``; default stays human-readable so the dev
     loop is unchanged.

  2. **`trace_id` ContextVar** — propagates a single id through the
     HTTP request lifecycle so log lines emitted at *any* depth (router,
     ToolExecutor, EventLog, embedder, …) carry the same trace_id and
     can be grepped together. Set by ``TraceIdMiddleware`` at request
     entry; cleared at exit. ContextVar carries across ``asyncio`` and
     ``run_in_threadpool`` boundaries by default.

How callers use it
==================

Server side (FastAPI)::

    from brain.serve.logging_setup import configure_logging, TraceIdMiddleware
    configure_logging()
    app.add_middleware(TraceIdMiddleware)

Anywhere in the call tree::

    import logging
    logger = logging.getLogger(__name__)
    logger.info("memory recall complete", extra={"top_k": 5})
    # → in JSON mode: {"ts":..., "level":"INFO", "logger":"brain.X",
    #                  "msg":"memory recall complete", "trace_id":"...",
    #                  "top_k":5}

Read the trace_id directly when you need to thread it (e.g. into the
event log) via :func:`current_trace_id`.
"""

from __future__ import annotations

import contextvars
import logging
import os
import time
from typing import Any
from uuid import uuid4

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request


# ── ContextVar plumbing ─────────────────────────────────────────────────────

_TRACE_ID: contextvars.ContextVar[str | None] = contextvars.ContextVar("sb_trace_id", default=None)


def current_trace_id() -> str | None:
    """Return the trace_id active in the current async/thread context."""
    return _TRACE_ID.get()


def set_trace_id(value: str | None) -> contextvars.Token[str | None]:
    """Set the trace_id for this context. Returns a Token to reset later."""
    return _TRACE_ID.set(value)


def reset_trace_id(token: contextvars.Token[str | None]) -> None:
    """Reset the ContextVar to its previous value (use the Token from set_trace_id)."""
    _TRACE_ID.reset(token)


# ── Log filter that injects trace_id into every record ─────────────────────


class _TraceIdFilter(logging.Filter):
    """Inject the active ``trace_id`` from the ContextVar onto every record.

    Records that already have a ``trace_id`` attribute are left alone so
    callers can override per-call when they need to.
    """

    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003 — stdlib name
        if not hasattr(record, "trace_id") or record.trace_id is None:
            record.trace_id = current_trace_id() or ""
        return True


# ── Formatter selection ─────────────────────────────────────────────────────


def _build_json_formatter() -> logging.Formatter:
    try:
        # python-json-logger 3.x reorganised the package layout.
        try:
            from pythonjsonlogger.json import JsonFormatter  # type: ignore[import]
        except ImportError:
            from pythonjsonlogger.jsonlogger import JsonFormatter  # type: ignore[import]
    except ImportError:
        # Fall back to a hand-rolled minimal formatter — better than failing
        # silently with text logs in a "production" container.
        return _MinimalJsonFormatter()

    return JsonFormatter(
        # Order is significant for log readers; keep ts/level/logger first.
        "%(asctime)s %(levelname)s %(name)s %(message)s %(trace_id)s",
        rename_fields={
            "asctime": "ts",
            "levelname": "level",
            "name": "logger",
            "message": "msg",
        },
        timestamp=False,  # keep ISO from asctime; don't double-stamp
    )


class _MinimalJsonFormatter(logging.Formatter):
    """One-line JSON fallback when python-json-logger isn't importable."""

    def format(self, record: logging.LogRecord) -> str:
        import json

        payload: dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created))
            + f".{int(record.msecs):03d}Z",
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "trace_id": getattr(record, "trace_id", "") or "",
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        # Promote any ``extra`` fields onto the payload top-level.
        for key, value in record.__dict__.items():
            if key in payload or key.startswith("_"):
                continue
            if key in {
                "args",
                "asctime",
                "created",
                "exc_info",
                "exc_text",
                "filename",
                "funcName",
                "levelname",
                "levelno",
                "lineno",
                "module",
                "msecs",
                "message",
                "msg",
                "name",
                "pathname",
                "process",
                "processName",
                "relativeCreated",
                "stack_info",
                "thread",
                "threadName",
                "taskName",
            }:
                continue
            try:
                json.dumps(value)
                payload[key] = value
            except TypeError:
                payload[key] = repr(value)
        return json.dumps(payload, default=str)


def _human_formatter() -> logging.Formatter:
    """Default human-readable formatter — preserves dev-loop readability."""
    return logging.Formatter(
        fmt="%(asctime)s %(levelname)-7s [%(trace_id)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


# ── Configure ──────────────────────────────────────────────────────────────


_CONFIGURED = False


def configure_logging(*, force: bool = False) -> None:
    """Install the trace_id filter + chosen formatter on the root logger.

    Idempotent — call once at process start. ``force=True`` re-applies even
    if previously configured (useful for tests that want to reset).

    Format selection:
      * ``SB_LOG_FORMAT=json`` → JSON formatter, one record per line
      * anything else (or unset) → human-readable formatter

    Level selection:
      * ``SB_LOG_LEVEL`` (default ``INFO``)
    """
    global _CONFIGURED
    if _CONFIGURED and not force:
        return

    fmt_choice = os.environ.get("SB_LOG_FORMAT", "").strip().lower()
    level_name = os.environ.get("SB_LOG_LEVEL", "INFO").strip().upper()
    level = getattr(logging, level_name, logging.INFO)

    formatter = _build_json_formatter() if fmt_choice == "json" else _human_formatter()

    root = logging.getLogger()
    # Remove any prior SB-installed handlers so we don't double-emit on reload.
    for h in list(root.handlers):
        if getattr(h, "_sb_installed", False):
            root.removeHandler(h)

    handler = logging.StreamHandler()
    handler.setFormatter(formatter)
    handler.addFilter(_TraceIdFilter())
    handler._sb_installed = True  # type: ignore[attr-defined]
    root.addHandler(handler)
    root.setLevel(level)

    _CONFIGURED = True


# ── Middleware ──────────────────────────────────────────────────────────────


_TRACE_HEADER_CANDIDATES = ("x-sb-trace-id", "x-trace-id", "x-request-id")


class TraceIdMiddleware(BaseHTTPMiddleware):
    """Set a ``trace_id`` ContextVar for every HTTP request.

    Reads from ``X-SB-Trace-ID`` / ``X-Trace-ID`` / ``X-Request-ID`` if the
    caller supplied one (preserve correlation across hops); otherwise
    generates a fresh ``traj_<12 hex>`` matching the Memory API's
    grounded-answer trajectory_id format.

    Echoes the trace_id back in the response header ``X-SB-Trace-ID`` so
    the caller's logs can stitch back to the Memory API logs.
    """

    async def dispatch(self, request: Request, call_next):
        trace_id = ""
        for header in _TRACE_HEADER_CANDIDATES:
            value = request.headers.get(header)
            if value:
                trace_id = value.strip()
                break
        if not trace_id:
            trace_id = f"traj_{uuid4().hex[:12]}"

        token = set_trace_id(trace_id)
        try:
            response = await call_next(request)
        finally:
            reset_trace_id(token)

        response.headers["X-SB-Trace-ID"] = trace_id
        return response
