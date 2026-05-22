"""Safe code execution tools with artifact capture."""

from __future__ import annotations

import hashlib
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from brain.runtime.contracts import ArtifactRef
from brain.sandbox.docker_sandbox import DockerSandbox
from brain.sandbox.models import SandboxResult
from brain.sandbox.router import LocalSandbox, SandboxUnavailableError, get_sandbox
from brain.workflows.executor import SandboxedExecutor

if TYPE_CHECKING:
    from brain.agent.tools import AgentToolRegistry


_LANGUAGE_SUFFIX = {
    "python": ".py",
    "bash": ".sh",
    "javascript": ".js",
}


@dataclass(frozen=True)
class _CommandSpec:
    local: str
    isolated: list[str]


def register_sandbox_tools(registry: "AgentToolRegistry") -> None:
    from brain.agent.tools import ToolSpec

    registry.tools["sandbox_run_code"] = ToolSpec(
        name="sandbox_run_code",
        description="Run Python, bash, or JavaScript in a sandboxed working directory with artifact capture.",  # noqa: E501
        parameters={
            "type": "object",
            "properties": {
                "language": {"type": "string", "enum": ["python", "bash", "javascript"]},
                "code": {"type": "string"},
                "timeout_s": {"type": "integer", "minimum": 1, "maximum": 180},
                "artifact_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Relative file paths to capture after execution",
                },
            },
            "required": ["language", "code"],
        },
        fn=lambda args: _sandbox_run_code(registry, args),
    )
    registry._write_tools.add("sandbox_run_code")


def _sandbox_run_code(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    language = str(arguments.get("language", "")).strip().lower()
    if language not in _LANGUAGE_SUFFIX:
        return {"error": f"Unsupported language: {language}"}
    code = str(arguments.get("code", ""))
    if not code.strip():
        return {"error": "code is required"}

    run_id = f"sandbox-{uuid.uuid4().hex[:8]}"
    run_dir = registry.settings.paths.state_dir.parent / "out" / "sandbox" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    script_path = run_dir / f"main{_LANGUAGE_SUFFIX[language]}"
    script_path.write_text(code, encoding="utf-8")

    timeout_s = int(arguments.get("timeout_s") or registry.settings.sandbox.timeout_s)
    result = _execute_sandboxed_code(
        registry=registry,
        language=language,
        code=code,
        run_dir=run_dir,
        script_path=script_path,
        timeout_s=timeout_s,
    )

    raw_artifacts = arguments.get("artifact_paths") or []
    artifacts = [str(script_path)]
    if isinstance(raw_artifacts, list):
        for item in raw_artifacts:
            candidate = (run_dir / str(item)).resolve()
            if (
                candidate.exists()
                and candidate.is_file()
                and run_dir.resolve() in candidate.parents
            ):
                artifacts.append(str(candidate))

    return {
        "run_id": run_id,
        "returncode": result.exit_code,
        "stdout": result.stdout,
        "stderr": result.stderr,
        "timed_out": result.timed_out,
        "denied": result.exit_code == -1 and bool(result.stderr),
        "sandbox_backend": result.backend,
        "artifacts": sorted(set(artifacts)),
        "artifact_refs": [_artifact_ref(Path(item)) for item in sorted(set(artifacts))],
        "cwd": str(run_dir),
    }


def _execute_sandboxed_code(
    *,
    registry: "AgentToolRegistry",
    language: str,
    code: str,
    run_dir: Path,
    script_path: Path,
    timeout_s: int,
) -> SandboxResult:
    sandbox_settings = registry.settings.sandbox
    backend = str(getattr(sandbox_settings, "backend", "docker"))
    command = _command_for_language(language, script_path.name)

    if backend == "local":
        return _run_local(command.local, run_dir=run_dir, timeout_s=timeout_s)

    try:
        sandbox = get_sandbox(
            backend,  # type: ignore[arg-type]
            timeout=timeout_s,
            mem_limit=str(getattr(sandbox_settings, "mem_limit", "256m")),
            image=str(getattr(sandbox_settings, "image", "python:3.12-slim")),
            fail_if_unavailable=bool(getattr(sandbox_settings, "fail_if_unavailable", True)),
        )
    except SandboxUnavailableError as exc:
        return SandboxResult(stdout="", stderr=str(exc), exit_code=-1, backend=backend)

    if isinstance(sandbox, DockerSandbox):
        return sandbox.run_script(command=command.isolated, working_dir=run_dir)
    if isinstance(sandbox, LocalSandbox):
        return _run_local(command.local, run_dir=run_dir, timeout_s=timeout_s)

    if language != "python":
        return SandboxResult(
            stdout="",
            stderr=f"{backend} sandbox only supports Python code through this tool",
            exit_code=-1,
            backend=backend,
        )
    return sandbox.run(code)


def _command_for_language(language: str, script_name: str) -> _CommandSpec:
    if language == "python":
        return _CommandSpec(
            local=f"{sys.executable} {script_name}",
            isolated=["python", script_name],
        )
    if language == "bash":
        return _CommandSpec(
            local=f"/bin/bash {script_name}",
            isolated=["/bin/bash", script_name],
        )
    return _CommandSpec(
        local=f"node {script_name}",
        isolated=["node", script_name],
    )


def _run_local(command: str, *, run_dir: Path, timeout_s: int) -> SandboxResult:
    executor = SandboxedExecutor(allowed_cwd=run_dir, timeout_s=timeout_s)
    result = executor.execute(command, cwd=run_dir)
    return SandboxResult(
        stdout=result.stdout,
        stderr=result.stderr,
        exit_code=result.returncode,
        timed_out=result.timed_out,
        backend="local",
    )


def _artifact_ref(path: Path) -> dict[str, Any]:
    raw = path.read_bytes() if path.exists() and path.is_file() else b""
    media_type = (
        "application/json"
        if path.suffix.lower() == ".json"
        else ("text/markdown" if path.suffix.lower() == ".md" else "text/plain")
    )
    return ArtifactRef(
        path=str(path),
        label=path.name,
        media_type=media_type,
        exists=path.exists(),
        size_bytes=len(raw),
        sha256=hashlib.sha256(raw).hexdigest() if raw else "",
    ).to_dict()
