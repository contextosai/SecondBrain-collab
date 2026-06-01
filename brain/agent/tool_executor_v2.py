"""BoundedToolExecutor — deadline-aware, late-write-safe tool execution.

Key improvements over ``AgentHarness._run_tool_call`` /
``AgentHarness._run_tool_call_timed``:

  1. **Explicit deadline propagation** — the per-tool deadline is passed into
     RunContext rather than the full turn timeout.

  2. **Late-write blocking** — when a tool completes *after* the deadline,
     ``TurnRuntimeState.complete_trace()`` returns False and the executor
     skips all side effects (event log, tool_results, etc.).

  3. **Typed outcomes** — returns a ``ToolOutcome`` union instead of
     ``dict[str, Any]`` with ad-hoc error conventions.

  4. **DeadlineToken** — passed alongside RunContext so cooperative tools
     can exit early without waiting for the thread-level hard timeout.

  5. **ArtifactStore integration** — oversized outputs are stored via
     ArtifactStore (session-scoped, TTL-aware) instead of raw temp files.

The executor is stateless (no instance fields mutated by calls) so a single
instance can be used concurrently by the parallel wave executor.
"""

from __future__ import annotations

import concurrent.futures
import json
import logging
import pathlib
import time
from typing import Any

from brain.agent.artifact_store import ArtifactStore
from brain.agent.tool_payloads import build_compressed_tool_output, model_facing_tool_output
from brain.agent.tool_outcomes import (
    ToolArtifactReference,
    ToolDenied,
    ToolExecutionResult,
    ToolFailure,
    ToolOutcome,
    ToolTimeout,
)
from brain.agent.turn_budget import DeadlineToken, TurnBudget
from brain.agent.turn_state import TurnRuntimeState
from brain.kernel import RunContext
from brain.providers.base import ToolCall
from brain.runtime.middleware import RuntimeMiddlewareManager, ToolMiddlewareContext

logger = logging.getLogger(__name__)

# Oversized output threshold — same as legacy TOOL_MESSAGE_MAX_CHARS
_MAX_INLINE_CHARS = 12_000
# Payload truncation constants (match legacy values)
_MAX_STRING_CHARS = 3_000
_MAX_ITEMS = 200
_MAX_KEYS = 80
_MAX_DEPTH = 4


class BoundedToolExecutor:
    """Executes a single tool call with deadline enforcement and write-gate safety.

    This class is a drop-in replacement for the ``_run_tool_call`` /
    ``_run_tool_call_timed`` pair.  It is stateless: all mutable turn-state
    is stored in the ``TurnRuntimeState`` passed to ``execute()``.
    """

    def __init__(
        self,
        *,
        tools_registry: Any,
        callbacks: Any,
        event_log: Any,
        checkpoint_store: Any | None,
        artifact_store: ArtifactStore,
        thinking_manager: Any,
        run_context_metadata: dict[str, Any] | None = None,
        middleware: list[object] | tuple[object, ...] | None = None,
    ) -> None:
        self._tools = tools_registry
        self._callbacks = callbacks
        self._event_log = event_log
        self._checkpoint_store = checkpoint_store
        self._artifact_store = artifact_store
        self._thinking = thinking_manager
        self._run_context_metadata = dict(run_context_metadata or {})
        self._middleware = RuntimeMiddlewareManager(middleware)

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    def execute(
        self,
        call: ToolCall,
        state: TurnRuntimeState,
        *,
        web_mode: str,
        budget: TurnBudget,
        tool_timeout_cap_s: float,
    ) -> ToolOutcome:
        """Execute *call*, respecting *budget* and writing to *state*.

        Returns a typed ``ToolOutcome``; never raises.
        """
        # Gate: if the turn is already past deadline, deny immediately
        if budget.is_expired():
            return ToolDenied(
                call_id=call.id,
                tool_name=call.name,
                reason="deadline",
                details="Turn deadline already expired.",
            )

        per_tool_s = budget.per_tool_remaining_s(tool_timeout_cap_s)
        deadline_token = DeadlineToken.from_budget(budget, tool_timeout_cap_s)
        trace_id = f"{state.session_id}:{call.id}"
        state.set_trace_running(trace_id, call.name)

        executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        future = executor.submit(
            self._run_tool_call,
            call=call,
            state=state,
            web_mode=web_mode,
            budget=budget,
            deadline_token=deadline_token,
            trace_id=trace_id,
        )

        try:
            outcome = future.result(timeout=per_tool_s)
            executor.shutdown(wait=False)
            return outcome
        except concurrent.futures.TimeoutError:
            executor.shutdown(wait=False)
            deadline_token.cancel()  # signal background thread to stop cooperating
            state.mark_trace_timed_out(trace_id)

            retryable = self._retryable_on_timeout(call.name)
            elapsed_ms = int(per_tool_s * 1000)
            msg = f"Tool '{call.name}' timed out after {per_tool_s:.0f}s"
            self._thinking.on_tool_error(msg)

            # Log timeout event (main thread — writes still open)
            self._log_tool_call(
                state=state,
                call=call,
                trace_id=trace_id,
                status="error",
                result={"status": "error", "error": msg, "timed_out": True, "retryable": retryable},
                elapsed_ms=elapsed_ms,
                contract_metadata={
                    "status": "error",
                    "error": msg,
                    "timed_out": True,
                    "retryable": retryable,
                },
            )
            state.record_tool_result(
                call.name,
                status="error",
                latency_ms=elapsed_ms,
                trace_id=trace_id,
                retryable=retryable,
            )
            outcome = ToolTimeout(
                call_id=call.id,
                tool_name=call.name,
                deadline_s=budget.tool_deadline(tool_timeout_cap_s),
                elapsed_ms=elapsed_ms,
                retryable=retryable,
            )
            middleware_context = self._tool_middleware_context(
                call=call,
                state=state,
                trace_id=trace_id,
            )
            self._middleware.on_tool_error(middleware_context, msg)
            self._middleware.after_tool_call(middleware_context, outcome)
            return outcome

    # ------------------------------------------------------------------ #
    # Internal execution (runs in thread)
    # ------------------------------------------------------------------ #

    def _run_tool_call(
        self,
        *,
        call: ToolCall,
        state: TurnRuntimeState,
        web_mode: str,
        budget: TurnBudget,
        deadline_token: DeadlineToken,
        trace_id: str,
    ) -> ToolOutcome:
        start = time.perf_counter()
        status = "ok"
        result: dict[str, Any] = {}
        contract_meta: dict[str, Any] = {}
        middleware_context = self._tool_middleware_context(
            call=call,
            state=state,
            trace_id=trace_id,
        )
        self._middleware.before_tool_call(middleware_context)

        run_ctx_meta = dict(self._run_context_metadata)
        run_ctx_meta.setdefault("source", "BoundedToolExecutor._run_tool_call")

        try:
            if call.name == "web_search" and web_mode == "off":
                result = {"error": "web_search is disabled for this session."}
                status = "error"
                contract_meta = {"status": "error", "error": result["error"]}
            else:
                run_ctx = RunContext(
                    session_id=state.session_id,
                    actor="agent",
                    permission_mode=self._tools.permission_mode.value,
                    web_mode=web_mode,
                    trace_id=trace_id,
                    # Per-tool deadline, not full turn timeout
                    timeout_s=max(1, int(deadline_token.remaining_s())),
                    metadata=run_ctx_meta,
                )
                tool_result = self._tools.run_with_context(
                    call.name, call.arguments, run_context=run_ctx
                )

                # Write confirmation flow
                if "Write confirmation required" in str(tool_result.error or ""):
                    outcome = self._handle_write_confirmation(
                        call=call,
                        state=state,
                        web_mode=web_mode,
                        run_ctx_meta=run_ctx_meta,
                        trace_id=trace_id,
                        deadline_token=deadline_token,
                    )
                    if outcome is not None:
                        self._middleware.after_tool_call(middleware_context, outcome)
                        return outcome
                    # Confirmed — re-run
                    tool_result = self._tools.run_with_context(
                        call.name,
                        call.arguments,
                        run_context=RunContext(
                            session_id=state.session_id,
                            actor="agent",
                            permission_mode=self._tools.permission_mode.value,
                            web_mode=web_mode,
                            trace_id=trace_id,
                            timeout_s=max(1, int(deadline_token.remaining_s())),
                            metadata=run_ctx_meta,
                        ),
                        confirm_write=True,
                    )

                result = tool_result.to_legacy_dict()
                status = "ok" if tool_result.status == "ok" and "error" not in result else "error"
                contract_meta = {
                    "status": tool_result.status,
                    "error": tool_result.error,
                    "artifacts": tool_result.artifacts,
                    "citations": tool_result.citations,
                    "risk_tags": tool_result.risk_tags,
                    "telemetry": tool_result.telemetry,
                }
                if status == "error" and tool_result.error:
                    self._thinking.on_tool_error(tool_result.error)

        except Exception as exc:
            status = "error"
            result = {"error": str(exc)}
            contract_meta = {"status": "error", "error": str(exc)}
            self._thinking.on_tool_error(str(exc))

        elapsed_ms = int((time.perf_counter() - start) * 1000)

        # Late-write gate: if this thread ran past the deadline, suppress side effects
        writes_ok = state.complete_trace(trace_id, latency_ms=elapsed_ms)
        if not writes_ok:
            return ToolTimeout(
                call_id=call.id,
                tool_name=call.name,
                deadline_s=0.0,  # deadline already expired
                elapsed_ms=elapsed_ms,
                retryable=False,
            )

        # Side effects (only reached if within deadline)
        if state.is_accepting_writes():
            self._log_tool_call(
                state=state,
                call=call,
                trace_id=trace_id,
                status=status,
                result=result,
                elapsed_ms=elapsed_ms,
                contract_metadata=contract_meta,
            )
            state.record_tool_result(
                call.name,
                status=status,
                latency_ms=elapsed_ms,
                trace_id=trace_id,
                retryable=True,
            )

        # Build typed outcome
        if status == "error":
            retryable = bool(result.get("retryable", True))
            outcome: ToolOutcome = ToolFailure(
                call_id=call.id,
                tool_name=call.name,
                error=str(result.get("error", "unknown error")),
                retryable=retryable,
                elapsed_ms=elapsed_ms,
            )
            self._middleware.on_tool_error(middleware_context, outcome.error)
            self._middleware.after_tool_call(middleware_context, outcome)
            return outcome

        # Keep live personal-system results answerable in the next model call without
        # making the model chase opaque artifact ids through retrieval tools.
        model_result = model_facing_tool_output(call.name, result)

        # Check oversized output
        serialized = _serialize_output(model_result)
        if len(serialized) > _MAX_INLINE_CHARS and state.is_accepting_writes():
            ref = self._artifact_store.store(
                state.session_id,
                _serialize_output(result),
                tool_name=call.name,
            )
            # Opt-in: hand the model an inline, readable, reversible digest
            # instead of an opaque artifact id it has to chase through a
            # retrieval tool. Default off → existing artifact behavior.
            compressed = build_compressed_tool_output(
                serialized,
                artifact_id=ref.artifact_id,
                max_inline_chars=_MAX_INLINE_CHARS,
            )
            if compressed is not None:
                outcome = ToolExecutionResult(
                    call_id=call.id,
                    tool_name=call.name,
                    output=compressed,
                    elapsed_ms=elapsed_ms,
                )
                self._middleware.after_tool_call(middleware_context, outcome)
                return outcome
            outcome = ToolArtifactReference(
                call_id=call.id,
                tool_name=call.name,
                artifact_id=ref.artifact_id,
                summary=ref.summary,
                size_bytes=ref.size_bytes,
            )
            self._middleware.after_tool_call(middleware_context, outcome)
            return outcome

        outcome = ToolExecutionResult(
            call_id=call.id,
            tool_name=call.name,
            output=model_result,
            elapsed_ms=elapsed_ms,
        )
        self._middleware.after_tool_call(middleware_context, outcome)
        return outcome

    def _handle_write_confirmation(
        self,
        *,
        call: ToolCall,
        state: TurnRuntimeState,
        web_mode: str,
        run_ctx_meta: dict[str, Any],
        trace_id: str,
        deadline_token: DeadlineToken,
    ) -> ToolOutcome | None:
        """Handle write confirmation flow.

        Returns a ToolDenied if write was rejected, or None if confirmed
        (caller should proceed to re-execute with confirm_write=True).
        """
        diff_str: str | None = None
        try:
            from brain.agent.diff_preview import generate_diff, generate_edit_diff

            args = call.arguments
            if call.name == "write_file" and "path" in args:
                diff_str = generate_diff(pathlib.Path(args["path"]), args.get("content", ""))
            elif call.name == "edit_file" and "path" in args:
                diff_str = generate_edit_diff(
                    pathlib.Path(args["path"]),
                    args.get("old_text", ""),
                    args.get("new_text", ""),
                )
        except Exception:
            pass

        confirmed = self._callbacks.on_write_confirm(call.name, call.arguments, diff=diff_str)
        if not confirmed:
            return ToolDenied(
                call_id=call.id,
                tool_name=call.name,
                reason="write_denied",
                details="Write confirmation declined.",
            )

        # Snapshot before confirmed write
        if self._checkpoint_store is not None:
            try:
                paths = self._tools.extract_write_paths(call.name, call.arguments)
                if paths:
                    self._checkpoint_store.snapshot(paths, description=call.name)
            except Exception:
                logger.debug("Checkpoint snapshot failed", exc_info=True)

        return None  # confirmed — caller proceeds

    def _log_tool_call(
        self,
        *,
        state: TurnRuntimeState,
        call: ToolCall,
        trace_id: str,
        status: str,
        result: dict[str, Any],
        elapsed_ms: int,
        contract_metadata: dict[str, Any],
    ) -> None:
        try:
            self._event_log.log_tool_call(
                session_id=state.session_id,
                tool_name=call.name,
                tool_args_json=json.dumps(call.arguments, ensure_ascii=True, sort_keys=True),
                tool_result_json=json.dumps(result, ensure_ascii=True),
                status=status,
                latency_ms=elapsed_ms,
                trace_id=trace_id,
                metadata=contract_metadata,
                tool_call_id=call.id,
            )
        except Exception:
            logger.debug("Failed to log tool call", exc_info=True)

    def _tool_middleware_context(
        self,
        *,
        call: ToolCall,
        state: TurnRuntimeState,
        trace_id: str,
    ) -> ToolMiddlewareContext:
        return ToolMiddlewareContext(
            session_id=state.session_id,
            trace_id=trace_id,
            call_id=call.id,
            tool_name=call.name,
            arguments=dict(call.arguments or {}),
            metadata=dict(self._run_context_metadata),
        )

    def _retryable_on_timeout(self, tool_name: str) -> bool:
        tools_dict = getattr(self._tools, "tools", None)
        if isinstance(tools_dict, dict):
            spec = tools_dict.get(tool_name)
            if spec is not None:
                meta = getattr(spec, "metadata", None)
                if isinstance(meta, dict):
                    val = meta.get("retry_on_timeout")
                    if val is not None:
                        return bool(val)
        return True


# ---------------------------------------------------------------------------
# Output serialization helpers (preserved from original harness)
# ---------------------------------------------------------------------------


def _serialize_output(result: dict[str, Any]) -> str:
    compacted = _compact_output(result)
    return json.dumps(compacted, ensure_ascii=True)


def _compact_output(result: Any) -> Any:
    if not isinstance(result, dict):
        s = str(result)
        return {"value": s[:_MAX_STRING_CHARS] + "..." if len(s) > _MAX_STRING_CHARS else s}
    if "entries" in result and isinstance(result.get("entries"), list):
        entries = result["entries"]
        truncated = entries[:_MAX_ITEMS]
        out = dict(result)
        out["entries"] = truncated
        if len(entries) > _MAX_ITEMS:
            out["_truncated"] = True
            out["_original_count"] = len(entries)
        return out
    return _truncate_payload(result, depth=0)


def _truncate_payload(obj: Any, depth: int) -> Any:
    if depth >= _MAX_DEPTH:
        return "..." if not isinstance(obj, (int, float, bool)) and obj else obj
    if isinstance(obj, str):
        return obj[:_MAX_STRING_CHARS] + "..." if len(obj) > _MAX_STRING_CHARS else obj
    if isinstance(obj, list):
        limit = _MAX_ITEMS if depth == 0 else _MAX_ITEMS // 2
        truncated = [_truncate_payload(item, depth + 1) for item in obj[:limit]]
        if len(obj) > limit:
            truncated.append(f"... ({len(obj) - limit} more items)")
        return truncated
    if isinstance(obj, dict):
        limit = _MAX_KEYS if depth == 0 else _MAX_KEYS // 2
        items = list(obj.items())[:limit]
        result = {k: _truncate_payload(v, depth + 1) for k, v in items}
        if len(obj) > limit:
            result["_omitted_keys"] = len(obj) - limit
        return result
    return obj
