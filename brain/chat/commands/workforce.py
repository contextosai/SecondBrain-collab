"""The /workforce slash command for local AI workforce operations."""

from __future__ import annotations

from typing import Any

from rich.table import Table

from .base import CommandContext, confirm_mutating_command


class WorkforceCommand:
    name = "workforce"
    aliases: tuple[str, ...] = ("workforces",)
    help_text = "/workforce <list|show|dashboard|run|continue> ..."

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "list": {"--all": None, "--json": None},
            "show": {"--json": None},
            "dashboard": {"--workforce": None, "--json": None},
            "run": {
                "--project": None,
                "--dry-run": None,
                "--detach": None,
                "--no-detach": None,
                "--json": None,
                "--yes": None,
            },
            "continue": {
                "--detach": None,
                "--no-detach": None,
                "--json": None,
                "--yes": None,
            },
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        if len(tokens) < 2:
            ctx.console.print("[red]Usage:[/red] /workforce <list|show|dashboard|run|continue> ...")
            return False

        subcommand = tokens[1].strip().lower()
        handler = {
            "list": self._list,
            "show": self._show,
            "dashboard": self._dashboard,
            "run": self._run,
            "continue": self._continue,
        }.get(subcommand)
        if handler is None:
            ctx.console.print(
                "[red]Unknown /workforce subcommand.[/red] "
                "Use /workforce list|show|dashboard|run|continue"
            )
            return False
        handler(tokens, state, ctx)
        return False

    def _list(self, tokens: list[str], state: Any, ctx: CommandContext) -> None:
        from brain.workforce import WorkforceRegistry

        _ = state
        include_disabled = "--all" in tokens[2:]
        json_out = "--json" in tokens[2:]
        registry = WorkforceRegistry(settings=ctx.settings)
        rows = registry.list_workforces(include_disabled=include_disabled)
        payload = [
            {
                "id": row.spec.id,
                "version": row.spec.version,
                "title": row.spec.title,
                "tags": row.spec.tags,
                "schedule": row.spec.schedule,
                "roles": [role.id for role in row.spec.roles],
                "role_count": len(row.spec.roles),
                "source_path": row.source_path,
                "enabled": registry.is_enabled(row.spec.id),
            }
            for row in rows
        ]
        if json_out:
            ctx.print_json({"workforces": payload, "errors": registry.errors})
            return
        table = Table(title=f"Workforces ({len(payload)})")
        table.add_column("ID", style="cyan")
        table.add_column("Title", style="white")
        table.add_column("Schedule", style="green")
        table.add_column("Roles", style="magenta")
        table.add_column("State", style="dim")
        for row in payload:
            table.add_row(
                str(row["id"]),
                str(row["title"]),
                str(row.get("schedule") or "manual"),
                str(row["role_count"]),
                "enabled" if row.get("enabled") else "disabled",
            )
        ctx.console.print(table)
        for error in registry.errors:
            ctx.console.print(f"[red]Spec error:[/red] {error}")

    def _show(self, tokens: list[str], state: Any, ctx: CommandContext) -> None:
        from brain.workforce import WorkforceRegistry

        _ = state
        args = [token for token in tokens[2:] if token != "--json"]
        json_out = "--json" in tokens[2:]
        if not args:
            ctx.console.print("[red]Usage:[/red] /workforce show <workforce_id> [--json]")
            return
        row = WorkforceRegistry(settings=ctx.settings).get_workforce(
            args[0],
            include_disabled=True,
        )
        if row is None:
            ctx.console.print(f"[red]Unknown workforce:[/red] {args[0]}")
            return
        payload = row.spec.model_dump(mode="json")
        payload["source_path"] = row.source_path
        if json_out:
            ctx.print_json(payload)
            return
        ctx.console.print(f"[bold]{row.spec.id}[/bold] v{row.spec.version}")
        ctx.console.print(row.spec.title)
        if row.spec.description:
            ctx.console.print(f"[dim]{row.spec.description}[/dim]")
        ctx.console.print(f"Roles: {len(row.spec.roles)}")
        ctx.console.print(f"Schedule: {row.spec.schedule or '-'}")
        ctx.console.print(f"Source: {row.source_path}")

    def _dashboard(self, tokens: list[str], state: Any, ctx: CommandContext) -> None:
        from brain.serve.services import build_services
        from brain.workforce import WorkforceRunner

        _ = state
        args = tokens[2:]
        json_out = "--json" in args
        workforce_id = _option_value(args, "--workforce")
        payload = WorkforceRunner(services=build_services(enforce_approvals=True)).dashboard(
            workforce_id=workforce_id,
        )
        if json_out:
            ctx.print_json(payload)
            return
        summary = payload.get("summary") or {}
        ctx.console.print("[bold]Workforce Dashboard[/bold]")
        ctx.console.print(f"Runs: {summary.get('run_count', 0)}")
        ctx.console.print(f"Lessons: {summary.get('lesson_count', 0)}")
        ctx.console.print(f"Proposals: {summary.get('proposal_count', 0)}")
        if workforce_id:
            ctx.console.print(f"Workforce: {workforce_id}")

    def _run(self, tokens: list[str], state: Any, ctx: CommandContext) -> None:
        from brain.serve.services import build_services
        from brain.workforce import WorkforceRegistry, WorkforceRunner

        args = tokens[2:]
        positional = [token for token in args if not token.startswith("-")]
        if not positional:
            ctx.console.print(
                "[red]Usage:[/red] /workforce run <workforce_id> "
                "[--project <id>] [--dry-run] [--no-detach] [--json] [--yes]"
            )
            return
        force_yes = "--yes" in args
        if not confirm_mutating_command(
            state,
            ctx,
            command_name="workforce_run",
            force_yes=force_yes,
        ):
            return
        workforce_id = positional[0]
        registry = WorkforceRegistry(settings=ctx.settings)
        row = registry.get_workforce(workforce_id)
        if row is None:
            ctx.console.print(f"[red]Unknown or disabled workforce:[/red] {workforce_id}")
            return
        result = WorkforceRunner(services=build_services(enforce_approvals=True)).run(
            spec=row.spec,
            project_ids=_option_values(args, "--project"),
            dry_run="--dry-run" in args,
            detach="--no-detach" not in args,
        )
        if "--json" in args:
            ctx.print_json(result)
            return
        _print_run_result(ctx, result, label=f"Workforce {workforce_id}")

    def _continue(self, tokens: list[str], state: Any, ctx: CommandContext) -> None:
        from brain.serve.services import build_services
        from brain.workforce import WorkforceRunner

        args = tokens[2:]
        positional = [token for token in args if not token.startswith("-")]
        if not positional:
            ctx.console.print(
                "[red]Usage:[/red] /workforce continue <run_id> [--no-detach] [--json] [--yes]"
            )
            return
        force_yes = "--yes" in args
        if not confirm_mutating_command(
            state,
            ctx,
            command_name="workforce_continue",
            force_yes=force_yes,
        ):
            return
        try:
            result = WorkforceRunner(services=build_services(enforce_approvals=True)).continue_run(
                run_id=positional[0],
                detach="--no-detach" not in args,
            )
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return
        if "--json" in args:
            ctx.print_json(result)
            return
        _print_run_result(ctx, result, label=f"Workforce run {positional[0]}")


def _option_value(tokens: list[str], name: str) -> str | None:
    for index, token in enumerate(tokens):
        if token == name and index + 1 < len(tokens):
            return tokens[index + 1]
        prefix = f"{name}="
        if token.startswith(prefix):
            return token[len(prefix) :]
    return None


def _option_values(tokens: list[str], name: str) -> list[str]:
    values: list[str] = []
    for index, token in enumerate(tokens):
        if token == name and index + 1 < len(tokens):
            values.append(tokens[index + 1])
            continue
        prefix = f"{name}="
        if token.startswith(prefix):
            values.append(token[len(prefix) :])
    return [value for value in values if value.strip()]


def _print_run_result(ctx: CommandContext, result: dict[str, Any], *, label: str) -> None:
    status = str(result.get("status") or "unknown")
    style = (
        "green"
        if status in {"completed", "dry_run"}
        else "yellow"
        if status == "running"
        else "red"
    )
    metadata = dict(result.get("metadata") or {})
    ctx.console.print(f"[{style}]{label}: {status}[/{style}]")
    ctx.console.print(f"Run id: {result.get('run_id')}")
    if result.get("dashboard_uri"):
        ctx.console.print(f"Dashboard: {result.get('dashboard_uri')}")
    pending = metadata.get("pending_role_ids") or []
    waiting = metadata.get("waiting_role_ids") or []
    if pending:
        ctx.console.print(f"Pending roles: {', '.join(str(item) for item in pending)}")
    if waiting:
        ctx.console.print(f"Waiting roles: {', '.join(str(item) for item in waiting)}")
    if result.get("error"):
        ctx.console.print(f"[red]Error:[/red] {result['error']}")


__all__ = ["WorkforceCommand"]
