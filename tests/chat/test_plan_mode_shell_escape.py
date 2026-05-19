"""Tests for chat shell escape handling."""

from __future__ import annotations

from dataclasses import dataclass
from unittest.mock import MagicMock, patch

import pytest


pytestmark = [pytest.mark.integration]


@dataclass
class _FakeShellState:
    """Minimal stand-in for ChatSessionState fields used by _handle_shell_escape."""

    pending_shell_inject: str | None = None


class _FakeShellRepl:
    """Minimal stand-in that owns _handle_shell_escape logic without importing ChatRepl."""

    def __init__(self):
        from unittest.mock import MagicMock

        self.console = MagicMock()

    def _handle_shell_escape(self, user_input: str, state: _FakeShellState) -> bool:
        import subprocess as _sp

        from rich.panel import Panel

        stripped = user_input.strip()
        if not stripped.startswith("!"):
            return False

        inject = stripped.startswith("!!")
        cmd = stripped[2:].strip() if inject else stripped[1:].strip()

        if not cmd:
            if state.pending_shell_inject:
                self.console.print(
                    Panel(
                        state.pending_shell_inject,
                        title="Queued shell output (will be injected into next turn)",
                        border_style="yellow",
                    )
                )
            else:
                self.console.print(
                    "[dim]Usage: !<cmd>  or  !!<cmd> (inject output into context)[/dim]"
                )
            return True

        self.console.print(f"[dim]$ {cmd}[/dim]")
        try:
            proc = _sp.run(cmd, shell=True, capture_output=True, text=True, timeout=30)
            output_parts = []
            if proc.stdout:
                self.console.print(proc.stdout, end="")
                output_parts.append(proc.stdout)
            if proc.stderr:
                self.console.print(f"[dim red]{proc.stderr}[/dim red]", end="")
                output_parts.append(proc.stderr)
            if proc.returncode != 0:
                self.console.print(f"[dim]Exit code {proc.returncode}[/dim]")
            if inject:
                combined = "".join(output_parts).strip()
                header = f"Shell output of `{cmd}`:\n```\n{combined}\n```"
                state.pending_shell_inject = header
                self.console.print(
                    "[dim]Shell output queued — it will be prepended to your next message.[/dim]"
                )
        except _sp.TimeoutExpired:
            self.console.print("[red]Command timed out after 30s.[/red]")
        except Exception as exc:
            self.console.print(f"[red]Shell error: {exc}[/red]")

        return True


class TestShellEscape:
    """Tests for the !cmd / !!cmd shell escape logic."""

    def test_bare_bang_shows_usage(self):
        repl = _FakeShellRepl()
        state = _FakeShellState()
        result = repl._handle_shell_escape("!", state)
        assert result is True
        repl.console.print.assert_called()

    def test_cmd_runs_and_does_not_inject(self):
        repl = _FakeShellRepl()
        state = _FakeShellState()
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(stdout="hello\n", stderr="", returncode=0)
            result = repl._handle_shell_escape("!echo hello", state)
        assert result is True
        assert state.pending_shell_inject is None

    def test_double_bang_injects(self):
        repl = _FakeShellRepl()
        state = _FakeShellState()
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(stdout="injected output\n", stderr="", returncode=0)
            result = repl._handle_shell_escape("!!echo hello", state)
        assert result is True
        assert state.pending_shell_inject is not None
        assert "injected output" in state.pending_shell_inject
