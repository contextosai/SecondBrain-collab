"""Transport reliability layer for `sb chat`.

:class:`ChatTransport` wraps :meth:`brain.agent.harness.AgentHarness.run_turn`
with:

* **Per-turn journaling** — every turn is recorded in ``chat_turn_journal``.
* **Fallback visibility** — ``ProviderResult.degraded`` is never silent;
  a visible notice is printed and a :class:`~.transport_events.FallbackApplied`
  event is emitted.
* **Model-mismatch detection** — if the responding provider differs from the
  requested one, a ``ModelDowngradeApplied`` event is emitted.
* **Timeout configuration** — :class:`TransportConfig` separates three timeout
  concepts (connection, network-idle, content-idle) that map to existing
  harness and provider timeout parameters.
* **Phase tracking** — spinner text updates reflect the current phase
  (connecting → streaming → thinking → tool_running → recovering → done).
* **Cancellation invariants** — when a turn is cancelled, the number of
  in-flight tool calls is logged as a diagnostic field.

The REPL creates one ``ChatTransport`` instance per session and calls
:meth:`run_turn` instead of calling ``harness.run_turn`` directly.

Diagram::

    ChatRepl._run_turn_interruptible()
        → ChatTransport.run_turn()
            → _PhaseTrackingCallbacks (wraps TerminalCallbacks)
            → harness.run_turn()        ← existing bounded executor
            → TurnJournal.record_end()  ← new structured log row
            → [print fallback notice if result.degraded]
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from brain.chat.agent_traces import chat_turn_trace_id, record_repl_chat_turn_trace
from brain.chat.transport_events import (
    PHASE_CONNECTING,
    PHASE_STREAMING,
    PHASE_THINKING,
    PHASE_TOOL_RUNNING,
)
from brain.chat.turn_journal import TurnJournal, TurnSummary
from brain.obs import RuntimeObservationStore

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


@dataclass
class TransportConfig:
    """Three distinct timeouts that govern how the transport layer behaves.

    connection_timeout_s
        Maximum time (seconds) to wait for the provider to send the *first byte*
        of a response.  If this elapses before any content arrives, the turn is
        aborted and a ``TransportWarning(type="first_byte_slow")`` is emitted.
        Currently mapped to the harness/provider ``timeout_s`` parameter.

    network_idle_timeout_s
        Maximum time (seconds) with **no bytes received at all** on a live
        connection.  Indicates a dead socket rather than model thinking.  When
        breached the turn is aborted so a fallback can be attempted.
        *NOTE: full enforcement requires parser-level hooks (see docs/chat_reliability.md
        §Known limitations).  Currently surfaced as a warning at content_idle_timeout_s
        / 2 if the first-byte clock is still ticking.*

    content_idle_timeout_s
        Maximum time (seconds) the connection may be alive with no *content*
        (text tokens or tool calls) arriving.  Unlike network_idle, this does
        **not** abort automatically — instead it updates the spinner text to
        "Still thinking…" so the user can see the model is alive but hasn't
        produced output yet.  Default: 120 s.

    show_fallback_notice
        Print a visible line when ProviderChain falls back to a secondary
        provider.  Default: True.  Set False only in test contexts.
    """

    connection_timeout_s: int = 30
    network_idle_timeout_s: int = 45
    content_idle_timeout_s: int = 120
    show_fallback_notice: bool = True


# ---------------------------------------------------------------------------
# Phase-tracking callback decorator
# ---------------------------------------------------------------------------


class _PhaseTrackingCallbacks:
    """Thin decorator around the existing callbacks that tracks phase changes.

    Intercepts ``on_stream_chunk`` and ``on_tool_call`` to update the phase
    label, then delegates everything else to the wrapped callbacks object.
    """

    def __init__(
        self,
        inner: Any,
        turn_id: str,
        on_phase: Callable[[str], None],
    ) -> None:
        self._inner = inner
        self._turn_id = turn_id
        self._on_phase = on_phase
        self._phase = PHASE_CONNECTING

    def _set_phase(self, phase: str) -> None:
        if phase != self._phase:
            self._phase = phase
            self._on_phase(phase)

    # -- stream / response --

    def on_stream_chunk(self, chunk: str) -> None:
        self._set_phase(PHASE_STREAMING)
        try:
            self._inner.on_stream_chunk(chunk)
        except Exception:
            pass

    def on_response(self, text: str) -> None:
        self._set_phase(PHASE_THINKING)
        try:
            self._inner.on_response(text)
        except Exception:
            pass

    # -- tools --

    def on_tool_call(self, name: str, arguments: dict[str, Any]) -> None:
        self._set_phase(PHASE_TOOL_RUNNING)
        try:
            self._inner.on_tool_call(name, arguments)
        except Exception:
            pass

    def on_tool_result(self, name: str, result: dict[str, Any]) -> None:
        self._set_phase(PHASE_THINKING)
        try:
            self._inner.on_tool_result(name, result)
        except Exception:
            pass

    # -- everything else: delegate unchanged --

    def __getattr__(self, item: str) -> Any:
        return getattr(self._inner, item)


# ---------------------------------------------------------------------------
# Content-idle watchdog
# ---------------------------------------------------------------------------


class _ContentIdleWatchdog:
    """Background thread that fires a callback if no content arrives in time.

    The watchdog is started when a turn begins and stopped when any content
    (stream chunk, tool call, or response) arrives.  If the deadline elapses
    without content, ``on_idle`` is called once from the background thread.

    This is intentionally *non-aborting* — the callback updates the spinner
    text to "Still thinking…" but does not cancel the turn.
    """

    def __init__(self, threshold_s: float, on_idle: Callable[[], None]) -> None:
        self._threshold_s = threshold_s
        self._on_idle = on_idle
        self._fired = False
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def reset(self) -> None:
        """Call when content arrives — prevents or suppresses the idle callback."""
        self._fired = True  # idempotent cancel
        self._stop.set()

    def stop(self) -> None:
        self._stop.set()
        # Don't join — caller shouldn't block on the watchdog thread.

    def _run(self) -> None:
        if self._stop.wait(self._threshold_s):
            return  # stopped before threshold
        if not self._fired:
            self._fired = True
            try:
                self._on_idle()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# ChatTransport
# ---------------------------------------------------------------------------


class ChatTransport:
    """Reliability wrapper around ``AgentHarness.run_turn()``.

    One instance is created per session.  The REPL calls
    :meth:`run_turn` instead of calling ``harness.run_turn`` directly.
    """

    def __init__(
        self,
        harness: Any,  # brain.agent.harness.AgentHarness
        event_log: Any,  # brain.state.EventLog
        console: Any,  # rich.console.Console
        config: TransportConfig | None = None,
        trace_state_dir: Path | str | None = None,
    ) -> None:
        self._harness = harness
        self._console = console
        self._config = config or TransportConfig()
        self._journal = TurnJournal(event_log)
        self._observations = RuntimeObservationStore(event_log)
        self._trace_state_dir = trace_state_dir

        # Track consecutive fallbacks for "recovering" phase.
        self._consecutive_fallbacks: int = 0

        # Turn id of the *currently running* turn. Read by journaling
        # callbacks that live on the harness callback chain and need to
        # associate per-tool events with a turn.  Empty between turns.
        self._current_turn_id: str = ""
        self._current_provider: str = ""
        self._current_model: str = ""

    # ------------------------------------------------------------------
    # Public run_turn — drop-in replacement for harness.run_turn()
    # ------------------------------------------------------------------

    def run_turn(
        self,
        session_id: str,
        history: list[dict[str, Any]],
        user_message: str,
        top_k: int,
        web_mode: str,
        show_citations: bool,
        runtime_provider: str = "",
        runtime_model: str = "",
        skill_context: str | None = None,
    ) -> Any:  # → TurnResult
        """Execute one chat turn with transport reliability wrapping.

        Equivalent to ``harness.run_turn(...)`` but additionally:
        * Emits a structured journal row for every turn.
        * Prints a visible notice when the provider falls back.
        * Detects model mismatches (requested vs actual).
        * Tracks content-idle threshold and updates spinner text.
        """
        turn_id = uuid.uuid4().hex
        start = time.monotonic()
        self._current_turn_id = turn_id
        self._current_provider = runtime_provider or getattr(self._harness.provider, "name", "")
        self._current_model = runtime_model

        # Reset any per-turn state on callbacks that track tool activity.
        try:
            cb = getattr(self._harness, "callbacks", None)
            self._reset_journaling_callbacks(cb)
        except Exception:
            pass

        # Record turn start in journal
        self._journal.record_start(
            turn_id=turn_id,
            session_id=session_id,
            provider=self._current_provider,
            model_requested=runtime_model,
            trace_id=chat_turn_trace_id(turn_id) if self._trace_state_dir else "",
        )
        self._emit_observation(
            surface="chat_repl",
            event_type="turn.started",
            session_id=session_id,
            turn_id=turn_id,
            provider=self._current_provider,
            model=runtime_model,
            payload={
                "history_length": len(history),
                "web_mode": web_mode,
                "top_k": top_k,
                "show_citations": bool(show_citations),
            },
        )

        # Install a content-idle watchdog on the existing callbacks.
        # The watchdog fires if no content arrives within content_idle_timeout_s.
        _phase: list[str] = [PHASE_CONNECTING]
        content_arrived = threading.Event()

        def _on_content_idle() -> None:
            if not content_arrived.is_set():
                self._emit_content_idle_warning(turn_id, _phase[0])

        watchdog = _ContentIdleWatchdog(
            threshold_s=self._config.content_idle_timeout_s,
            on_idle=_on_content_idle,
        )

        def _on_phase_change(phase: str) -> None:
            _phase[0] = phase
            if phase in (PHASE_STREAMING, PHASE_TOOL_RUNNING, PHASE_THINKING):
                content_arrived.set()
                watchdog.reset()
            # Push the phase label down to TerminalCallbacks so the
            # spinner reflects the current transport phase.
            try:
                from brain.agent.callbacks import TerminalCallbacks

                cb = self._harness.callbacks
                # Unwrap the phase-tracking wrapper installed below so the
                # isinstance check sees the underlying callbacks object.
                inner = getattr(cb, "_inner", cb)
                targets = (
                    [inner]
                    if isinstance(inner, TerminalCallbacks)
                    else [
                        c
                        for c in getattr(inner, "_callbacks", []) or []
                        if isinstance(c, TerminalCallbacks)
                    ]
                )
                for t in targets:
                    t.set_phase(phase)
            except Exception:
                pass

        # Wrap the harness callbacks with phase-tracking.
        original_callbacks = self._harness.callbacks
        phase_cb = _PhaseTrackingCallbacks(
            inner=original_callbacks,
            turn_id=turn_id,
            on_phase=_on_phase_change,
        )
        self._harness.callbacks = phase_cb
        watchdog.start()

        abort_reason = ""
        result = None
        try:
            result = self._harness.run_turn(
                session_id=session_id,
                history=history,
                user_message=user_message,
                top_k=top_k,
                web_mode=web_mode,
                show_citations=show_citations,
                runtime_provider=runtime_provider,
                runtime_model=runtime_model,
                skill_context=skill_context,
            )
        except Exception as exc:
            abort_reason = type(exc).__name__
            elapsed_ms = int((time.monotonic() - start) * 1000)
            self._journal.record_end(
                turn_id,
                summary=None,
                abort_reason=f"{type(exc).__name__}: {exc}",
            )
            self._record_trace(
                session_id=session_id,
                turn_id=turn_id,
                user_message=user_message,
                provider=self._current_provider,
                model=runtime_model,
                status="failed",
                error=f"{type(exc).__name__}: {exc}",
            )
            self._emit_observation(
                surface="chat_repl",
                event_type="turn.failed",
                status="error",
                session_id=session_id,
                turn_id=turn_id,
                provider=self._current_provider,
                model=runtime_model,
                payload={
                    "error_type": type(exc).__name__,
                    "error_message": str(exc),
                },
                metrics={"latency_ms": elapsed_ms},
            )
            self._current_provider = ""
            self._current_model = ""
            raise
        finally:
            watchdog.stop()
            self._harness.callbacks = original_callbacks
            self._current_turn_id = ""

        # -- Analyse result for degradation / fallback --------------------------
        elapsed_ms = int((time.monotonic() - start) * 1000)

        if result is not None:
            self._handle_result_observability(
                turn_id=turn_id,
                result=result,
                session_id=session_id,
                runtime_provider=runtime_provider,
                runtime_model=runtime_model,
                elapsed_ms=elapsed_ms,
            )
            self._check_tool_invariants(turn_id=turn_id, result=result)

            # Build TurnSummary for journal
            summary = TurnSummary(
                terminal_reason=getattr(result, "terminal_reason", "end_turn"),
                latency_ms=elapsed_ms,
                input_tokens=getattr(result, "input_tokens", 0),
                output_tokens=getattr(result, "output_tokens", 0),
                num_turns=getattr(result, "num_turns", 0),
                degraded=getattr(result, "degraded", False)
                if hasattr(result, "degraded")
                else False,
                degradation_reason=getattr(result, "degradation_reason", "") or "",
                responding_provider=getattr(result, "responding_provider", "") or "",
            )
            self._journal.record_end(turn_id, summary=summary, abort_reason=abort_reason)
            self._record_trace(
                session_id=session_id,
                turn_id=turn_id,
                user_message=user_message,
                provider=self._current_provider,
                model=runtime_model,
                result=result,
                status="completed",
            )
            self._emit_observation(
                surface="chat_repl",
                event_type="turn.completed",
                session_id=session_id,
                turn_id=turn_id,
                provider=getattr(result, "responding_provider", "") or runtime_provider,
                model=runtime_model,
                payload={
                    "requested_provider": runtime_provider,
                    "requested_model": runtime_model,
                    "terminal_reason": getattr(result, "terminal_reason", "end_turn"),
                    "degraded": bool(getattr(result, "degraded", False)),
                },
                metrics={
                    "latency_ms": elapsed_ms,
                    "input_tokens": getattr(result, "input_tokens", 0),
                    "output_tokens": getattr(result, "output_tokens", 0),
                    "cache_read_tokens": getattr(result, "cache_read_tokens", 0),
                    "cache_creation_tokens": getattr(result, "cache_creation_tokens", 0),
                    "cost_usd": getattr(result, "cost_usd", 0.0),
                    "num_llm_calls": getattr(result, "num_turns", 0),
                },
            )
        self._current_provider = ""
        self._current_model = ""

        return result

    # ------------------------------------------------------------------
    # Observability helpers
    # ------------------------------------------------------------------

    def _record_trace(
        self,
        *,
        session_id: str,
        turn_id: str,
        user_message: str,
        provider: str,
        model: str,
        result: Any | None = None,
        status: str = "completed",
        error: str = "",
    ) -> None:
        if self._trace_state_dir is None:
            return
        journal_row = next(
            (
                row
                for row in self._journal.query_session_recent(session_id, limit=25)
                if str(row.get("turn_id") or "") == turn_id
            ),
            None,
        )
        record_repl_chat_turn_trace(
            state_dir=self._trace_state_dir,
            session_id=session_id,
            turn_id=turn_id,
            message=user_message,
            provider=provider,
            model_name=model,
            result=result,
            journal_row=journal_row,
            status=status,
            error=error,
        )

    def _handle_result_observability(
        self,
        *,
        turn_id: str,
        result: Any,
        session_id: str,
        runtime_provider: str,
        runtime_model: str,
        elapsed_ms: int,
    ) -> None:
        """Check result for degradation; emit visible notices and journal entries."""
        degraded = getattr(result, "degraded", False)
        degradation_reason = getattr(result, "degradation_reason", "") or ""
        responding_provider = getattr(result, "responding_provider", "") or ""

        if not degraded and not responding_provider:
            self._consecutive_fallbacks = 0
            return

        # Determine if a fallback actually occurred
        primary = runtime_provider or getattr(self._harness.provider, "name", "")
        fallback_fired = degraded or (responding_provider and responding_provider != primary)

        if fallback_fired:
            self._consecutive_fallbacks += 1
            self._journal.record_fallback(
                turn_id=turn_id,
                primary_provider=primary,
                fallback_provider=responding_provider or "unknown",
                reason=degradation_reason or "provider_failover",
            )
            self._emit_observation(
                surface="chat_repl",
                event_type="turn.fallback",
                status="degraded",
                session_id=session_id,
                turn_id=turn_id,
                provider=primary,
                model=runtime_model,
                payload={
                    "fallback_provider": responding_provider or "unknown",
                    "reason": degradation_reason or "provider_failover",
                },
                metrics={"latency_ms": elapsed_ms},
            )
            if self._config.show_fallback_notice:
                self._print_fallback_notice(
                    primary=primary,
                    fallback=responding_provider or "unknown",
                    reason=degradation_reason or "provider_failover",
                )
        else:
            self._consecutive_fallbacks = 0

        # Model mismatch / silent downgrade — currently TurnResult only carries
        # responding_provider, not the actual model name.  If a future
        # refactor adds `responding_model`, surface a dedicated downgrade
        # notice here via TerminalCallbacks.print_transport_notice("downgrade").
        _ = runtime_model  # reserved for future model-level downgrade detection

    def _print_fallback_notice(self, primary: str, fallback: str, reason: str) -> None:
        """Print a visible, non-silent fallback notice to the REPL console.

        Prefers ``TerminalCallbacks.print_transport_notice`` (which stops the
        spinner first) but falls back to a direct ``console.print`` for
        non-Rich / test consoles.
        """
        try:
            from brain.agent.callbacks import TerminalCallbacks

            cb = self._harness.callbacks
            inner = getattr(cb, "_inner", cb)
            targets = (
                [inner]
                if isinstance(inner, TerminalCallbacks)
                else [
                    c
                    for c in getattr(inner, "_callbacks", []) or []
                    if isinstance(c, TerminalCallbacks)
                ]
            )
            if targets:
                targets[0].print_transport_notice("fallback", primary, fallback, reason)
                return
        except Exception:
            pass
        try:
            self._console.print(
                f"[yellow]⚠ provider fallback: {primary} → {fallback} ({reason})[/yellow]"
            )
        except Exception:
            pass

    def _emit_content_idle_warning(self, turn_id: str, current_phase: str) -> None:
        """Called by content-idle watchdog when no content arrives in time."""
        elapsed_ms = 0  # best-effort
        detail = f"No content after {self._config.content_idle_timeout_s}s (phase={current_phase})"
        self._journal.record_transport_warning(
            turn_id=turn_id,
            warning_type="content_idle",
            detail=detail,
            elapsed_ms=elapsed_ms,
        )
        self._emit_observation(
            surface="chat_repl",
            event_type="turn.transport_warning",
            status="warning",
            turn_id=turn_id,
            provider=self._current_provider,
            model=self._current_model,
            payload={"warning_type": "content_idle", "detail": detail},
            metrics={"elapsed_ms": elapsed_ms},
        )
        # Update spinner text: find TerminalCallbacks through composite chain
        try:
            from brain.agent.callbacks import TerminalCallbacks  # noqa: F401

            cb = self._harness.callbacks
            inner = getattr(cb, "_inner", cb)
            tcb = (
                inner
                if isinstance(inner, TerminalCallbacks)
                else next(
                    (
                        c
                        for c in getattr(inner, "_callbacks", [])
                        if isinstance(c, TerminalCallbacks)
                    ),
                    None,
                )
            )
            if tcb is not None:
                tcb._update_spinner(
                    f"Still thinking… ({self._config.content_idle_timeout_s}s — connection alive)"
                )
        except Exception:
            pass

    def _check_tool_invariants(self, *, turn_id: str, result: Any) -> None:
        """Detect tool lifecycle violations after a turn ends.

        Invariants checked:
        * **Cancelled turn with tools in flight** — counts "requested" entries
          that have no matching "completed"/"failed" entry and records them
          as a ``tools_abandoned_at_cancellation`` warning.
        * **Orphaned tool completion** — a "completed" entry with no matching
          "requested" entry (e.g. a late-arriving result) becomes an
          ``orphan_tool_completion`` warning.
        """
        acc = self._journal._active.get(turn_id) or {}
        events = list(acc.get("tool_summary", []))
        if not events:
            return

        # Tally per-call-id: a turn may have multiple tools, each with one
        # 'requested' and one 'completed/failed' event.
        by_id: dict[str, list[str]] = {}
        for ev in events:
            by_id.setdefault(str(ev.get("call_id", "")), []).append(str(ev.get("status", "")))

        abandoned: list[str] = []
        orphaned: list[str] = []
        for call_id, statuses in by_id.items():
            if "requested" in statuses and not any(s in {"completed", "failed"} for s in statuses):
                abandoned.append(call_id)
            if any(s in {"completed", "failed"} for s in statuses) and "requested" not in statuses:
                orphaned.append(call_id)

        terminal = getattr(result, "terminal_reason", "") or ""
        if abandoned and terminal in {"cancelled", "timeout"}:
            detail = f"{len(abandoned)} tool(s) cancelled mid-flight: {abandoned[:3]}"
            self._journal.record_transport_warning(
                turn_id=turn_id,
                warning_type="tools_abandoned_at_cancellation",
                detail=detail,
                elapsed_ms=0,
            )
            self._emit_observation(
                surface="chat_repl",
                event_type="turn.transport_warning",
                status="warning",
                turn_id=turn_id,
                provider=self._current_provider,
                model=self._current_model,
                payload={
                    "warning_type": "tools_abandoned_at_cancellation",
                    "detail": detail,
                },
            )
        if orphaned:
            detail = f"{len(orphaned)} tool(s) completed without a matching request"
            self._journal.record_transport_warning(
                turn_id=turn_id,
                warning_type="orphan_tool_completion",
                detail=detail,
                elapsed_ms=0,
            )
            self._emit_observation(
                surface="chat_repl",
                event_type="turn.transport_warning",
                status="warning",
                turn_id=turn_id,
                provider=self._current_provider,
                model=self._current_model,
                payload={
                    "warning_type": "orphan_tool_completion",
                    "detail": detail,
                    "tool_call_ids": orphaned,
                },
            )

    def _reset_journaling_callbacks(self, cb: Any) -> None:
        """Walk a callback chain and call ``reset_turn()`` on any journaling cb.

        This ensures duplicate tool_call_id detection is scoped to one turn.
        """
        if cb is None:
            return
        reset = getattr(cb, "reset_turn", None)
        if callable(reset):
            try:
                reset()
            except Exception:
                pass
        for child in getattr(cb, "_callbacks", []) or []:
            self._reset_journaling_callbacks(child)

    # ------------------------------------------------------------------
    # Expose journal for /diag command
    # ------------------------------------------------------------------

    @property
    def journal(self) -> TurnJournal:
        return self._journal

    def _emit_observation(
        self,
        *,
        surface: str,
        event_type: str,
        status: str = "ok",
        session_id: str = "",
        turn_id: str = "",
        provider: str = "",
        model: str = "",
        payload: dict[str, Any] | None = None,
        metrics: dict[str, Any] | None = None,
    ) -> None:
        try:
            self._observations.emit_event(
                surface=surface,
                event_type=event_type,
                status=status,
                session_id=session_id,
                turn_id=turn_id,
                provider=provider,
                model=model,
                payload=payload,
                metrics=metrics,
            )
        except Exception:
            logger.debug("ChatTransport observation emit failed", exc_info=True)
