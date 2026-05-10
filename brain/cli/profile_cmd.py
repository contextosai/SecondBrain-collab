"""sb profile — show and edit the vault/USER.md personal profile."""

from __future__ import annotations

import os
import subprocess

import typer
from rich.table import Table

from brain.cli._factory import console


def register(app: typer.Typer) -> None:
    profile_app = typer.Typer(help="User profile — view and edit vault/USER.md.")
    app.add_typer(profile_app, name="profile")

    @profile_app.command("show")
    def show() -> None:
        """Display your current user profile parsed from vault/USER.md.

        Example::

            sb profile show
        """
        from brain.profile import load_profile
        from brain.config import get_vault_dir

        profile = load_profile(get_vault_dir())

        table = Table(show_header=False, box=None, padding=(0, 1))
        table.add_column("Field", style="bold cyan")
        table.add_column("Value")

        table.add_row("Name", profile.name or "[dim](not set)[/dim]")
        table.add_row("Email", profile.email or "[dim](not set)[/dim]")
        table.add_row("Timezone", profile.timezone)
        table.add_row("Team", profile.team or "[dim](not set)[/dim]")

        if profile.accounts:
            for svc, acct in profile.accounts.items():
                table.add_row(f"Account ({svc})", acct)

        if profile.gcal_calendars:
            table.add_row("GCal calendars", ", ".join(profile.gcal_calendars))

        if profile.slack_channels:
            table.add_row("Slack channels", ", ".join(profile.slack_channels))

        if profile.slack_briefing_channel:
            table.add_row("Slack briefing channel", profile.slack_briefing_channel)

        if profile.preferences:
            for key, value in profile.iter_preference_items():
                table.add_row(f"Pref ({key})", value)

        console.print(table)

    @profile_app.command("edit")
    def edit() -> None:
        """Open vault/USER.md in your default editor.

        Uses the EDITOR environment variable, falling back to 'vi'.

        Example::

            sb profile edit
        """
        from brain.config import get_vault_dir

        vault_root = get_vault_dir()
        path = vault_root / "USER.md"

        if not path.exists():
            _create_template(path)
            console.print(f"[green]Created template at {path}[/green]")

        editor = os.environ.get("EDITOR", "vi")
        subprocess.run([editor, str(path)], check=False)


def _create_template(path) -> None:
    from pathlib import Path

    Path(path).parent.mkdir(parents=True, exist_ok=True)
    template = Path(__file__).resolve().parents[1] / "profile" / "USER.md.template"
    if template.exists():
        content = template.read_text(encoding="utf-8")
    else:
        # Fallback if template file is missing
        content = (
            '---\nname: ""\nemail: ""\ntimezone: UTC\nteam: ""\n'
            'accounts:\n  github: ""\n  gmail: ""\n  slack: ""\n'
            "gcal_calendars:\n  - primary\nslack_channels: []\n"
            'slack_briefing_channel: ""\n'
            "# Recommended preferences buckets: communication, execution, heartbeat,\n"
            "# drafts, meetings, focus\n"
            "preferences: {}\n---\n\n"
            "# About Me\n\nSee brain/profile/USER.md.template for field docs.\n"
        )
    Path(path).write_text(content, encoding="utf-8")
