"""Policy simulation commands."""

from __future__ import annotations

import json
import shlex
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import typer
from rich.table import Table
from typer.core import TyperGroup

from brain.cli._factory import _ensure_initialized, console
from brain.db.topology import StateDatabase, resolve_db_path
from brain.policies.approval_mode import ApprovalMode, parse_approval_mode
from brain.policies.command_safety import classify_command
from brain.runtime.contracts import PolicySimulationResult
from brain.state import run_migrations
from brain.state.db import get_connection


class PolicyAliasGroup(TyperGroup):
    """Route `sb policy <task_graph_id>` to the task policy preview alias."""

    def resolve_command(self, ctx, args):  # type: ignore[no-untyped-def]
        if args and args[0] not in self.commands and not str(args[0]).startswith("-"):
            args.insert(0, "preview")
        return super().resolve_command(ctx, args)


def _decision_for(*, action_class: str, approval_mode: ApprovalMode) -> tuple[str, bool]:
    if action_class in {"blocked", "dangerous", "destructive"}:
        return "denied", False
    if approval_mode == ApprovalMode.READ_ONLY:
        return ("allowed", False) if action_class in {"safe", "read_only"} else ("denied", False)
    if approval_mode == ApprovalMode.FULL:
        return "allowed", False
    if action_class in {"safe", "read_only"}:
        return "allowed", False
    return "approval_required", True


def _classify_tool(tool_name: str, args: dict[str, object]) -> tuple[str, list[str]]:
    text = f"{tool_name} {json.dumps(args, sort_keys=True, default=str)}".lower()
    if any(token in text for token in ("delete", "remove", "drop", "reset", "force")):
        return "destructive", ["destructive tool name or argument"]
    if any(token in text for token in ("send", "publish", "post", "email", "slack", "webhook")):
        return "external_write", ["external write tool name or argument"]
    if any(token in text for token in ("write", "update", "create", "patch", "edit")):
        return "local_write", ["write-capable tool name or argument"]
    return "read_only", []


def _coerce_backend(value: str):
    normalized = value.strip().lower()
    if normalized not in {"docker", "e2b", "local"}:
        raise typer.BadParameter("--backend must be one of: docker, e2b, local")
    return normalized


def _coerce_network(value: str):
    normalized = value.strip().lower()
    if normalized not in {"none", "restricted", "on"}:
        raise typer.BadParameter("--network must be one of: none, restricted, on")
    return normalized


def _persist_simulation(result: PolicySimulationResult) -> PolicySimulationResult:
    settings = _ensure_initialized()
    run_migrations(settings.paths.db_path)
    runtime_db_path = resolve_db_path(settings.paths.db_path, StateDatabase.RUNTIME)
    simulation_id = result.simulation_id or f"polsim_{uuid4().hex[:16]}"
    created_at = result.created_at or datetime.now(timezone.utc).isoformat()
    with get_connection(runtime_db_path) as conn:
        conn.execute(
            """
            INSERT INTO policy_simulation_runs (
                simulation_id, input_kind, action_class, approval_mode, decision,
                approval_required, reasons_json, matched_patterns_json, input_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                simulation_id,
                result.input_kind,
                result.action_class,
                result.approval_mode,
                result.decision,
                1 if result.approval_required else 0,
                json.dumps(result.reasons, ensure_ascii=True),
                json.dumps(result.matched_patterns, ensure_ascii=True),
                json.dumps(result.input, ensure_ascii=True, sort_keys=True),
                created_at,
            ),
        )
    return PolicySimulationResult(
        input_kind=result.input_kind,
        action_class=result.action_class,
        approval_mode=result.approval_mode,
        decision=result.decision,
        approval_required=result.approval_required,
        reasons=result.reasons,
        matched_patterns=result.matched_patterns,
        input=result.input,
        simulation_id=simulation_id,
        created_at=created_at,
    )


def register(app: typer.Typer) -> None:
    @app.command("simulate")
    def policy_simulate(
        command: str = typer.Option("", "--command", help="Shell command to classify"),
        tool: str = typer.Option("", "--tool", help="Tool name to classify"),
        tool_args: str = typer.Option("{}", "--tool-args", help="Tool arguments as JSON"),
        action_class: str = typer.Option("", "--action-class", help="Explicit action class"),
        approval_mode: str = typer.Option(
            "safe", "--approval-mode", help="read_only | safe | full"
        ),
        no_persist: bool = typer.Option(False, "--no-persist", help="Do not store the simulation"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Dry-run policy classification for commands, tools, or action classes."""
        selected = sum(1 for value in (command, tool, action_class) if str(value).strip())
        if selected != 1:
            console.print("[red]Provide exactly one of --command, --tool, or --action-class.[/red]")
            raise typer.Exit(1)
        mode = parse_approval_mode(approval_mode)
        reasons: list[str] = []
        matched: list[str] = []
        input_payload: dict[str, object]
        input_kind: str
        resolved_class: str

        if command:
            input_kind = "command"
            argv = shlex.split(command)
            risk = classify_command(command)
            resolved_class = risk.level
            reasons = [risk.reason] if risk.reason else []
            matched = list(risk.matched_patterns)
            input_payload = {"command": command, "argv": argv}
        elif tool:
            input_kind = "tool"
            try:
                parsed_args = json.loads(tool_args or "{}")
            except json.JSONDecodeError as exc:
                raise typer.BadParameter(f"--tool-args must be JSON: {exc}") from exc
            parsed_args = parsed_args if isinstance(parsed_args, dict) else {"value": parsed_args}
            resolved_class, reasons = _classify_tool(tool, parsed_args)
            input_payload = {"tool": tool, "arguments": parsed_args}
        else:
            input_kind = "action_class"
            resolved_class = action_class.strip().lower()
            input_payload = {"action_class": resolved_class}

        decision, approval_required = _decision_for(action_class=resolved_class, approval_mode=mode)
        result = PolicySimulationResult(
            input_kind=input_kind,
            action_class=resolved_class,
            approval_mode=mode.value,
            decision=decision,
            approval_required=approval_required,
            reasons=reasons,
            matched_patterns=matched,
            input=input_payload,
        )
        if not no_persist:
            result = _persist_simulation(result)
        payload = {"policy_simulation": result.to_dict()}
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        table = Table(title="Policy Simulation")
        table.add_column("Field", style="cyan")
        table.add_column("Value", style="white")
        row = result.to_dict()
        for key in ("input_kind", "action_class", "approval_mode", "decision"):
            table.add_row(key, str(row.get(key) or ""))
        table.add_row("approval_required", str(result.approval_required).lower())
        console.print(table)

    @app.command("preflight")
    def policy_preflight(
        command: str = typer.Argument(..., help="Shell command to preflight"),
        cwd: Path | None = typer.Option(
            None,
            "--cwd",
            help="Working directory for command containment checks.",
        ),
        root: Path | None = typer.Option(
            None,
            "--root",
            help="Allowed root. Defaults to shell_exec.cwd_root.",
        ),
        writable_root: list[Path] | None = typer.Option(
            None,
            "--writable-root",
            help="Writable root allowed for write-like commands. Repeatable.",
        ),
        backend: str = typer.Option(
            "",
            "--backend",
            help="Isolation backend for policy evaluation. Defaults to shell_exec.isolation_backend.",
        ),
        network: str = typer.Option(
            "",
            "--network",
            help="Network mode for policy evaluation. Defaults to shell_exec.network_mode.",
        ),
        approved: bool = typer.Option(
            False,
            "--approved",
            help="Simulate human approval for caution-level commands.",
        ),
        allow_unsafe_local: bool = typer.Option(
            False,
            "--allow-unsafe-local",
            help="Allow write-like commands under local backend.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Run the execution-isolation preflight used by command runtimes."""
        from brain.config import get_settings
        from brain.sandbox.policy import ExecutionIsolationPolicy

        settings = get_settings()
        allowed_root = (root or settings.shell_exec.cwd_root).expanduser().resolve()
        working_dir = cwd.expanduser().resolve() if cwd is not None else allowed_root
        writable_roots = tuple(path.expanduser().resolve() for path in (writable_root or []))
        policy = ExecutionIsolationPolicy(
            backend=_coerce_backend(backend or settings.shell_exec.isolation_backend),
            allowed_cwd=allowed_root,
            writable_roots=writable_roots or (allowed_root,),
            network_mode=_coerce_network(network or settings.shell_exec.network_mode),
            allow_unsafe_local=allow_unsafe_local,
            require_hard_sandbox_for_writes=True,
            allowed_commands=tuple(settings.shell_exec.allowlist),
            denied_commands=tuple(settings.shell_exec.denylist),
            timeout_s=settings.shell_exec.timeout_s,
            max_output_bytes=max(
                settings.shell_exec.stdout_limit_bytes,
                settings.shell_exec.stderr_limit_bytes,
            ),
        )
        preflight = policy.command_preflight(command, cwd=working_dir, approved=approved)
        payload = {"preflight": preflight.to_dict()}
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return

        table = Table(title="Execution Preflight")
        table.add_column("Field", style="cyan")
        table.add_column("Value", style="white")
        row = preflight.to_dict()
        for key in (
            "status",
            "reason",
            "backend",
            "network_mode",
            "cwd",
            "risk_level",
            "write_intent",
        ):
            table.add_row(key, str(row.get(key) or ""))
        console.print(table)
