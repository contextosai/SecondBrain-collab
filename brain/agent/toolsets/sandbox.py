"""Safe code execution tools with artifact capture."""

from __future__ import annotations

import hashlib
import sys
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from brain.runtime.contracts import ArtifactRef
from brain.workflows.executor import SandboxedExecutor

if TYPE_CHECKING:
    from brain.agent.tools import AgentToolRegistry


_LANGUAGE_SUFFIX = {
    "python": ".py",
    "bash": ".sh",
    "javascript": ".js",
}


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

    if language == "python":
        command = f"{sys.executable} {script_path.name}"
    elif language == "bash":
        command = f"/bin/bash {script_path.name}"
    else:
        command = f"node {script_path.name}"

    executor = SandboxedExecutor(
        allowed_cwd=run_dir, timeout_s=int(arguments.get("timeout_s") or 60)
    )
    result = executor.execute(command, cwd=run_dir)

    artifacts = [str(script_path)]
    raw_artifacts = arguments.get("artifact_paths") or []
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
        "returncode": result.returncode,
        "stdout": result.stdout,
        "stderr": result.stderr,
        "timed_out": result.timed_out,
        "denied": result.denied,
        "artifacts": sorted(set(artifacts)),
        "artifact_refs": [_artifact_ref(Path(item)) for item in sorted(set(artifacts))],
        "cwd": str(run_dir),
    }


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
