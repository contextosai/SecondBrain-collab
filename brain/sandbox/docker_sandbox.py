"""Docker-based sandbox for isolated code execution."""

from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path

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
        return self._run_container(["python", "-c", code], stdin=stdin)

    def run_script(
        self,
        *,
        command: list[str],
        working_dir: Path,
        stdin: str | None = None,
        network_mode: str = "none",
    ) -> SandboxResult:
        """Execute a script from *working_dir* mounted at ``/workspace``."""
        return self._run_container(
            command,
            stdin=stdin,
            volumes={str(working_dir): {"bind": "/workspace", "mode": "rw"}},
            working_dir="/workspace",
            user=_host_user(),
            network_mode=network_mode,
        )

    def _run_container(
        self,
        command: list[str],
        *,
        stdin: str | None = None,
        volumes: dict[str, dict[str, str]] | None = None,
        working_dir: str | None = None,
        user: str = "65534:65534",
        network_mode: str = "none",
    ) -> SandboxResult:
        """Execute *command* in a fresh container and return the result."""
        client = self._ensure_client()

        timed_out = False

        container = None
        try:
            container = client.containers.run(
                self.image,
                command,
                stdin_open=bool(stdin),
                detach=True,
                mem_limit=self.mem_limit,
                network_mode=network_mode,
                read_only=True,
                tmpfs={"/tmp": "rw,noexec,nosuid,size=64m,mode=1777"},
                cap_drop=["ALL"],
                security_opt=["no-new-privileges:true"],
                pids_limit=128,
                user=user,
                volumes=volumes,
                working_dir=working_dir,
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


def _host_user() -> str:
    if hasattr(os, "getuid") and hasattr(os, "getgid"):
        return f"{os.getuid()}:{os.getgid()}"
    return "65534:65534"
