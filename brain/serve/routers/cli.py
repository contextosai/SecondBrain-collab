"""CLI execution routes."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from ..auth import require_auth
from ..chat_runtime import sse_event
from ..models import CliRunRequest, CliRunResponse
from ..payloads import approval_payload_for
from ..services import ServeServices, assert_cli_approval, normalize_argv, resolve_command_effect


def build_router(services: ServeServices, auth_token: str | None) -> APIRouter:
    router = APIRouter()

    async def run_cli_stream(argv: list[str], *, cwd: str, timeout_s: int) -> AsyncIterator[bytes]:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "brain.cli",
            *argv,
            cwd=cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        start = asyncio.get_event_loop().time()
        yield sse_event({"type": "started", "payload": {"argv": argv, "pid": process.pid}})
        assert process.stdout is not None
        try:
            while True:
                line = await asyncio.wait_for(process.stdout.readline(), timeout=timeout_s)
                if not line:
                    break
                text = line.decode("utf-8", errors="replace")
                yield sse_event({"type": "output", "payload": {"text": text}})
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
            yield sse_event({"type": "timeout", "payload": {"timeout_s": timeout_s}})
            return

        exit_code = await process.wait()
        elapsed_ms = int((asyncio.get_event_loop().time() - start) * 1000)
        yield sse_event(
            {"type": "completed", "payload": {"exit_code": exit_code, "duration_ms": elapsed_ms}}
        )

    @router.get("/cli/schema")
    def cli_schema(request: Request) -> dict[str, Any]:
        require_auth(request, auth_token)
        return services.schema_payload

    @router.post("/cli/run")
    async def cli_run(request: Request, run: CliRunRequest) -> Any:
        require_auth(request, auth_token)
        argv = normalize_argv(run)
        cwd = str(Path(run.cwd).resolve()) if run.cwd else str(Path.cwd())
        effect, path_str = resolve_command_effect(argv, services.schema_payload)
        assert_cli_approval(services, run, argv, cwd, effect, approval_payload_for)

        if run.stream:
            stream = run_cli_stream(argv, cwd=cwd, timeout_s=run.timeout_s)
            return StreamingResponse(stream, media_type="text/event-stream")

        started = asyncio.get_event_loop().time()
        try:
            completed = await asyncio.to_thread(
                subprocess.run,
                [sys.executable, "-m", "brain.cli", *argv],
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=run.timeout_s,
            )
        except subprocess.TimeoutExpired as exc:
            raise HTTPException(
                status_code=408, detail=f"Command timed out after {run.timeout_s}s"
            ) from exc

        elapsed_ms = int((asyncio.get_event_loop().time() - started) * 1000)
        payload = CliRunResponse(
            argv=argv,
            cwd=cwd,
            effect=effect,
            exit_code=int(completed.returncode or 0),
            stdout=str(completed.stdout or ""),
            stderr=str(completed.stderr or ""),
            duration_ms=elapsed_ms,
        )
        status = 200 if completed.returncode == 0 else 400
        body = payload.model_dump()
        body["command_path"] = path_str
        return JSONResponse(status_code=status, content=body)

    return router
