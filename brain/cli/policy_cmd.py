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

    # ------------------------------------------------------------------
    # Wave 4A — ExecPolicy DSL commands
    # ------------------------------------------------------------------
    #
    # ``check`` / ``check-net`` / ``list`` / ``validate`` / ``explain``
    # operate over the kernel's :class:`brain.kernel.execpolicy.ExecPolicy`
    # surface. They are read-only inspection commands — none mutates the
    # loaded rules. ``validate`` is the operator's pre-flight before
    # dropping a new file into ``~/.secondbrain/policies/``.

    def _parse_arg_kv(values: list[str] | None) -> dict[str, str]:
        """Parse a list of ``--arg key=value`` strings into a dict.

        Values stay strings — the policy layer tokenises them, so JSON-
        decoding would just lose information. Callers wanting nested
        structures should pre-serialise (``--arg payload='{"a":1}'``).
        """
        if not values:
            return {}
        parsed: dict[str, str] = {}
        for raw in values:
            if "=" not in raw:
                raise typer.BadParameter(f"--arg must be key=value, got {raw!r}")
            key, _, val = raw.partition("=")
            key = key.strip()
            if not key:
                raise typer.BadParameter(f"--arg key cannot be empty: {raw!r}")
            parsed[key] = val
        return parsed

    def _decision_style(decision_value: str) -> str:
        match decision_value:
            case "forbidden":
                return "red"
            case "prompt":
                return "yellow"
            case "allow":
                return "green"
            case _:
                return "white"

    @app.command("check")
    def policy_check(
        tool: str = typer.Argument(..., help="Tool name to evaluate."),
        arg: list[str] | None = typer.Option(
            None,
            "--arg",
            help="Tool argument as key=value. Repeat for multiple. "
            "Use --arg command='git push --force' for shell-style tools.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON instead of a table."),
    ) -> None:
        """Evaluate *tool* against the loaded ExecPolicy."""
        from brain.kernel.execpolicy import get_default_policy

        arguments = _parse_arg_kv(arg)
        try:
            policy = get_default_policy()
        except Exception as exc:  # noqa: BLE001
            console.print(f"[red]Failed to load default policy: {exc}[/red]")
            raise typer.Exit(2) from None
        decision = policy.check_tool(tool, arguments)
        payload = {
            "tool": tool,
            "arguments": arguments,
            "decision": decision.decision.value,
            "heuristic_applied": decision.heuristic_applied,
            "matched_rules": [
                {
                    "rule": m.rule_name,
                    "decision": m.decision.value,
                    "justification": m.justification,
                }
                for m in decision.matched_rules
            ],
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        style = _decision_style(decision.decision.value)
        console.print(
            f"Decision: [{style}]{decision.decision.value.upper()}[/{style}] "
            f"({'heuristic' if decision.heuristic_applied else 'rule-matched'})"
        )
        if decision.matched_rules:
            table = Table(title=f"Matched rules for {tool}")
            table.add_column("Rule", style="cyan")
            table.add_column("Decision", style="magenta")
            table.add_column("Justification", style="white")
            for m in decision.matched_rules:
                table.add_row(m.rule_name, m.decision.value, m.justification)
            console.print(table)

    @app.command("check-net")
    def policy_check_net(
        host: str = typer.Argument(..., help="Host to evaluate (e.g. api.openai.com)."),
        protocol: str = typer.Option("https", "--protocol", help="http | https | *"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON instead of a table."),
    ) -> None:
        """Evaluate ``protocol://host`` against the loaded ExecPolicy network rules."""
        from brain.kernel.execpolicy import get_default_policy

        try:
            policy = get_default_policy()
        except Exception as exc:  # noqa: BLE001
            console.print(f"[red]Failed to load default policy: {exc}[/red]")
            raise typer.Exit(2) from None
        decision = policy.check_network(host=host, protocol=protocol)
        payload = {
            "host": host,
            "protocol": protocol,
            "decision": decision.decision.value,
            "matched_rules": [
                {
                    "rule": m.rule_name,
                    "decision": m.decision.value,
                    "justification": m.justification,
                }
                for m in decision.matched_rules
            ],
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        style = _decision_style(decision.decision.value)
        console.print(f"{protocol}://{host}: [{style}]{decision.decision.value.upper()}[/{style}]")
        if decision.matched_rules:
            table = Table(title="Matched network rules")
            table.add_column("Rule", style="cyan")
            table.add_column("Decision", style="magenta")
            table.add_column("Justification", style="white")
            for m in decision.matched_rules:
                table.add_row(m.rule_name, m.decision.value, m.justification)
            console.print(table)

    @app.command("list")
    def policy_list(
        json_out: bool = typer.Option(False, "--json", help="Emit JSON instead of tables."),
    ) -> None:
        """List every loaded ExecPolicy rule, grouped by decision."""
        from brain.kernel.execpolicy import get_default_policy

        try:
            policy = get_default_policy()
        except Exception as exc:  # noqa: BLE001
            console.print(f"[red]Failed to load default policy: {exc}[/red]")
            raise typer.Exit(2) from None
        tool_rules = policy.tool_rules()
        net_rules = policy.network_rules()
        if json_out:
            typer.echo(
                json.dumps(
                    {
                        "tool_rules": [
                            {
                                "name": r.display_name,
                                "pattern": [
                                    list(p) if isinstance(p, tuple) else p for p in r.pattern
                                ],
                                "decision": r.decision.value,
                                "justification": r.justification,
                            }
                            for r in tool_rules
                        ],
                        "network_rules": [
                            {
                                "name": r.display_name,
                                "host": r.host,
                                "protocol": r.protocol,
                                "decision": r.decision.value,
                                "justification": r.justification,
                            }
                            for r in net_rules
                        ],
                    },
                    indent=2,
                    ensure_ascii=True,
                )
            )
            return
        if tool_rules:
            table = Table(title=f"Tool rules ({len(tool_rules)})")
            table.add_column("Decision", style="magenta")
            table.add_column("Rule", style="cyan")
            table.add_column("Justification", style="white")
            for rule in sorted(tool_rules, key=lambda r: (r.decision.value, r.display_name)):
                table.add_row(rule.decision.value, rule.display_name, rule.justification)
            console.print(table)
        if net_rules:
            table = Table(title=f"Network rules ({len(net_rules)})")
            table.add_column("Decision", style="magenta")
            table.add_column("Endpoint", style="cyan")
            table.add_column("Justification", style="white")
            for rule in sorted(net_rules, key=lambda r: (r.decision.value, r.host)):
                table.add_row(
                    rule.decision.value,
                    f"{rule.protocol}://{rule.host}",
                    rule.justification,
                )
            console.print(table)
        if not tool_rules and not net_rules:
            console.print("[yellow]No rules loaded.[/yellow]")

    @app.command("validate")
    def policy_validate(
        path: Path | None = typer.Argument(
            None,
            help="Path to a .rules file. Defaults to the bundled default.",
        ),
    ) -> None:
        """Validate a ``.rules`` file. Exits 0 on success, 2 on failure."""
        from brain.kernel.execpolicy import (
            ExecPolicy,
            PolicyValidationError,
            default_policy_path,
        )

        target = path if path is not None else default_policy_path()
        try:
            policy = ExecPolicy.load(target)
        except PolicyValidationError as exc:
            console.print(f"[red]Validation failed for {target}:[/red]")
            for failure in exc.failures:
                console.print(f"  - {failure}")
            raise typer.Exit(2) from None
        except FileNotFoundError:
            console.print(f"[red]Rules file not found: {target}[/red]")
            raise typer.Exit(2) from None
        console.print(
            f"[green]OK[/green] {target} — "
            f"{len(policy.tool_rules())} tool rule(s), "
            f"{len(policy.network_rules())} network rule(s)."
        )

    @app.command("explain")
    def policy_explain(
        tool: str = typer.Argument(..., help="Tool name to evaluate."),
        arg: list[str] | None = typer.Option(
            None,
            "--arg",
            help="Tool argument as key=value. Repeat for multiple.",
        ),
    ) -> None:
        """Pretty-print the full explain output for *tool*."""
        from brain.kernel.execpolicy import get_default_policy

        arguments = _parse_arg_kv(arg)
        try:
            policy = get_default_policy()
        except Exception as exc:  # noqa: BLE001
            console.print(f"[red]Failed to load default policy: {exc}[/red]")
            raise typer.Exit(2) from None
        explanation = policy.explain(tool, arguments)
        typer.echo(json.dumps(explanation, indent=2, ensure_ascii=True))
