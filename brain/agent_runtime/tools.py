"""Runtime tool registry with permission-aware execution."""

from __future__ import annotations

import asyncio
import json
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from brain.contracts import FunctionToolSpec as ToolSpec
from brain.agent_runtime.policy import PermissionPolicy
from brain.mutation_checkpoints import create_mutation_checkpoint
from brain.web.adk_search import ADKSearchClient, WebSearchUnavailableError


@dataclass(frozen=True)
class ToolContext:
    session_id: str
    agent_id: str
    person_id: str


@dataclass
class ToolExecution:
    status: str
    output: dict[str, Any]
    request_id: str | None = None
    reason: str = ""


class ToolRegistry:
    """Minimal runtime tool catalog used by the gateway assistant."""

    SAFE_COMMANDS: set[str] = {
        "cat",
        "date",
        "echo",
        "find",
        "head",
        "ls",
        "pwd",
        "rg",
        "sed",
        "tail",
        "wc",
    }

    def __init__(
        self,
        *,
        workspace_root: Path,
        permission_policy: PermissionPolicy,
        tools_allowlist: list[str] | None = None,
        web_search_client: ADKSearchClient | None = None,
    ):
        self.workspace_root = workspace_root.resolve()
        self.permission_policy = permission_policy
        self.web_search_client = web_search_client
        self._tools_allowlist = set(tools_allowlist or []) or None
        self.tools: dict[str, ToolSpec] = {
            "read_file": ToolSpec(
                name="read_file",
                description="Read file content from the configured workspace.",
                parameters={
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                    "required": ["path"],
                },
            ),
            "write_file": ToolSpec(
                name="write_file",
                description="Write file content to a path in the configured workspace.",
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "content": {"type": "string"},
                    },
                    "required": ["path", "content"],
                },
            ),
            "run_command": ToolSpec(
                name="run_command",
                description="Run a restricted command inside the workspace.",
                parameters={
                    "type": "object",
                    "properties": {
                        "argv": {"type": "array", "items": {"type": "string"}},
                        "command": {"type": "string"},
                        "cwd": {"type": "string"},
                        "timeout_s": {"type": "integer", "minimum": 1, "maximum": 120},
                    },
                },
            ),
            "web_search": ToolSpec(
                name="web_search",
                description="Search the web with the configured search backend.",
                parameters={
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                    "required": ["query"],
                },
            ),
        }

    def schemas(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for name in sorted(self.tools.keys()):
            spec = self.tools[name]
            if self._tools_allowlist is not None and name not in self._tools_allowlist:
                continue
            rows.append(spec.schema())
        return rows

    async def execute(self, name: str, payload: dict[str, Any], ctx: ToolContext) -> ToolExecution:
        if self._tools_allowlist is not None and name not in self._tools_allowlist:
            return ToolExecution(status="error", output={"error": f"Tool not allowed: {name}"})

        if name == "read_file":
            return await self._read_file(payload)
        if name == "write_file":
            return await self._write_file(payload, ctx)
        if name == "run_command":
            return await self._run_command(payload, ctx)
        if name == "web_search":
            return await self._web_search(payload)
        return ToolExecution(status="error", output={"error": f"Unknown tool: {name}"})

    async def _read_file(self, payload: dict[str, Any]) -> ToolExecution:
        raw = str(payload.get("path") or "").strip()
        if not raw:
            return ToolExecution(status="error", output={"error": "path is required"})
        try:
            path = self._resolve_workspace_path(raw)
        except ValueError as exc:
            return ToolExecution(status="error", output={"error": str(exc)})
        if not path.exists():
            return ToolExecution(status="error", output={"error": f"File not found: {path}"})
        if path.is_dir():
            return ToolExecution(status="error", output={"error": "path must point to a file"})
        content = await asyncio.to_thread(path.read_text, encoding="utf-8", errors="ignore")
        return ToolExecution(status="ok", output={"path": str(path), "content": content})

    async def _write_file(self, payload: dict[str, Any], ctx: ToolContext) -> ToolExecution:
        raw = str(payload.get("path") or "").strip()
        content = str(payload.get("content") or "")
        if not raw:
            return ToolExecution(status="error", output={"error": "path is required"})
        try:
            path = self._resolve_workspace_path(raw)
        except ValueError as exc:
            return ToolExecution(status="error", output={"error": str(exc)})

        check = self.permission_policy.evaluate_command(
            argv=["write_file", str(path)],
            cwd=str(path.parent),
            session_id=ctx.session_id,
            agent_id=ctx.agent_id,
            person_id=ctx.person_id,
            tool_name="write_file",
            approval_subject="File write",
            approval_reason="File write requires explicit approval",
            pattern_namespace="write_file",
        )
        if check.denied:
            return ToolExecution(
                status="error", output={"error": check.reason}, reason=check.reason
            )
        if not check.allowed:
            reason = check.reason or "File write requires approval"
            return ToolExecution(
                status="needs_approval",
                output={
                    "status": "needs_approval",
                    "message": f"NEEDS_APPROVAL: {reason} {check.request_id}",
                },
                request_id=check.request_id,
                reason=reason,
            )

        try:
            checkpoint_id = await asyncio.to_thread(self._checkpoint_before_write, path, ctx)
        except Exception as exc:  # noqa: BLE001
            return ToolExecution(
                status="error",
                output={"error": f"Pre-mutation checkpoint failed: {exc}"},
                reason=str(exc),
            )
        await asyncio.to_thread(path.parent.mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread(path.write_text, content, encoding="utf-8")
        return ToolExecution(
            status="ok",
            output={
                "path": str(path),
                "bytes_written": len(content.encode("utf-8")),
                "checkpoint_id": checkpoint_id,
            },
        )

    async def _run_command(self, payload: dict[str, Any], ctx: ToolContext) -> ToolExecution:
        argv = payload.get("argv")
        if isinstance(argv, list):
            parts = [str(v).strip() for v in argv if str(v).strip()]
        else:
            raw_command = str(payload.get("command") or "").strip()
            parts = shlex.split(raw_command) if raw_command else []
        if not parts:
            return ToolExecution(status="error", output={"error": "argv or command is required"})

        raw_cwd = str(payload.get("cwd") or ".").strip()
        try:
            cwd = self._resolve_workspace_path(raw_cwd)
        except ValueError:
            cwd = self.workspace_root

        cmd = parts[0].lower()
        if cmd not in self.SAFE_COMMANDS or self.permission_policy.is_dangerous(parts):
            check = self.permission_policy.evaluate_command(
                argv=parts,
                cwd=str(cwd),
                session_id=ctx.session_id,
                agent_id=ctx.agent_id,
                person_id=ctx.person_id,
            )
            if check.denied:
                return ToolExecution(
                    status="error", output={"error": check.reason}, reason=check.reason
                )
            if not check.allowed:
                reason = check.reason or "Command requires approval"
                return ToolExecution(
                    status="needs_approval",
                    output={
                        "status": "needs_approval",
                        "message": f"NEEDS_APPROVAL: {reason} {check.request_id}",
                    },
                    request_id=check.request_id,
                    reason=reason,
                )

        timeout_s = int(payload.get("timeout_s") or 20)
        timeout_s = max(1, min(120, timeout_s))
        try:
            proc = await asyncio.create_subprocess_exec(
                *parts,
                cwd=str(cwd),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
        except asyncio.TimeoutError:
            try:
                proc.kill()  # type: ignore[name-defined]
                await proc.communicate()  # type: ignore[name-defined]
            except Exception:
                pass
            return ToolExecution(
                status="error", output={"error": f"Command timed out after {timeout_s}s"}
            )
        except FileNotFoundError:
            return ToolExecution(status="error", output={"error": f"Command not found: {parts[0]}"})
        except Exception as exc:  # pragma: no cover - defensive path
            return ToolExecution(status="error", output={"error": str(exc)})

        stdout_s = stdout.decode("utf-8", errors="ignore")
        stderr_s = stderr.decode("utf-8", errors="ignore")
        return ToolExecution(
            status="ok" if proc.returncode == 0 else "error",
            output={
                "argv": parts,
                "cwd": str(cwd),
                "exit_code": proc.returncode,
                "stdout": stdout_s[:20000],
                "stderr": stderr_s[:20000],
            },
        )

    async def _web_search(self, payload: dict[str, Any]) -> ToolExecution:
        query = str(payload.get("query") or "").strip()
        if not query:
            return ToolExecution(status="error", output={"error": "query is required"})
        if self.web_search_client is None:
            return ToolExecution(
                status="ok",
                output={
                    "query": query,
                    "note": "web_search backend is not configured; returning stub response.",
                    "sources": [],
                },
            )
        try:
            result = await asyncio.to_thread(self.web_search_client.search, query)
        except WebSearchUnavailableError as exc:
            return ToolExecution(status="error", output={"error": str(exc)})
        return ToolExecution(status="ok", output=result.to_dict())

    def _resolve_workspace_path(self, value: str) -> Path:
        path = Path(value).expanduser()
        if not path.is_absolute():
            path = (self.workspace_root / path).resolve()
        else:
            path = path.resolve()
        try:
            path.relative_to(self.workspace_root)
        except ValueError:
            raise ValueError(f"Path escapes workspace: {value}")
        return path

    def _checkpoint_before_write(self, path: Path, ctx: ToolContext) -> str | None:
        manifest = create_mutation_checkpoint(
            [path],
            label="agent_runtime:write_file",
            metadata={
                "tool_name": "write_file",
                "session_id": ctx.session_id,
                "agent_id": ctx.agent_id,
                "person_id": ctx.person_id,
                "source": "agent_runtime.ToolRegistry._write_file",
            },
            default_root=self.workspace_root,
        )
        return getattr(manifest, "checkpoint_id", None)

    @staticmethod
    def tool_result_payload(result: ToolExecution) -> str:
        return json.dumps(
            {
                "status": result.status,
                "output": result.output,
                "request_id": result.request_id,
                "reason": result.reason,
            },
            ensure_ascii=True,
        )
