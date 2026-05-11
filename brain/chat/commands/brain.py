"""The /brain slash command for super-intelligence demo operations in chat REPL."""

from __future__ import annotations

from typing import Any

from rich.table import Table

from .base import CommandContext, confirm_mutating_command
from .parsing import FlagSpec, parse_flags


class BrainCommand:
    name = "brain"
    aliases: tuple[str, ...] = ()
    help_text = "/brain <demo|queue|enqueue|run|chief|notes|dream|insights>"

    def __init__(self, ctx: CommandContext) -> None:
        _ = ctx

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "help": None,
            "demo": {"--json": None},
            "queue": {"--status": None, "--limit": None, "--json": None},
            "enqueue": {"--query": None, "--priority": None, "--yes": None, "--json": None},
            "run": {"--max-items": None, "--dry-run": None, "--yes": None, "--json": None},
            "chief": {"--dry-run": None, "--limit": None, "--yes": None, "--json": None},
            "notes": {"--status": None, "--limit": None, "--json": None},
            "dream": {"--lookback-days": None, "--dry-run": None, "--yes": None, "--json": None},
            "insights": {
                "--query": None,
                "--status": None,
                "--type": None,
                "--limit": None,
                "--json": None,
            },
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        if len(tokens) == 1 or tokens[1] in {"help", "-h", "--help"}:
            self._print_help(ctx)
            return False

        action = tokens[1].lower()
        args = tokens[2:]
        handlers = {
            "demo": self._demo,
            "queue": self._queue,
            "enqueue": self._enqueue,
            "run": self._run,
            "chief": self._chief,
            "notes": self._notes,
            "dream": self._dream,
            "insights": self._insights,
        }
        handler = handlers.get(action)
        if handler is None:
            ctx.console.print(f"[red]Unknown /brain action:[/red] {action}")
            self._print_help(ctx)
            return False
        return handler(args, state, ctx)

    def _print_help(self, ctx: CommandContext) -> None:
        ctx.console.print(
            "\n".join(
                [
                    "[bold]Usage:[/bold] /brain <action> [args]",
                    "",
                    "  /brain demo",
                    "  /brain queue [--status <status>] [--limit <n>] [--json]",
                    "  /brain enqueue <topic> [--query <text>] [--priority <n>] [--yes] [--json]",
                    "  /brain run [--max-items <n>] [--dry-run] [--yes] [--json]",
                    "  /brain chief [--dry-run] [--limit <n>] [--yes] [--json]",
                    "  /brain notes [--status <status>] [--limit <n>] [--json]",
                    "  /brain dream [--lookback-days <n>] [--dry-run] [--yes] [--json]",
                    "  /brain insights [--query <text>] [--status <s>] [--type <t>] [--limit <n>] [--json]",  # noqa: E501
                ]
            )
        )

    def _demo(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        _ = state
        try:
            flags, positional = parse_flags(args, [], boolean_flags={"--json"})
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if positional:
            ctx.console.print("[red]Usage:[/red] /brain demo [--json]")
            return False

        steps = [
            {
                "step": 1,
                "command": '/brain enqueue "updated_at migration mismatch" --query "why updated_at missing"',  # noqa: E501
            },
            {"step": 2, "command": "/brain queue --json"},
            {"step": 3, "command": "/brain run --json"},
            {"step": 4, "command": "/brain chief --dry-run --json"},
            {"step": 5, "command": "/brain dream --dry-run --json"},
            {"step": 6, "command": '/brain insights --query "migration updated_at" --json'},
        ]
        if bool(flags.get("--json")):
            ctx.print_json(steps)
            return False

        ctx.console.print("[bold]Super Intelligence Demo (in-chat)[/bold]")
        for row in steps:
            ctx.console.print(f"  {row['step']}. {row['command']}")
        return False

    def _queue(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        _ = state
        specs = [
            FlagSpec("--status", True, str, None),
            FlagSpec("--limit", True, int, 20),
        ]
        try:
            flags, positional = parse_flags(args, specs, boolean_flags={"--json"})
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if positional:
            ctx.console.print(
                "[red]Usage:[/red] /brain queue [--status <status>] [--limit <n>] [--json]"
            )
            return False

        from brain.cli._factory import get_research_queue_store

        store = get_research_queue_store()
        if store is None:
            ctx.console.print("[yellow]Autonomous research is disabled.[/yellow]")
            return False
        rows = store.list(status=flags["--status"], limit=max(1, int(flags["--limit"])))

        if bool(flags.get("--json")):
            ctx.print_json([row.to_dict() for row in rows])
            return False
        if not rows:
            ctx.console.print("[dim]Research queue is empty.[/dim]")
            return False

        table = Table(title=f"Research Queue ({len(rows)})")
        table.add_column("ID", style="dim", max_width=16)
        table.add_column("Status")
        table.add_column("Pri", justify="right")
        table.add_column("Topic", style="green")
        for row in rows:
            table.add_row(row.queue_id[:16], row.status, str(row.priority), row.topic[:64])
        ctx.console.print(table)
        return False

    def _enqueue(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        specs = [
            FlagSpec("--query", True, str, ""),
            FlagSpec("--priority", True, int, 4),
        ]
        try:
            flags, positional = parse_flags(args, specs, boolean_flags={"--yes", "--json"})
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if not positional:
            ctx.console.print(
                "[red]Usage:[/red] /brain enqueue <topic> [--query <text>] [--priority <n>] [--yes] [--json]"  # noqa: E501
            )
            return False

        if not confirm_mutating_command(
            state,
            ctx,
            command_name="/brain enqueue",
            force_yes=bool(flags.get("--yes")),
        ):
            return False

        topic = " ".join(positional).strip()
        from brain.cli._factory import get_research_queue_store

        store = get_research_queue_store()
        if store is None:
            ctx.console.print("[yellow]Autonomous research is disabled.[/yellow]")
            return False
        row = store.enqueue(
            topic=topic,
            query_text=str(flags["--query"] or topic),
            trigger_type="chat_slash",
            trigger_text=f"Queued from /brain enqueue in session {state.session_id}",
            session_id=state.session_id,
            priority=int(flags["--priority"]),
            payload={"source": "chat_slash"},
        )
        if bool(flags.get("--json")):
            ctx.print_json(row.to_dict())
            return False
        ctx.console.print(f"[green]Queued research task:[/green] {row.queue_id}")
        return False

    def _run(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        specs = [FlagSpec("--max-items", True, int, 3)]
        try:
            flags, positional = parse_flags(
                args, specs, boolean_flags={"--dry-run", "--yes", "--json"}
            )
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if positional:
            ctx.console.print(
                "[red]Usage:[/red] /brain run [--max-items <n>] [--dry-run] [--yes] [--json]"
            )
            return False

        dry_run = bool(flags.get("--dry-run"))
        if not dry_run:
            if not confirm_mutating_command(
                state,
                ctx,
                command_name="/brain run",
                force_yes=bool(flags.get("--yes")),
            ):
                return False

        from brain.cli._factory import get_autonomous_research_learner

        learner = get_autonomous_research_learner()
        if learner is None:
            ctx.console.print("[yellow]Autonomous research is disabled.[/yellow]")
            return False
        rows = learner.process_due(max_items=max(1, int(flags["--max-items"])), dry_run=dry_run)
        if bool(flags.get("--json")):
            ctx.print_json(rows)
            return False
        if not rows:
            ctx.console.print("[dim]No due research items.[/dim]")
            return False
        ctx.console.print(f"[green]Processed research items:[/green] {len(rows)}")
        return False

    def _chief(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        specs = [FlagSpec("--limit", True, int, 10)]
        try:
            flags, positional = parse_flags(
                args, specs, boolean_flags={"--dry-run", "--yes", "--json"}
            )
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if positional:
            ctx.console.print(
                "[red]Usage:[/red] /brain chief [--dry-run] [--limit <n>] [--yes] [--json]"
            )
            return False

        dry_run = bool(flags.get("--dry-run"))
        if not dry_run:
            if not confirm_mutating_command(
                state,
                ctx,
                command_name="/brain chief",
                force_yes=bool(flags.get("--yes")),
            ):
                return False

        from brain.cli._factory import get_chief_of_staff

        chief = get_chief_of_staff()
        if chief is None:
            ctx.console.print("[yellow]Chief-of-staff subsystem is disabled.[/yellow]")
            return False
        rows = chief.run(dry_run=dry_run, limit=max(1, int(flags["--limit"])))
        if bool(flags.get("--json")):
            ctx.print_json([row.to_dict() for row in rows])
            return False
        if not rows:
            ctx.console.print("[dim]No chief notes generated.[/dim]")
            return False
        ctx.console.print(f"[green]Chief notes generated:[/green] {len(rows)}")
        return False

    def _notes(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        _ = state
        specs = [
            FlagSpec("--status", True, str, "active"),
            FlagSpec("--limit", True, int, 20),
        ]
        try:
            flags, positional = parse_flags(args, specs, boolean_flags={"--json"})
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if positional:
            ctx.console.print(
                "[red]Usage:[/red] /brain notes [--status <status>] [--limit <n>] [--json]"
            )
            return False

        from brain.cli._factory import get_chief_of_staff

        chief = get_chief_of_staff()
        if chief is None:
            ctx.console.print("[yellow]Chief-of-staff subsystem is disabled.[/yellow]")
            return False
        rows = chief.list_notes(status=flags["--status"], limit=max(1, int(flags["--limit"])))
        if bool(flags.get("--json")):
            ctx.print_json([row.to_dict() for row in rows])
            return False
        if not rows:
            ctx.console.print("[dim]No chief notes found.[/dim]")
            return False
        table = Table(title=f"Chief Notes ({len(rows)})")
        table.add_column("ID", style="dim", max_width=16)
        table.add_column("Priority", justify="right")
        table.add_column("Title", style="green")
        for row in rows:
            table.add_row(row.note_id[:16], f"{row.priority:.2f}", row.title[:72])
        ctx.console.print(table)
        return False

    def _dream(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        specs = [FlagSpec("--lookback-days", True, int, 0)]
        try:
            flags, positional = parse_flags(
                args, specs, boolean_flags={"--dry-run", "--yes", "--json"}
            )
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if positional:
            ctx.console.print(
                "[red]Usage:[/red] /brain dream [--lookback-days <n>] [--dry-run] [--yes] [--json]"
            )
            return False

        dry_run = bool(flags.get("--dry-run"))
        if not dry_run:
            if not confirm_mutating_command(
                state,
                ctx,
                command_name="/brain dream",
                force_yes=bool(flags.get("--yes")),
            ):
                return False

        from brain.cli._factory import get_dreamer

        dreamer = get_dreamer()
        if dreamer is None:
            ctx.console.print("[yellow]Intelligence or memory subsystem is disabled.[/yellow]")
            return False
        lookback_days = int(flags["--lookback-days"])
        if lookback_days <= 0:
            lookback_days = int(ctx.settings.intelligence.lookback_days)
        report = dreamer.dream(lookback_days=lookback_days, dry_run=dry_run)
        if bool(flags.get("--json")):
            ctx.print_json(report.to_dict())
            return False
        ctx.console.print(
            f"[green]Dream complete:[/green] method={report.method} proposed={len(report.proposed)} "  # noqa: E501
            f"created={len(report.created_ids)} dedup={report.dedup_hits}"
        )
        return False

    def _insights(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        _ = state
        specs = [
            FlagSpec("--query", True, str, ""),
            FlagSpec("--status", True, str, None),
            FlagSpec("--type", True, str, None),
            FlagSpec("--limit", True, int, 20),
        ]
        try:
            flags, positional = parse_flags(args, specs, boolean_flags={"--json"})
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if positional:
            ctx.console.print(
                "[red]Usage:[/red] /brain insights [--query <text>] [--status <s>] [--type <t>] [--limit <n>] [--json]"  # noqa: E501
            )
            return False

        from brain.cli._factory import get_insight_store

        store = get_insight_store()
        if store is None:
            ctx.console.print("[yellow]Memory/intelligence subsystem is disabled.[/yellow]")
            return False
        query = str(flags["--query"] or "").strip()
        limit = max(1, int(flags["--limit"]))
        if query:
            rows = store.search(query, status=flags["--status"], limit=limit)
            if flags["--type"]:
                rows = [row for row in rows if row.insight_type == flags["--type"]][:limit]
        else:
            rows = store.list(status=flags["--status"], insight_type=flags["--type"], limit=limit)

        if bool(flags.get("--json")):
            ctx.print_json([row.to_dict() for row in rows])
            return False
        if not rows:
            ctx.console.print("[dim]No insights found.[/dim]")
            return False
        table = Table(title=f"Insights ({len(rows)})")
        table.add_column("ID", style="dim", max_width=16)
        table.add_column("Type", style="cyan")
        table.add_column("Title", style="green")
        table.add_column("Importance", justify="right")
        for row in rows:
            table.add_row(
                row.insight_id[:16], row.insight_type, row.title[:60], f"{row.importance:.2f}"
            )
        ctx.console.print(table)
        return False
