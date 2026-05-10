"""Docker-based sandbox for isolated code execution."""

from __future__ import annotations

import logging
import shutil

from brain.sandbox.models import SandboxResult

logger = logging.getLogger(__name__)


def docker_available() -> bool:
    """Check if Docker daemon is reachable."""
    if shutil.which("docker") is None:
        return False
    try:
        import docker

        client = docker.from_env()
        client.ping()
        return True
    except Exception:
        return False


class DockerSandbox:
    """Execute code inside an ephemeral Docker container.

    Uses the ``docker`` Python SDK to spin up a short-lived container,
    pipe code to ``python -c``, and capture stdout/stderr.
    """

    def __init__(
        self,
        image: str = "python:3.12-slim",
        timeout: int = 30,
        mem_limit: str = "256m",
    ):
        self.image = image
        self.timeout = timeout
        self.mem_limit = mem_limit
        self._client = None

    def _ensure_client(self):
        if self._client is None:
            import docker

            self._client = docker.from_env()
        return self._client

    def run(self, code: str, stdin: str | None = None) -> SandboxResult:
        """Execute *code* in a fresh container and return the result."""
        client = self._ensure_client()

        command = ["python", "-c", code]
        timed_out = False

        container = None
        try:
            container = client.containers.run(
                self.image,
                command,
                stdin_open=bool(stdin),
                detach=True,
                mem_limit=self.mem_limit,
                network_mode="none",
                read_only=True,
                tmpfs={"/tmp": "size=64m"},
            )
            try:
                result = container.wait(timeout=self.timeout)
                exit_code = int(result.get("StatusCode", -1))
            except Exception:
                # container.wait() raises on timeout; treat any wait failure as timeout
                timed_out = True
                exit_code = -1
                try:
                    container.kill()
                except Exception:
                    pass

            stdout = container.logs(stdout=True, stderr=False).decode("utf-8", errors="replace")
            stderr = container.logs(stdout=False, stderr=True).decode("utf-8", errors="replace")

            return SandboxResult(
                stdout=stdout,
                stderr=stderr,
                exit_code=exit_code,
                timed_out=timed_out,
                backend="docker",
            )

        except Exception as exc:
            logger.error("Docker sandbox execution failed: %s", exc)
            return SandboxResult(
                stdout="",
                stderr=f"Docker sandbox error: {exc}",
                exit_code=-1,
                timed_out=False,
                backend="docker",
            )
        finally:
            if container is not None:
                try:
                    container.remove(force=True)
                except Exception:
                    logger.warning("Failed to remove Docker container; it may need manual cleanup")
