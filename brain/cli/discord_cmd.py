"""sb discord — Discord integration (webhook send, bot listen)."""

from __future__ import annotations

import typer

from brain.cli._factory import console, get_settings


def register(app: typer.Typer) -> None:
    discord_app = typer.Typer(help="Discord — send messages via webhook or bot.")
    app.add_typer(discord_app, name="discord")

    @discord_app.command("auth")
    def auth() -> None:
        """Save Discord webhook URL and/or bot token to keys.env.

        For webhook-only (easiest):
          Server Settings → Integrations → Webhooks → New Webhook → Copy URL

        For bot (needed for listen mode):
          https://discord.com/developers/applications → New App → Bot → Token

        Example::

            sb discord auth
        """
        from pathlib import Path

        keys_path = Path.home() / ".config" / "secondbrain" / "keys.env"
        keys_path.parent.mkdir(parents=True, exist_ok=True)

        console.print("Paste your Discord webhook URL (or Enter to skip): ", end="")
        webhook = input().strip()

        console.print("Paste your Discord bot token (or Enter to skip): ", end="")
        bot_token = input().strip()

        lines = keys_path.read_text().splitlines() if keys_path.exists() else []

        def _set(lines: list[str], key: str, val: str) -> list[str]:
            out = [line for line in lines if not line.startswith(f"{key}=")]
            if val:
                out.append(f"{key}={val}")
            return out

        lines = _set(lines, "DISCORD_WEBHOOK_URL", webhook)
        lines = _set(lines, "DISCORD_BOT_TOKEN", bot_token)
        keys_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

        console.print(f"[green]Saved to {keys_path}[/green]")

        if webhook:
            try:
                import os

                from brain.connectors.discord import DiscordConnector

                os.environ["DISCORD_WEBHOOK_URL"] = webhook
                ok = DiscordConnector.from_webhook().test_webhook()
                if ok:
                    console.print("[green]Webhook test successful.[/green]")
            except Exception as exc:
                console.print(f"[yellow]Webhook test failed: {exc}[/yellow]")

    @discord_app.command("send")
    def send(
        message: str = typer.Argument(..., help="Message to send"),
        channel_id: str = typer.Option("", "--channel", "-c", help="Channel ID (bot mode only)"),
        username: str = typer.Option(
            "SecondBrain", "--username", help="Bot display name for webhook"
        ),
        force: bool = typer.Option(False, "--force", help="Send even if proactivity < assistant"),
    ) -> None:
        """Send a message to Discord via webhook or bot.

        Requires ProactivityLevel >= ASSISTANT or --force.

        Examples::

            sb discord send "Hello from SecondBrain!"
            sb discord send "Update" --channel 1234567890
        """
        from brain.connectors.discord import DiscordConnector
        from brain.proactivity import ProactivityLevel, can_generate_drafts

        settings = get_settings()
        level = ProactivityLevel(settings.proactivity.level)
        if not force and not can_generate_drafts(level):
            console.print(
                f"[yellow]Proactivity level '{level.value}' doesn't allow sending messages.[/yellow]\n"  # noqa: E501
                "Use --force or run: sb proactivity set assistant"
            )
            raise typer.Exit(1)

        connector = DiscordConnector.from_settings(settings.connectors.discord)
        try:
            result = connector.send_message(
                message, username=username, channel_id=channel_id or None
            )
            console.print(f"[green]Message sent.[/green] [dim]{result}[/dim]")
        except Exception as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

    @discord_app.command("listen")
    def listen() -> None:
        """Start a Discord bot and listen for messages (blocking).

        Requires DISCORD_BOT_TOKEN and discord.py installed.
        pip install discord.py

        Listens for DMs and @mentions, routes them to sb ask, and replies.

        Example::

            sb discord listen
        """
        from brain.connectors.discord import DiscordConnector

        settings = get_settings()
        connector = DiscordConnector.from_settings(settings.connectors.discord)

        def _handler(event: dict) -> str | None:
            content = event.get("content", "").strip()
            if not content:
                return None

            # Remove bot mention
            import re

            content = re.sub(r"<@!?\d+>\s*", "", content).strip()
            if not content:
                return "Hi! Ask me anything about your SecondBrain."

            return _ask(content, settings)

        console.print("[bold]Discord bot listening... Press Ctrl+C to stop.[/bold]")
        try:
            connector.listen(_handler)
        except KeyboardInterrupt:
            console.print("\n[yellow]Discord bot stopped.[/yellow]")
        except Exception as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

    @discord_app.command("test")
    def test() -> None:
        """Test the Discord webhook connection.

        Example::

            sb discord test
        """
        from brain.connectors.discord import DiscordConnector

        settings = get_settings()
        connector = DiscordConnector.from_settings(settings.connectors.discord)
        try:
            ok = connector.test_webhook()
            if ok:
                console.print("[green]Discord webhook connection successful.[/green]")
            else:
                console.print("[red]Discord webhook test failed.[/red]")
                raise typer.Exit(1)
        except Exception as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)


def _ask(question: str, settings) -> str:
    try:
        from brain.cli._helpers import _get_provider
        from brain.retrieve.hybrid import HybridRetriever

        retriever = HybridRetriever(settings)
        results = retriever.retrieve(question, top_k=5)
        context = "\n\n".join(r.content[:500] for r in results) if results else ""
        provider = _get_provider(settings)
        prompt = f"Answer this question using the context.\n\nContext:\n{context}\n\nQuestion: {question}"  # noqa: E501
        resp = provider.generate([{"role": "user", "content": prompt}])
        return resp.text.strip()[:2000]
    except Exception as exc:
        return f"(Error: {exc})"
