"""Non-interactive print-mode runner for ``sb chat --print``.

Mirrors Claude Code's ``claude --print`` behaviour:
  - Accepts a single prompt string
  - Runs one full agent turn through AgentHarness
  - Exits cleanly with the result in the requested format

Output formats
--------------
text        Plain-text assistant response (default)
json        Single JSON object with result, usage, cost, timing
stream-json Line-delimited JSON events:
              system/init  → session metadata
              assistant    → each LLM response chunk
              tool_use     → when a tool is called
              tool_result  → tool output
              result       → final summary (mirrors Claude Code's result event)
codex-json  Codex CLI-shaped JSONL:
              thread.started → turn.started → item.completed → turn.completed
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from brain.agent.callbacks import AgentCallbacks, NullCallbacks, PreToolResult
from brain.chat.modes import (
    ConversationMode,
    build_plan_artifact,
    parse_conversation_mode,
    render_plan_artifact_text,
)
from brain.providers.cost import estimate_cost_usd


# ---------------------------------------------------------------------------
# Print-mode callbacks — emit stream-json events to stdout
# ---------------------------------------------------------------------------


class StreamJsonCallbacks(AgentCallbacks):
    """Emit line-delimited JSON events to *sink* for each agent lifecycle event.

    Each event is a JSON object with a ``"type"`` field.
    """

    def __init__(
        self,
        session_id: str,
        sink: Callable[[str], None] | None = None,
    ) -> None:
        self._session_id = session_id
        self._sink = sink or (lambda s: print(s, flush=True))
        self._step_index = 0
        self._stream_started = False

    def _emit(self, obj: dict[str, Any]) -> None:
        obj.setdefault("session_id", self._session_id)
        obj.setdefault("uuid", uuid.uuid4().hex)
        self._sink(json.dumps(obj))

    # Lifecycle ----------------------------------------------------------------

    def on_turn_start(self, session_id: str, turn_number: int) -> None:
        pass  # system/init emitted by PrintModeRunner before run_turn()

    def on_thinking(self, text: str) -> None:
        self._emit(
            {
                "type": "assistant",
                "subtype": "thinking",
                "text": text[:500],  # truncate for stream hygiene
            }
        )

    def on_tool_call(self, name: str, arguments: dict[str, Any]) -> None:
        self._step_index += 1
        self._emit(
            {
                "type": "tool_use",
                "tool_name": name,
                "tool_input": arguments,
                "step": self._step_index,
            }
        )

    def on_tool_result(self, name: str, result: dict[str, Any]) -> None:
        summary: dict[str, Any] = {"name": name}
        if "error" in result:
            summary["error"] = result["error"]
        elif isinstance(result, dict):
            # Include a compact summary to avoid flooding stdout
            keys = list(result.keys())[:4]
            summary["keys"] = keys
            if "chunks" in result:
                summary["chunks"] = len(result["chunks"])
        self._emit(
            {
                "type": "tool_result",
                "tool_name": name,
                "result_summary": summary,
                "step": self._step_index,
            }
        )

    def on_stream_chunk(self, chunk: str) -> None:
        if not self._stream_started:
            self._stream_started = True
        self._emit({"type": "assistant_delta", "text": chunk})

    def on_response(self, text: str) -> None:
        if not self._stream_started and text:
            self._emit({"type": "assistant", "text": text})

    def on_reflection(self, result: Any) -> None:
        self._emit(
            {
                "type": "reflection",
                "text": str(getattr(result, "reflection", result))[:300],
            }
        )

    def on_turn_end(self, session_id: str) -> None:
        pass  # final result event emitted by PrintModeRunner

    def on_error(self, error: Exception) -> None:
        self._emit({"type": "error", "message": str(error)})

    # Stubs for protocol compliance
    def on_context_warning(self, warning: Any) -> None:
        pass

    def on_context_compacted(self, *a: Any, **kw: Any) -> None:
        pass

    def on_tool_batch(self, names: list[str], *, parallel: bool) -> None:
        pass

    def on_pre_tool_use(self, name: str, arguments: dict[str, Any]) -> PreToolResult:
        return PreToolResult(allow=True)

    def on_post_tool_use(
        self, name: str, arguments: dict[str, Any], result: dict[str, Any]
    ) -> dict[str, Any]:
        return result

    def on_tool_validation_error(self, *a: Any, **kw: Any) -> None:
        pass

    def on_tool_selected(self, *a: Any, **kw: Any) -> None:
        pass

    def on_turn_start_tools(self, count: int) -> None:
        pass

    def on_usage(self, *a: Any, **kw: Any) -> None:
        pass

    def on_loop_warning(self, payload: dict[str, Any]) -> None:
        self._emit({"type": "loop_warning", **payload})


# ---------------------------------------------------------------------------
# Effort presets
# ---------------------------------------------------------------------------

#: Maps --effort level → (think_level str, max_steps int)
EFFORT_PRESETS: dict[str, tuple[str, int]] = {
    "low": ("off", 3),
    "medium": ("low", 6),
    "high": ("medium", 10),
    "max": ("high", 16),
}


def resolve_effort(
    effort: str | None,
    think_level: str | None,
    max_steps: int | None,
    base_max_steps: int = 6,
) -> tuple[str, int]:
    """Resolve (think_level, max_steps) from --effort and explicit overrides.

    Explicit ``--think-level`` / ``--max-steps`` always beat ``--effort``.
    """
    if effort is not None:
        preset = EFFORT_PRESETS.get(effort.lower())
        if preset is None:
            raise ValueError(
                f"Unknown --effort level '{effort}'. Valid: {', '.join(EFFORT_PRESETS)}"
            )
        base_tl, base_ms = preset
    else:
        base_tl, base_ms = "off", base_max_steps

    final_tl = think_level if think_level is not None else base_tl
    final_ms = max_steps if max_steps is not None else base_ms
    return final_tl, final_ms


# ---------------------------------------------------------------------------
# PrintModeRunner
# ---------------------------------------------------------------------------


@dataclass
class PrintRunResult:
    """Outcome of a single print-mode agent run."""

    text: str
    session_id: str
    is_error: bool = False
    terminal_reason: str = "end_turn"
    duration_ms: int = 0
    num_turns: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    iterations: list[dict[str, Any]] = field(default_factory=list)
    total_cost_usd: float = 0.0
    permission_denials: list[str] = field(default_factory=list)
    plan_artifact: dict[str, Any] | None = None


def _estimate_cost(
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int,
    cache_creation_tokens: int,
    model: str,
) -> float:
    """Estimate display cost with the centralized provider pricing table."""
    return round(
        estimate_cost_usd(
            model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_write_tokens=cache_creation_tokens,
        ),
        6,
    )


class PrintModeRunner:
    """Run a single agent turn non-interactively.

    Usage::

        runner = PrintModeRunner(harness, session_id=sid)
        result = runner.run(prompt, output_format="json")
    """

    def __init__(
        self,
        harness: Any,  # AgentHarness, avoid circular import
        *,
        session_id: str | None = None,
        model: str = "",
        provider_name: str = "",
        tools_list: list[str] | None = None,
        output_format: str = "text",
        max_budget_usd: float | None = None,
        conversation_mode: str = ConversationMode.ASK.value,
        sink: Callable[[str], None] | None = None,
    ) -> None:
        self._harness = harness
        self._session_id = session_id or f"print_{uuid.uuid4().hex[:12]}"
        self._model = model
        self._provider_name = provider_name
        self._tools_list = tools_list or []
        self._output_format = output_format.lower()
        self._max_budget_usd = max_budget_usd
        self._conversation_mode = parse_conversation_mode(conversation_mode)
        self._sink = sink or (lambda s: print(s, flush=True))

        if self._output_format == "stream-json":
            self._stream_cb = StreamJsonCallbacks(session_id=self._session_id, sink=self._sink)
            self._harness.callbacks = self._stream_cb
        else:
            self._stream_cb = None
            self._harness.callbacks = NullCallbacks()

    def _emit(self, obj: dict[str, Any]) -> None:
        obj.setdefault("session_id", self._session_id)
        obj.setdefault("uuid", uuid.uuid4().hex)
        self._sink(json.dumps(obj))

    def _emit_init(self) -> None:
        """Emit the system/init event (stream-json only)."""
        self._emit(
            {
                "type": "system",
                "subtype": "init",
                "session_id": self._session_id,
                "model": self._model,
                "provider": self._provider_name,
                "tools": self._tools_list,
                "output_style": "stream-json",
            }
        )

    def run(
        self,
        prompt: str,
        *,
        top_k: int = 5,
        web_mode: str = "auto",
        skill_context: str | None = None,
    ) -> PrintRunResult:
        """Run one turn and return a ``PrintRunResult``.

        For text/json formats, output is buffered and returned.
        For stream-json, events are emitted to *sink* during the run.
        """
        if self._output_format == "stream-json":
            self._emit_init()
        elif self._output_format == "codex-json":
            self._sink(
                json.dumps(
                    {
                        "type": "thread.started",
                        "thread_id": self._session_id,
                    }
                )
            )
            self._sink(json.dumps({"type": "turn.started"}))

        start_ms = int(time.perf_counter() * 1000)

        try:
            turn = self._harness.run_turn(
                session_id=self._session_id,
                history=[],
                user_message=prompt,
                top_k=top_k,
                web_mode=web_mode,
                show_citations=False,
                skill_context=skill_context,
            )
        except Exception as exc:
            elapsed = int(time.perf_counter() * 1000) - start_ms
            err_result = PrintRunResult(
                text=f"Error: {exc}",
                session_id=self._session_id,
                is_error=True,
                terminal_reason="error",
                duration_ms=elapsed,
            )
            self._output_result(err_result)
            return err_result

        elapsed = int(time.perf_counter() * 1000) - start_ms
        cost = _estimate_cost(
            turn.input_tokens,
            turn.output_tokens,
            turn.cache_read_tokens,
            turn.cache_creation_tokens,
            self._model,
        )
        if cost == 0.0:
            cost = round(float(getattr(turn, "cost_usd", 0.0) or 0.0), 6)

        plan_artifact: dict[str, Any] | None = None
        if self._conversation_mode == ConversationMode.PLAN and turn.text.strip():
            artifact = build_plan_artifact(
                session_id=self._session_id,
                turn_id="",
                goal=prompt,
                assistant_text=turn.text,
            )
            plan_artifact = artifact.to_event_payload()

        result = PrintRunResult(
            text=turn.text,
            session_id=self._session_id,
            is_error=False,
            terminal_reason=getattr(turn, "terminal_reason", "end_turn"),
            duration_ms=elapsed,
            num_turns=getattr(turn, "num_turns", 0),
            input_tokens=turn.input_tokens,
            output_tokens=turn.output_tokens,
            cache_read_tokens=turn.cache_read_tokens,
            cache_creation_tokens=turn.cache_creation_tokens,
            iterations=getattr(turn, "iterations", []),
            total_cost_usd=cost,
            permission_denials=list(getattr(turn, "permission_denials", [])),
            plan_artifact=plan_artifact,
        )

        # Budget check — warn but don't retroactively fail (already ran)
        if self._max_budget_usd is not None and cost > self._max_budget_usd:
            import sys as _sys

            print(
                f"[warn] cost ${cost:.4f} exceeded --max-budget-usd ${self._max_budget_usd:.4f}",
                file=_sys.stderr,
            )

        self._output_result(result)
        return result

    def _output_result(self, result: PrintRunResult) -> None:
        fmt = self._output_format

        if fmt == "text":
            self._sink(result.text)
            if result.plan_artifact is not None:
                self._sink("")
                self._sink(render_plan_artifact_text(result.plan_artifact))

        elif fmt == "json":
            payload = {
                "type": "result",
                "subtype": "success" if not result.is_error else "error",
                "is_error": result.is_error,
                "session_id": result.session_id,
                "result": result.text,
                "terminal_reason": result.terminal_reason,
                "duration_ms": result.duration_ms,
                "num_turns": result.num_turns,
                "total_cost_usd": result.total_cost_usd,
                "usage": {
                    "input_tokens": result.input_tokens,
                    "output_tokens": result.output_tokens,
                    "cache_read_input_tokens": result.cache_read_tokens,
                    "cache_creation_input_tokens": result.cache_creation_tokens,
                    "iterations": result.iterations,
                },
                "permission_denials": result.permission_denials,
            }
            if result.plan_artifact is not None:
                payload["plan_artifact"] = result.plan_artifact
            self._sink(json.dumps(payload, indent=2))

        elif fmt == "stream-json":
            if result.plan_artifact is not None:
                self._emit({"type": "plan_artifact", **result.plan_artifact})
            # The final result event
            self._emit(_result_payload(result))
        elif fmt == "codex-json":
            item: dict[str, Any] = {
                "id": "item_0",
                "type": "agent_message",
                "text": result.text,
            }
            if result.plan_artifact is not None:
                item["plan_artifact"] = result.plan_artifact
            self._sink(json.dumps({"type": "item.completed", "item": item}))
            self._sink(
                json.dumps(
                    {
                        "type": "turn.completed",
                        "usage": {
                            "input_tokens": result.input_tokens,
                            "cached_input_tokens": result.cache_read_tokens,
                            "output_tokens": result.output_tokens,
                            "reasoning_output_tokens": 0,
                        },
                        "session_id": result.session_id,
                        "duration_ms": result.duration_ms,
                        "is_error": result.is_error,
                    }
                )
            )


def _result_payload(result: PrintRunResult) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "type": "result",
        "subtype": "success" if not result.is_error else "error",
        "is_error": result.is_error,
        "result": result.text,
        "terminal_reason": result.terminal_reason,
        "duration_ms": result.duration_ms,
        "num_turns": result.num_turns,
        "total_cost_usd": result.total_cost_usd,
        "usage": {
            "input_tokens": result.input_tokens,
            "output_tokens": result.output_tokens,
            "cache_read_input_tokens": result.cache_read_tokens,
            "cache_creation_input_tokens": result.cache_creation_tokens,
            "iterations": result.iterations,
        },
        "permission_denials": result.permission_denials,
    }
    if result.plan_artifact is not None:
        payload["plan_artifact"] = result.plan_artifact
    return payload
