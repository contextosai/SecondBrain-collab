"""sb habits — track daily habits from vault/HABITS.md."""

from __future__ import annotations

import typer
from rich.table import Table

from brain.cli._factory import console, get_settings


def register(app: typer.Typer) -> None:
    habits_app = typer.Typer(help="Habits tracker — daily checklist from vault/HABITS.md.")
    app.add_typer(habits_app, name="habits")

    @habits_app.command("show")
    def show() -> None:
        """Show today's habit checklist with completion status.

        Example::

            sb habits show
        """
        from brain.config import get_vault_dir
        from brain.daily.log import DailyLog
        from brain.habits.tracker import HabitsTracker

        vault_root = get_vault_dir()
        tracker = HabitsTracker(vault_root)
        tracker.load()

        if not tracker.habits():
            console.print(
                "[yellow]No habits defined. Create vault/HABITS.md to get started.[/yellow]"
            )
            console.print("[dim]Run: sb habits template[/dim]")
            return

        log = DailyLog(vault_root)
        daily_text = log.read()
        habits = tracker.check_today(daily_text)

        table = Table("Status", "Habit", "Pillar", "Description", show_header=True)
        for h in habits:
            status = "[green]✓[/green]" if h.completed_today else "[red]○[/red]"
            table.add_row(status, h.name, h.pillar, h.description[:60])

        done = sum(1 for h in habits if h.completed_today)
        total = len(habits)
        console.print(table)
        console.print(f"\n[bold]{done}/{total} habits completed today[/bold]")

    @habits_app.command("check")
    def check(
        name: str = typer.Argument(..., help="Name of the habit to mark complete"),
    ) -> None:
        """Mark a habit as complete for today.

        Example::

            sb habits check Exercise
        """
        from brain.config import get_vault_dir
        from brain.habits.tracker import HabitsTracker

        vault_root = get_vault_dir()
        tracker = HabitsTracker(vault_root)
        tracker.load()

        if tracker.mark_complete(name):
            console.print(f"[green]Habit '{name}' marked complete.[/green]")
        else:
            known = [h.name for h in tracker.habits()]
            console.print(f"[red]Habit '{name}' not found.[/red]")
            if known:
                console.print(f"[dim]Known habits: {', '.join(known)}[/dim]")

    @habits_app.command("nudge")
    def nudge(
        no_llm: bool = typer.Option(False, "--no-llm", help="Skip LLM, print pending habits only"),
    ) -> None:
        """Get an LLM-generated motivational nudge for incomplete habits.

        Example::

            sb habits nudge
        """
        from brain.config import get_vault_dir
        from brain.daily.log import DailyLog
        from brain.habits.tracker import HabitsTracker

        vault_root = get_vault_dir()
        tracker = HabitsTracker(vault_root)
        log = DailyLog(vault_root)
        daily_text = log.read()
        habits = tracker.check_today(daily_text)
        pending = [h for h in habits if not h.completed_today]

        if not pending:
            console.print("[green]All habits complete — great work today![/green]")
            return

        names = ", ".join(h.name for h in pending)
        console.print(f"[yellow]Pending habits:[/yellow] {names}")

        if no_llm:
            return

        settings = get_settings()
        try:
            from brain.cli._helpers import _get_provider

            provider = _get_provider(settings)
            prompt = (
                f"The user has these habits still pending for today: {names}.\n"
                "Write a short (2-3 sentences) warm, encouraging nudge to motivate them. "
                "Be specific about the habits. No lists, just natural prose."
            )
            with console.status("Generating nudge..."):
                resp = provider.generate([{"role": "user", "content": prompt}])
            console.print(f"\n[italic]{resp.text}[/italic]")
        except Exception:
            console.print("[dim](No LLM available for nudge)[/dim]")

    @habits_app.command("template")
    def template() -> None:
        """Create a starter vault/HABITS.md template.

        Example::

            sb habits template
        """
        from brain.config import get_vault_dir

        path = get_vault_dir() / "HABITS.md"
        if path.exists():
            console.print(f"[yellow]vault/HABITS.md already exists at {path}[/yellow]")
            return

        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "---\n"
            "pillars:\n"
            "  - name: health\n"
            "    description: Physical and mental wellbeing\n"
            "  - name: learning\n"
            "    description: Continuous growth\n"
            "  - name: focus\n"
            "    description: Deep work and presence\n"
            "habits:\n"
            "  - name: Exercise\n"
            "    pillar: health\n"
            "    description: At least 20 minutes of movement\n"
            "    auto_detect:\n"
            "      - workout\n"
            "      - ran\n"
            "      - gym\n"
            "      - walk\n"
            "  - name: Read\n"
            "    pillar: learning\n"
            "    description: Read a book or article\n"
            "    auto_detect:\n"
            "      - read\n"
            "      - reading\n"
            "  - name: Deep Work\n"
            "    pillar: focus\n"
            "    description: 90+ minutes of focused work without distractions\n"
            "    auto_detect:\n"
            "      - deep work\n"
            "      - focus block\n"
            "---\n\n"
            "# Habits\n\n"
            "Edit the frontmatter above to define your habits and pillars.\n"
            "The `auto_detect` keywords are matched against today's daily log.\n",
            encoding="utf-8",
        )
        console.print(f"[green]Created habits template at {path}[/green]")
