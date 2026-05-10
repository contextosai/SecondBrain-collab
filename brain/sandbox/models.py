"""Shared data models for sandbox backends."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class SandboxResult:
    """Result of a sandboxed code execution."""

    stdout: str
    stderr: str
    exit_code: int
    timed_out: bool = False
    backend: str = "unknown"
