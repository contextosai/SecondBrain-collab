"""Chat execution helpers for the local serve daemon."""

from __future__ import annotations

import asyncio
import difflib
import json
import math
import os
import threading
from collections import defaultdict, deque
from pathlib import Path
from typing import Any, AsyncIterator
from uuid import uuid4

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from rich.console import Console

from brain.agent import AgentHarness, AgentToolRegistry
from brain.agent.callbacks import PreToolResult
from brain.agent.prompts import PromptBuilder
from brain.agent.thinking import ThinkLevel
from brain.agent.tool_outcomes import (
    ToolArtifactReference,
    ToolDenied,
    ToolExecutionResult,
    ToolFailure,
    ToolOutcome,
    ToolTimeout,
)
from brain.chat.agent_traces import chat_turn_trace_id, record_chat_turn_trace
from brain.chat.antahkarana import build_chat_antahkarana_context
from brain.chat.commands import CommandContext, build_default_registry
from brain.chat.modes import (
    ConversationMode,
    build_plan_artifact,
    latest_plan_artifact,
    mode_instruction_context,
    resolve_chat_mode,
)
from brain.chat.plan_context import build_plan_grounding_context
from brain.chat.repl import ChatSessionState
from brain.chat.session_store import SessionStore
from brain.context.compaction import CompactionConfig, ContextCompactor, get_effective_budget
from brain.policies import approval_mode_for_permission, parse_mode_token
from brain.projects.access import project_access_decision
from brain.projects.store import ProjectStore
from brain.projects.workspace import compile_project_workspace_context
from brain.providers import make_provider
from brain.runtime.contracts import CHAT_STREAM_EVENT_TYPES
from brain.runtime.quota import QuotaLedger, QuotaPolicy, UsageBreakdown
from brain.skills.discovery import resolve_skill_roots
from brain.skills.registry import SkillRegistry
from brain.skills.router import SkillRouter
from brain.skills.runtime import format_skill_context, load_selected
from brain.web import ADKSearchClient

from .models import ChatApprovalResumeRequest, ChatSendRequest
from .services import (
    ServeServices,
    file_hash_store,
    resolve_model,
    retriever,
    vector_store,
)

# Canonical list of every SSE event type this runtime can emit.
# Keep in sync with QueueCallbacks below.  The web UI fetches this via
# GET /stream-events and warns in the browser console if it receives a
# type that isn't in its reduceStreamEvent switch.
STREAM_EVENT_TYPES: list[str] = list(CHAT_STREAM_EVENT_TYPES)
_WORKER_DONE_EVENT = "__worker_done__"


class _ActiveChatTurn:
    def __init__(
        self,
        *,
        session_id: str,
        turn_id: str,
        harness: Any,
        callbacks: "QueueCallbacks",
    ) -> None:
        self.session_id = session_id
        self.turn_id = turn_id
        self.harness = harness
        self.callbacks = callbacks
        self.cancel_requested = False

    def cancel(self, reason: str) -> dict[str, Any]:
        self.cancel_requested = True
        cancel = getattr(self.harness, "cancel", None)
        if callable(cancel):
            cancel(reason)
        self.callbacks.cancel_stream(reason)
        return {
            "cancelled": True,
            "status": "cancel_requested",
            "session_id": self.session_id,
            "turn_id": self.turn_id,
            "reason": reason,
        }


_ACTIVE_CHAT_TURNS: dict[str, _ActiveChatTurn] = {}
_ACTIVE_CHAT_TURNS_LOCK = threading.Lock()


def _register_active_turn(
    *,
    session_id: str,
    turn_id: str,
    harness: Any,
    callbacks: "QueueCallbacks",
) -> None:
    with _ACTIVE_CHAT_TURNS_LOCK:
        previous = _ACTIVE_CHAT_TURNS.get(session_id)
        _ACTIVE_CHAT_TURNS[session_id] = _ActiveChatTurn(
            session_id=session_id,
            turn_id=turn_id,
            harness=harness,
            callbacks=callbacks,
        )
    if previous is not None:
        previous.cancel("superseded_by_new_turn")


def _unregister_active_turn(session_id: str, turn_id: str) -> None:
    with _ACTIVE_CHAT_TURNS_LOCK:
        current = _ACTIVE_CHAT_TURNS.get(session_id)
        if current is not None and current.turn_id == turn_id:
            _ACTIVE_CHAT_TURNS.pop(session_id, None)


def active_chat_turn_payload(session_id: str) -> dict[str, Any] | None:
    with _ACTIVE_CHAT_TURNS_LOCK:
        active = _ACTIVE_CHAT_TURNS.get(session_id)
        if active is None:
            return None
        return {
            "session_id": active.session_id,
            "turn_id": active.turn_id,
            "status": "cancel_requested" if active.cancel_requested else "running",
            "cancel_requested": active.cancel_requested,
        }


def cancel_chat_turn(
    services: ServeServices,
    session_id: str,
    *,
    reason: str = "operator_stop",
) -> dict[str, Any]:
    with _ACTIVE_CHAT_TURNS_LOCK:
        active = _ACTIVE_CHAT_TURNS.get(session_id)
    if active is None:
        payload = {
            "message": "Turn stop requested by operator.",
            "reason": reason,
            "session_id": session_id,
            "status": "not_running",
        }
        try:
            SessionStore(services.event_log).append_event(session_id, "error", payload)
        except Exception:
            pass
        return {
            "cancelled": False,
            "status": "not_running",
            "session_id": session_id,
            "reason": reason,
        }
    return active.cancel(reason)


def sse_event(payload: dict[str, Any]) -> bytes:
    encoded = _replace_non_finite(jsonable_encoder(payload))
    return f"data: {json.dumps(encoded, ensure_ascii=True, allow_nan=False)}\n\n".encode("utf-8")


def _replace_non_finite(value: Any) -> Any:
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(key): _replace_non_finite(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_replace_non_finite(item) for item in value]
    return value


def _tool_outcome_payload(outcome: ToolOutcome) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "tool_call_id": getattr(outcome, "call_id", ""),
        "tool_name": getattr(outcome, "tool_name", ""),
        "outcome_type": type(outcome).__name__,
    }
    if isinstance(outcome, ToolExecutionResult):
        payload.update(
            {
                "status": "ok",
                "elapsed_ms": outcome.elapsed_ms,
                "result": outcome.output,
                "was_coerced": outcome.was_coerced,
            }
        )
    elif isinstance(outcome, ToolTimeout):
        payload.update(
            {
                "status": "timeout",
                "elapsed_ms": outcome.elapsed_ms,
                "deadline_s": outcome.deadline_s,
                "retryable": outcome.retryable,
                "error": f"Tool '{outcome.tool_name}' timed out.",
            }
        )
    elif isinstance(outcome, ToolFailure):
        payload.update(
            {
                "status": "error",
                "elapsed_ms": outcome.elapsed_ms,
                "retryable": outcome.retryable,
                "error": outcome.error,
            }
        )
    elif isinstance(outcome, ToolDenied):
        payload.update(
            {
                "status": "denied",
                "reason": outcome.reason,
                "details": outcome.details,
            }
        )
    elif isinstance(outcome, ToolArtifactReference):
        payload.update(
            {
                "status": "artifact",
                "artifact_id": outcome.artifact_id,
                "summary": outcome.summary,
                "size_bytes": outcome.size_bytes,
            }
        )
    else:
        payload["status"] = "unknown"
    return payload


def _policy_decision_payload(
    *,
    subject: str,
    outcome: str,
    reason: str,
    source: str,
    tool_name: str | None = None,
    request_id: str | None = None,
    permission_mode: str | None = None,
    approval_mode: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "subject": subject,
        "outcome": outcome,
        "reason": reason,
        "source": source,
        "policy_path": "execution_mode -> approval_policy -> runtime_callbacks",
    }
    if tool_name:
        payload["tool_name"] = tool_name
    if request_id:
        payload["request_id"] = request_id
    if permission_mode:
        payload["permission_mode"] = permission_mode
    if approval_mode:
        payload["approval_mode"] = approval_mode
    return payload


def _transport_diagnostic_payload(result: Any, *, requested_provider: str) -> dict[str, Any] | None:
    degraded = bool(getattr(result, "degraded", False))
    failures = list(getattr(result, "provider_failures", []) or [])
    responding_provider = str(getattr(result, "responding_provider", "") or requested_provider)
    if not degraded and not failures and responding_provider == requested_provider:
        return None
    return {
        "status": "degraded" if degraded else "observed",
        "kind": "provider_fallback"
        if responding_provider != requested_provider
        else "provider_warning",
        "provider_requested": requested_provider,
        "provider_actual": responding_provider,
        "reason": str(getattr(result, "degradation_reason", "") or ""),
        "failure_count": len(failures),
        "provider_failures": failures,
    }


class QueueCallbacks:
    """Bridge AgentHarness callback events to SSE and session_events rows."""

    def __init__(
        self,
        *,
        loop: asyncio.AbstractEventLoop,
        queue: asyncio.Queue[dict[str, Any]],
        session_store: SessionStore,
        session_id: str,
        services: ServeServices,
        turn_id: str,
        provider: str,
        model_name: str,
        person_id: str,
        agent_id: str,
        turn_request: dict[str, Any],
        approved_request: dict[str, Any] | None = None,
    ) -> None:
        self._loop = loop
        self._queue = queue
        self._session_store = session_store
        self._session_id = session_id
        self._turn_id = turn_id
        self._provider = provider
        self._model_name = model_name
        self._observations = services.observation_store
        self._approval_policy = services.approval_policy
        self._person_id = person_id
        self._agent_id = agent_id
        self._turn_request = dict(turn_request)
        self._approved_request = approved_request
        self.pending_approval: dict[str, Any] | None = None
        self.tools_used: list[str] = []
        self._pending_tool_call_ids: dict[str, deque[str]] = defaultdict(deque)
        self._thinking_parts: list[str] = []
        self._reflection_parts: list[str] = []
        self._stream_open = True
        self._cancel_requested = False
        self._first_provider_output_seen = False

    def _emit_observation(
        self,
        *,
        event_type: str,
        status: str = "ok",
        payload: dict[str, Any] | None = None,
        metrics: dict[str, Any] | None = None,
        provider: str | None = None,
        model_name: str | None = None,
    ) -> None:
        try:
            self._observations.emit_event(
                surface="serve_chat",
                event_type=event_type,
                status=status,
                session_id=self._session_id,
                turn_id=self._turn_id,
                provider=provider or self._provider,
                model=model_name or self._model_name,
                agent_id=self._agent_id,
                payload=payload,
                metrics=metrics,
            )
        except Exception:
            return

    def _emit(self, event_type: str, payload: dict[str, Any]) -> None:
        payload = dict(payload)
        if self._turn_id and "turn_id" not in payload:
            payload["turn_id"] = self._turn_id
        envelope = {"type": event_type, "payload": payload}
        if self._stream_open:
            try:
                self._loop.call_soon_threadsafe(self._queue.put_nowait, envelope)
            except RuntimeError:
                self._stream_open = False
        try:
            self._session_store.append_event(self._session_id, event_type, payload)
        except Exception:
            return
        if event_type == "tool_call":
            self._emit_observation(event_type="tool.called", payload=payload)
        elif event_type == "tool_result":
            result_payload = payload.get("result") if isinstance(payload, dict) else {}
            status = (
                "error" if isinstance(result_payload, dict) and "error" in result_payload else "ok"
            )
            self._emit_observation(
                event_type="tool.failed" if status == "error" else "tool.completed",
                status=status,
                payload=payload,
            )
        elif event_type == "tool_outcome":
            outcome_status = str(payload.get("status") or "ok")
            self._emit_observation(
                event_type="tool.outcome",
                status="error" if outcome_status in {"error", "timeout"} else "ok",
                payload=payload,
            )
        elif event_type == "approval_required":
            self._emit_observation(
                event_type="approval.required", status="waiting", payload=payload
            )
        elif event_type == "approval_applied":
            self._emit_observation(event_type="approval.applied", payload=payload)
        elif event_type == "retrieval":
            self._emit_observation(event_type="retrieval.completed", payload=payload)
        elif event_type == "usage":
            self._emit_observation(
                event_type="turn.usage",
                payload=payload,
                metrics={
                    "input_tokens": payload.get("input_tokens", 0),
                    "output_tokens": payload.get("output_tokens", 0),
                    "cache_read_tokens": payload.get("cache_read_tokens", 0),
                    "cache_creation_tokens": payload.get("cache_creation_tokens", 0),
                    "cost_usd": payload.get("cost_usd") or payload.get("estimated_cost_usd") or 0.0,
                },
                provider=str(payload.get("provider") or self._provider),
                model_name=str(payload.get("model") or self._model_name),
            )
        elif event_type == "antahkarana":
            self._emit_observation(event_type="cognition.completed", payload=payload)
        elif event_type == "session_state":
            self._emit_observation(
                event_type="session.state",
                payload=payload,
                provider=str(payload.get("provider") or self._provider),
                model_name=str(payload.get("model") or self._model_name),
            )
        elif event_type == "transport_diagnostic":
            self._emit_observation(
                event_type="turn.transport_diagnostic",
                status=str(payload.get("status") or "ok"),
                payload=payload,
            )
        elif event_type == "loop_warning":
            self._emit_observation(
                event_type="turn.loop_warning",
                status=str(payload.get("status") or "warning"),
                payload=payload,
            )
        elif event_type == "policy_decision":
            self._emit_observation(
                event_type="policy.decision",
                status=str(payload.get("outcome") or "observed"),
                payload=payload,
            )
        elif event_type == "hook_event":
            self._emit_observation(
                event_type="tool.hook",
                status=str(payload.get("status") or "ok"),
                payload=payload,
            )
        elif event_type == "sandbox_notice":
            self._emit_observation(
                event_type="sandbox.notice",
                status=str(payload.get("isolation") or "observed"),
                payload=payload,
            )
        elif event_type == "subagent_event":
            self._emit_observation(
                event_type="subagent.lifecycle",
                status=str(payload.get("status") or "observed"),
                payload=payload,
            )

    def on_turn_start(self, session_id: str, turn_number: int) -> None:
        self._emit(
            "turn_start",
            {
                "session_id": session_id,
                "turn_number": turn_number,
                "turn_id": self._turn_id,
            },
        )

    def on_session_state(self, payload: dict[str, Any]) -> None:
        self._emit("session_state", payload)

    def on_session_checkpoint(self, payload: dict[str, Any]) -> None:
        self._emit("session_checkpoint", payload)

    def on_turn_start_tools(self, tool_count: int) -> None:
        self._emit("turn_start_tools", {"tool_count": tool_count})

    def on_pre_tool_use(self, name: str, arguments: dict[str, Any]) -> PreToolResult:
        self._emit(
            "hook_event",
            {
                "phase": "pre_tool_use",
                "hook_name": "callbacks.on_pre_tool_use",
                "tool_name": name,
                "status": "observed",
                "arguments_preview": sorted(arguments.keys()),
            },
        )
        return PreToolResult()

    def on_post_tool_use(
        self, name: str, arguments: dict[str, Any], result: dict[str, Any]
    ) -> dict[str, Any]:
        self._emit(
            "hook_event",
            {
                "phase": "post_tool_use",
                "hook_name": "callbacks.on_post_tool_use",
                "tool_name": name,
                "status": "observed",
                "has_error": "error" in result,
                "arguments_preview": sorted(arguments.keys()),
            },
        )
        if name in {"spawn_subagent", "check_subagent", "cancel_subagent"}:
            subject = result.get("subagent") if isinstance(result.get("subagent"), dict) else result
            if isinstance(subject, dict) and subject.get("agent_id"):
                self._emit("subagent_event", dict(subject))
        return result

    def on_tool_batch(self, names: list[str], parallel: bool) -> None:
        self._emit(
            "tool_batch",
            {
                "tool_names": list(names),
                "parallel": bool(parallel),
                "tool_count": len(names),
            },
        )

    def on_context_warning(self, warning: Any) -> None:
        self._emit(
            "context_warning",
            {
                "level": str(getattr(warning, "level", "warning")),
                "message": str(getattr(warning, "message", str(warning))),
                "tokens_used": getattr(warning, "tokens_used", None),
                "budget_tokens": getattr(warning, "budget_tokens", None),
            },
        )

    def on_context_compacted(
        self,
        original_count: int,
        compacted_count: int,
        tokens_saved: int,
        *,
        summary: str | None = None,
        preserved_messages: int | None = None,
        resume_cursor: str | None = None,
    ) -> None:
        payload = {
            "original_count": int(original_count),
            "compacted_count": int(compacted_count),
            "tokens_saved": int(tokens_saved),
            "summary": summary,
            "preserved_messages": preserved_messages,
            "resume_cursor": resume_cursor,
        }
        self._emit("context_compacted", payload)
        continuity = {
            "summary": summary,
            "preserved_messages": preserved_messages,
            "tokens_saved": int(tokens_saved),
        }
        self.on_session_checkpoint(
            {
                "session_id": self._session_id,
                "checkpoint_type": "continuity",
                "status": "compacted",
                "summary_text": summary
                or f"Compacted context and saved ~{int(tokens_saved):,} tokens.",
                "resume_cursor": resume_cursor,
                "continuity": continuity,
            }
        )

    def on_tool_validation_error(self, tool_name: str, errors: list[str], attempt: int) -> None:
        self._emit(
            "tool_validation_error",
            {
                "tool_name": tool_name,
                "errors": list(errors),
                "attempt": int(attempt),
            },
        )

    def on_tool_selected(self, total_tools: int, selected_tools: int, query: str) -> None:
        self._emit(
            "tool_selected",
            {
                "total_tools": int(total_tools),
                "selected_tools": int(selected_tools),
                "query": query,
            },
        )

    def on_step_progress(self, step_id: str, description: str, status: str, wave: int) -> None:
        self._emit(
            "step_progress",
            {
                "step_id": step_id,
                "description": description,
                "status": status,
                "wave": int(wave),
            },
        )

    def on_loop_warning(self, payload: dict[str, Any]) -> None:
        self._emit("loop_warning", payload)

    def close_stream(self) -> None:
        self._stream_open = False

    @property
    def cancel_requested(self) -> bool:
        return self._cancel_requested

    def cancel_stream(self, reason: str = "operator_stop") -> None:
        if self._cancel_requested:
            return
        self._cancel_requested = True
        payload = {
            "message": "Turn stopped by operator.",
            "reason": reason,
            "session_id": self._session_id,
            "turn_id": self._turn_id,
        }
        self._emit("error", payload)
        self._emit_observation(
            event_type="turn.cancelled",
            status="cancelled",
            payload=payload,
        )
        self.close_stream()
        try:
            self._loop.call_soon_threadsafe(
                self._queue.put_nowait,
                {"type": _WORKER_DONE_EVENT, "payload": {"cancelled": True}},
            )
        except RuntimeError:
            return

    def trace_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        thinking_text = "\n\n".join(part for part in self._thinking_parts if part.strip()).strip()
        reflection_text = "\n\n".join(
            part for part in self._reflection_parts if part.strip()
        ).strip()
        if thinking_text:
            payload["thinking_text"] = thinking_text
            payload["thinking_char_count"] = len(thinking_text)
        if reflection_text:
            payload["reflection_text"] = reflection_text
            payload["reflection_char_count"] = len(reflection_text)
        return payload

    def on_thinking(self, text: str) -> None:
        trace_text = str(text or "")
        if trace_text.strip():
            self._thinking_parts.append(trace_text)
        self._emit("thinking", {"text": trace_text})

    def on_tool_call(self, name: str, arguments: dict[str, Any]) -> None:
        if not self._first_provider_output_seen:
            self._first_provider_output_seen = True
            self.on_step_progress(
                "provider_wait",
                "Provider returned a tool call.",
                "completed",
                0,
            )
        if name not in self.tools_used:
            self.tools_used.append(name)
        call_id = str(arguments.get("_tool_call_id") or arguments.get("id") or "").strip()
        if not call_id:
            call_id = f"{name}:{uuid4().hex[:12]}"
        self._pending_tool_call_ids[name].append(call_id)
        self._emit("tool_call", {"name": name, "arguments": arguments, "tool_call_id": call_id})

    def on_tool_result(self, name: str, result: dict[str, Any]) -> None:
        call_id = str(result.get("tool_call_id") or "").strip()
        if not call_id:
            pending = self._pending_tool_call_ids.get(name)
            if pending:
                call_id = pending.popleft()
        if not call_id:
            call_id = f"{name}:{uuid4().hex[:12]}"
        self._emit("tool_result", {"name": name, "result": result, "tool_call_id": call_id})

    def on_tool_outcome(self, outcome: ToolOutcome) -> None:
        self._emit("tool_outcome", _tool_outcome_payload(outcome))

    def on_reflection(self, result: Any) -> None:
        reflection_text = str(getattr(result, "reflection", "") or "")
        if reflection_text.strip():
            self._reflection_parts.append(reflection_text)
        self._emit("reflection", {"text": reflection_text})

    def on_stream_chunk(self, text: str) -> None:
        if not self._first_provider_output_seen:
            self._first_provider_output_seen = True
            self.on_step_progress(
                "provider_wait",
                "Provider started streaming output.",
                "completed",
                0,
            )
        self._emit("token", {"text": text})

    def on_response(self, text: str) -> None:
        self._emit("response", {"text": text})

    def on_turn_end(self, session_id: str) -> None:
        self._emit("turn_end", {"session_id": session_id})

    def on_usage(self, input_tokens: int, output_tokens: int, **metadata: Any) -> None:
        cache_read = int(
            metadata.get("cache_read_tokens") or metadata.get("cache_read_input_tokens") or 0
        )
        cache_creation = int(
            metadata.get("cache_creation_tokens")
            or metadata.get("cache_creation_input_tokens")
            or 0
        )
        cost = metadata.get("cost_usd")
        estimated_cost = metadata.get("estimated_cost_usd", cost)
        payload = {
            "input_tokens": int(input_tokens or 0),
            "output_tokens": int(output_tokens or 0),
            "cache_read_tokens": cache_read,
            "cache_creation_tokens": cache_creation,
            "cache_read_input_tokens": cache_read,
            "cache_creation_input_tokens": cache_creation,
            "total_tokens": int(input_tokens or 0) + int(output_tokens or 0),
            "cost_usd": cost,
            "estimated_cost_usd": estimated_cost,
            "usage_available": bool(metadata.get("usage_available", True)),
            "provider": str(metadata.get("provider") or self._provider),
            "model": str(metadata.get("model") or self._model_name),
            "session_id": self._session_id,
            "turn_id": self._turn_id,
        }
        self._emit("usage", payload)

    def emit_antahkarana(self, summary: dict[str, Any]) -> None:
        self._emit("antahkarana", summary)

    def emit_retrieval(self, payload: dict[str, Any]) -> None:
        self._emit("retrieval", payload)

    def emit_policy_decision(self, payload: dict[str, Any]) -> None:
        self._emit("policy_decision", payload)

    def emit_sandbox_notice(self, payload: dict[str, Any]) -> None:
        self._emit("sandbox_notice", payload)

    def emit_transport_diagnostic(self, payload: dict[str, Any]) -> None:
        self._emit("transport_diagnostic", payload)

    def _approval_matches(self, tool_name: str, arguments: dict[str, Any]) -> bool:
        if not self._approved_request:
            return False
        payload = self._approved_request.get("payload", {}) or {}
        if str(self._approved_request.get("status") or "") != "approved":
            return False
        if str(self._approved_request.get("tool_name") or "") != tool_name:
            return False
        expected_args = payload.get("tool_arguments")
        if isinstance(expected_args, dict):
            return json.dumps(expected_args, sort_keys=True) == json.dumps(
                arguments, sort_keys=True
            )
        return True

    def on_write_confirm(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        diff: str | None = None,
    ) -> bool:
        if self._approval_matches(tool_name, arguments):
            self.emit_policy_decision(
                _policy_decision_payload(
                    subject="tool_execution",
                    outcome="approved",
                    reason="Previously approved request matched this write-capable tool call.",
                    source="serve_chat_approval_resume",
                    tool_name=tool_name,
                    request_id=str(self._approved_request.get("request_id") or ""),
                )
            )
            self._emit(
                "approval_applied",
                {
                    "request_id": self._approved_request.get("request_id"),
                    "tool_name": tool_name,
                },
            )
            return True
        if self.pending_approval is not None:
            return False
        pattern = f"sb.serve.chat:{tool_name}"
        request_payload = {
            "display": f"{tool_name} via web chat",
            "reason": "Web chat turn requested a write-capable tool.",
            "pattern": pattern,
            "tool_arguments": arguments,
            "tool_diff": diff,
            "chat_turn": self._turn_request,
        }
        request_id = self._approval_policy.create_approval_request(
            session_id=self._session_id,
            agent_id=self._agent_id,
            person_id=self._person_id,
            tool_name=tool_name,
            payload=request_payload,
        )
        approval_payload = {
            "request_id": request_id,
            "tool_name": tool_name,
            "arguments": arguments,
            "diff": diff,
            "reason": request_payload["reason"],
        }
        self.pending_approval = approval_payload
        self.emit_policy_decision(
            _policy_decision_payload(
                subject="tool_execution",
                outcome="approval_required",
                reason=request_payload["reason"],
                source="serve_chat_callbacks",
                tool_name=tool_name,
                request_id=request_id,
            )
        )
        self._emit("approval_required", approval_payload)
        return False


def build_antahkarana_context(
    settings,
    *,
    user_input: str,
    session_id: str,
    provider: Any | None,
    decision_store: Any | None = None,
    event_log: Any | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    try:
        return build_chat_antahkarana_context(
            settings,
            user_input=user_input,
            session_id=session_id,
            provider=provider,
            decision_store=decision_store,
            event_log=event_log,
            callsite="serve.chat.antahkarana",
        )
    except Exception:
        return None, None


def _latest_session_state_payload(
    session_store: SessionStore,
    session_id: str | None,
) -> dict[str, Any]:
    if not session_id or not session_store.exists(session_id):
        return {}
    for event in reversed(session_store.list_events(session_id, limit=200)):
        if event.type == "session_state" and isinstance(event.payload, dict):
            return dict(event.payload)
    return {}


def _coerce_string_list(value: Any) -> list[str] | None:
    if not isinstance(value, list):
        return None
    cleaned = [str(item).strip() for item in value if str(item).strip()]
    return list(dict.fromkeys(cleaned))


def _effective_runtime_payload(
    *,
    session_store: SessionStore,
    req: ChatSendRequest,
    settings: Any,
) -> dict[str, Any]:
    persisted = _latest_session_state_payload(session_store, req.session_id)
    conversation_mode = (
        req.conversation_mode or persisted.get("conversation_mode") or ConversationMode.ASK.value
    )
    apply_plan_id = req.apply_plan_id or persisted.get("apply_plan_id")
    permission_mode = req.permission_mode or persisted.get("permission_mode")
    approval_mode = req.approval_mode or persisted.get("approval_mode")
    if (req.conversation_mode == ConversationMode.EXECUTE.value or req.apply_plan_id) and not (
        req.permission_mode or req.approval_mode
    ):
        permission_mode = None
        approval_mode = None
    return {
        "agent_profile": str(
            req.agent_profile or persisted.get("agent_profile") or settings.agents.default_profile
        ),
        "project_id": str(req.project_id or persisted.get("project_id") or "").strip() or None,
        "web_mode": str(req.web_mode or persisted.get("web_mode") or "auto"),
        "top_k": req.top_k if req.top_k is not None else persisted.get("top_k"),
        "conversation_mode": conversation_mode,
        "apply_plan_id": apply_plan_id,
        "permission_mode": permission_mode,
        "approval_mode": approval_mode,
        "think_level": req.think_level or persisted.get("think_level"),
        "antahkarana_enabled": (
            req.antahkarana_enabled
            if isinstance(req.antahkarana_enabled, bool)
            else bool(persisted.get("antahkarana_enabled", True))
        ),
        "skills_enabled": (
            req.skills_enabled
            if isinstance(req.skills_enabled, bool)
            else bool(persisted.get("skills_enabled", True))
        ),
        "skills_debug": (
            req.skills_debug
            if isinstance(req.skills_debug, bool)
            else bool(persisted.get("skills_debug", False))
        ),
        "tool_sets": _coerce_string_list(req.tool_sets)
        or _coerce_string_list(persisted.get("tool_sets"))
        or None,
    }


def _session_state_payload(
    *,
    session_id: str,
    provider: str,
    model_name: str,
    state: ChatSessionState,
    harness: Any,
) -> dict[str, Any]:
    return {
        "status": "turn_started",
        "session_id": session_id,
        "provider": provider,
        "model": model_name,
        "web_mode": state.web_mode,
        "top_k": int(state.top_k),
        "agent_profile": state.agent_profile,
        "project_id": getattr(state, "project_id", None),
        "conversation_mode": getattr(state, "conversation_mode", ConversationMode.ASK.value),
        "apply_plan_id": getattr(state, "pending_apply_plan_id", None),
        "permission_mode": state.permission_mode.value,
        "approval_mode": approval_mode_for_permission(state.permission_mode).value,
        "think_level": _thinking_level(harness),
        "antahkarana_enabled": bool(state.antahkarana_enabled),
        "tool_sets": list(state.enabled_tool_sets or ()),
        "skills_enabled": bool(state.skills_enabled),
        "skills_debug": bool(state.skills_debug),
        "instruction_sources": list(state.instruction_sources or ()),
        "policy_path": "request -> resolve_execution_mode -> approval_policy -> callbacks",
        "sandbox_mode": "local_in_process",
        "sandbox_isolation": "best_effort",
    }


def _completed_session_state_payload(
    session_state_payload: dict[str, Any],
) -> dict[str, Any]:
    return {**session_state_payload, "status": "turn_completed", "apply_plan_id": None}


def _build_skill_context(
    *,
    settings: Any,
    user_input: str,
    skills_enabled: bool,
) -> tuple[str | None, dict[str, Any] | None]:
    if not (skills_enabled and getattr(settings.skills, "enabled", False)):
        return None, None
    registry = SkillRegistry()
    router = SkillRouter(
        score_threshold=settings.skills.score_threshold,
        max_selected=settings.skills.max_selected,
    )
    try:
        roots = resolve_skill_roots(
            list(settings.skills.roots),
            include_codex_home=settings.skills.include_codex_home,
        )
        manifests = registry.refresh(roots)
    except Exception:
        manifests = []
    if not manifests:
        return None, None

    decisions = router.route(user_input, manifests)
    selected_names = [decision.skill_name for decision in decisions if decision.selected]
    explain = {
        "decisions": [decision.model_dump() for decision in decisions],
        "selected": selected_names,
    }
    if not selected_names:
        return None, explain

    try:
        loaded = load_selected(manifests, selected_names)
    except Exception:
        return None, explain

    return format_skill_context(loaded), explain


def _project_workspace_for_request(
    *,
    settings: Any,
    project_id: str | None,
    actor_id: str = "local_ui",
    query: str = "",
    retriever: Any | None = None,
) -> tuple[str, dict[str, Any] | None]:
    if not project_id:
        return "", None
    store = ProjectStore(settings.paths.db_path)
    try:
        decision = project_access_decision(store, project_id, actor_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}") from exc
    if not decision.allowed:
        raise HTTPException(status_code=403, detail=decision.reason or "Project access denied.")
    try:
        compiled = compile_project_workspace_context(
            settings,
            project_id,
            query=query,
            retriever=retriever,
        )
    except KeyError as exc:  # pragma: no cover - checked above
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}") from exc
    return compiled.text, compiled.payload


def _link_project_session_if_needed(
    *,
    settings: Any,
    project_id: str | None,
    actor_id: str = "local_ui",
    session_id: str,
    title: str,
    role: str = "chat",
) -> None:
    if not project_id:
        return
    store = ProjectStore(settings.paths.db_path)
    try:
        decision = project_access_decision(store, project_id, actor_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}") from exc
    if not decision.allowed:
        raise HTTPException(status_code=403, detail=decision.reason or "Project access denied.")
    if store.get_project(project_id) is None:
        raise HTTPException(status_code=404, detail=f"Project not found: {project_id}")
    store.link_session(
        project_id,
        session_id,
        title=title,
        role=role,
        metadata={"linked_via": "serve_chat"},
    )


def _governance_gate_for(
    settings: Any, *, provider: str, model: str, tools: Any, actor_id: str = "local_owner"
) -> "Any | None":
    """The live GovernanceGate bound to the request's principal, or None if disabled.

    Shares one process-cached base gate (Antahkarana stack, kill switch, charter)
    and binds it to the turn's principal so identity scopes (#18) and the retrieval
    sensitivity ceiling (#5) reflect that user's role."""
    from brain.agent.governance import get_shared_gate

    base = get_shared_gate(
        settings, agent_name="chat_agent", provider=provider, model=model, tools=tools
    )
    if base is None:
        return None
    roles = dict(getattr(settings.policies, "principal_roles", {}) or {})
    role = roles.get(actor_id, getattr(settings.policies, "default_principal_role", "owner"))
    return base.for_principal(actor_id, role)


def build_chat_harness(
    services: ServeServices,
    req: ChatSendRequest,
    *,
    stream: bool,
    actor_id: str = "local_ui",
) -> tuple[AgentHarness, SessionStore, str, str, int]:
    settings = services.settings
    session_store = SessionStore(services.event_log)
    effective = _effective_runtime_payload(
        session_store=session_store,
        req=req,
        settings=settings,
    )
    profile_name = str(effective["agent_profile"])
    profile = settings.agents.profiles.get(profile_name)
    if profile is None:
        raise HTTPException(status_code=400, detail=f"Unknown agent profile: {profile_name}")

    model_name = resolve_model(req.provider, req.model)
    try:
        resolved_chat_mode = resolve_chat_mode(
            conversation_mode=effective["conversation_mode"],
            apply_plan_id=effective["apply_plan_id"],
            requested_permission_mode=effective["permission_mode"],
            requested_approval_mode=effective["approval_mode"],
            default_permission_mode=settings.policies.permission_mode,
        )
        permission_mode = resolved_chat_mode.permission_mode
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid chat mode: {exc}") from exc

    try:
        tools = AgentToolRegistry(
            settings=settings,
            retriever=retriever(settings),
            event_log=services.event_log,
            vector_store=vector_store(settings),
            file_hash_store=file_hash_store(settings),
            web_search_client=ADKSearchClient(
                model=os.environ.get("SB_GEMINI_SEARCH_MODEL", "gemini-2.0-flash"),
                state_dir=settings.paths.state_dir,
            ),
            permission_mode=permission_mode,
            enabled_tool_sets=effective["tool_sets"] or profile.tool_sets,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    project_workspace_text, _project_workspace_payload = _project_workspace_for_request(
        settings=settings,
        project_id=effective.get("project_id"),
        actor_id=actor_id,
        query=req.message,
        retriever=tools.retriever,
    )
    prompt_builder = PromptBuilder(
        settings=settings,
        tools_registry=tools,
        db_path=settings.paths.db_path,
        working_dir=Path.cwd(),
        project_workspace=project_workspace_text,
        project_id=str(effective.get("project_id") or ""),
    )
    system_prompt = prompt_builder.build(
        profile_name=profile_name,
        web_mode=str(effective["web_mode"]),
        permission_mode=permission_mode,
    )
    harness = AgentHarness(
        provider=make_provider(provider_name=req.provider, model=model_name),
        tools=tools,
        event_log=services.event_log,
        memory_retriever=None,
        memory_extractor=None,
        autonomous_research_learner=None,
        max_steps=profile.max_steps,
        timeout_s=profile.timeout_s,
        think_level=(
            effective["think_level"] or profile.think_level or settings.reasoning.think_level
        ),
        system_prompt=system_prompt,
        stream=stream,
        redact_logs=settings.policies.redact_logs,
        governance=_governance_gate_for(
            settings, provider=req.provider, model=model_name, tools=tools, actor_id=actor_id
        ),
    )
    top_k = int(effective["top_k"] if effective["top_k"] is not None else profile.top_k)
    return harness, session_store, model_name, profile_name, max(1, top_k)


def _thinking_level(harness: Any) -> str:
    config = getattr(harness, "_thinking", None)
    config = getattr(config, "config", None)
    level = getattr(config, "level", None)
    return str(getattr(level, "value", "off"))


class _WebCommandConsole(Console):
    """Rich console that records output and never blocks on stdin prompts."""

    def __init__(self) -> None:
        super().__init__(record=True, force_terminal=False, color_system=None, width=100)

    def input(
        self,
        prompt: str = "",
        *,
        markup: bool = True,
        emoji: bool = True,
        password: bool = False,
        stream=None,
    ) -> str:  # type: ignore[override]
        _ = password
        if prompt:
            self.print(prompt, markup=markup, emoji=emoji)
        return ""


def _is_slash_command(text: str) -> bool:
    stripped = text.strip()
    return stripped.startswith("/") and stripped != "/"


def _normalize_command_name(name: str) -> str:
    stripped = name.strip()
    if not stripped:
        return "/command"
    return stripped if stripped.startswith("/") else f"/{stripped}"


def _apply_session_state_payload(
    *,
    state: ChatSessionState,
    harness: Any,
    payload: dict[str, Any],
) -> None:
    session_id = payload.get("session_id")
    if isinstance(session_id, str) and session_id:
        state.session_id = session_id
    provider = payload.get("provider")
    if isinstance(provider, str):
        state.provider_name = provider
    model = payload.get("model")
    if isinstance(model, str):
        state.model = model
    web_mode = payload.get("web_mode")
    if isinstance(web_mode, str) and web_mode in {"on", "off", "auto"}:
        state.web_mode = web_mode
    top_k = payload.get("top_k")
    try:
        if top_k is not None:
            state.top_k = max(1, int(top_k))
    except (TypeError, ValueError):
        pass
    agent_profile = payload.get("agent_profile")
    if isinstance(agent_profile, str) and agent_profile:
        state.agent_profile = agent_profile
    project_id = payload.get("project_id")
    if isinstance(project_id, str):
        state.project_id = project_id or None
    conversation_mode = payload.get("conversation_mode")
    if isinstance(conversation_mode, str) and conversation_mode:
        try:
            state.conversation_mode = ConversationMode(conversation_mode).value
        except ValueError:
            pass
    apply_plan_id = payload.get("apply_plan_id")
    if isinstance(apply_plan_id, str):
        state.pending_apply_plan_id = apply_plan_id or None
    permission_mode = payload.get("permission_mode")
    if isinstance(permission_mode, str) and permission_mode:
        try:
            parsed = parse_mode_token(permission_mode)
        except ValueError:
            parsed = None
        if parsed is not None:
            state.permission_mode = parsed
            tools = getattr(harness, "tools", None)
            if tools is not None and hasattr(tools, "set_permission_mode"):
                tools.set_permission_mode(parsed)
    think_level = payload.get("think_level")
    if isinstance(think_level, str) and think_level in {"off", "low", "medium", "high"}:
        thinking = getattr(harness, "_thinking", None)
        config = getattr(thinking, "config", None)
        if config is not None and hasattr(config, "level"):
            config.level = ThinkLevel.from_string(think_level)
    antahkarana_enabled = payload.get("antahkarana_enabled")
    if isinstance(antahkarana_enabled, bool):
        state.antahkarana_enabled = antahkarana_enabled
    tool_sets = payload.get("tool_sets")
    if isinstance(tool_sets, list):
        state.enabled_tool_sets = tuple(str(item) for item in tool_sets if str(item).strip())
    skills_enabled = payload.get("skills_enabled")
    if isinstance(skills_enabled, bool):
        state.skills_enabled = skills_enabled
    skills_debug = payload.get("skills_debug")
    if isinstance(skills_debug, bool):
        state.skills_debug = skills_debug
    instruction_sources = payload.get("instruction_sources")
    if isinstance(instruction_sources, list):
        state.instruction_sources = tuple(
            str(item) for item in instruction_sources if str(item).strip()
        )


def _restore_command_state_from_events(
    *,
    session_store: SessionStore,
    state: ChatSessionState,
    harness: Any,
) -> None:
    events = session_store.list_events(state.session_id, limit=200)
    session_state_restored = False
    for event in reversed(events):
        payload = event.payload if isinstance(event.payload, dict) else {}
        if event.type == "session_state" and not session_state_restored:
            _apply_session_state_payload(state=state, harness=harness, payload=payload)
            session_state_restored = True
        elif event.type == "completed":
            if state.last_context_pack is None and isinstance(payload.get("context_pack"), dict):
                state.last_context_pack = payload.get("context_pack")
            if state.last_local_citations is None and isinstance(
                payload.get("local_citations"), list
            ):
                state.last_local_citations = [
                    str(item) for item in payload.get("local_citations", [])
                ]
            if state.last_web_citations is None and isinstance(payload.get("web_citations"), list):
                state.last_web_citations = [
                    item for item in payload.get("web_citations", []) if isinstance(item, dict)
                ]
            if state.last_skill_explain is None and isinstance(payload.get("skill_explain"), dict):
                state.last_skill_explain = payload.get("skill_explain")
        elif event.type == "retrieval":
            if state.last_context_pack is None and isinstance(payload.get("context_pack"), dict):
                state.last_context_pack = payload.get("context_pack")
            if state.last_local_citations is None and isinstance(
                payload.get("local_citations"), list
            ):
                state.last_local_citations = [
                    str(item) for item in payload.get("local_citations", [])
                ]
            if state.last_web_citations is None and isinstance(payload.get("web_citations"), list):
                state.last_web_citations = [
                    item for item in payload.get("web_citations", []) if isinstance(item, dict)
                ]
        elif event.type == "antahkarana" and state.last_antahkarana is None:
            state.last_antahkarana = payload
        if (
            session_state_restored
            and state.last_context_pack is not None
            and state.last_local_citations is not None
            and state.last_web_citations is not None
            and state.last_antahkarana is not None
        ):
            break


def _command_session_state_payload(
    *,
    state: ChatSessionState,
    session_store: SessionStore,
    harness: Any,
) -> dict[str, Any]:
    session = session_store.load(state.session_id)
    return {
        **_session_state_payload(
            session_id=state.session_id,
            provider=state.provider_name,
            model_name=state.model,
            state=state,
            harness=harness,
        ),
        "status": "command_completed",
        "title": session.metadata.title,
    }


def _prepare_turn_runtime(
    *,
    services: ServeServices,
    payload: ChatSendRequest,
    harness: Any,
    session_store: SessionStore,
    session_id: str,
    model_name: str,
    profile_name: str,
    top_k: int,
    defer_antahkarana: bool = False,
) -> tuple[
    ChatSessionState, dict[str, Any], dict[str, Any] | None, str | None, dict[str, Any] | None
]:
    settings = services.settings
    effective = _effective_runtime_payload(
        session_store=session_store,
        req=payload,
        settings=settings,
    )
    resolved_chat_mode = resolve_chat_mode(
        conversation_mode=effective["conversation_mode"],
        apply_plan_id=effective["apply_plan_id"],
        requested_permission_mode=effective["permission_mode"],
        requested_approval_mode=effective["approval_mode"],
        default_permission_mode=settings.policies.permission_mode,
    )
    apply_plan: dict[str, Any] | None = None
    if resolved_chat_mode.apply_plan_id:
        apply_plan = latest_plan_artifact(
            session_store=session_store,
            session_id=session_id,
            plan_id=resolved_chat_mode.apply_plan_id,
        )
        if apply_plan is None:
            raise HTTPException(
                status_code=404,
                detail=f"Plan not found: {resolved_chat_mode.apply_plan_id}",
            )
    history = session_store.load(session_id).to_history()[-40:]
    state = ChatSessionState(
        session_id=session_id,
        web_mode=str(effective["web_mode"]),
        top_k=top_k,
        show_citations=True,
        save_transcript=False,
        history=history,
        provider_name=payload.provider,
        model=model_name,
        permission_mode=resolved_chat_mode.permission_mode,
        conversation_mode=resolved_chat_mode.conversation_mode.value,
        pending_apply_plan_id=resolved_chat_mode.apply_plan_id,
        last_plan_artifact=apply_plan,
        agent_profile=profile_name,
        project_id=effective.get("project_id"),
        enabled_tool_sets=tuple(
            getattr(getattr(harness, "tools", None), "enabled_tool_sets", ()) or ()
        ),
        antahkarana_enabled=bool(effective["antahkarana_enabled"]),
        skills_enabled=bool(effective["skills_enabled"]),
        skills_debug=bool(effective["skills_debug"]),
    )
    antahkarana_summary: dict[str, Any] | None = None
    antahkarana_context: str | None = None
    if state.antahkarana_enabled and not defer_antahkarana:
        antahkarana_summary, antahkarana_context = build_antahkarana_context(
            settings,
            user_input=payload.message,
            session_id=session_id,
            provider=getattr(harness, "provider", None),
            decision_store=getattr(harness, "decision_store", None),
            event_log=services.event_log,
        )
        if antahkarana_summary is not None:
            state.last_antahkarana = antahkarana_summary
            session_store.append_event(session_id, "antahkarana", antahkarana_summary)

    skill_context, skill_explain = _build_skill_context(
        settings=settings,
        user_input=payload.message,
        skills_enabled=state.skills_enabled,
    )
    state.last_skill_explain = skill_explain
    plan_grounding_context = (
        build_plan_grounding_context(goal=payload.message, cwd=Path.cwd())
        if resolved_chat_mode.conversation_mode == ConversationMode.PLAN
        else None
    )
    combined_context = (
        "\n\n".join(
            part
            for part in (
                mode_instruction_context(
                    conversation_mode=resolved_chat_mode.conversation_mode,
                    apply_plan=apply_plan,
                ),
                plan_grounding_context,
                antahkarana_context,
                skill_context,
            )
            if part
        )
        or None
    )
    return (
        state,
        _session_state_payload(
            session_id=session_id,
            provider=payload.provider,
            model_name=model_name,
            state=state,
            harness=harness,
        ),
        antahkarana_summary,
        combined_context,
        skill_explain,
    )


def _render_recorded_console(console: Console) -> str:
    text = console.export_text(clear=False).strip()
    return text


def _run_slash_command(
    *,
    services: ServeServices,
    payload: ChatSendRequest,
    harness: Any,
    session_store: SessionStore,
    session_id: str,
    model_name: str,
    profile_name: str,
    top_k: int,
    turn_id: str,
    approved_request: dict[str, Any] | None = None,
) -> dict[str, Any]:
    settings = services.settings
    effective = _effective_runtime_payload(
        session_store=session_store,
        req=payload,
        settings=settings,
    )
    resolved_chat_mode = resolve_chat_mode(
        conversation_mode=effective["conversation_mode"],
        apply_plan_id=effective["apply_plan_id"],
        requested_permission_mode=effective["permission_mode"],
        requested_approval_mode=effective["approval_mode"],
        default_permission_mode=settings.policies.permission_mode,
    )
    permission_mode = resolved_chat_mode.permission_mode
    loaded = session_store.load(session_id)
    active_model = getattr(getattr(harness, "tools", None), "active_model", None) or model_name
    model_budget = (
        get_effective_budget(active_model, settings.models.context_windows)
        if active_model
        else None
    )
    compactor = ContextCompactor(
        config=CompactionConfig(
            max_tokens=settings.context.max_tokens,
            preserve_recent=settings.context.preserve_recent,
            summarize_batch_size=settings.context.summarize_batch_size,
        ),
        summarizer=harness.provider if settings.context.auto_compact else None,
        model_context_window=model_budget,
    )
    if hasattr(harness, "_context_windows"):
        harness._context_windows = dict(settings.models.context_windows)
    if settings.context.auto_compact and hasattr(harness, "_compactor"):
        harness._compactor = compactor

    console = _WebCommandConsole()
    state = ChatSessionState(
        session_id=session_id,
        web_mode=str(effective["web_mode"]),
        top_k=top_k,
        show_citations=True,
        save_transcript=False,
        history=loaded.to_history(),
        provider_name=payload.provider,
        model=model_name,
        permission_mode=permission_mode,
        conversation_mode=resolved_chat_mode.conversation_mode.value,
        pending_apply_plan_id=resolved_chat_mode.apply_plan_id,
        agent_profile=profile_name,
        project_id=effective.get("project_id"),
        enabled_tool_sets=tuple(
            getattr(getattr(harness, "tools", None), "enabled_tool_sets", ()) or ()
        ),
        antahkarana_enabled=bool(effective["antahkarana_enabled"]),
        skills_enabled=bool(effective["skills_enabled"]),
        skills_debug=bool(effective["skills_debug"]),
    )
    _restore_command_state_from_events(session_store=session_store, state=state, harness=harness)
    _apply_session_state_payload(
        state=state,
        harness=harness,
        payload={
            "session_id": session_id,
            "provider": payload.provider,
            "model": model_name,
            "web_mode": effective["web_mode"],
            "top_k": top_k,
            "agent_profile": profile_name,
            "project_id": effective["project_id"],
            "conversation_mode": resolved_chat_mode.conversation_mode.value,
            "apply_plan_id": resolved_chat_mode.apply_plan_id,
            "permission_mode": permission_mode.value,
            "approval_mode": resolved_chat_mode.approval_mode.value,
            "think_level": effective["think_level"],
            "antahkarana_enabled": effective["antahkarana_enabled"],
            "skills_enabled": effective["skills_enabled"],
            "skills_debug": effective["skills_debug"],
            "tool_sets": list(effective["tool_sets"] or ()),
        },
    )
    turn_request = {
        "message": payload.message,
        "session_id": state.session_id,
        "turn_id": turn_id,
        "provider": state.provider_name,
        "model": state.model,
        "web_mode": state.web_mode,
        "top_k": int(state.top_k),
        "agent_profile": state.agent_profile,
        "project_id": state.project_id,
        "conversation_mode": state.conversation_mode,
        "apply_plan_id": state.pending_apply_plan_id,
        "permission_mode": state.permission_mode.value,
        "approval_mode": resolved_chat_mode.approval_mode.value,
        "think_level": _thinking_level(harness),
        "antahkarana_enabled": bool(state.antahkarana_enabled),
        "skills_enabled": bool(state.skills_enabled),
        "skills_debug": bool(state.skills_debug),
        "tool_sets": list(state.enabled_tool_sets or ()),
        "slash_command": True,
    }
    pending_command_approval: dict[str, Any] | None = None
    stripped = payload.message.strip()
    tokens = stripped.split()
    cmd_name = tokens[0].lstrip("/").lower() if tokens else ""
    normalized_command_name = _normalize_command_name(cmd_name or "command")
    session_store.append_event(
        state.session_id,
        "turn_start",
        {
            "session_id": state.session_id,
            "turn_id": turn_id,
            "turn_number": 0,
            "slash_command": True,
            "command_name": normalized_command_name,
        },
    )

    def _request_command_approval(command_name: str) -> dict[str, Any] | None:
        nonlocal pending_command_approval
        if pending_command_approval is not None:
            return pending_command_approval
        normalized_name = _normalize_command_name(command_name)
        request_payload = {
            "display": f"{normalized_name} via web chat",
            "reason": "Web chat slash command requested a mutating operation.",
            "pattern": f"sb.serve.chat.command:{normalized_name.lstrip('/')}",
            "chat_turn": {
                **turn_request,
                "command_name": normalized_name,
            },
            "slash_command": True,
            "command_name": normalized_name,
            "slash_input": stripped,
        }
        request_id = services.approval_policy.create_approval_request(
            session_id=state.session_id,
            agent_id="serve_chat",
            person_id="local_ui",
            tool_name=normalized_name,
            payload=request_payload,
        )
        pending_command_approval = {
            "request_id": request_id,
            "tool_name": normalized_name,
            "arguments": {"command": normalized_name, "input": stripped},
            "reason": request_payload["reason"],
            "turn_id": turn_id,
        }
        session_store.append_event(state.session_id, "approval_required", pending_command_approval)
        return pending_command_approval

    cmd_ctx = CommandContext(
        console=console,
        event_log=services.event_log,
        settings=settings,
        tools=harness.tools,
        harness=harness,
        session_store=session_store,
        compactor=compactor,
        auto_compact=settings.context.auto_compact,
        request_command_approval=_request_command_approval,
        approved_command_request=approved_request,
    )
    registry = build_default_registry(cmd_ctx)
    command = registry.get(cmd_name) if cmd_name else None
    exit_requested = False
    error_message: str | None = None
    approval_applied_payload: dict[str, Any] | None = None
    if approved_request is not None and str(approved_request.get("status") or "") == "approved":
        approval_applied_payload = {
            "request_id": approved_request.get("request_id"),
            "tool_name": normalized_command_name,
            "turn_id": turn_id,
        }
        session_store.append_event(state.session_id, "approval_applied", approval_applied_payload)

    if not stripped or not stripped.startswith("/"):
        console.print("[red]Slash commands must start with '/'.[/red]")
        error_message = "Slash commands must start with '/'."
    elif command is None:
        suggestions = difflib.get_close_matches(
            cmd_name, registry.command_names(), n=3, cutoff=0.45
        )
        if suggestions:
            suggestion_text = ", ".join(f"/{name}" for name in suggestions)
            console.print(
                f"[red]Unknown command:[/red] /{cmd_name}. Did you mean: {suggestion_text} ?"
            )
        else:
            console.print(f"[red]Unknown command:[/red] /{cmd_name}. Try /help")
        error_message = f"Unknown command /{cmd_name}."
    else:
        try:
            from brain.chat.commands.base import tokenize_slash

            parsed_tokens = tokenize_slash(stripped, console)
            if parsed_tokens:
                exit_requested = bool(command.handle(parsed_tokens, state, cmd_ctx))
        except Exception as exc:  # pragma: no cover - defensive
            console.print(f"[red]Command failed:[/red] {exc}")
            error_message = str(exc)

    output_text = _render_recorded_console(console)
    if not output_text:
        if exit_requested:
            output_text = "Exit is only available in the terminal REPL."
        elif error_message:
            output_text = error_message
        else:
            output_text = f"/{cmd_name or 'command'} completed."

    final_session_id = state.session_id
    services.event_log.log_chat_message(
        session_id=final_session_id,
        role="user",
        content=stripped,
        metadata={"slash_command": True, "command_name": cmd_name or None},
    )
    session_state_payload = _command_session_state_payload(
        state=state,
        session_store=session_store,
        harness=harness,
    )
    approval_message = output_text
    if pending_command_approval is not None:
        approval_suffix = "Approval required to continue this slash command."
        approval_message = f"{output_text}\n\n{approval_suffix}" if output_text else approval_suffix
    services.event_log.log_chat_message(
        session_id=final_session_id,
        role="assistant",
        content=approval_message if pending_command_approval is not None else output_text,
        metadata={
            "slash_command": True,
            "command_name": cmd_name or None,
            "session_state": session_state_payload,
            "approval_request_id": pending_command_approval.get("request_id")
            if pending_command_approval
            else None,
        },
    )
    session_state_payload = {**session_state_payload, "turn_id": turn_id}
    session_store.append_event(final_session_id, "session_state", session_state_payload)
    trace_id = chat_turn_trace_id(turn_id)
    completed_payload = {
        "session_id": final_session_id,
        "turn_id": turn_id,
        "text": approval_message if pending_command_approval is not None else output_text,
        "local_citations": [],
        "web_citations": [],
        "input_tokens": 0,
        "output_tokens": 0,
        "tools_used": [],
        "slash_command": True,
        "command_name": cmd_name or None,
        "session_state": session_state_payload,
        "approval_request_id": pending_command_approval.get("request_id")
        if pending_command_approval
        else None,
        "approval_reason": pending_command_approval.get("reason")
        if pending_command_approval
        else None,
        "trace_id": trace_id,
    }
    session_store.append_event(final_session_id, "completed", completed_payload)
    record_chat_turn_trace(
        state_dir=services.settings.paths.state_dir,
        session_store=session_store,
        session_id=final_session_id,
        turn_id=turn_id,
        message=stripped,
        provider=state.provider_name,
        model_name=state.model,
        profile_name=state.agent_profile,
        status="completed",
        session_state_payload=session_state_payload,
        completed_payload=completed_payload,
        slash_command=True,
        resumed=approved_request is not None,
    )
    return {
        "session_id": final_session_id,
        "provider": state.provider_name,
        "model": state.model,
        "profile": state.agent_profile,
        "message": approval_message if pending_command_approval is not None else output_text,
        "session_state": session_state_payload,
        "completed": completed_payload,
        "approval": pending_command_approval,
        "approval_applied": approval_applied_payload,
        "slash_command": True,
        "trace_id": trace_id,
    }


def _retrieval_payload(result: Any, session_id: str) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "local_citations": getattr(result, "local_citations", []),
        "web_citations": getattr(result, "web_citations", []),
        "context_pack": getattr(result, "context_pack_json", None),
    }


def _session_event_payload(
    *,
    session_id: str,
    provider: str,
    model_name: str,
    profile_name: str,
    resumed_request_id: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "session_id": session_id,
        "provider": provider,
        "model": model_name,
        "profile": profile_name,
    }
    if resumed_request_id:
        payload["resumed_approval_request_id"] = resumed_request_id
    return payload


def _completed_payload(
    *,
    session_id: str,
    result: Any,
    callbacks: QueueCallbacks,
    antahkarana_summary: dict[str, Any] | None,
    skill_explain: dict[str, Any] | None = None,
    completed_request_id: str | None = None,
    resumed: bool = False,
) -> dict[str, Any]:
    retrieval_payload = _retrieval_payload(result, session_id)
    final_text = getattr(result, "text", "")
    if not resumed and callbacks.pending_approval is not None:
        final_text = "Approval required to continue this turn."
    usage = UsageBreakdown.from_provider_result(
        result,
        provider=callbacks._provider,
        model=callbacks._model_name,
        session_id=session_id,
        turn_id=callbacks._turn_id,
        source="serve_chat_completed",
    )
    quota = QuotaLedger.from_usage(usage, session_id=session_id, turn_id=callbacks._turn_id)
    quota_payload = quota.budget_payload(QuotaPolicy())
    payload = {
        "session_id": session_id,
        "turn_id": callbacks._turn_id,
        "trace_id": chat_turn_trace_id(callbacks._turn_id),
        "text": final_text,
        "requested_provider": callbacks._provider,
        "requested_model": callbacks._model_name,
        "actual_provider": str(getattr(result, "responding_provider", "") or callbacks._provider),
        "actual_model": str(getattr(result, "responding_model", "") or callbacks._model_name),
        "local_citations": retrieval_payload["local_citations"],
        "web_citations": retrieval_payload["web_citations"],
        "context_pack": retrieval_payload["context_pack"],
        **usage.to_payload(),
        "quota": quota_payload,
        **callbacks.trace_payload(),
        "approval_request_id": (
            completed_request_id
            if resumed
            else callbacks.pending_approval.get("request_id")
            if callbacks.pending_approval
            else None
        ),
        "approval_reason": (
            callbacks.pending_approval.get("reason") if callbacks.pending_approval else None
        ),
        "cognition_summary": (antahkarana_summary or {}).get("cognition_summary"),
        "active_goal_ids": (antahkarana_summary or {}).get("active_goal_ids", []),
        "focus_state": (antahkarana_summary or {}).get("focus_state"),
        "guardrail_status": (antahkarana_summary or {}).get("guardrail_status"),
        "memory_effects": (antahkarana_summary or {}).get("memory_effects"),
        "next_actions": (antahkarana_summary or {}).get("next_actions", []),
        "decision_record_ids": (antahkarana_summary or {}).get("decision_record_ids", []),
        "uncertainty": (antahkarana_summary or {}).get("uncertainty"),
        "runtime_model": (antahkarana_summary or {}).get("runtime_model"),
        "layer_catalog": (antahkarana_summary or {}).get("layer_catalog", {}),
        "tools_used": list(callbacks.tools_used),
        "skill_explain": skill_explain,
        "selected_skills": list((skill_explain or {}).get("selected", [])),
    }
    if resumed:
        payload["resumed"] = True
    return payload


def _maybe_build_plan_artifact_payload(
    *,
    session_state_payload: dict[str, Any],
    session_id: str,
    turn_id: str,
    message: str,
    result: Any,
) -> dict[str, Any] | None:
    if str(session_state_payload.get("conversation_mode") or "") != ConversationMode.PLAN.value:
        return None
    text = str(getattr(result, "text", "") or "").strip()
    if not text:
        return None
    artifact = build_plan_artifact(
        session_id=session_id,
        turn_id=turn_id,
        goal=message,
        assistant_text=text,
    )
    return artifact.to_event_payload()


def _plan_applied_payload(
    session_state_payload: dict[str, Any], *, session_id: str
) -> dict[str, Any] | None:
    plan_id = str(session_state_payload.get("apply_plan_id") or "").strip()
    if not plan_id:
        return None
    return {
        "plan_id": plan_id,
        "session_id": session_id,
        "source": "serve_chat",
    }


def _compute_pending_antahkarana(
    *,
    services: ServeServices,
    session_store: SessionStore,
    session_id: str,
    user_message: str,
    harness: Any,
) -> tuple[dict[str, Any] | None, str | None]:
    summary, context = build_antahkarana_context(
        services.settings,
        user_input=user_message,
        session_id=session_id,
        provider=getattr(harness, "provider", None),
        decision_store=getattr(harness, "decision_store", None),
        event_log=services.event_log,
    )
    if summary is not None:
        try:
            session_store.append_event(session_id, "antahkarana", summary)
        except Exception:
            pass
    return summary, context


async def _stream_turn(
    *,
    harness: Any,
    session_store: SessionStore,
    session_id: str,
    turn_id: str,
    history: list[dict[str, str]],
    message: str,
    top_k: int,
    web_mode: str,
    provider: str,
    model_name: str,
    profile_name: str,
    session_state_payload: dict[str, Any],
    antahkarana_summary: dict[str, Any] | None,
    antahkarana_context: str | None,
    skill_explain: dict[str, Any] | None,
    services: ServeServices,
    turn_request: dict[str, Any],
    approved_request: dict[str, Any] | None = None,
    completed_request_id: str | None = None,
    resumed: bool = False,
    antahkarana_pending: bool = False,
) -> StreamingResponse:
    async def stream_chat() -> AsyncIterator[bytes]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        loop = asyncio.get_event_loop()
        callbacks = QueueCallbacks(
            loop=loop,
            queue=queue,
            session_store=session_store,
            session_id=session_id,
            services=services,
            turn_id=turn_id,
            provider=provider,
            model_name=model_name,
            person_id="local_ui",
            agent_id="serve_chat",
            turn_request=turn_request,
            approved_request=approved_request,
        )
        harness.callbacks = callbacks
        _register_active_turn(
            session_id=session_id,
            turn_id=turn_id,
            harness=harness,
            callbacks=callbacks,
        )
        result_box: dict[str, Any] = {}
        callbacks._emit_observation(
            event_type="turn.started",
            payload={
                "stream": True,
                "profile": profile_name,
                "message_length": len(message),
            },
        )
        callbacks.on_step_progress("runtime", "Starting turn runtime.", "running", 0)

        def run_turn() -> None:
            try:
                effective_skill_context = antahkarana_context
                if antahkarana_pending:
                    callbacks.on_step_progress(
                        "antahkarana",
                        "Reflecting on context.",
                        "running",
                        0,
                    )
                    try:
                        deferred_summary, deferred_context = _compute_pending_antahkarana(
                            services=services,
                            session_store=session_store,
                            session_id=session_id,
                            user_message=message,
                            harness=harness,
                        )
                        if deferred_summary is not None:
                            callbacks.emit_antahkarana(deferred_summary)
                        merged = "\n\n".join(
                            part for part in (deferred_context, antahkarana_context) if part
                        )
                        effective_skill_context = merged or None
                        callbacks.on_step_progress(
                            "antahkarana",
                            "Reflection complete.",
                            "completed",
                            0,
                        )
                    except Exception:
                        callbacks.on_step_progress(
                            "antahkarana",
                            "Reflection skipped after error.",
                            "completed",
                            0,
                        )
                callbacks.on_step_progress(
                    "provider_wait",
                    f"Connecting to {provider}/{model_name}.",
                    "running",
                    0,
                )
                result_box["result"] = harness.run_turn(
                    session_id=session_id,
                    history=history,
                    user_message=message,
                    top_k=top_k,
                    web_mode=web_mode,
                    show_citations=True,
                    runtime_provider=provider,
                    runtime_model=model_name,
                    skill_context=effective_skill_context,
                )
            except Exception as exc:  # pragma: no cover - defensive
                result_box["error"] = str(exc)

        done_event = threading.Event()

        def run_turn_and_mark_done() -> None:
            try:
                run_turn()
            finally:
                done_event.set()
                _unregister_active_turn(session_id, turn_id)
                try:
                    loop.call_soon_threadsafe(
                        queue.put_nowait,
                        {"type": _WORKER_DONE_EVENT, "payload": {}},
                    )
                except RuntimeError:
                    callbacks.close_stream()

        worker = threading.Thread(
            target=run_turn_and_mark_done,
            name=f"sb-serve-chat-{turn_id}",
            daemon=True,
        )
        worker.start()
        yield sse_event(
            {
                "type": "session",
                "payload": _session_event_payload(
                    session_id=session_id,
                    provider=provider,
                    model_name=model_name,
                    profile_name=profile_name,
                    resumed_request_id=completed_request_id if resumed else None,
                ),
            }
        )
        callbacks.on_session_state(session_state_payload)
        callbacks.emit_policy_decision(
            _policy_decision_payload(
                subject="turn_runtime",
                outcome="configured",
                reason="Resolved runtime execution mode for this chat turn.",
                source="serve_chat_runtime",
                permission_mode=str(session_state_payload.get("permission_mode") or ""),
                approval_mode=str(session_state_payload.get("approval_mode") or ""),
            )
        )
        callbacks.emit_sandbox_notice(
            {
                "requested_backend": "serve_chat",
                "resolved_backend": "local_in_process",
                "isolation": "best_effort",
                "reason": "Serve chat executes in-process; no hard sandbox was attached to this turn.",  # noqa: E501
            }
        )
        applied_payload = _plan_applied_payload(session_state_payload, session_id=session_id)
        if applied_payload is not None:
            session_store.append_event(session_id, "plan_applied", applied_payload)
            yield sse_event({"type": "plan_applied", "payload": applied_payload})
        if antahkarana_summary is not None:
            callbacks.emit_antahkarana(antahkarana_summary)

        try:
            heartbeat_interval = max(
                0.25,
                float(os.environ.get("SB_SERVE_STREAM_HEARTBEAT_S", "8") or "8"),
            )
        except ValueError:
            heartbeat_interval = 8.0
        try:
            idle_timeout_s = float(
                os.environ.get("SB_SERVE_STREAM_IDLE_TIMEOUT_S", "")
                or getattr(harness, "timeout_s", 60)
                or 60
            )
        except (TypeError, ValueError):
            idle_timeout_s = 60.0
        idle_timeout_s = max(heartbeat_interval, idle_timeout_s)
        heartbeat_wave = 0
        last_stream_activity = loop.time()
        try:
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=heartbeat_interval)
                except asyncio.TimeoutError:
                    if done_event.is_set():
                        break
                    if loop.time() - last_stream_activity >= idle_timeout_s:
                        cancel = getattr(harness, "cancel", None)
                        if callable(cancel):
                            cancel("stream_idle_timeout")
                        callbacks.cancel_stream("stream_idle_timeout")
                        continue
                    heartbeat_wave += 1
                    heartbeat_payload = {
                        "step_id": "provider_wait",
                        "description": f"Waiting for {provider}/{model_name} response.",
                        "status": "running",
                        "wave": heartbeat_wave,
                        "heartbeat": True,
                        "idle_timeout_s": idle_timeout_s,
                    }
                    try:
                        session_store.append_event(session_id, "step_progress", heartbeat_payload)
                    except Exception:
                        pass
                    yield sse_event({"type": "step_progress", "payload": heartbeat_payload})
                    continue
                if event.get("type") == _WORKER_DONE_EVENT:
                    break
                last_stream_activity = loop.time()
                yield sse_event(event)
        except asyncio.CancelledError:
            cancel = getattr(harness, "cancel", None)
            if callable(cancel):
                cancel("stream_cancelled_or_client_disconnected")
            callbacks.close_stream()
            _unregister_active_turn(session_id, turn_id)
            callbacks._emit_observation(
                event_type="turn.cancelled",
                status="cancelled",
                payload={"reason": "stream_cancelled_or_client_disconnected"},
            )
            raise
        finally:
            if not done_event.is_set():
                callbacks.close_stream()
        if callbacks.cancel_requested:
            _unregister_active_turn(session_id, turn_id)
            record_chat_turn_trace(
                state_dir=services.settings.paths.state_dir,
                session_store=session_store,
                session_id=session_id,
                turn_id=turn_id,
                message=message,
                provider=provider,
                model_name=model_name,
                profile_name=profile_name,
                status="cancelled",
                session_state_payload=session_state_payload,
                error_payload={"message": "Turn cancelled.", "turn_id": turn_id},
                resumed=resumed,
            )
            return
        if "error" in result_box:
            error_payload = {
                "message": result_box["error"],
                "session_id": session_id,
                "turn_id": turn_id,
            }
            session_store.append_event(session_id, "error", error_payload)
            record_chat_turn_trace(
                state_dir=services.settings.paths.state_dir,
                session_store=session_store,
                session_id=session_id,
                turn_id=turn_id,
                message=message,
                provider=provider,
                model_name=model_name,
                profile_name=profile_name,
                status="failed",
                session_state_payload=session_state_payload,
                error_payload=error_payload,
                resumed=resumed,
            )
            callbacks._emit_observation(
                event_type="turn.failed",
                status="error",
                payload={"error_message": result_box["error"]},
            )
            yield sse_event({"type": "error", "payload": {"message": result_box["error"]}})
            _unregister_active_turn(session_id, turn_id)
            return
        result = result_box.get("result")
        plan_artifact_payload = _maybe_build_plan_artifact_payload(
            session_state_payload=session_state_payload,
            session_id=session_id,
            turn_id=turn_id,
            message=message,
            result=result,
        )
        if plan_artifact_payload is not None and callbacks.pending_approval is None:
            session_store.append_event(session_id, "plan_artifact", plan_artifact_payload)
            yield sse_event({"type": "plan_artifact", "payload": plan_artifact_payload})
        transport_payload = _transport_diagnostic_payload(result, requested_provider=provider)
        if transport_payload is not None:
            callbacks.emit_transport_diagnostic(transport_payload)
        retrieval_payload = _retrieval_payload(result, session_id)
        callbacks.emit_retrieval(retrieval_payload)
        completed_payload = _completed_payload(
            session_id=session_id,
            result=result,
            callbacks=callbacks,
            antahkarana_summary=antahkarana_summary,
            skill_explain=skill_explain,
            completed_request_id=completed_request_id,
            resumed=resumed,
        )
        if plan_artifact_payload is not None:
            completed_payload["plan_artifact"] = plan_artifact_payload
        completed_session_state_payload = {
            **_completed_session_state_payload(session_state_payload),
            "turn_id": turn_id,
        }
        session_store.append_event(session_id, "session_state", completed_session_state_payload)
        yield sse_event({"type": "session_state", "payload": completed_session_state_payload})
        session_store.append_event(session_id, "completed", completed_payload)
        record_chat_turn_trace(
            state_dir=services.settings.paths.state_dir,
            session_store=session_store,
            session_id=session_id,
            turn_id=turn_id,
            message=message,
            provider=provider,
            model_name=model_name,
            profile_name=profile_name,
            status="completed",
            session_state_payload=completed_session_state_payload,
            completed_payload=completed_payload,
            resumed=resumed,
        )
        callbacks._emit_observation(
            event_type="turn.completed",
            payload={
                "profile": profile_name,
                "tools_used": list(callbacks.tools_used),
                "approval_request_id": completed_payload.get("approval_request_id"),
            },
            metrics={
                "input_tokens": completed_payload.get("input_tokens", 0),
                "output_tokens": completed_payload.get("output_tokens", 0),
                "cache_read_tokens": completed_payload.get("cache_read_tokens", 0),
                "cache_creation_tokens": completed_payload.get("cache_creation_tokens", 0),
                "cost_usd": completed_payload.get("cost_usd")
                or completed_payload.get("estimated_cost_usd")
                or 0.0,
            },
            provider=str(completed_payload.get("session_state", {}).get("provider") or provider),
            model_name=str(completed_payload.get("session_state", {}).get("model") or model_name),
        )
        yield sse_event({"type": "completed", "payload": completed_payload})
        _unregister_active_turn(session_id, turn_id)

    return StreamingResponse(stream_chat(), media_type="text/event-stream")


async def _run_non_stream_turn(
    *,
    harness: Any,
    session_store: SessionStore,
    session_id: str,
    turn_id: str,
    history: list[dict[str, str]],
    message: str,
    top_k: int,
    web_mode: str,
    provider: str,
    model_name: str,
    profile_name: str,
    session_state_payload: dict[str, Any],
    antahkarana_summary: dict[str, Any] | None,
    antahkarana_context: str | None,
    skill_explain: dict[str, Any] | None,
    services: ServeServices,
    turn_request: dict[str, Any],
    approved_request: dict[str, Any] | None = None,
    completed_request_id: str | None = None,
    resumed: bool = False,
) -> dict[str, Any]:
    callbacks = QueueCallbacks(
        loop=asyncio.get_event_loop(),
        queue=asyncio.Queue(),
        session_store=session_store,
        session_id=session_id,
        services=services,
        turn_id=turn_id,
        provider=provider,
        model_name=model_name,
        person_id="local_ui",
        agent_id="serve_chat",
        turn_request=turn_request,
        approved_request=approved_request,
    )
    harness.callbacks = callbacks
    callbacks._emit_observation(
        event_type="turn.started",
        payload={
            "stream": False,
            "profile": profile_name,
            "message_length": len(message),
        },
    )
    callbacks.emit_policy_decision(
        _policy_decision_payload(
            subject="turn_runtime",
            outcome="configured",
            reason="Resolved runtime execution mode for this chat turn.",
            source="serve_chat_runtime",
            permission_mode=str(session_state_payload.get("permission_mode") or ""),
            approval_mode=str(session_state_payload.get("approval_mode") or ""),
        )
    )
    callbacks.emit_sandbox_notice(
        {
            "requested_backend": "serve_chat",
            "resolved_backend": "local_in_process",
            "isolation": "best_effort",
            "reason": "Serve chat executes in-process; no hard sandbox was attached to this turn.",
        }
    )
    applied_payload = _plan_applied_payload(session_state_payload, session_id=session_id)
    if applied_payload is not None:
        session_store.append_event(session_id, "plan_applied", applied_payload)
    try:
        result = await asyncio.to_thread(
            harness.run_turn,
            session_id,
            history,
            message,
            top_k,
            web_mode,
            True,
            provider,
            model_name,
            antahkarana_context,
        )
    except Exception as exc:
        error_payload = {
            "message": str(exc),
            "error_type": type(exc).__name__,
            "session_id": session_id,
            "turn_id": turn_id,
        }
        session_store.append_event(session_id, "error", error_payload)
        record_chat_turn_trace(
            state_dir=services.settings.paths.state_dir,
            session_store=session_store,
            session_id=session_id,
            turn_id=turn_id,
            message=message,
            provider=provider,
            model_name=model_name,
            profile_name=profile_name,
            status="failed",
            session_state_payload=session_state_payload,
            error_payload=error_payload,
            resumed=resumed,
        )
        callbacks._emit_observation(
            event_type="turn.failed",
            status="error",
            payload={"error_type": type(exc).__name__, "error_message": str(exc)},
        )
        raise
    retrieval_payload = _retrieval_payload(result, session_id)
    transport_payload = _transport_diagnostic_payload(result, requested_provider=provider)
    if transport_payload is not None:
        session_store.append_event(
            session_id,
            "transport_diagnostic",
            {**transport_payload, "turn_id": turn_id},
        )
    session_state_payload = {**session_state_payload, "turn_id": turn_id}
    session_store.append_event(session_id, "session_state", session_state_payload)
    session_store.append_event(
        session_id,
        "policy_decision",
        {
            **_policy_decision_payload(
                subject="turn_runtime",
                outcome="configured",
                reason="Resolved runtime execution mode for this chat turn.",
                source="serve_chat_runtime",
                permission_mode=str(session_state_payload.get("permission_mode") or ""),
                approval_mode=str(session_state_payload.get("approval_mode") or ""),
            ),
            "turn_id": turn_id,
        },
    )
    session_store.append_event(
        session_id,
        "sandbox_notice",
        {
            "requested_backend": "serve_chat",
            "resolved_backend": "local_in_process",
            "isolation": "best_effort",
            "reason": "Serve chat executes in-process; no hard sandbox was attached to this turn.",
            "turn_id": turn_id,
        },
    )
    plan_artifact_payload = _maybe_build_plan_artifact_payload(
        session_state_payload=session_state_payload,
        session_id=session_id,
        turn_id=turn_id,
        message=message,
        result=result,
    )
    if plan_artifact_payload is not None and callbacks.pending_approval is None:
        session_store.append_event(session_id, "plan_artifact", plan_artifact_payload)
    session_store.append_event(session_id, "retrieval", {**retrieval_payload, "turn_id": turn_id})
    completed_session_state_payload = _completed_session_state_payload(session_state_payload)
    session_store.append_event(session_id, "session_state", completed_session_state_payload)
    usage = UsageBreakdown.from_provider_result(
        result,
        provider=provider,
        model=model_name,
        session_id=session_id,
        turn_id=turn_id,
        source="serve_chat_response",
    )
    quota = QuotaLedger.from_usage(usage, session_id=session_id, turn_id=turn_id)
    payload = {
        "session_id": session_id,
        "turn_id": turn_id,
        "trace_id": chat_turn_trace_id(turn_id),
        "provider": provider,
        "model": model_name,
        "requested_provider": provider,
        "requested_model": model_name,
        "actual_provider": str(getattr(result, "responding_provider", "") or provider),
        "actual_model": str(getattr(result, "responding_model", "") or model_name),
        "profile": profile_name,
        "session_state": completed_session_state_payload,
        "message": (
            getattr(result, "text", "")
            if resumed or callbacks.pending_approval is None
            else "Approval required to continue this turn."
        ),
        "local_citations": retrieval_payload["local_citations"],
        "web_citations": retrieval_payload["web_citations"],
        "context_pack": retrieval_payload["context_pack"],
        **usage.to_payload(),
        "quota": quota.budget_payload(QuotaPolicy()),
        **callbacks.trace_payload(),
        "antahkarana": antahkarana_summary,
        "cognition_summary": (antahkarana_summary or {}).get("cognition_summary"),
        "active_goal_ids": (antahkarana_summary or {}).get("active_goal_ids", []),
        "focus_state": (antahkarana_summary or {}).get("focus_state"),
        "guardrail_status": (antahkarana_summary or {}).get("guardrail_status"),
        "memory_effects": (antahkarana_summary or {}).get("memory_effects"),
        "next_actions": (antahkarana_summary or {}).get("next_actions", []),
        "decision_record_ids": (antahkarana_summary or {}).get("decision_record_ids", []),
        "uncertainty": (antahkarana_summary or {}).get("uncertainty"),
        "runtime_model": (antahkarana_summary or {}).get("runtime_model"),
        "layer_catalog": (antahkarana_summary or {}).get("layer_catalog", {}),
        "tools_used": list(callbacks.tools_used),
        "skill_explain": skill_explain,
        "selected_skills": list((skill_explain or {}).get("selected", [])),
        "approval_request_id": (
            completed_request_id
            if resumed
            else callbacks.pending_approval.get("request_id")
            if callbacks.pending_approval
            else None
        ),
        "approval_reason": callbacks.pending_approval.get("reason")
        if callbacks.pending_approval
        else None,
    }
    if applied_payload is not None:
        payload["plan_applied"] = applied_payload
    if plan_artifact_payload is not None:
        payload["plan_artifact"] = plan_artifact_payload
    if not resumed:
        payload["retrieval"] = _retrieval_payload(result, session_id)
    else:
        payload["resumed"] = True
    completed_payload = _completed_payload(
        session_id=session_id,
        result=result,
        callbacks=callbacks,
        antahkarana_summary=antahkarana_summary,
        skill_explain=skill_explain,
        completed_request_id=completed_request_id,
        resumed=resumed,
    )
    if applied_payload is not None:
        completed_payload["plan_applied"] = applied_payload
    if plan_artifact_payload is not None:
        completed_payload["plan_artifact"] = plan_artifact_payload
    session_store.append_event(session_id, "completed", completed_payload)
    record_chat_turn_trace(
        state_dir=services.settings.paths.state_dir,
        session_store=session_store,
        session_id=session_id,
        turn_id=turn_id,
        message=message,
        provider=provider,
        model_name=model_name,
        profile_name=profile_name,
        status="completed",
        session_state_payload=completed_session_state_payload,
        completed_payload=completed_payload,
        resumed=resumed,
    )
    callbacks._emit_observation(
        event_type="turn.completed",
        payload={
            "profile": profile_name,
            "tools_used": list(callbacks.tools_used),
            "approval_request_id": payload.get("approval_request_id"),
        },
        metrics={
            "input_tokens": payload.get("input_tokens", 0),
            "output_tokens": payload.get("output_tokens", 0),
            "cache_read_tokens": payload.get("cache_read_tokens", 0),
            "cache_creation_tokens": payload.get("cache_creation_tokens", 0),
            "cost_usd": payload.get("cost_usd") or payload.get("estimated_cost_usd") or 0.0,
        },
        provider=provider,
        model_name=model_name,
    )
    return payload


async def send_chat(
    services: ServeServices,
    payload: ChatSendRequest,
    *,
    actor_id: str = "local_ui",
) -> Any:
    harness, session_store, model_name, profile_name, top_k = build_chat_harness(
        services,
        payload,
        stream=payload.stream,
        actor_id=actor_id,
    )
    session_id = payload.session_id or f"chat_{uuid4().hex[:12]}"
    if not session_store.exists(session_id):
        session_store.create(
            session_id=session_id,
            provider=payload.provider,
            model=model_name,
            web_mode=payload.web_mode,
            title=payload.message[:80],
        )
    effective_for_link = _effective_runtime_payload(
        session_store=session_store,
        req=payload,
        settings=services.settings,
    )
    _link_project_session_if_needed(
        settings=services.settings,
        project_id=effective_for_link.get("project_id"),
        actor_id=actor_id,
        session_id=session_id,
        title=payload.message[:80],
    )
    if _is_slash_command(payload.message):
        turn_id = f"turn_{uuid4().hex[:12]}"
        slash_result = await asyncio.to_thread(
            _run_slash_command,
            services=services,
            payload=payload,
            harness=harness,
            session_store=session_store,
            session_id=session_id,
            model_name=model_name,
            profile_name=profile_name,
            top_k=top_k,
            turn_id=turn_id,
        )
        final_session_id = str(slash_result["session_id"])
        session_payload = _session_event_payload(
            session_id=final_session_id,
            provider=str(slash_result["provider"]),
            model_name=str(slash_result["model"]),
            profile_name=str(slash_result["profile"]),
        )
        if payload.stream:

            async def stream_slash_command() -> AsyncIterator[bytes]:
                yield sse_event({"type": "session", "payload": session_payload})
                if slash_result.get("approval_applied") is not None:
                    yield sse_event(
                        {"type": "approval_applied", "payload": slash_result["approval_applied"]}
                    )
                yield sse_event({"type": "session_state", "payload": slash_result["session_state"]})
                if slash_result.get("approval") is not None:
                    yield sse_event(
                        {"type": "approval_required", "payload": slash_result["approval"]}
                    )
                yield sse_event({"type": "completed", "payload": slash_result["completed"]})

            return StreamingResponse(
                stream_slash_command(),
                media_type="text/event-stream",
            )
        return {
            "session_id": final_session_id,
            "provider": str(slash_result["provider"]),
            "model": str(slash_result["model"]),
            "profile": str(slash_result["profile"]),
            "message": str(slash_result["message"]),
            "session_state": slash_result["session_state"],
            "approval_request_id": (
                slash_result["approval"]["request_id"] if slash_result.get("approval") else None
            ),
            "approval_reason": (
                slash_result["approval"]["reason"] if slash_result.get("approval") else None
            ),
            "slash_command": True,
            "trace_id": slash_result["trace_id"],
        }
    state, session_state_payload, antahkarana_summary, combined_context, skill_explain = (
        _prepare_turn_runtime(
            services=services,
            payload=payload,
            harness=harness,
            session_store=session_store,
            session_id=session_id,
            model_name=model_name,
            profile_name=profile_name,
            top_k=top_k,
            defer_antahkarana=bool(payload.stream),
        )
    )
    turn_request = {
        "message": payload.message,
        "session_id": session_id,
        "provider": payload.provider,
        "model": model_name,
        "web_mode": state.web_mode,
        "top_k": int(state.top_k),
        "agent_profile": profile_name,
        "project_id": state.project_id,
        "conversation_mode": state.conversation_mode,
        "apply_plan_id": state.pending_apply_plan_id,
        "permission_mode": state.permission_mode.value,
        "approval_mode": approval_mode_for_permission(state.permission_mode).value,
        "think_level": _thinking_level(harness),
        "antahkarana_enabled": bool(state.antahkarana_enabled),
        "skills_enabled": bool(state.skills_enabled),
        "skills_debug": bool(state.skills_debug),
        "tool_sets": list(state.enabled_tool_sets or ()),
    }
    turn_id = f"turn_{uuid4().hex[:12]}"
    if payload.stream:
        return await _stream_turn(
            harness=harness,
            session_store=session_store,
            session_id=session_id,
            turn_id=turn_id,
            history=state.history or [],
            message=payload.message,
            top_k=top_k,
            web_mode=state.web_mode,
            provider=payload.provider,
            model_name=model_name,
            profile_name=profile_name,
            session_state_payload=session_state_payload,
            antahkarana_summary=antahkarana_summary,
            antahkarana_context=combined_context,
            skill_explain=skill_explain,
            services=services,
            turn_request=turn_request,
            antahkarana_pending=bool(state.antahkarana_enabled),
        )
    return await _run_non_stream_turn(
        harness=harness,
        session_store=session_store,
        session_id=session_id,
        turn_id=turn_id,
        history=state.history or [],
        message=payload.message,
        top_k=top_k,
        web_mode=state.web_mode,
        provider=payload.provider,
        model_name=model_name,
        profile_name=profile_name,
        session_state_payload=session_state_payload,
        antahkarana_summary=antahkarana_summary,
        antahkarana_context=combined_context,
        skill_explain=skill_explain,
        services=services,
        turn_request=turn_request,
    )


async def resume_chat_approval(
    services: ServeServices,
    request_id: str,
    body: ChatApprovalResumeRequest,
) -> Any:
    approved_request = services.approval_policy.get_request(request_id)
    if approved_request is None:
        raise HTTPException(status_code=404, detail="Approval request not found.")
    if str(approved_request.get("status", "")) != "approved":
        raise HTTPException(status_code=409, detail="Approval request is not approved.")
    request_payload = approved_request.get("payload", {}) or {}
    turn_request = request_payload.get("chat_turn")
    if not isinstance(turn_request, dict):
        raise HTTPException(status_code=409, detail="Approval request is missing chat turn state.")

    resume_payload = ChatSendRequest(
        message=str(turn_request.get("message") or ""),
        session_id=str(turn_request.get("session_id") or approved_request["session_id"]),
        provider=str(turn_request.get("provider") or "openai"),
        model=str(turn_request.get("model") or "") or None,
        project_id=str(turn_request.get("project_id") or "") or None,
        web_mode=str(turn_request.get("web_mode") or "auto"),
        top_k=int(turn_request.get("top_k") or 5),
        agent_profile=str(turn_request.get("agent_profile") or "") or None,
        conversation_mode=str(turn_request.get("conversation_mode") or "") or None,
        apply_plan_id=str(turn_request.get("apply_plan_id") or "") or None,
        permission_mode=str(turn_request.get("permission_mode") or "") or None,
        approval_mode=str(turn_request.get("approval_mode") or "") or None,
        think_level=str(turn_request.get("think_level") or "") or None,
        antahkarana_enabled=(
            bool(turn_request.get("antahkarana_enabled"))
            if turn_request.get("antahkarana_enabled") is not None
            else None
        ),
        skills_enabled=(
            bool(turn_request.get("skills_enabled"))
            if turn_request.get("skills_enabled") is not None
            else None
        ),
        skills_debug=(
            bool(turn_request.get("skills_debug"))
            if turn_request.get("skills_debug") is not None
            else None
        ),
        tool_sets=_coerce_string_list(turn_request.get("tool_sets")),
        stream=body.stream,
    )
    if bool(request_payload.get("slash_command")):
        harness, session_store, model_name, profile_name, top_k = build_chat_harness(
            services,
            resume_payload,
            stream=body.stream,
        )
        session_id = str(turn_request.get("session_id") or approved_request["session_id"])
        turn_id = f"turn_{uuid4().hex[:12]}"
        slash_result = await asyncio.to_thread(
            _run_slash_command,
            services=services,
            payload=resume_payload,
            harness=harness,
            session_store=session_store,
            session_id=session_id,
            model_name=model_name,
            profile_name=profile_name,
            top_k=top_k,
            turn_id=turn_id,
            approved_request=approved_request,
        )
        session_payload = _session_event_payload(
            session_id=str(slash_result["session_id"]),
            provider=str(slash_result["provider"]),
            model_name=str(slash_result["model"]),
            profile_name=str(slash_result["profile"]),
            resumed_request_id=request_id,
        )
        if body.stream:

            async def stream_resumed_slash_command() -> AsyncIterator[bytes]:
                yield sse_event({"type": "session", "payload": session_payload})
                if slash_result.get("approval_applied") is not None:
                    yield sse_event(
                        {"type": "approval_applied", "payload": slash_result["approval_applied"]}
                    )
                yield sse_event({"type": "session_state", "payload": slash_result["session_state"]})
                if slash_result.get("approval") is not None:
                    yield sse_event(
                        {"type": "approval_required", "payload": slash_result["approval"]}
                    )
                yield sse_event({"type": "completed", "payload": slash_result["completed"]})

            return StreamingResponse(
                stream_resumed_slash_command(),
                media_type="text/event-stream",
            )
        return {
            "session_id": str(slash_result["session_id"]),
            "provider": str(slash_result["provider"]),
            "model": str(slash_result["model"]),
            "profile": str(slash_result["profile"]),
            "message": str(slash_result["message"]),
            "session_state": slash_result["session_state"],
            "approval_request_id": (
                slash_result["approval"]["request_id"] if slash_result.get("approval") else None
            ),
            "approval_reason": (
                slash_result["approval"]["reason"] if slash_result.get("approval") else None
            ),
            "slash_command": True,
            "resumed": True,
            "trace_id": slash_result["trace_id"],
        }
    harness, session_store, model_name, profile_name, top_k = build_chat_harness(
        services,
        resume_payload,
        stream=body.stream,
    )
    session_id = str(turn_request.get("session_id") or approved_request["session_id"])
    turn_id = f"turn_{uuid4().hex[:12]}"
    state, session_state_payload, antahkarana_summary, combined_context, skill_explain = (
        _prepare_turn_runtime(
            services=services,
            payload=resume_payload,
            harness=harness,
            session_store=session_store,
            session_id=session_id,
            model_name=model_name,
            profile_name=profile_name,
            top_k=top_k,
            defer_antahkarana=bool(body.stream),
        )
    )
    if body.stream:
        return await _stream_turn(
            harness=harness,
            session_store=session_store,
            session_id=session_id,
            turn_id=turn_id,
            history=state.history or [],
            message=resume_payload.message,
            top_k=top_k,
            web_mode=state.web_mode,
            provider=resume_payload.provider,
            model_name=model_name,
            profile_name=profile_name,
            session_state_payload=session_state_payload,
            antahkarana_summary=antahkarana_summary,
            antahkarana_context=combined_context,
            skill_explain=skill_explain,
            services=services,
            turn_request=turn_request,
            approved_request=approved_request,
            completed_request_id=request_id,
            resumed=True,
            antahkarana_pending=bool(state.antahkarana_enabled),
        )
    return await _run_non_stream_turn(
        harness=harness,
        session_store=session_store,
        session_id=session_id,
        turn_id=turn_id,
        history=state.history or [],
        message=resume_payload.message,
        top_k=top_k,
        web_mode=state.web_mode,
        provider=resume_payload.provider,
        model_name=model_name,
        profile_name=profile_name,
        session_state_payload=session_state_payload,
        antahkarana_summary=antahkarana_summary,
        antahkarana_context=combined_context,
        skill_explain=skill_explain,
        services=services,
        turn_request=turn_request,
        approved_request=approved_request,
        completed_request_id=request_id,
        resumed=True,
    )
