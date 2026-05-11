"""Agent-harness operator commands: verify, checkpoint, rewind."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import typer
from rich.table import Table

from brain.agent_harness import (
    AgentRunnerKind,
    AgentRunStatus,
    AgentRunTraceEvent,
    AgentRunTraceStore,
    Checkpoint,
    CheckpointType,
    TaskRun,
    VerificationResultBridge,
    VerificationStatus,
)
from brain.agent_harness import (
    VerificationCheckResult as TraceVerificationCheckResult,
)
from brain.background_sessions import BackgroundSessionStore
from brain.background_sessions.file_checkpoints import (
    FileCheckpointError,
    FileCheckpointManager,
)
from brain.background_sessions.verification import VerificationRunner
from brain.cli._factory import _ensure_initialized, console, get_event_log
from brain.db.topology import StateDatabase, resolve_db_path
from brain.interactive_prompt import prompt_confirm
from brain.tasks import TaskPlanner


def _emit_json(payload: object) -> None:
    typer.echo(json.dumps(payload, indent=2, default=str))


def _checkpoint_manager() -> FileCheckpointManager:
    settings = _ensure_initialized()
    return FileCheckpointManager(settings.paths.state_dir, default_root=Path.cwd())


def _trace_store() -> AgentRunTraceStore:
    settings = _ensure_initialized()
    return AgentRunTraceStore(settings.paths.state_dir)


def _wire_value(value: Any) -> str:
    return str(getattr(value, "value", value) or "")


def _trace_summary_payload(trace: Any) -> dict[str, Any]:
    task_run = trace.task_run
    return {
        "trace_id": trace.trace_id,
        "run_id": trace.run_id,
        "session_id": trace.session_id,
        "status": _wire_value(getattr(task_run, "status", "")),
        "runner_kind": _wire_value(getattr(task_run, "runner_kind", "")),
        "goal": str(getattr(task_run, "goal", "") or ""),
        "source": str((trace.metadata or {}).get("source") or ""),
        "event_count": len(trace.events),
        "updated_at": trace.updated_at,
    }


def _default_changed_paths() -> list[str]:
    try:
        result = subprocess.run(
            ["git", "-C", str(Path.cwd()), "status", "--porcelain", "--untracked-files=normal"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except Exception:
        return []
    if result.returncode != 0:
        return []
    paths: list[str] = []
    for line in result.stdout.splitlines():
        raw = line[3:].strip()
        if " -> " in raw:
            raw = raw.split(" -> ", 1)[1].strip()
        if raw:
            paths.append(raw)
    return paths


def _load_json_plan(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise typer.BadParameter(f"Invalid verification plan JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise typer.BadParameter("Verification plan JSON must be an object.")
    return payload


def _verification_plan_for_target(target: str) -> tuple[dict[str, Any], str]:
    candidate = Path(target).expanduser()
    if candidate.is_file():
        return _load_json_plan(candidate), str(candidate)

    settings = _ensure_initialized()
    session = BackgroundSessionStore(settings.paths.db_path).get(target)
    if session is not None:
        plan = (
            session.metadata.get("verification_plan")
            if isinstance(session.metadata, dict)
            else None
        )
        return (plan if isinstance(plan, dict) else {"checks": []}), target

    work_db_path = resolve_db_path(settings.paths.db_path, StateDatabase.WORK)
    graph = TaskPlanner(work_db_path).load(target)
    if graph is not None:
        plan = graph.metadata.get("verification_plan") if isinstance(graph.metadata, dict) else None
        return (plan if isinstance(plan, dict) else {"checks": []}), target

    raise typer.BadParameter(f"Verification target not found: {target}")


def _status_for_trace(status: str) -> AgentRunStatus:
    return (
        AgentRunStatus.COMPLETED if status in {"pass", "completed", "ok"} else AgentRunStatus.FAILED
    )


def _record_operator_trace(
    *,
    event_type: str,
    goal: str,
    status: str,
    payload: dict[str, Any],
    session_id: str | None = None,
    checkpoint: Checkpoint | None = None,
    verification_result: VerificationResultBridge | None = None,
) -> str:
    task_run = TaskRun(
        goal=goal,
        session_id=session_id,
        runner_kind=AgentRunnerKind.TASK,
        status=_status_for_trace(status),
        cwd=str(Path.cwd()),
        metadata={"operator_command": event_type},
    )
    if checkpoint is not None:
        checkpoint.run_id = task_run.run_id
        task_run.checkpoints.append(checkpoint)
    if verification_result is not None:
        task_run.verification_result = verification_result
    trace = _trace_store().create(
        task_run=task_run,
        checkpoints=[checkpoint] if checkpoint is not None else None,
        verification_result=verification_result,
        events=[
            AgentRunTraceEvent(
                event_type=event_type,
                status=status,
                summary=goal,
                payload=payload,
                session_id=session_id,
                checkpoint_id=checkpoint.checkpoint_id if checkpoint else None,
            )
        ],
        metadata={"source": "sb agent-harness operator command"},
    )
    return trace.trace_id


def _verification_bridge(
    *,
    target: str,
    result: Any,
) -> VerificationResultBridge:
    return VerificationResultBridge(
        task_id=target,
        status=VerificationStatus.PASS if result.status == "pass" else VerificationStatus.FAIL,
        checks=[
            TraceVerificationCheckResult(
                name=check.name,
                status=check.status,
                details=check.message,
                evidence_refs=(
                    [str(check.details["path"])]
                    if isinstance(check.details, dict) and check.details.get("path")
                    else []
                ),
                metadata={
                    "check_type": check.check_type,
                    "required": check.required,
                    "duration_ms": check.duration_ms,
                    "returncode": check.returncode,
                },
            )
            for check in result.checks
        ],
        final_confidence=1.0 if result.status == "pass" else 0.0,
        completed_at=result.ended_at,
        source_model="brain.background_sessions.verification.VerificationRunResult",
        metadata={
            "started_at": result.started_at,
            "duration_ms": result.duration_ms,
        },
    )


def _render_checkpoint_diff(checkpoint_id: str, *, json_out: bool) -> None:
    diff = _checkpoint_manager().diff_against_checkpoint(checkpoint_id)
    payload = diff.model_dump(mode="json")
    if json_out:
        _emit_json(payload)
        return
    table = Table(title=f"Checkpoint Diff: {checkpoint_id}")
    table.add_column("Status", style="cyan")
    table.add_column("Path", style="white", overflow="fold")
    table.add_column("Reason", style="yellow")
    for row in diff.entries:
        if row.status == "unchanged":
            continue
        table.add_row(row.status, row.path, row.reason or "-")
    if diff.changed:
        console.print(table)
    else:
        console.print(f"[green]No changes since checkpoint:[/green] {checkpoint_id}")


def register(app: typer.Typer, *, traces_app: typer.Typer | None = None) -> None:
    checkpoints_app = typer.Typer(help="Durable local file checkpoint operations.")
    app.add_typer(checkpoints_app, name="checkpoints")
    # Reuse the caller-supplied traces_app when provided so commands stay on
    # the same Typer that ``brain.cli.traces.register`` populates.  Mounting
    # a fresh local Typer here would shadow the richer command set.
    if traces_app is None:
        traces_app = typer.Typer(help="Inspect durable agent-run traces.")
        app.add_typer(traces_app, name="traces")

    @app.command("verify")
    def verify_cmd(
        target: str = typer.Argument(
            ..., help="Verification plan JSON path, background session id, or task graph id"
        ),
        cwd: Path | None = typer.Option(None, "--cwd", help="Working directory for checks"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Run deterministic verification checks for a plan, run, or task."""
        plan, resolved_target = _verification_plan_for_target(target)
        checks = plan.get("checks") if isinstance(plan, dict) else None
        if not isinstance(checks, list) or not checks:
            payload = {
                "target": resolved_target,
                "status": "unverified",
                "checks": [],
                "reason": (plan or {}).get("unverified_reason")
                or "No verification checks configured.",
            }
            trace_id = _record_operator_trace(
                event_type="agent.verify",
                goal=f"Verify {resolved_target}",
                status="unverified",
                payload=payload,
                session_id=resolved_target,
            )
            payload["trace_id"] = trace_id
            if json_out:
                _emit_json(payload)
            else:
                console.print(f"[yellow]Unverified:[/yellow] {payload['reason']}")
            raise typer.Exit(1)

        result = VerificationRunner(default_cwd=cwd or Path.cwd()).run_plan(plan)
        payload = result.model_dump(mode="json")
        payload["target"] = resolved_target
        bridge = _verification_bridge(target=resolved_target, result=result)
        payload["trace_id"] = _record_operator_trace(
            event_type="agent.verify",
            goal=f"Verify {resolved_target}",
            status=result.status,
            payload=payload,
            session_id=resolved_target,
            verification_result=bridge,
        )
        get_event_log().log_event(
            event_type="agent.verify",
            actor="user",
            session_id=resolved_target,
            inputs={"target": target, "cwd": str(cwd or Path.cwd())},
            outputs={
                "status": result.status,
                "check_count": len(result.checks),
                "failed_count": sum(1 for check in result.checks if check.status != "pass"),
            },
            status=result.status,
        )
        if json_out:
            _emit_json(payload)
        else:
            table = Table(title=f"Verification: {result.status}")
            table.add_column("Check", style="cyan")
            table.add_column("Type", style="magenta")
            table.add_column("Status", style="green")
            table.add_column("Message", style="white", overflow="fold")
            for check in result.checks:
                table.add_row(check.name, check.check_type, check.status, check.message)
            console.print(table)
        if not result.ok:
            raise typer.Exit(1)

    @app.command("checkpoint")
    def checkpoint_cmd(
        paths: list[Path] | None = typer.Argument(None, help="Paths to snapshot"),
        label: str = typer.Option("", "--label", "-m", help="Checkpoint label"),
        all_files: bool = typer.Option(False, "--all", help="Snapshot the current directory"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Create a durable local file checkpoint."""
        selected = [str(path) for path in (paths or [])]
        if not selected and all_files:
            selected = [str(Path.cwd())]
        if not selected:
            selected = _default_changed_paths()
        if not selected:
            console.print("[yellow]No changed paths found. Pass paths or use --all.[/yellow]")
            raise typer.Exit(1)
        try:
            manifest = _checkpoint_manager().create_checkpoint(selected, label=label)
        except FileCheckpointError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = manifest.model_dump(mode="json")
        checkpoint = Checkpoint(
            checkpoint_id=manifest.checkpoint_id,
            run_id="pending",
            checkpoint_type=CheckpointType.TOOL,
            summary=f"File checkpoint: {label or manifest.checkpoint_id}",
            state=payload,
            metadata={"source": "sb checkpoint"},
        )
        payload["trace_id"] = _record_operator_trace(
            event_type="agent.checkpoint",
            goal=f"Create file checkpoint {manifest.checkpoint_id}",
            status="completed",
            payload=payload,
            session_id=manifest.checkpoint_id,
            checkpoint=checkpoint,
        )
        get_event_log().log_event(
            event_type="agent.checkpoint",
            actor="user",
            session_id=manifest.checkpoint_id,
            inputs={"paths": selected, "label": label},
            outputs={"checkpoint_id": manifest.checkpoint_id, "entry_count": len(manifest.entries)},
            status="completed",
        )
        if json_out:
            _emit_json(payload)
            return
        console.print(
            f"[green]Checkpoint created:[/green] {manifest.checkpoint_id} "
            f"({len(manifest.entries)} entries)"
        )

    @app.command("rewind")
    def rewind_cmd(
        checkpoint_id: str = typer.Argument(..., help="Checkpoint id"),
        keep_extra: bool = typer.Option(
            False, "--keep-extra", help="Do not remove files added under checkpointed directories"
        ),
        yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation prompt"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Restore files from a durable checkpoint."""
        if not yes and not prompt_confirm(
            console=console,
            prompt=f"Restore files from checkpoint {checkpoint_id}?",
            default=False,
            history_name="agent_checkpoint_rewind_confirm",
        ):
            console.print("[dim]Rewind cancelled.[/dim]")
            raise typer.Exit(0)
        result = _checkpoint_manager().rewind(checkpoint_id, remove_extra=not keep_extra)
        payload = result.model_dump(mode="json")
        checkpoint = Checkpoint(
            checkpoint_id=checkpoint_id,
            run_id="pending",
            checkpoint_type=CheckpointType.RECOVERY,
            summary=f"Rewind file checkpoint {checkpoint_id}",
            state=payload,
            metadata={"source": "sb rewind"},
        )
        payload["trace_id"] = _record_operator_trace(
            event_type="agent.rewind",
            goal=f"Rewind file checkpoint {checkpoint_id}",
            status="completed" if result.ok else "failed",
            payload=payload,
            session_id=checkpoint_id,
            checkpoint=checkpoint,
        )
        get_event_log().log_event(
            event_type="agent.rewind",
            actor="user",
            session_id=checkpoint_id,
            inputs={"checkpoint_id": checkpoint_id, "keep_extra": keep_extra},
            outputs=payload,
            status="completed" if result.ok else "failed",
        )
        if json_out:
            _emit_json(payload)
        else:
            console.print(
                f"[green]Rewind restored:[/green] {len(result.restored)} "
                f"[yellow]deleted:[/yellow] {len(result.deleted)}"
            )
            for error in result.errors:
                console.print(f"[red]{error}[/red]")
        if not result.ok:
            raise typer.Exit(1)

    @checkpoints_app.command("list")
    def checkpoints_list(
        limit: int = typer.Option(20, "--limit", min=1, max=200),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List durable file checkpoints."""
        rows = _checkpoint_manager().list_checkpoints(limit=limit)
        payload = {"count": len(rows), "checkpoints": [row.model_dump(mode="json") for row in rows]}
        if json_out:
            _emit_json(payload)
            return
        if not rows:
            console.print("[dim]No file checkpoints found.[/dim]")
            return
        table = Table(title="File Checkpoints")
        table.add_column("Checkpoint", style="cyan")
        table.add_column("Created", style="white")
        table.add_column("Entries", style="magenta")
        table.add_column("Label", style="green")
        for row in rows:
            table.add_row(
                row.checkpoint_id, row.created_at, str(len(row.entries)), row.label or "-"
            )
        console.print(table)

    @checkpoints_app.command("diff")
    def checkpoints_diff(
        checkpoint_id: str = typer.Argument(..., help="Checkpoint id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Diff current files against a checkpoint."""
        _render_checkpoint_diff(checkpoint_id, json_out=json_out)

    @checkpoints_app.command("show")
    def checkpoints_show(
        checkpoint_id: str = typer.Argument(..., help="Checkpoint id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show a checkpoint manifest."""
        manifest = _checkpoint_manager().get_checkpoint(checkpoint_id)
        payload = manifest.model_dump(mode="json")
        if json_out:
            _emit_json(payload)
            return
        console.print_json(json.dumps(payload, indent=2))

    @traces_app.command("agent-list")
    def traces_list(
        limit: int = typer.Option(20, "--limit", min=1, max=200),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List durable agent-run trace receipts (separate from decision traces)."""

        rows = _trace_store().list(limit=limit)
        summaries = [_trace_summary_payload(row) for row in rows]
        payload = {"count": len(summaries), "traces": summaries}
        if json_out:
            _emit_json(payload)
            return
        if not summaries:
            console.print("[dim]No agent-run traces found.[/dim]")
            return
        table = Table(title="Agent Run Traces")
        table.add_column("Trace", style="cyan")
        table.add_column("Status", style="green")
        table.add_column("Kind", style="magenta")
        table.add_column("Source", style="yellow")
        table.add_column("Updated", style="white")
        table.add_column("Goal", style="white", overflow="fold")
        for row in summaries:
            table.add_row(
                str(row["trace_id"]),
                str(row["status"]),
                str(row["runner_kind"]),
                str(row["source"] or "-"),
                str(row["updated_at"]),
                str(row["goal"] or "-"),
            )
        console.print(table)

    @traces_app.command("agent-show")
    def traces_show(
        trace_id: str = typer.Argument(..., help="Agent-run trace id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show a durable agent-run trace receipt (separate from decision traces)."""

        try:
            trace = _trace_store().get(trace_id)
        except FileNotFoundError:
            console.print(f"[red]Trace not found:[/red] {trace_id}")
            raise typer.Exit(1)
        payload = trace.model_dump(mode="json")
        if json_out:
            _emit_json(payload)
            return
        console.print_json(json.dumps(payload, indent=2))


def render_checkpoint_diff(checkpoint_id: str, *, json_out: bool = False) -> None:
    """Shared implementation for the top-level `sb diff <checkpoint_id>` alias."""
    _render_checkpoint_diff(checkpoint_id, json_out=json_out)
