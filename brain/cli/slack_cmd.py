"""sb slack — Slack integration (send messages, Socket Mode listen)."""

from __future__ import annotations

import typer

from brain.cli._factory import console, get_settings


def register(app: typer.Typer) -> None:
    slack_app = typer.Typer(help="Slack — send messages and run a Socket Mode bot.")
    app.add_typer(slack_app, name="slack")

    @slack_app.command("auth")
    def auth() -> None:
        """Save your Slack bot token to keys.env.

        You need:
          - SLACK_BOT_TOKEN  (xoxb-...) — from your Slack app's OAuth page
          - SLACK_APP_TOKEN  (xapp-...) — for Socket Mode (optional)

        Example::

            sb slack auth
        """
        from pathlib import Path

        keys_path = Path.home() / ".config" / "secondbrain" / "keys.env"
        keys_path.parent.mkdir(parents=True, exist_ok=True)

        console.print("Paste your Slack bot token (xoxb-...): ", end="")
        bot_token = input().strip()
        if not bot_token.startswith("xoxb-"):
            console.print("[yellow]Warning: token doesn't start with xoxb-[/yellow]")

        console.print(
            "Paste your Slack app-level token (xapp-...) for Socket Mode, or press Enter to skip: ",
            end="",
        )
        app_token = input().strip()

        # Append (or update) in keys.env
        lines = []
        if keys_path.exists():
            lines = keys_path.read_text().splitlines()

        def _set_key(lines: list[str], key: str, value: str) -> list[str]:
            new_lines = [line for line in lines if not line.startswith(f"{key}=")]
            if value:
                new_lines.append(f"{key}={value}")
            return new_lines

        lines = _set_key(lines, "SLACK_BOT_TOKEN", bot_token)
        if app_token:
            lines = _set_key(lines, "SLACK_APP_TOKEN", app_token)

        keys_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        console.print(f"[green]Saved Slack tokens to {keys_path}[/green]")
        console.print("[dim]Reload your shell or run: source ~/.config/secondbrain/keys.env[/dim]")

    @slack_app.command("send")
    def send(
        channel: str = typer.Argument(..., help="Channel name (#general) or DM user ID"),
        message: str = typer.Argument(..., help="Message to send"),
        force: bool = typer.Option(
            False, "--force", help="Send even if proactivity level < assistant"
        ),
    ) -> None:
        """Send a message to a Slack channel or DM.

        Requires ProactivityLevel >= ASSISTANT or --force.

        Examples::

            sb slack send "#general" "Hello from SecondBrain!"
            sb slack send "U01234ABC" "Direct message"
        """
        from brain.connectors.slack import SlackConnector
        from brain.proactivity import ProactivityLevel, can_generate_drafts

        settings = get_settings()
        level = ProactivityLevel(settings.proactivity.level)

        if not force and not can_generate_drafts(level):
            console.print(
                f"[yellow]Proactivity level '{level.value}' doesn't allow sending messages.[/yellow]\n"  # noqa: E501
                "Use --force or run: sb proactivity set assistant"
            )
            raise typer.Exit(1)

        connector = SlackConnector.from_settings(settings.connectors.slack)
        try:
            result = connector.send_message(channel=channel, text=message)
            ts = result.get("ts", "")
            console.print(f"[green]Message sent to {channel}[/green] [dim](ts: {ts})[/dim]")
        except ImportError as exc:
            from rich.panel import Panel

            console.print(
                Panel(
                    f"{exc}\n\n[dim]Then re-run:[/dim] [bold]sb slack send[/bold]",
                    title="[red]Missing dependency[/red]",
                    border_style="red",
                )
            )
            raise typer.Exit(1)
        except Exception as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

    @slack_app.command("listen")
    def listen(
        briefing: bool = typer.Option(
            False, "--briefing", help="Enable /briefing command in Slack"
        ),
    ) -> None:
        """Start a Slack Socket Mode bot (blocking).

        Listens for DMs and @mentions, routes them to sb ask, and replies.
        Requires SLACK_BOT_TOKEN and SLACK_APP_TOKEN.

        Example::

            sb slack listen
        """
        from brain.connectors.slack import SlackConnector

        settings = get_settings()
        connector = SlackConnector.from_settings(settings.connectors.slack)

        def _handler(event: dict) -> str | None:
            text = event.get("text", "").strip()
            if not text:
                return None

            # Remove bot mention (<@BOTID> text → text)
            import re

            text = re.sub(r"<@[A-Z0-9]+>\s*", "", text).strip()
            if not text:
                return "Hi! Ask me anything about your SecondBrain."

            # Special /briefing command
            if briefing and text.lower() in ("/briefing", "briefing"):
                return _get_briefing()

            # Route to sb ask
            return _ask(text, settings)

        console.print("[bold]Slack bot listening... Press Ctrl+C to stop.[/bold]")
        try:
            connector.listen(_handler)
        except KeyboardInterrupt:
            console.print("\n[yellow]Slack bot stopped.[/yellow]")
        except ImportError as exc:
            from rich.panel import Panel

            console.print(
                Panel(
                    f"{exc}\n\n[dim]Then re-run:[/dim] [bold]sb slack listen[/bold]",
                    title="[red]Missing dependency[/red]",
                    border_style="red",
                )
            )
            raise typer.Exit(1)
        except Exception as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

    @slack_app.command("channels")
    def channels() -> None:
        """List Slack channels the bot is in.

        Example::

            sb slack channels
        """
        from rich.table import Table

        from brain.connectors.slack import SlackConnector

        settings = get_settings()
        connector = SlackConnector.from_settings(settings.connectors.slack)
        try:
            chs = connector.get_channels()
            if not chs:
                console.print("[dim]No channels found (check bot permissions).[/dim]")
                return
            table = Table("ID", "Name", "Members")
            for c in chs[:50]:
                table.add_row(c.get("id", ""), c.get("name", ""), str(c.get("num_members", "?")))
            console.print(table)
        except ImportError as exc:
            from rich.panel import Panel

            console.print(
                Panel(
                    f"{exc}\n\n[dim]Install with:[/dim] [bold]pip install slack-sdk[/bold]",
                    title="[red]Missing dependency[/red]",
                    border_style="red",
                )
            )
            raise typer.Exit(1)
        except Exception as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)


def _ask(question: str, settings) -> str:
    """Route a question through the SecondBrain ask pipeline."""
    try:
        from brain.cli._helpers import _get_provider
        from brain.retrieve.hybrid import HybridRetriever

        retriever = HybridRetriever(settings)
        results = retriever.retrieve(question, top_k=5)
        context = "\n\n".join(r.content[:500] for r in results) if results else ""

        provider = _get_provider(settings)
        prompt = f"Answer this question using the context below.\n\nContext:\n{context}\n\nQuestion: {question}"  # noqa: E501
        resp = provider.generate([{"role": "user", "content": prompt}])
        return resp.text.strip()
    except Exception as exc:
        return f"(Error: {exc})"


def _get_briefing() -> str:
    """Generate a short daily briefing for Slack."""
    try:
        from datetime import date

        from brain.config import get_vault_dir
        from brain.daily.log import DailyLog

        vault_root = get_vault_dir()
        log = DailyLog(vault_root)
        text = log.read()
        if text:
            return f"*Daily Log — {date.today().isoformat()}*\n\n{text[:800]}"
        return "No briefing available yet. Run `sb heartbeat run` to generate one."
    except Exception as exc:
        return f"(Briefing error: {exc})"
