"""Agent execution callbacks for streaming and event handling."""

from __future__ import annotations

import getpass
import sys
import threading
from dataclasses import dataclass
from typing import Any, Callable, Protocol

from brain.agent_runtime.policy import PermissionPolicy
from brain.orchestrator.approvals import ApprovalStore

# Optional rich imports for terminal callbacks
try:
    from rich.console import Console
    from rich.live import Live
    from rich.spinner import Spinner

    HAS_RICH = True
except ImportError:
    HAS_RICH = False
    Console = None  # type: ignore
    Spinner = None  # type: ignore
    Live = None  # type: ignore


class ReflectionResult:
    """Placeholder for type compatibility (actual class in thinking.py)."""

    reflection: str
    should_continue: bool
    suggested_action: str | None
    confidence: float


@dataclass(frozen=True)
class PreToolResult:
    """Result of a pre-tool-use hook evaluation.

    Returned by ``on_pre_tool_use`` to control whether a tool call proceeds
    and optionally modify its arguments before execution.
    """

    allow: bool = True
    arguments: dict[str, Any] | None = None  # None = keep original arguments
    reason: str | None = None  # Explanation when blocked


class AgentCallbacks(Protocol):
    """
    Protocol for agent execution callbacks.

    Implement this protocol to receive events during agent execution.
    Events are emitted at key points in the agent lifecycle.

    **Parallel tool waves:** Independent READ_ONLY tools may run concurrently. Callbacks
    such as ``on_pre_tool_use``, ``on_tool_call``, and ``on_tool_result`` may therefore be
    invoked from different worker threads in the same turn. Implementations must be
    thread-safe, or construct ``AgentHarness`` with
    ``serialize_parallel_pre_tool_callbacks=True`` to serialize the pre-tool hook across
    workers.
    """

    def on_turn_start(self, session_id: str, turn_number: int) -> None:
        """Called when a turn starts."""
        ...

    def on_thinking(self, text: str) -> None:
        """Called during thinking phase."""
        ...

    def on_tool_call(self, name: str, arguments: dict[str, Any]) -> None:
        """Called when a tool is invoked."""
        ...

    def on_tool_result(self, name: str, result: dict[str, Any]) -> None:
        """Called when a tool returns."""
        ...

    def on_tool_outcome(self, outcome: Any) -> None:
        """Called when a typed tool outcome is available for a tool call."""
        ...

    def on_reflection(self, result: Any) -> None:
        """Called after reflection."""
        ...

    def on_response(self, text: str) -> None:
        """Called when generating response text."""
        ...

    def on_turn_end(self, session_id: str) -> None:
        """Called when a turn completes."""
        ...

    def on_error(self, error: Exception) -> None:
        """Called when an error occurs."""
        ...

    def on_stream_chunk(self, chunk: str) -> None:
        """Called for each streaming chunk (if streaming enabled)."""
        ...

    def on_usage(self, input_tokens: int, output_tokens: int, **metadata: Any) -> None:
        """Called with token usage after a turn completes."""
        ...

    def on_write_confirm(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        diff: str | None = None,
    ) -> bool:
        """Called when a write tool needs user confirmation. Return True to allow."""
        ...

    def on_pre_tool_use(self, name: str, arguments: dict[str, Any]) -> PreToolResult:
        """Called before tool execution. Can block or modify arguments."""
        ...

    def on_post_tool_use(
        self, name: str, arguments: dict[str, Any], result: dict[str, Any]
    ) -> dict[str, Any]:
        """Called after tool execution. Can trigger side-effects or modify result."""
        ...

    def on_tool_batch(self, names: list[str], parallel: bool) -> None:
        """Called when a batch of tool calls is about to execute."""
        ...

    def on_turn_start_tools(self, tool_count: int) -> None:
        """Called at start of a tool-call batch with the number of tools."""
        ...

    def on_context_warning(self, warning: Any) -> None:
        """Called when context usage crosses a warning threshold."""
        ...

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
        """Called after automatic context compaction fires."""
        ...

    def on_tool_validation_error(self, tool_name: str, errors: list[str], attempt: int) -> None:
        """Called when tool argument validation fails; LLM will self-repair."""
        ...

    def on_tool_selected(self, total_tools: int, selected_tools: int, query: str) -> None:
        """Called after semantic tool selection to report how many tools were filtered."""
        ...

    def on_step_progress(self, step_id: str, description: str, status: str, wave: int) -> None:
        """Called by AgenticRuntime when each plan step starts or completes."""
        ...

    def on_loop_warning(self, payload: dict[str, Any]) -> None:
        """Called when the runtime detects a likely repeated agent loop."""
        ...


class NullCallbacks:
    """No-op implementation of AgentCallbacks."""

    def on_turn_start(self, session_id: str, turn_number: int) -> None:
        pass

    def on_thinking(self, text: str) -> None:
        pass

    def on_tool_call(self, name: str, arguments: dict[str, Any]) -> None:
        pass

    def on_tool_result(self, name: str, result: dict[str, Any]) -> None:
        pass

    def on_tool_outcome(self, outcome: Any) -> None:
        pass

    def on_reflection(self, result: Any) -> None:
        pass

    def on_response(self, text: str) -> None:
        pass

    def on_turn_end(self, session_id: str) -> None:
        pass

    def on_error(self, error: Exception) -> None:
        pass

    def on_stream_chunk(self, chunk: str) -> None:
        pass

    def on_usage(self, input_tokens: int, output_tokens: int, **metadata: Any) -> None:
        _ = metadata
        pass

    def on_write_confirm(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        diff: str | None = None,
    ) -> bool:
        _ = diff
        return False

    def on_pre_tool_use(self, name: str, arguments: dict[str, Any]) -> PreToolResult:
        return PreToolResult()

    def on_post_tool_use(
        self, name: str, arguments: dict[str, Any], result: dict[str, Any]
    ) -> dict[str, Any]:
        return result

    def on_tool_batch(self, names: list[str], parallel: bool) -> None:
        pass

    def on_turn_start_tools(self, tool_count: int) -> None:
        pass

    def on_context_warning(self, warning: Any) -> None:
        pass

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
        _ = (summary, preserved_messages, resume_cursor)
        pass

    def on_tool_validation_error(self, tool_name: str, errors: list[str], attempt: int) -> None:
        pass

    def on_tool_selected(self, total_tools: int, selected_tools: int, query: str) -> None:
        pass

    def on_step_progress(self, step_id: str, description: str, status: str, wave: int) -> None:
        pass

    def on_loop_warning(self, payload: dict[str, Any]) -> None:
        pass


class TerminalCallbacks:
    """
    Terminal-friendly callbacks with rich output (Claude Code style).

    Provides visual feedback during agent execution using
    spinners, step-progress lines, thinking traces, and turn summaries.
    """

    # Display-mode presets toggled via /verbose
    VERBOSE_OFF = "off"  # spinner only, no per-step detail
    VERBOSE_NORMAL = "normal"  # tool calls shown (default)
    VERBOSE_FULL = "full"  # tool calls + thinking + reflection
    WRITE_APPROVAL_AGENT_ID = "sb_chat"

    def __init__(
        self,
        console: Any = None,
        show_tool_calls: bool = True,
        show_thinking: bool = False,
        show_reflection: bool = False,
        quiet: bool = False,
        settings: Any = None,
        approval_store: ApprovalStore | None = None,
        cancel_fn: Callable[[], None] | None = None,
    ):
        if not HAS_RICH:
            raise ImportError(
                "rich is required for TerminalCallbacks. Install with: pip install rich"
            )
        self.console = console or Console()
        self.show_tool_calls = show_tool_calls
        self.show_thinking = show_thinking
        self.show_reflection = show_reflection
        self.quiet = quiet
        self.settings = settings
        self.approval_store = approval_store
        self.cancel_fn = cancel_fn
        self.permission_policy = (
            PermissionPolicy(settings.paths.db_path, approval_mode="safe")
            if settings is not None
            else None
        )
        self._approval_person_id = _default_person_id()
        self._live: Live | None = None
        self._current_spinner: Spinner | None = None
        self._stream_started: bool = False
        self._current_session_id: str | None = None
        # Live turn progress tracking
        self._step_index: int = 0
        self._total_steps: int = 0
        self._step_start_time: float = 0.0
        # Turn-level metrics (reset each turn)
        self._turn_start_time: float = 0.0
        self._turn_tool_count: int = 0
        self._turn_thinking_chars: int = 0

        # Token velocity tracking (streaming tokens/sec)
        self._stream_chunk_count: int = 0
        self._stream_first_chunk_time: float = 0.0

        # Ticker thread (started per-turn, stopped when spinner stops)
        self._ticker_stop: threading.Event = threading.Event()
        self._ticker_thread: threading.Thread | None = None

        # Transport phase label (set by ChatTransport via set_phase()).
        # Read by the ticker loop so the spinner text reflects the current
        # transport phase: connecting / streaming / thinking / tool_running /
        # recovering.  Default is empty → ticker uses the legacy "Thinking…"
        # text so behavior is unchanged when ChatTransport is not in use.
        self._phase: str = ""
        self._phase_detail: str = ""

    # ------------------------------------------------------------------
    # Verbose-mode helpers (called from /verbose command)
    # ------------------------------------------------------------------

    def set_verbose(self, mode: str) -> None:
        """Set display verbosity: 'off', 'normal', or 'full'."""
        if mode == self.VERBOSE_OFF:
            self.show_tool_calls = False
            self.show_thinking = False
            self.show_reflection = False
        elif mode == self.VERBOSE_FULL:
            self.show_tool_calls = True
            self.show_thinking = True
            self.show_reflection = True
        else:  # normal
            self.show_tool_calls = True
            self.show_thinking = False
            self.show_reflection = False

    @property
    def verbose_mode(self) -> str:
        if self.show_thinking and self.show_reflection:
            return self.VERBOSE_FULL
        if not self.show_tool_calls:
            return self.VERBOSE_OFF
        return self.VERBOSE_NORMAL

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_turn_start(self, session_id: str, turn_number: int) -> None:
        import time as _time

        self._current_session_id = session_id
        self._stream_started = False
        self._turn_start_time = _time.monotonic()
        self._turn_tool_count = 0
        self._turn_thinking_chars = 0
        self._stream_chunk_count = 0
        self._stream_first_chunk_time = 0.0
        # Reset transport phase — the previous turn's phase should not
        # leak into the next turn's spinner text.
        self._phase = ""
        self._phase_detail = ""
        if self.quiet:
            return
        self._start_spinner("Thinking...")
        self._start_ticker()

    def on_thinking(self, text: str) -> None:
        if self.quiet:
            return
        self._turn_thinking_chars += len(text)
        if not self.show_thinking:
            # Even when hidden, show a one-line hint that thinking happened
            self._update_spinner(f"Thinking... ({len(text):,} chars)")
            return
        self._stop_spinner()
        # Show collapsible thinking trace — truncate very long blocks
        lines = text.splitlines()
        if len(lines) <= 12:
            for line in lines:
                self.console.print(f"[dim italic]  | {line}[/dim italic]")
        else:
            for line in lines[:5]:
                self.console.print(f"[dim italic]  | {line}[/dim italic]")
            self.console.print(
                f"[dim italic]  | ... ({len(lines) - 10} more lines) ...[/dim italic]"
            )
            for line in lines[-5:]:
                self.console.print(f"[dim italic]  | {line}[/dim italic]")
        self.console.print()  # blank line separator

    def on_tool_call(self, name: str, arguments: dict[str, Any]) -> None:
        import time as _time

        self._step_index += 1
        self._turn_tool_count += 1
        self._step_start_time = _time.monotonic()
        if self.quiet:
            return
        progress = (
            f"Step {self._step_index}/{self._total_steps} — {name}"
            if self._total_steps > 0
            else f"Using {name}..."
        )
        self._update_spinner(progress)
        if self.show_tool_calls:
            # Show tool name with key argument values
            key_args = {k: v for k, v in list(arguments.items())[:2]}
            args_str = ", ".join(
                f"{k}={v!r}" if len(repr(v)) < 40 else f"{k}=..." for k, v in key_args.items()
            )
            step_label = (
                f"[cyan]{self._step_index}/{self._total_steps}[/cyan] "
                if self._total_steps > 0
                else ""
            )
            self.console.print(f"  {step_label}[dim]{name}({args_str})[/dim]")

    def on_tool_result(self, name: str, result: dict[str, Any]) -> None:
        import time as _time

        if self.quiet:
            return
        elapsed = _time.monotonic() - self._step_start_time if self._step_start_time else 0
        if "error" in result:
            self.console.print(f"  [red]x {name}: {result['error']}[/red]")
        elif self.show_tool_calls:
            summary = self._summarize_result(result)
            elapsed_str = f" ({elapsed:.1f}s)" if elapsed > 0.1 else ""
            self.console.print(f"  [dim green]done[/dim green] [dim]{summary}{elapsed_str}[/dim]")

        # Inline diff display for file-write tools.
        # When the agent writes or edits a file, render a compact unified diff
        # so the user can immediately see what changed — Claude Code style.
        if name in {"write_file", "edit_file", "patch_file", "create_file"} and not self.quiet:
            self._render_file_diff(name, result)

    def on_tool_outcome(self, outcome: Any) -> None:
        _ = outcome

    def _render_file_diff(self, tool_name: str, result: dict[str, Any]) -> None:
        """Render a compact inline unified diff for file-write tool results.

        Handles both ``{"old_content": ..., "new_content": ...}`` and
        ``{"path": ..., "written": ...}`` result shapes gracefully.
        """
        import difflib

        old_text: str = result.get("old_content") or result.get("before") or ""
        new_text: str = (
            result.get("new_content")
            or result.get("after")
            or result.get("written")
            or result.get("content")
            or ""
        )
        path: str = result.get("path") or result.get("file") or ""

        if not new_text:
            return

        old_lines = old_text.splitlines(keepends=True) if old_text else []
        new_lines = new_text.splitlines(keepends=True)

        diff = list(
            difflib.unified_diff(
                old_lines,
                new_lines,
                fromfile=f"a/{path}" if path else "before",
                tofile=f"b/{path}" if path else "after",
                lineterm="",
                n=3,
            )
        )

        if not diff:
            return

        MAX_DIFF_LINES = 60
        truncated = len(diff) > MAX_DIFF_LINES
        display_diff = diff[:MAX_DIFF_LINES]

        lines_out: list[str] = []
        for line in display_diff:
            if line.startswith("+++") or line.startswith("---"):
                lines_out.append(f"[bold]{line}[/bold]")
            elif line.startswith("+"):
                lines_out.append(f"[green]{line}[/green]")
            elif line.startswith("-"):
                lines_out.append(f"[red]{line}[/red]")
            elif line.startswith("@@"):
                lines_out.append(f"[cyan]{line}[/cyan]")
            else:
                lines_out.append(f"[dim]{line}[/dim]")

        if truncated:
            lines_out.append(f"[dim]  … {len(diff) - MAX_DIFF_LINES} more lines[/dim]")

        title = f"diff — {path}" if path else f"diff — {tool_name}"
        try:
            from rich.panel import Panel

            self.console.print(Panel("\n".join(lines_out), title=title, border_style="dim"))
        except Exception:
            for ln in lines_out:
                self.console.print(f"  {ln}")

    def on_reflection(self, result: Any) -> None:
        if self.quiet or not self.show_reflection:
            return
        self._stop_spinner()
        reflection_text = getattr(result, "reflection", str(result))
        # Show reflection in a panel for visual distinction
        lines = reflection_text.strip().splitlines()
        if len(lines) <= 6:
            display = reflection_text.strip()
        else:
            display = "\n".join(lines[:3]) + f"\n... ({len(lines) - 3} more lines)"
        self.console.print("[yellow]Reflection:[/yellow]")
        for line in display.splitlines():
            self.console.print(f"  [yellow dim]{line}[/yellow dim]")

    def on_response(self, text: str) -> None:
        self._stop_spinner()

    def on_turn_end(self, session_id: str) -> None:
        import time as _time

        self._stop_spinner()
        if self.quiet:
            return
        # Turn summary line (Claude Code style)
        elapsed = _time.monotonic() - self._turn_start_time if self._turn_start_time else 0
        parts: list[str] = []
        if self._turn_tool_count > 0:
            parts.append(f"{self._turn_tool_count} tool{'s' if self._turn_tool_count != 1 else ''}")
        if self._turn_thinking_chars > 0:
            parts.append(f"{self._turn_thinking_chars:,} chars thinking")
        if elapsed > 0.5:
            parts.append(f"{elapsed:.1f}s")
        # Token velocity — only meaningful when streaming produced chunks
        if self._stream_chunk_count > 5 and self._stream_first_chunk_time > 0.0:
            stream_duration = _time.monotonic() - self._stream_first_chunk_time
            if stream_duration > 0.1:
                tok_per_sec = self._stream_chunk_count / stream_duration
                parts.append(f"{tok_per_sec:.0f} tok/s")
        if parts:
            self.console.print(f"[dim]  ({' | '.join(parts)})[/dim]")

    def on_error(self, error: Exception) -> None:
        self._stop_spinner()
        if not self.quiet:
            self.console.print(f"[red]Error: {error}[/red]")

    def on_stream_chunk(self, chunk: str) -> None:
        import time as _time

        if not self.quiet:
            if not self._stream_started:
                self._stop_spinner()
                self.console.print("[bold green]assistant>[/bold green] ", end="")
                self._stream_started = True
                self._stream_first_chunk_time = _time.monotonic()
                self._stream_chunk_count = 0
            # markup=False: treat chunk as literal text (not Rich formatting directives)
            # highlight=False: skip syntax highlighting on streaming fragments
            self.console.print(chunk, end="", markup=False, highlight=False)
            self.console.file.flush()
        # Track regardless of quiet mode so velocity is always available
        if self._stream_first_chunk_time == 0.0:
            self._stream_first_chunk_time = _time.monotonic()
        self._stream_chunk_count += 1

    def on_usage(self, input_tokens: int, output_tokens: int, **metadata: Any) -> None:
        _ = metadata
        if not self.quiet:
            self.console.print(f"[dim]tokens: ~{input_tokens:,} in / ~{output_tokens:,} out[/dim]")

    def on_write_confirm(
        self, tool_name: str, arguments: dict[str, Any], *, diff: str | None = None
    ) -> bool:
        self._stop_spinner()
        if (
            tool_name == "mcp_call_tool"
            and self.settings is not None
            and self.approval_store is not None
            and self._current_session_id
        ):
            from brain.mcp import MCPService
            from brain.mcp.approvals import MCPApprovalManager

            manager = MCPApprovalManager(
                service=MCPService(self.settings, event_log=None),
                approval_store=self.approval_store,
            )
            request = manager.build_request(
                session_id=self._current_session_id,
                server_id=str(arguments.get("server", "")).strip(),
                capability_name=str(arguments.get("tool", "")).strip(),
                arguments=dict(arguments.get("arguments") or {})
                if isinstance(arguments.get("arguments"), dict)
                else {},
            )
            resolution = manager.prompt_and_record(self.console, request)
            return resolution.approved
        pattern = self._write_approval_pattern(tool_name)
        if self.permission_policy is not None:
            decision = self.permission_policy.lookup_approval(
                pattern,
                agent_id=self.WRITE_APPROVAL_AGENT_ID,
                person_id=self._approval_person_id,
            )
            if decision == "allow":
                if not self.quiet:
                    self.console.print(
                        f"[green]Stored write rule allowed:[/green] {tool_name} "
                        "[dim](matched saved approval rule)[/dim]"
                    )
                return True
            if decision == "deny":
                if not self.quiet:
                    self.console.print(
                        f"[red]Stored write rule denied:[/red] {tool_name} "
                        "[dim](matched saved approval rule)[/dim]"
                    )
                return False

        self._render_write_approval_review(tool_name, arguments, diff=diff)
        decision = self._prompt_write_decision()
        if decision == "once":
            return True
        if decision in {"agent", "person", "global"} and self.permission_policy is not None:
            ok, message = self.permission_policy.remember_approval_rule(
                pattern,
                approve=True,
                scope=decision,
                agent_id=self.WRITE_APPROVAL_AGENT_ID,
                person_id=self._approval_person_id,
            )
            if not self.quiet:
                style = "green" if ok else "red"
                self.console.print(f"[{style}]{message}[/{style}]")
            return ok
        return False

    def _write_approval_pattern(self, tool_name: str) -> str:
        return f"sb.chat.repl.write:{str(tool_name or '').strip().lower()}"

    def _render_write_approval_review(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        diff: str | None = None,
    ) -> None:
        import json as _json

        args_preview = _json.dumps(arguments, indent=2, ensure_ascii=False, sort_keys=True)
        if len(args_preview) > 1000:
            args_preview = args_preview[:1000] + "\n..."
        self.console.print(f"\n[yellow]Write approval required:[/yellow] {tool_name}")
        self.console.print(
            "[bold]What happens:[/bold] Execute a write-capable tool call in this REPL session."
        )
        self.console.print(
            "[bold]Why approval is required:[/bold] This tool can modify local or external state."
        )
        self.console.print("[bold]Rule target options:[/bold] once, agent, person, global")
        self.console.print("[bold]Arguments:[/bold]")
        self.console.print(args_preview, markup=False, highlight=False)
        if diff:
            from brain.agent.diff_preview import colorize_diff, truncate_diff

            self.console.print("[bold]Diff preview:[/bold]")
            self.console.print(
                colorize_diff(truncate_diff(diff)),
                markup=False,
                highlight=False,
            )

    def _prompt_write_decision(self) -> str:
        if not sys.stdin.isatty():
            return "deny"

        self.console.print(
            "[dim]Approve once [o], allow for agent [a], allow for person [p], allow globally [g], deny [n][/dim] ",  # noqa: E501
            end="",
        )
        try:
            answer = _read_one_char()
            self.console.print(answer or "n")
        except (KeyboardInterrupt, EOFError):
            self.console.print("n")
            return "deny"

        normalized = (answer or "n").strip().lower()
        mapping = {
            "o": "once",
            "y": "once",
            "a": "agent",
            "p": "person",
            "g": "global",
            "n": "deny",
        }
        return mapping.get(normalized, "deny")

    def on_pre_tool_use(self, name: str, arguments: dict[str, Any]) -> PreToolResult:
        return PreToolResult()

    def on_post_tool_use(
        self, name: str, arguments: dict[str, Any], result: dict[str, Any]
    ) -> dict[str, Any]:
        return result

    def on_tool_batch(self, names: list[str], parallel: bool) -> None:
        if self.quiet:
            return
        mode = "parallel" if parallel else "sequential"
        self.console.print(f"[dim]  batch: {len(names)} tools ({mode})[/dim]")

    def on_turn_start_tools(self, tool_count: int) -> None:
        self._step_index = 0
        self._total_steps = tool_count
        self._step_start_time = 0.0

    def on_context_warning(self, warning: Any) -> None:
        if self.quiet:
            return
        msg = getattr(warning, "message", str(warning))
        level = getattr(warning, "level", "warning")
        style = "red" if level == "critical" else "yellow"
        self.console.print(f"[{style}]{msg}[/{style}]")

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
        _ = (summary, preserved_messages, resume_cursor)
        if self.quiet:
            return
        self.console.print(
            f"[dim cyan]  [compact] {original_count}→{compacted_count} messages, "
            f"~{tokens_saved:,} tokens freed[/dim cyan]"
        )

    def on_tool_validation_error(self, tool_name: str, errors: list[str], attempt: int) -> None:
        if self.quiet:
            return
        self.console.print(
            f"  [yellow]⚠ arg validation failed for {tool_name} (attempt {attempt}): "
            f"{errors[0] if errors else 'unknown'}[/yellow]"
        )

    def on_tool_selected(self, total_tools: int, selected_tools: int, query: str) -> None:
        if self.quiet or not self.show_tool_calls:
            return
        if selected_tools < total_tools:
            self.console.print(
                f"[dim]  [tool-select] {selected_tools}/{total_tools} tools selected for query[/dim]"  # noqa: E501
            )

    def on_step_progress(self, step_id: str, description: str, status: str, wave: int) -> None:
        if self.quiet:
            return
        icon = {"running": "►", "completed": "✓", "failed": "✗", "blocked": "○"}.get(status, "·")
        color = {"completed": "green", "failed": "red", "blocked": "dim", "running": "cyan"}.get(
            status, "white"
        )
        self.console.print(f"  [{color}]{icon}[/{color}] [dim]{step_id}[/dim]: {description[:80]}")

    def on_loop_warning(self, payload: dict[str, Any]) -> None:
        if self.quiet:
            return
        status = str(payload.get("status") or "warning")
        style = "red" if status == "blocked" else "yellow"
        tools = ", ".join(str(item) for item in payload.get("tool_names", []) or [])
        reason = str(payload.get("reason") or "Repeated tool-call cycle detected.")
        suffix = f" ({tools})" if tools else ""
        self.console.print(f"[{style}]loop guard: {reason}{suffix}[/{style}]")

    def _start_spinner(self, message: str) -> None:
        """Start or update the spinner (TTY only)."""
        if not self.console.is_terminal:
            return  # No spinner in non-interactive / piped contexts
        if self._live is None:
            self._current_spinner = Spinner("dots", text=message)
            self._live = Live(self._current_spinner, console=self.console, refresh_per_second=10)
            self._live.start()
        else:
            self._update_spinner(message)

    def _update_spinner(self, message: str) -> None:
        """Update spinner message."""
        if self._current_spinner:
            self._current_spinner.update(text=message)

    def _stop_spinner(self) -> None:
        """Stop the spinner and any associated ticker/ESC threads."""
        self._stop_ticker()
        if self._live:
            self._live.stop()
            self._live = None
            self._current_spinner = None

    # ------------------------------------------------------------------
    # Elapsed-timer ticker
    # ------------------------------------------------------------------

    def _start_ticker(self) -> None:
        """Start the elapsed-time updater thread."""
        if not self.console.is_terminal:
            return
        self._ticker_stop.clear()
        self._ticker_thread = threading.Thread(target=self._ticker_loop, daemon=True)
        self._ticker_thread.start()

    def _stop_ticker(self) -> None:
        """Signal and join the ticker thread."""
        self._ticker_stop.set()
        if self._ticker_thread:
            self._ticker_thread.join(timeout=1.0)
            self._ticker_thread = None

    def _ticker_loop(self) -> None:
        """Update spinner text with elapsed seconds.

        Updates immediately at 0 s so the hint is visible from the start,
        then once per second until _ticker_stop is set.
        """
        import time as _t

        while True:
            elapsed = int(_t.monotonic() - self._turn_start_time)
            text = self._phase_label(elapsed)
            self._update_spinner(text)
            if self._ticker_stop.wait(1.0):
                break

    # ------------------------------------------------------------------
    # Transport phase integration
    # ------------------------------------------------------------------

    def set_phase(self, phase: str, detail: str = "") -> None:
        """Update the current transport phase.

        Called by :class:`brain.chat.transport.ChatTransport` when the
        transport layer observes a phase transition (e.g. connecting →
        streaming).  The next ticker tick picks up the new label.
        """
        self._phase = phase
        self._phase_detail = detail

    def _phase_label(self, elapsed: int) -> str:
        """Render spinner text for the current phase + elapsed time."""
        esc_hint = " (esc to interrupt)" if self.cancel_fn is not None else ""
        phase = self._phase
        detail = f" — {self._phase_detail}" if self._phase_detail else ""
        if phase == "connecting":
            return f"Connecting…{detail} ({elapsed}s)"
        if phase == "streaming":
            return f"Streaming…{detail}{esc_hint} ({elapsed}s)"
        if phase == "tool_running":
            return f"Running tool{detail}…{esc_hint} ({elapsed}s)"
        if phase == "recovering":
            return f"Recovering…{detail} ({elapsed}s)"
        # thinking / "" / unknown → legacy text.
        return f"Thinking…{esc_hint} ({elapsed}s)"

    def print_transport_notice(self, kind: str, primary: str, actual: str, reason: str) -> None:
        """Print a one-line visible transport notice.

        ``kind`` is ``"fallback"`` or ``"downgrade"``.  Never silent — the
        user must see when the provider chain took a non-default path.
        """
        self._stop_spinner()
        if kind == "downgrade":
            self.console.print(
                f"[yellow]⚠ model downgrade:[/yellow] [dim]{primary} → {actual} ({reason})[/dim]"
            )
        else:
            self.console.print(
                f"[yellow]⚠ provider fallback:[/yellow] [dim]{primary} → {actual} ({reason})[/dim]"
            )

    @staticmethod
    def _summarize_result(result: dict[str, Any], max_len: int = 60) -> str:
        """Create a brief summary of a tool result."""
        if "chunks" in result:
            return f"{len(result['chunks'])} chunks"
        if "items" in result:
            return f"{len(result['items'])} items"
        if "context_pack" in result:
            facts = result["context_pack"].get("relevant_facts", [])
            return f"{len(facts)} facts"
        if "sources" in result:
            return f"{len(result['sources'])} sources"
        if "ingested_count" in result:
            return f"ingested {result['ingested_count']}"

        # Generic summary
        summary = str(result)
        if len(summary) > max_len:
            return summary[:max_len] + "..."
        return summary


class CompositeCallbacks:
    """
    Combines multiple callback implementations.

    Events are forwarded to all registered callbacks.
    """

    def __init__(self, callbacks: list[AgentCallbacks] | None = None):
        self._callbacks = callbacks or []

    def add(self, callback: AgentCallbacks) -> None:
        """Add a callback implementation."""
        self._callbacks.append(callback)

    def remove(self, callback: AgentCallbacks) -> None:
        """Remove a callback implementation."""
        self._callbacks.remove(callback)

    def on_turn_start(self, session_id: str, turn_number: int) -> None:
        for cb in self._callbacks:
            try:
                cb.on_turn_start(session_id, turn_number)
            except Exception:
                pass

    def on_thinking(self, text: str) -> None:
        for cb in self._callbacks:
            try:
                cb.on_thinking(text)
            except Exception:
                pass

    def on_tool_call(self, name: str, arguments: dict[str, Any]) -> None:
        for cb in self._callbacks:
            try:
                cb.on_tool_call(name, arguments)
            except Exception:
                pass

    def on_tool_result(self, name: str, result: dict[str, Any]) -> None:
        for cb in self._callbacks:
            try:
                cb.on_tool_result(name, result)
            except Exception:
                pass

    def on_tool_outcome(self, outcome: Any) -> None:
        for cb in self._callbacks:
            try:
                cb.on_tool_outcome(outcome)
            except Exception:
                pass

    def on_reflection(self, result: Any) -> None:
        for cb in self._callbacks:
            try:
                cb.on_reflection(result)
            except Exception:
                pass

    def on_response(self, text: str) -> None:
        for cb in self._callbacks:
            try:
                cb.on_response(text)
            except Exception:
                pass

    def on_turn_end(self, session_id: str) -> None:
        for cb in self._callbacks:
            try:
                cb.on_turn_end(session_id)
            except Exception:
                pass

    def on_error(self, error: Exception) -> None:
        for cb in self._callbacks:
            try:
                cb.on_error(error)
            except Exception:
                pass

    def on_stream_chunk(self, chunk: str) -> None:
        for cb in self._callbacks:
            try:
                cb.on_stream_chunk(chunk)
            except Exception:
                pass

    def on_usage(self, input_tokens: int, output_tokens: int, **metadata: Any) -> None:
        for cb in self._callbacks:
            try:
                cb.on_usage(input_tokens, output_tokens, **metadata)
            except Exception:
                pass

    def on_write_confirm(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        diff: str | None = None,
    ) -> bool:
        for cb in self._callbacks:
            try:
                if cb.on_write_confirm(tool_name, arguments, diff=diff):
                    return True
            except Exception:
                pass
        return False

    def on_pre_tool_use(self, name: str, arguments: dict[str, Any]) -> PreToolResult:
        current_args = dict(arguments)
        for cb in self._callbacks:
            try:
                result = cb.on_pre_tool_use(name, current_args)
                if not result.allow:
                    return result
                if result.arguments is not None:
                    current_args = result.arguments
            except Exception:
                pass
        return PreToolResult(allow=True, arguments=current_args)

    def on_post_tool_use(
        self, name: str, arguments: dict[str, Any], result: dict[str, Any]
    ) -> dict[str, Any]:
        current = result
        for cb in self._callbacks:
            try:
                current = cb.on_post_tool_use(name, arguments, current)
            except Exception:
                pass
        return current

    def on_tool_batch(self, names: list[str], parallel: bool) -> None:
        for cb in self._callbacks:
            try:
                cb.on_tool_batch(names, parallel)
            except Exception:
                pass

    def on_turn_start_tools(self, tool_count: int) -> None:
        for cb in self._callbacks:
            try:
                cb.on_turn_start_tools(tool_count)
            except Exception:
                pass

    def on_context_warning(self, warning: Any) -> None:
        for cb in self._callbacks:
            try:
                cb.on_context_warning(warning)
            except Exception:
                pass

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
        _ = (summary, preserved_messages, resume_cursor)
        for cb in self._callbacks:
            try:
                cb.on_context_compacted(
                    original_count,
                    compacted_count,
                    tokens_saved,
                    summary=summary,
                    preserved_messages=preserved_messages,
                    resume_cursor=resume_cursor,
                )
            except Exception:
                pass

    def on_tool_validation_error(self, tool_name: str, errors: list[str], attempt: int) -> None:
        for cb in self._callbacks:
            try:
                cb.on_tool_validation_error(tool_name, errors, attempt)
            except Exception:
                pass

    def on_tool_selected(self, total_tools: int, selected_tools: int, query: str) -> None:
        for cb in self._callbacks:
            try:
                cb.on_tool_selected(total_tools, selected_tools, query)
            except Exception:
                pass

    def on_step_progress(self, step_id: str, description: str, status: str, wave: int) -> None:
        for cb in self._callbacks:
            try:
                cb.on_step_progress(step_id, description, status, wave)
            except Exception:
                pass

    def on_loop_warning(self, payload: dict[str, Any]) -> None:
        for cb in self._callbacks:
            try:
                cb.on_loop_warning(payload)
            except Exception:
                pass


class LoggingCallbacks:
    """
    Callbacks that log events for debugging/audit purposes.
    """

    def __init__(self, logger: Any = None):
        self._logger = logger
        self._events: list[dict[str, Any]] = []

    def on_turn_start(self, session_id: str, turn_number: int) -> None:
        self._log("turn_start", {"session_id": session_id, "turn_number": turn_number})

    def on_thinking(self, text: str) -> None:
        self._log("thinking", {"text": text[:200]})

    def on_tool_call(self, name: str, arguments: dict[str, Any]) -> None:
        self._log("tool_call", {"name": name, "arguments": arguments})

    def on_tool_result(self, name: str, result: dict[str, Any]) -> None:
        # Don't log full results to avoid bloat
        summary = {"name": name, "has_error": "error" in result}
        self._log("tool_result", summary)

    def on_tool_outcome(self, outcome: Any) -> None:
        self._log(
            "tool_outcome",
            {
                "tool_name": getattr(outcome, "tool_name", ""),
                "tool_call_id": getattr(outcome, "call_id", ""),
                "outcome_type": type(outcome).__name__,
            },
        )

    def on_reflection(self, result: Any) -> None:
        self._log("reflection", {"reflection": getattr(result, "reflection", str(result))[:200]})

    def on_response(self, text: str) -> None:
        self._log("response", {"length": len(text)})

    def on_turn_end(self, session_id: str) -> None:
        self._log("turn_end", {"session_id": session_id})

    def on_error(self, error: Exception) -> None:
        self._log("error", {"error": str(error), "type": type(error).__name__})

    def on_stream_chunk(self, chunk: str) -> None:
        # Don't log individual chunks
        pass

    def on_usage(self, input_tokens: int, output_tokens: int, **metadata: Any) -> None:
        payload = {"input_tokens": input_tokens, "output_tokens": output_tokens}
        payload.update(metadata)
        self._log("usage", payload)

    def on_write_confirm(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        diff: str | None = None,
    ) -> bool:
        self._log(
            "write_confirm_requested",
            {"tool_name": tool_name, "has_diff": bool(diff), "arguments": arguments},
        )
        return False

    def on_pre_tool_use(self, name: str, arguments: dict[str, Any]) -> PreToolResult:
        self._log("pre_tool_use", {"name": name})
        return PreToolResult()

    def on_post_tool_use(
        self, name: str, arguments: dict[str, Any], result: dict[str, Any]
    ) -> dict[str, Any]:
        self._log("post_tool_use", {"name": name, "has_error": "error" in result})
        return result

    def on_tool_batch(self, names: list[str], parallel: bool) -> None:
        self._log("tool_batch", {"names": names, "parallel": parallel})

    def on_turn_start_tools(self, tool_count: int) -> None:
        self._log("turn_start_tools", {"tool_count": tool_count})

    def on_context_warning(self, warning: Any) -> None:
        self._log("context_warning", {"warning": str(warning)})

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
        self._log(
            "context_compacted",
            {
                "original": original_count,
                "compacted": compacted_count,
                "tokens_saved": tokens_saved,
                "summary": summary,
                "preserved_messages": preserved_messages,
                "resume_cursor": resume_cursor,
            },
        )

    def on_tool_validation_error(self, tool_name: str, errors: list[str], attempt: int) -> None:
        self._log(
            "tool_validation_error", {"tool": tool_name, "errors": errors, "attempt": attempt}
        )

    def on_tool_selected(self, total_tools: int, selected_tools: int, query: str) -> None:
        self._log("tool_selected", {"total": total_tools, "selected": selected_tools})

    def on_step_progress(self, step_id: str, description: str, status: str, wave: int) -> None:
        self._log("step_progress", {"step_id": step_id, "status": status, "wave": wave})

    def on_loop_warning(self, payload: dict[str, Any]) -> None:
        self._log("loop_warning", dict(payload))

    def _log(self, event_type: str, data: dict[str, Any]) -> None:
        import time

        event = {"type": event_type, "timestamp": time.time(), **data}
        self._events.append(event)
        if self._logger:
            self._logger.debug(f"agent_event: {event}")

    def get_events(self) -> list[dict[str, Any]]:
        """Return all logged events."""
        return list(self._events)

    def clear_events(self) -> None:
        """Clear logged events."""
        self._events.clear()


def _default_person_id() -> str:
    try:
        user = getpass.getuser().strip()
    except Exception:
        user = ""
    return user or "local_cli"


def _read_one_char() -> str:
    try:
        return input().strip()
    except EOFError:
        raise
