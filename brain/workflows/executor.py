"""Sandboxed command execution for workflow and tool runtimes."""

from __future__ import annotations

import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from brain.sandbox.policy import ExecutionIsolationPolicy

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
    """Execute commands after deterministic isolation-policy preflight."""

    def __init__(
        self,
        allowed_cwd: Optional[Path] = None,
        timeout_s: int = 30,
        extra_denied: Optional[list[str]] = None,
        isolation_policy: ExecutionIsolationPolicy | None = None,
    ):
        self.allowed_cwd = allowed_cwd
        self.timeout_s = timeout_s
        self._denied = list(DENIED_COMMANDS)
        if extra_denied:
            self._denied.extend(extra_denied)
        self.isolation_policy = isolation_policy or ExecutionIsolationPolicy.local_compat(
            allowed_cwd=allowed_cwd,
            denied_commands=tuple(self._denied),
            timeout_s=timeout_s,
            max_output_bytes=MAX_OUTPUT_BYTES,
        )

    def check_command(self, command: str) -> Optional[str]:
        """Check if a command is denied. Returns deny reason or None."""
        preflight = self.isolation_policy.command_preflight(command, cwd=self.allowed_cwd)
        if not preflight.allowed:
            return preflight.reason
        return None

    def execute(
        self,
        command: str,
        cwd: Optional[Path] = None,
        timeout_s: Optional[int] = None,
    ) -> ExecutionResult:
        """Execute a shell command with safety checks."""
        working_dir = cwd or self.allowed_cwd
        if working_dir and not working_dir.is_dir():
            return ExecutionResult(
                command=command,
                returncode=-1,
                stdout="",
                stderr=f"Working directory does not exist: {working_dir}",
            )

        preflight = self.isolation_policy.command_preflight(command, cwd=working_dir)
        if not preflight.allowed:
            return ExecutionResult(
                command=command,
                returncode=-1,
                stdout="",
                stderr=preflight.reason,
                denied=True,
                deny_reason=preflight.reason,
            )

        effective_timeout = timeout_s or self.timeout_s
        max_output_bytes = self.isolation_policy.max_output_bytes
        try:
            result = subprocess.run(
                shlex.split(command),
                shell=False,
                capture_output=True,
                text=True,
                timeout=effective_timeout,
                cwd=str(working_dir) if working_dir else None,
            )
            stdout = result.stdout[:max_output_bytes]
            stderr = result.stderr[:max_output_bytes]
            if len(result.stdout) > max_output_bytes:
                stdout += "\n...[output truncated]"
            if len(result.stderr) > max_output_bytes:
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
