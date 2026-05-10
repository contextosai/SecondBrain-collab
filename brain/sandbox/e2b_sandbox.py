"""E2B cloud sandbox backend (optional, for heavier workloads)."""

from __future__ import annotations

import logging
import os

from brain.sandbox.models import SandboxResult

logger = logging.getLogger(__name__)


def e2b_available() -> bool:
    """Check if E2B SDK is installed and API key is configured."""
    if not os.environ.get("E2B_API_KEY"):
        return False
    try:
        import e2b_code_interpreter  # noqa: F401

        return True
    except ImportError:
        return False


class E2BSandbox:
    """Execute code via the E2B cloud sandbox.

    Requires ``pip install e2b-code-interpreter`` and ``E2B_API_KEY`` env var.
    """

    def __init__(self, timeout: int = 30):
        self.timeout = timeout

    def run(self, code: str, stdin: str | None = None) -> SandboxResult:
        """Execute *code* in an E2B cloud sandbox and return the result."""
        try:
            from e2b_code_interpreter import Sandbox
        except ImportError:
            return SandboxResult(
                stdout="",
                stderr="E2B SDK not installed. Install with: pip install e2b-code-interpreter",
                exit_code=-1,
                backend="e2b",
            )

        try:
            sandbox = Sandbox(timeout=self.timeout)
            try:
                execution = sandbox.run_code(code)
                stdout_parts = []
                stderr_parts = []
                for log in execution.logs.stdout:
                    stdout_parts.append(log)
                for log in execution.logs.stderr:
                    stderr_parts.append(log)
                exit_code = 0 if execution.error is None else 1
                if execution.error:
                    stderr_parts.append(f"{execution.error.name}: {execution.error.value}")
                return SandboxResult(
                    stdout="\n".join(stdout_parts),
                    stderr="\n".join(stderr_parts),
                    exit_code=exit_code,
                    backend="e2b",
                )
            finally:
                try:
                    sandbox.kill()
                except Exception:
                    pass
        except TimeoutError as exc:
            logger.error("E2B sandbox timed out: %s", exc)
            return SandboxResult(
                stdout="",
                stderr="E2B sandbox timed out",
                exit_code=-1,
                timed_out=True,
                backend="e2b",
            )
        except Exception as exc:
            logger.error("E2B sandbox execution failed: %s", exc)
            return SandboxResult(
                stdout="",
                stderr=f"E2B sandbox error: {exc}",
                exit_code=-1,
                backend="e2b",
            )
