"""sb daily — view and append to today's vault/daily log."""

from __future__ import annotations

from datetime import date

import typer
from rich.markdown import Markdown
from rich.panel import Panel

from brain.cli._factory import console


def register(app: typer.Typer) -> None:
    daily_app = typer.Typer(help="Daily log — view and append to vault/daily/YYYY-MM-DD.md.")
    app.add_typer(daily_app, name="daily")

    @daily_app.command("show")
    def show(
        log_date: str = typer.Option(
            "",
            "--date",
            "-d",
            help="Date to show (YYYY-MM-DD). Defaults to today.",
        ),
    ) -> None:
        """Show today's (or a specified date's) daily log.

        Examples::

            sb daily show
            sb daily show --date 2026-04-05
        """
        from brain.daily.log import DailyLog
        from brain.config import get_vault_dir

        vault_root = get_vault_dir()
        target = _parse_date(log_date)
        log = DailyLog(vault_root, date=target)

        if not log.exists():
            console.print(f"[yellow]No daily log for {target.isoformat()}.[/yellow]")
            console.print(f"[dim]Path: {log.path}[/dim]")
            return

        text = log.read()
        console.print(
            Panel(
                Markdown(text),
                title=f"[bold]Daily Log — {target.isoformat()}[/bold]",
                border_style="blue",
            )
        )

    @daily_app.command("append")
    def append(
        text: str = typer.Argument(..., help="Text to append to today's log"),
        section: str = typer.Option("note", "--section", "-s", help="Section heading"),
    ) -> None:
        """Append a note to today's daily log.

        Examples::

            sb daily append "Finished the refactor"
            sb daily append "Meeting went well" --section meeting
        """
        from brain.daily.log import DailyLog
        from brain.config import get_vault_dir

        vault_root = get_vault_dir()
        log = DailyLog(vault_root)
        log.append(section, text)
        console.print(f"[green]Appended to {log.path.name}[/green]")


def _parse_date(s: str) -> date:
    if not s:
        return date.today()
    try:
        return date.fromisoformat(s)
    except ValueError:
        raise typer.BadParameter(f"Invalid date format: {s!r} (expected YYYY-MM-DD)")
