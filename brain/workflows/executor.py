"""Sandboxed command execution for workflow and tool runtimes."""

from __future__ import annotations

import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


DENIED_COMMANDS: tuple[str, ...] = (
    "rm -rf",
    "dd ",
    "mkfs",
    "shutdown",
    "reboot",
    "format ",
    "drop table",
    "drop database",
    "> /dev/sd",
    ":(){ ",
)

MAX_OUTPUT_BYTES = 10240  # 10KB


@dataclass
class ExecutionResult:
    command: str
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False
    denied: bool = False
    deny_reason: str = ""

    def to_dict(self) -> dict:
        payload = {
            "command": self.command,
            "returncode": self.returncode,
            "stdout": self.stdout,
            "stderr": self.stderr,
        }
        if self.timed_out:
            payload["timed_out"] = True
        if self.denied:
            payload["denied"] = True
            payload["deny_reason"] = self.deny_reason
        return payload


class SandboxedExecutor:
    """Execute shell commands with a narrow deny-list and bounded output."""

    def __init__(
        self,
        allowed_cwd: Optional[Path] = None,
        timeout_s: int = 30,
        extra_denied: Optional[list[str]] = None,
    ):
        self.allowed_cwd = allowed_cwd
        self.timeout_s = timeout_s
        self._denied = list(DENIED_COMMANDS)
        if extra_denied:
            self._denied.extend(extra_denied)

    def check_command(self, command: str) -> Optional[str]:
        """Check if a command is denied. Returns deny reason or None."""
        lower = command.lower().strip()
        for pattern in self._denied:
            if pattern in lower:
                return f"Blocked command pattern: {pattern.strip()}"
        return None

    def execute(
        self,
        command: str,
        cwd: Optional[Path] = None,
        timeout_s: Optional[int] = None,
    ) -> ExecutionResult:
        """Execute a shell command with safety checks."""
        deny_reason = self.check_command(command)
        if deny_reason:
            return ExecutionResult(
                command=command,
                returncode=-1,
                stdout="",
                stderr=deny_reason,
                denied=True,
                deny_reason=deny_reason,
            )

        working_dir = cwd or self.allowed_cwd
        if working_dir and not working_dir.is_dir():
            return ExecutionResult(
                command=command,
                returncode=-1,
                stdout="",
                stderr=f"Working directory does not exist: {working_dir}",
            )

        effective_timeout = timeout_s or self.timeout_s
        try:
            result = subprocess.run(
                shlex.split(command),
                shell=False,
                capture_output=True,
                text=True,
                timeout=effective_timeout,
                cwd=str(working_dir) if working_dir else None,
            )
            stdout = result.stdout[:MAX_OUTPUT_BYTES]
            stderr = result.stderr[:MAX_OUTPUT_BYTES]
            if len(result.stdout) > MAX_OUTPUT_BYTES:
                stdout += "\n...[output truncated]"
            if len(result.stderr) > MAX_OUTPUT_BYTES:
                stderr += "\n...[output truncated]"
            return ExecutionResult(
                command=command,
                returncode=result.returncode,
                stdout=stdout,
                stderr=stderr,
            )
        except subprocess.TimeoutExpired:
            return ExecutionResult(
                command=command,
                returncode=-1,
                stdout="",
                stderr=f"Command timed out after {effective_timeout}s",
                timed_out=True,
            )
        except Exception as exc:
            return ExecutionResult(
                command=command,
                returncode=-1,
                stdout="",
                stderr=str(exc),
            )
