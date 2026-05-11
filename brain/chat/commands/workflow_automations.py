"""Workflow-native recurring automation slash commands."""

from __future__ import annotations

from typing import Any

from rich.table import Table

from brain.projects.store import ProjectStore
from brain.workflows.automations import WorkflowAutomationStore

from .base import CommandContext, confirm_mutating_command


def _automation_store(ctx: CommandContext) -> WorkflowAutomationStore:
    return WorkflowAutomationStore(ctx.settings.paths.state_dir)


def _project_store(ctx: CommandContext) -> ProjectStore:
    return ProjectStore(ctx.settings.paths.db_path)


def _parse_common_flags(args: list[str]) -> tuple[dict[str, Any], list[str]] | None:
    values: dict[str, Any] = {
        "status": None,
        "limit": 50,
        "json_out": False,
        "dry_run": False,
        "due_only": False,
        "yes": False,
        "paused": False,
        "prompt": None,
        "schedule": None,
        "priority": "medium",
        "project_id": None,
        "as_of": None,
    }
    positionals: list[str] = []
    i = 0
    while i < len(args):
        token = args[i]
        if token == "--status":
            if i + 1 >= len(args):
                return None
            values["status"] = args[i + 1]
            i += 2
            continue
        if token == "--limit":
            if i + 1 >= len(args):
                return None
            try:
                values["limit"] = max(1, int(args[i + 1]))
            except ValueError:
                return None
            i += 2
            continue
        if token == "--prompt":
            if i + 1 >= len(args):
                return None
            values["prompt"] = args[i + 1]
            i += 2
            continue
        if token == "--schedule":
            if i + 1 >= len(args):
                return None
            values["schedule"] = args[i + 1]
            i += 2
            continue
        if token == "--priority":
            if i + 1 >= len(args):
                return None
            values["priority"] = args[i + 1]
            i += 2
            continue
        if token == "--project":
            if i + 1 >= len(args):
                return None
            values["project_id"] = args[i + 1]
            i += 2
            continue
        if token == "--as-of":
            if i + 1 >= len(args):
                return None
            values["as_of"] = args[i + 1]
            i += 2
            continue
        if token == "--json":
            values["json_out"] = True
            i += 1
            continue
        if token == "--dry-run":
            values["dry_run"] = True
            i += 1
            continue
        if token == "--due-only":
            values["due_only"] = True
            i += 1
            continue
        if token == "--yes":
            values["yes"] = True
            i += 1
            continue
        if token == "--paused":
            values["paused"] = True
            i += 1
            continue
        if token.startswith("--"):
            return None
        positionals.append(token)
        i += 1
    return values, positionals


class WorkflowAutomationsCommand:
    name = "workflow-automations"
    aliases: tuple[str, ...] = ("workflow-automation",)
    help_text = "/workflow-automations <list|show|create|run|pause|resume|delete> ..."

    def __init__(self, ctx: CommandContext) -> None:
        _ = ctx

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "list": {"--status": {"active": None, "paused": None}, "--limit": None, "--json": None},
            "show": {"--json": None},
            "create": {
                "--prompt": None,
                "--schedule": None,
                "--priority": {"low": None, "medium": None, "high": None, "critical": None},
                "--project": None,
                "--paused": None,
                "--yes": None,
                "--json": None,
            },
            "run": {
                "--dry-run": None,
                "--due-only": None,
                "--limit": None,
                "--as-of": None,
                "--yes": None,
                "--json": None,
            },
            "pause": {"--yes": None, "--json": None},
            "resume": {"--yes": None, "--json": None},
            "delete": {"--yes": None, "--json": None},
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        if len(tokens) < 2:
            ctx.console.print(f"[red]Usage:[/red] {self.help_text}")
            return False
        subcommand = tokens[1].lower()
        parsed = _parse_common_flags(tokens[2:])
        if parsed is None:
            ctx.console.print(f"[red]Usage:[/red] {self.help_text}")
            return False
        flags, positionals = parsed
        store = _automation_store(ctx)

        try:
            if subcommand == "list":
                rows = [
                    row.to_dict()
                    for row in store.list(status=flags["status"], limit=flags["limit"])
                ]
                if flags["json_out"]:
                    ctx.print_json({"count": len(rows), "automations": rows})
                    return False
                if not rows:
                    ctx.console.print("[dim]No workflow automations configured.[/dim]")
                    return False
                table = Table(title="Workflow Automations")
                table.add_column("ID", style="cyan")
                table.add_column("Name", style="white")
                table.add_column("Status", style="green")
                table.add_column("Schedule", style="magenta")
                table.add_column("Next Run", style="dim")
                for row in rows:
                    table.add_row(
                        str(row["automation_id"]),
                        str(row["name"]),
                        str(row["status"]),
                        str(row["schedule"]),
                        str(row.get("next_run_at") or ""),
                    )
                ctx.console.print(table)
                return False

            if subcommand == "show":
                if len(positionals) != 1:
                    ctx.console.print(
                        "[red]Usage:[/red] /workflow-automations show <automation_id> [--json]"
                    )
                    return False
                row = store.get(positionals[0])
                if row is None:
                    ctx.console.print(f"[red]Unknown workflow automation:[/red] {positionals[0]}")
                    return False
                payload = row.to_dict()
                if flags["json_out"]:
                    ctx.print_json(payload)
                    return False
                ctx.console.print(f"[bold]{row.name}[/bold] ({row.automation_id})")
                ctx.console.print(f"Status: {row.status}")
                ctx.console.print(f"Schedule: {row.schedule}")
                ctx.console.print(f"Priority: {row.task_priority}")
                if row.next_run_at:
                    ctx.console.print(f"Next run: {row.next_run_at}")
                if row.last_run_at:
                    ctx.console.print(f"Last run: {row.last_run_at}")
                ctx.console.print(f"Prompt: {row.prompt}")
                return False

            if subcommand == "create":
                if len(positionals) != 1 or not flags["prompt"] or not flags["schedule"]:
                    ctx.console.print(
                        "[red]Usage:[/red] /workflow-automations create <name> --prompt <text> --schedule <schedule> "  # noqa: E501
                        "[--priority <low|medium|high|critical>] [--project <id>] [--paused] [--yes] [--json]"  # noqa: E501
                    )
                    return False
                if not confirm_mutating_command(
                    state,
                    ctx,
                    command_name="/workflow-automations create",
                    force_yes=flags["yes"],
                ):
                    return False
                row, _plain = store.create(
                    name=positionals[0],
                    prompt=str(flags["prompt"]),
                    schedule=str(flags["schedule"]),
                    status="paused" if flags["paused"] else "active",
                    task_priority=str(flags["priority"]),
                    project_id=flags["project_id"],
                )
                if flags["json_out"]:
                    ctx.print_json(row.to_dict())
                else:
                    ctx.console.print(
                        f"[green]Created workflow automation:[/green] {row.automation_id}"
                    )
                return False

            if subcommand == "run":
                if flags["due_only"] and positionals:
                    ctx.console.print(
                        "[red]Usage:[/red] /workflow-automations run <automation_id> [--dry-run] [--as-of <iso>] [--json] "  # noqa: E501
                        "| /workflow-automations run --due-only [--dry-run] [--limit <n>] [--as-of <iso>] [--yes] [--json]"  # noqa: E501
                    )
                    return False
                if not flags["due_only"] and len(positionals) != 1:
                    ctx.console.print(
                        "[red]Usage:[/red] /workflow-automations run <automation_id> [--dry-run] [--as-of <iso>] [--json] "  # noqa: E501
                        "| /workflow-automations run --due-only [--dry-run] [--limit <n>] [--as-of <iso>] [--yes] [--json]"  # noqa: E501
                    )
                    return False
                if not flags["dry_run"] and not confirm_mutating_command(
                    state,
                    ctx,
                    command_name="/workflow-automations run",
                    force_yes=flags["yes"],
                ):
                    return False
                if flags["due_only"]:
                    if flags["dry_run"]:
                        payload = {
                            "count": 0,
                            "due_only": True,
                            "runs": [
                                store.preview_run(row.automation_id, as_of=flags["as_of"])
                                for row in store.due(as_of=flags["as_of"], limit=flags["limit"])
                            ],
                        }
                        payload["count"] = len(payload["runs"])
                    else:
                        payload = store.run_due(
                            project_store=_project_store(ctx),
                            as_of=flags["as_of"],
                            limit=flags["limit"],
                        )
                elif flags["dry_run"]:
                    payload = store.preview_run(positionals[0], as_of=flags["as_of"])
                else:
                    payload = store.run(
                        positionals[0],
                        project_store=_project_store(ctx),
                        as_of=flags["as_of"],
                    )
                if flags["json_out"]:
                    ctx.print_json(payload)
                elif flags["dry_run"]:
                    ctx.console.print("[green]Workflow automation preview ready.[/green]")
                else:
                    ctx.console.print("[green]Workflow automation run complete.[/green]")
                return False

            if subcommand in {"pause", "resume", "delete"}:
                if len(positionals) != 1:
                    ctx.console.print(
                        f"[red]Usage:[/red] /workflow-automations {subcommand} <automation_id> [--yes] [--json]"  # noqa: E501
                    )
                    return False
                if not confirm_mutating_command(
                    state,
                    ctx,
                    command_name=f"/workflow-automations {subcommand}",
                    force_yes=flags["yes"],
                ):
                    return False
                if subcommand == "delete":
                    payload = store.delete(positionals[0])
                else:
                    payload = store.set_status(
                        positionals[0],
                        "paused" if subcommand == "pause" else "active",
                    ).to_dict()
                if flags["json_out"]:
                    ctx.print_json(payload)
                else:
                    ctx.console.print(
                        f"[green]{subcommand.title()}d workflow automation:[/green] {positionals[0]}"  # noqa: E501
                    )
                return False
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False

        ctx.console.print(f"[red]Unknown /workflow-automations subcommand.[/red] {subcommand}")
        return False
