"""Sandbox backend router — pick the best available execution backend."""

from __future__ import annotations

import logging
import subprocess
import sys
from typing import Literal

from brain.sandbox.docker_sandbox import DockerSandbox, docker_available
from brain.sandbox.e2b_sandbox import E2BSandbox, e2b_available
from brain.sandbox.models import SandboxResult

logger = logging.getLogger(__name__)

SandboxBackend = Literal["docker", "e2b", "local"]


class LocalSandbox:
    """Unsandboxed local subprocess execution (fallback)."""

    def __init__(self, timeout: int = 30):
        self.timeout = timeout

    def run(self, code: str, stdin: str | None = None) -> SandboxResult:
        try:
            result = subprocess.run(
                [sys.executable, "-c", code],
                capture_output=True,
                text=True,
                timeout=self.timeout,
                input=stdin,
            )
            return SandboxResult(
                stdout=result.stdout,
                stderr=result.stderr,
                exit_code=result.returncode,
                backend="local",
            )
        except subprocess.TimeoutExpired:
            return SandboxResult(
                stdout="",
                stderr="Execution timed out",
                exit_code=-1,
                timed_out=True,
                backend="local",
            )
        except Exception as exc:
            return SandboxResult(
                stdout="",
                stderr=str(exc),
                exit_code=-1,
                backend="local",
            )


class SandboxUnavailableError(RuntimeError):
    """Raised when the requested sandbox backend is unavailable and fallback is disallowed."""


def get_sandbox(
    backend: SandboxBackend = "docker",
    *,
    timeout: int = 30,
    mem_limit: str = "256m",
    image: str = "python:3.12-slim",
    fail_if_unavailable: bool = False,
) -> LocalSandbox | DockerSandbox | E2BSandbox:
    """Return the appropriate sandbox backend.

    Falls back to LocalSandbox unless *fail_if_unavailable* is True, in which
    case a ``SandboxUnavailableError`` is raised when the requested backend
    cannot be reached.
    """
    if backend == "docker":
        if docker_available():
            return DockerSandbox(image=image, timeout=timeout, mem_limit=mem_limit)
        if fail_if_unavailable:
            raise SandboxUnavailableError(
                "Docker backend requested but Docker daemon is not reachable"
            )
        logger.warning("Docker not available; falling back to local (unsafe) execution")
        return LocalSandbox(timeout=timeout)

    if backend == "e2b":
        if e2b_available():
            return E2BSandbox(timeout=timeout)
        if fail_if_unavailable:
            raise SandboxUnavailableError(
                "E2B backend requested but E2B SDK is not installed or E2B_API_KEY is not set"
            )
        logger.warning("E2B not available; falling back to local (unsafe) execution")
        return LocalSandbox(timeout=timeout)

    return LocalSandbox(timeout=timeout)


__all__ = [
    "SandboxBackend",
    "SandboxUnavailableError",
    "LocalSandbox",
    "DockerSandbox",
    "E2BSandbox",
    "get_sandbox",
    "docker_available",
    "e2b_available",
    "SandboxResult",
]
