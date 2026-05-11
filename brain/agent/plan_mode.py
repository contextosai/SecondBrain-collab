"""Plan-mode callbacks for SecondBrain's agent harness.

When the REPL runs in ``PermissionMode.PLAN``, ``PlanModeCallbacks`` is
injected into the callback chain.  Before each tool call fires it renders
a proposed-plan panel and asks the user to approve or deny:

    [plan] About to run:
      1. read_file(path='brain/foo.py')
      2. write_file(path='brain/foo.py', content=...)
    Allow? [y/n/skip N] (y):

Key design decisions
--------------------
* **Non-interactive fallback**: if stdin is not a TTY (e.g. `--print` mode),
  only the explicit read allowlist is admitted.  Plan mode must never become
  implicit write approval because a human prompt cannot be rendered.
* **Batch awareness**: ``on_pre_tool_use`` is called *per-tool*, so we show
  the current tool's name/args, not an entire wave at once.  Full-wave
  preview is a future enhancement.
* **Denial tracking**: denied tool names are appended to ``_denied`` so the
  harness can surface them in ``TurnResult.permission_denials``.
* **Thread safety**: ``on_pre_tool_use`` may be called from worker threads
  (parallel waves).  The prompt is marshalled to the main thread via
  ``prompt_toolkit.application.run_in_terminal`` when available, otherwise
  it falls back to a plain ``input()`` call.
"""

from __future__ import annotations

import sys
import threading
from typing import Any

from brain.agent.callbacks import PreToolResult

try:
    from rich.console import Console
    from rich.panel import Panel

    HAS_RICH = True
except ImportError:
    HAS_RICH = False
    Console = None  # type: ignore
    Panel = None  # type: ignore

# Tools that are always allowed in plan mode — read-only and low-risk
_ALWAYS_ALLOW = frozenset(
    {
        "get_context_pack",
        "checklist_read",
        "local_search",
        "list_directory",
        "read_file",
        "search_vault",
        "search_notes",
        "search_web_cached",
        "worker_check",
        "worker_list",
        "workspace_glob",
        "workspace_list",
        "workspace_read",
        "workspace_search",
    }
)

_PROMPT_LOCK = threading.Lock()


class PlanModeCallbacks:
    """Intercepts each tool call and prompts the user for approval.

    Parameters
    ----------
    console:
        Rich ``Console`` for formatted output.  If *None*, plain ``print``
        is used.
    always_allow_reads:
        When *True* (default), read-only tools in ``_ALWAYS_ALLOW`` skip the
        confirmation prompt.
    auto_approve:
        When *True*, every tool is approved without prompting (useful for
        tests or ``--print`` mode).
    """

    def __init__(
        self,
        console: Any = None,
        always_allow_reads: bool = True,
        auto_approve: bool = False,
    ) -> None:
        self._console = console
        self._always_allow_reads = always_allow_reads
        self._auto_approve = auto_approve
        self._denied: list[str] = []
        self._approved: list[str] = []

    # ------------------------------------------------------------------ #
    # Public result accessors
    # ------------------------------------------------------------------ #

    @property
    def denied(self) -> list[str]:
        """Tool names denied by the user this turn."""
        return list(self._denied)

    def reset(self) -> None:
        """Clear denial/approval logs between turns."""
        self._denied.clear()
        self._approved.clear()

    # ------------------------------------------------------------------ #
    # Callback protocol (only the relevant hooks are non-trivial)
    # ------------------------------------------------------------------ #

    def on_pre_tool_use(self, name: str, arguments: dict[str, Any]) -> PreToolResult:
        """Gate every tool call through the plan-mode prompt."""
        # Read-only tools — fast path
        if self._always_allow_reads and name in _ALWAYS_ALLOW:
            self._approved.append(name)
            return PreToolResult(allow=True)

        # Explicit yes-to-all from an interactive prompt.
        if self._auto_approve:
            self._approved.append(name)
            return PreToolResult(allow=True)

        # Non-interactive plan mode stays read-only.  Tools outside the small
        # allowlist are denied here even if the registry would later reject
        # write arguments, because there is no human available to approve.
        if not sys.stdin.isatty():
            self._denied.append(name)
            return PreToolResult(
                allow=False,
                reason=f"Plan mode cannot confirm {name!r} without an interactive TTY",
            )

        # Render the proposal and prompt
        allowed = self._prompt_user(name, arguments)
        if allowed:
            self._approved.append(name)
            return PreToolResult(allow=True)
        else:
            self._denied.append(name)
            return PreToolResult(
                allow=False,
                reason=f"User denied {name!r} in plan mode",
            )

    # Minimal stubs so CompositeCallbacks doesn't error
    def on_turn_start(self, session_id: str, turn_number: int) -> None:
        self.reset()

    def on_thinking(self, text: str) -> None:
        pass

    def on_tool_call(self, name: str, arguments: dict[str, Any]) -> None:
        pass

    def on_tool_result(self, name: str, result: dict[str, Any]) -> None:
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
        _ = (input_tokens, output_tokens, metadata)
        pass

    def on_write_confirm(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        diff: str | None = None,
    ) -> bool:
        _ = (tool_name, arguments, diff)
        return False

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
        self, original_count: int, compacted_count: int, tokens_saved: int
    ) -> None:
        pass

    def on_tool_validation_error(self, tool_name: str, errors: list[str], attempt: int) -> None:
        pass

    def on_tool_selected(self, total_tools: int, selected_tools: int, query: str) -> None:
        pass

    def on_step_progress(self, step_id: str, description: str, status: str, wave: int) -> None:
        pass

    def on_loop_warning(self, payload: dict[str, Any]) -> None:
        pass

    # ------------------------------------------------------------------ #
    # Private helpers
    # ------------------------------------------------------------------ #

    def _prompt_user(self, name: str, arguments: dict[str, Any]) -> bool:
        """Render the tool proposal and return True if the user approves."""
        with _PROMPT_LOCK:
            return self._do_prompt(name, arguments)

    def _do_prompt(self, name: str, arguments: dict[str, Any]) -> bool:
        """Single-threaded inner prompt — called inside _PROMPT_LOCK."""
        args_preview = _format_args(arguments)

        if HAS_RICH and self._console is not None:
            body = f"[bold]{name}[/bold]({args_preview})"
            self._console.print(
                Panel(
                    body,
                    title="[yellow]plan mode[/yellow] — proposed tool call",
                    border_style="yellow",
                    padding=(0, 1),
                )
            )
            self._console.print(
                "[dim]Allow?  y = yes  n = no  a = yes-to-all  [y/n/a][/dim] ",
                end="",
            )
        else:
            print(f"\n[plan] {name}({args_preview})")
            print("Allow? [y/n/a] ", end="", flush=True)

        try:
            answer = _read_one_char()
            # echo the choice
            if HAS_RICH and self._console is not None:
                self._console.print(answer or "y")
            else:
                print(answer or "y")
        except (EOFError, KeyboardInterrupt):
            if HAS_RICH and self._console is not None:
                self._console.print("n")
            else:
                print("n")
            return False

        answer = (answer or "y").lower().strip()
        if answer == "a":
            self._auto_approve = True
            return True
        return answer not in ("n", "no", "skip")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _format_args(arguments: dict[str, Any], max_len: int = 120) -> str:
    """Compact one-line representation of tool arguments."""
    if not arguments:
        return ""
    parts: list[str] = []
    for k, v in list(arguments.items())[:4]:
        rv = repr(v)
        if len(rv) > 40:
            rv = rv[:37] + "..."
        parts.append(f"{k}={rv}")
    result = ", ".join(parts)
    if len(arguments) > 4:
        result += f", +{len(arguments) - 4}"
    if len(result) > max_len:
        result = result[:max_len] + "…"
    return result


def _read_one_char() -> str:
    """Read a single character from stdin without requiring Enter."""
    try:
        import termios
        import tty

        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        try:
            tty.setraw(fd)
            ch = sys.stdin.read(1)
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
        return ch
    except Exception:
        # Fallback: read a full line
        line = sys.stdin.readline().strip()
        return line[:1] if line else "y"
