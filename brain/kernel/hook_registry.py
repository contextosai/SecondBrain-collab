"""Registry for tool hooks and the event-hook taxonomy.

Two surfaces live here for clarity (they were colocated when the
event taxonomy landed in Wave 3C):

* Tool hooks — sync ``before`` / ``after`` callbacks keyed by
  tool_id glob. Used by
  :class:`brain.kernel.tooling.executor.ToolExecutor`.
* Event hooks — sync or async callables keyed by
  :class:`brain.kernel.hooks.HookEvent`. Dispatched in parallel via
  :meth:`HookRegistry.dispatch`, with per-hook timeout and the
  three-state :class:`brain.kernel.hooks.HookOutcome` contract.
"""

from __future__ import annotations

import asyncio
import fnmatch
import logging
import threading
import time
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from brain.kernel.hooks import (
    AuditLogHook,
    DestructiveCommandBlockerHook,
    EventHookFn,
    HookEvent,
    HookOutcome,
    HookPayloadBase,
    HookResult,
    MemoryWriteValidationHook,
    PostToolHook,
    PreToolHook,
    SecretScanHook,
    coerce_hook_return,
    is_async_hook,
)

_LOG = logging.getLogger("brain.kernel.hooks")


# Sentinel + lock for the idempotent default-audit registration helper
# below. Tracked on the registry instance (not module-global) so each
# registry — including fresh per-test fixtures — has its own latch.
_AUDIT_HOOK_ATTR = "_default_decision_audit_hook"
_AUDIT_HOOK_LOCK = threading.Lock()


@dataclass
class _HookEntry:
    pattern: str  # tool_id glob pattern, e.g. "vision.*" or "*"
    hook: Any  # PreToolHook or PostToolHook implementor
    kind: str  # "pre" or "post"


@dataclass
class _EventHookEntry:
    """One registered event-hook entry."""

    hook: EventHookFn
    priority: int = 0  # lower runs first within an event (gather is parallel
    # but list order is preserved when reporting outcomes)
    name: str = ""  # display name; defaults to qualname


# Module-default per-hook timeout for :meth:`HookRegistry.dispatch`.
# Five seconds matches the latency budget of the most aggressive
# downstream subscriber (vault auto-ingest) on a cold cache. Callers
# override per-event when they need a tighter SLO.
DEFAULT_HOOK_TIMEOUT_S: float = 5.0


class HookRegistry:
    """Thread-safe registry of pre/post hooks keyed by tool_id glob patterns."""

    def __init__(self, *, install_defaults: bool = True) -> None:
        self._entries: list[_HookEntry] = []
        # Event hooks keyed by event. Lists are kept stable-sorted
        # by priority (asc) at registration time so display + outcome
        # order is deterministic.
        self._event_entries: dict[HookEvent, list[_EventHookEntry]] = defaultdict(list)
        self._lock = threading.Lock()
        if install_defaults:
            audit = AuditLogHook()
            self.register("*", audit, kind="pre")
            self.register("*", audit, kind="post")
            self.register("*", SecretScanHook(), kind="pre")
            self.register("*", DestructiveCommandBlockerHook(), kind="pre")
            self.register("*.memory*", MemoryWriteValidationHook(), kind="pre")
            self.register("memory*", MemoryWriteValidationHook(), kind="pre")

    def register(self, pattern: str, hook: Any, *, kind: str) -> None:
        """Register hook for tools matching glob pattern. kind='pre' or 'post'."""
        if kind not in ("pre", "post"):
            raise ValueError(f"kind must be 'pre' or 'post', got {kind!r}")
        with self._lock:
            self._entries.append(_HookEntry(pattern=pattern, hook=hook, kind=kind))

    def pre_hooks_for(self, tool_id: str) -> list[PreToolHook]:
        """Return all pre-hooks matching tool_id, in registration order."""
        with self._lock:
            return [
                e.hook
                for e in self._entries
                if e.kind == "pre" and fnmatch.fnmatch(tool_id, e.pattern)
            ]

    def post_hooks_for(self, tool_id: str) -> list[PostToolHook]:
        """Return all post-hooks matching tool_id, in registration order."""
        with self._lock:
            return [
                e.hook
                for e in self._entries
                if e.kind == "post" and fnmatch.fnmatch(tool_id, e.pattern)
            ]

    def list_all(self) -> list[dict]:
        """Return list of {pattern, kind, hook_class} dicts for CLI display."""
        with self._lock:
            return [
                {
                    "pattern": e.pattern,
                    "kind": e.kind,
                    "hook_class": type(e.hook).__name__,
                }
                for e in self._entries
            ]

    # ------------------------------------------------------------------
    # Event-hook taxonomy (Wave 3C).
    # ------------------------------------------------------------------

    def register_event(
        self,
        event: HookEvent,
        hook: EventHookFn,
        *,
        priority: int = 0,
        name: str | None = None,
    ) -> None:
        """Register *hook* against *event*.

        Lower ``priority`` values are listed first; ties preserve
        registration order. ``name`` defaults to ``hook.__qualname__`` and
        is surfaced by :meth:`list_event_hooks`.

        The hook may be sync or async. Returning ``None`` →
        :data:`HookResult.CONTINUE`. Returning :data:`HookResult.FAILED_ABORT`
        signals the caller to stop the surrounding operation.
        """
        if not isinstance(event, HookEvent):
            raise TypeError(f"event must be a HookEvent, got {type(event).__name__}")
        if not callable(hook):
            raise TypeError("hook must be callable")
        display_name = name or getattr(hook, "__qualname__", repr(hook))
        entry = _EventHookEntry(hook=hook, priority=int(priority), name=display_name)
        with self._lock:
            bucket = self._event_entries[event]
            bucket.append(entry)
            # Stable sort by priority — preserves registration order for ties.
            bucket.sort(key=lambda e: e.priority)

    def unregister_event(self, event: HookEvent, hook: EventHookFn) -> bool:
        """Remove *hook* from *event*. Returns True iff a row was removed.

        Compares with ``==`` so bound-method handles (which create a new
        object on every attribute access) match by function+instance
        identity rather than object identity. Callers passing free
        functions or partials get the same equality semantics.
        """
        with self._lock:
            bucket = self._event_entries.get(event)
            if not bucket:
                return False
            before = len(bucket)
            bucket[:] = [e for e in bucket if e.hook != hook]
            return len(bucket) < before

    def event_hooks_for(self, event: HookEvent) -> list[EventHookFn]:
        """Return registered hooks for *event* in dispatch order."""
        with self._lock:
            return [e.hook for e in self._event_entries.get(event, [])]

    def list_event_hooks(self) -> list[dict]:
        """Return list of {event, priority, hook_name, hook_class} dicts."""
        with self._lock:
            rows: list[dict] = []
            for event, bucket in self._event_entries.items():
                for entry in bucket:
                    rows.append(
                        {
                            "event": str(event),
                            "priority": entry.priority,
                            "hook_name": entry.name,
                            "hook_class": type(entry.hook).__name__,
                        }
                    )
            return rows

    async def dispatch(
        self,
        event: HookEvent,
        payload: HookPayloadBase,
        *,
        timeout_s: float = DEFAULT_HOOK_TIMEOUT_S,
    ) -> list[HookOutcome]:
        """Fire every registered hook for *event* in parallel.

        Contract:

        * Each hook runs in parallel via :func:`asyncio.gather`. Hook
          execution order is non-deterministic within a single event; the
          *returned outcomes list* follows registration order so callers
          can correlate outcome → hook.
        * Sync hooks are offloaded via :func:`asyncio.to_thread` so a
          blocking hook can't stall the event loop.
        * Each hook gets its own ``timeout_s`` via :func:`asyncio.wait_for`.
          Timeouts → :data:`HookResult.FAILED_CONTINUE` (the operation
          proceeds; the timeout is logged on the outcome).
        * Exceptions inside a hook → :data:`HookResult.FAILED_CONTINUE`.
          The exception text is captured on the outcome; other hooks
          still run.
        * Returning :data:`HookResult.FAILED_ABORT` from any hook signals
          the caller (via :attr:`HookOutcome.should_abort`) to stop the
          surrounding operation. The other hooks still run — abort is a
          *signal*, not a cancellation.
        * Returning ``None`` from a legacy hook → :data:`HookResult.CONTINUE`.
        """
        if not isinstance(event, HookEvent):
            raise TypeError(f"event must be a HookEvent, got {type(event).__name__}")
        if not isinstance(payload, HookPayloadBase):
            raise TypeError(
                f"payload must be a HookPayloadBase subclass, got {type(payload).__name__}"
            )
        with self._lock:
            entries = list(self._event_entries.get(event, []))
        if not entries:
            return []

        tasks = [
            asyncio.create_task(
                _run_one_event_hook(entry.hook, payload, timeout_s),
                name=f"hook:{event}:{entry.name}",
            )
            for entry in entries
        ]
        # gather with return_exceptions=False because _run_one_event_hook
        # already converts all exceptions into HookOutcome objects.
        return await asyncio.gather(*tasks)


async def _run_one_event_hook(
    hook: EventHookFn,
    payload: HookPayloadBase,
    timeout_s: float,
) -> HookOutcome:
    """Run a single hook, applying timeout + exception isolation.

    Returns a :class:`HookOutcome` for every outcome:
    success / timeout / exception / failed-abort. Never raises.
    """
    start = time.monotonic()

    async def _invoke() -> Any:
        if is_async_hook(hook):
            return await hook(payload)
        # Offload sync hook so a blocking call doesn't stall the loop.
        return await asyncio.to_thread(hook, payload)

    try:
        # ``shield`` would be wrong here — we want wait_for to cancel
        # the inner task on timeout so a slow hook doesn't leak.
        if timeout_s <= 0:
            value = await _invoke()
        else:
            value = await asyncio.wait_for(_invoke(), timeout=timeout_s)
    except asyncio.TimeoutError:
        elapsed = time.monotonic() - start
        _LOG.warning(
            "hook timed out: hook=%s event=%s timeout_s=%.3f",
            getattr(hook, "__qualname__", repr(hook)),
            payload.event,
            timeout_s,
        )
        return HookOutcome(
            result=HookResult.FAILED_CONTINUE,
            error=f"timeout after {timeout_s:.3f}s",
            elapsed_s=elapsed,
        )
    except (KeyboardInterrupt, SystemExit):
        # Never swallow these — they must propagate.
        raise
    except Exception as exc:  # noqa: BLE001 — explicit fail-soft path
        elapsed = time.monotonic() - start
        _LOG.warning(
            "hook raised: hook=%s event=%s err=%s",
            getattr(hook, "__qualname__", repr(hook)),
            payload.event,
            exc,
        )
        return HookOutcome(
            result=HookResult.FAILED_CONTINUE,
            error=f"{type(exc).__name__}: {exc}",
            elapsed_s=elapsed,
        )

    elapsed = time.monotonic() - start
    return coerce_hook_return(value, elapsed_s=elapsed)


def should_abort(outcomes: list[HookOutcome]) -> bool:
    """Helper: ``True`` iff any outcome demands the operation abort."""
    return any(o.should_abort for o in outcomes)


# Module-level singleton
_DEFAULT_REGISTRY: HookRegistry | None = None
_REGISTRY_LOCK = threading.Lock()


def get_hook_registry() -> HookRegistry:
    """Return the process-level default HookRegistry (created on first call)."""
    global _DEFAULT_REGISTRY
    if _DEFAULT_REGISTRY is None:
        with _REGISTRY_LOCK:
            if _DEFAULT_REGISTRY is None:
                _DEFAULT_REGISTRY = HookRegistry(install_defaults=True)
    return _DEFAULT_REGISTRY


# ---------------------------------------------------------------------------
# Decision-audit registration helper (Wave 4B)
# ---------------------------------------------------------------------------
#
# Wave 4B owns ``brain/kernel/audit.py``, which provides
# :class:`DecisionAuditHook`. We don't auto-install it in
# :meth:`HookRegistry.__init__` because audit writing is a SOC2-grade
# side effect that some test runners + ephemeral CLIs explicitly want
# turned off. Instead, callers opt in via
# :func:`enable_default_audit_hook`. Bootstrap code passes
# ``enable_audit=True`` and the daemon flips it on once at startup.
#
# Importing :mod:`brain.kernel.audit` lazily inside the helper keeps
# the import cycle clean: ``audit`` imports from this module's sister
# ``hooks`` for payload types, and ``hook_registry`` would otherwise
# pull in the filesystem-touching ``AuditLogWriter`` at import time.


def enable_default_audit_hook(
    registry: HookRegistry | None = None,
    *,
    writer: Any | None = None,
) -> Any:
    """Register :class:`DecisionAuditHook` on PRE/PERMISSION/POST events.

    Idempotent: a second call on the same registry is a no-op and
    returns the previously-installed hook. Pass a custom *writer*
    (typically a :class:`brain.kernel.audit.AuditLogWriter`) to send
    rows somewhere other than the default profile audit dir.

    Returns the installed :class:`DecisionAuditHook` so callers can
    advance its clock / inspect in-flight rows from tests.
    """

    reg = registry if registry is not None else get_hook_registry()

    with _AUDIT_HOOK_LOCK:
        existing = getattr(reg, _AUDIT_HOOK_ATTR, None)
        if existing is not None:
            return existing

        # Lazy import — see module-docstring comment.
        from brain.kernel.audit import DecisionAuditHook

        hook = DecisionAuditHook(writer=writer)
        reg.register_event(
            HookEvent.PRE_TOOL_USE,
            hook.on_pre_tool_use,
            name="DecisionAuditHook.on_pre_tool_use",
        )
        reg.register_event(
            HookEvent.PERMISSION_REQUEST,
            hook.on_permission_request,
            name="DecisionAuditHook.on_permission_request",
        )
        reg.register_event(
            HookEvent.POST_TOOL_USE,
            hook.on_post_tool_use,
            name="DecisionAuditHook.on_post_tool_use",
        )
        setattr(reg, _AUDIT_HOOK_ATTR, hook)
        return hook


def disable_default_audit_hook(registry: HookRegistry | None = None) -> bool:
    """Remove the :class:`DecisionAuditHook` from *registry* if present.

    Returns ``True`` iff a hook was actually unregistered. Mostly
    useful for tests that opt in then opt back out.
    """

    reg = registry if registry is not None else get_hook_registry()
    with _AUDIT_HOOK_LOCK:
        hook = getattr(reg, _AUDIT_HOOK_ATTR, None)
        if hook is None:
            return False
        reg.unregister_event(HookEvent.PRE_TOOL_USE, hook.on_pre_tool_use)
        reg.unregister_event(HookEvent.PERMISSION_REQUEST, hook.on_permission_request)
        reg.unregister_event(HookEvent.POST_TOOL_USE, hook.on_post_tool_use)
        setattr(reg, _AUDIT_HOOK_ATTR, None)
        return True


def get_default_audit_hook(registry: HookRegistry | None = None) -> Any | None:
    """Return the installed :class:`DecisionAuditHook`, or ``None``."""

    reg = registry if registry is not None else get_hook_registry()
    return getattr(reg, _AUDIT_HOOK_ATTR, None)
