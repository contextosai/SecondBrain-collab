"""sb teams — Microsoft Teams integration commands."""

from __future__ import annotations

import json

import typer

from brain.cli._factory import console, get_settings
from brain.cli.teams_extra_cmds import register_extra_commands
from brain.cli.teams_planner_cmds import register_planner_commands
from brain.cli.teams_support import (
    emit_preview,
    graph_error_message,
    message_preview,
    parse_json_objects,
    parse_mentions,
)


def register(app: typer.Typer) -> None:
    teams_app = typer.Typer(help="Microsoft Teams — Graph-backed chat reads and sends.")
    app.add_typer(teams_app, name="teams")
    register_extra_commands(
        teams_app,
        connector_factory=lambda: _connector(),
        call=_call,
        emit_payload=lambda payload, json_out: _emit_payload(payload, json_out=json_out),
        require_force=_require_force,
    )
    register_planner_commands(
        teams_app,
        connector_factory=lambda: _connector(),
        call=_call,
        emit_payload=lambda payload, json_out: _emit_payload(payload, json_out=json_out),
        require_force=_require_force,
    )

    @teams_app.command("auth")
    def auth(
        token_env: str = typer.Option(
            "TEAMS_GRAPH_TOKEN",
            "--token-env",
            help="Environment/keychain name for the Microsoft Graph access token.",
        ),
        value: str | None = typer.Argument(
            None,
            help="Token value. Omit to be prompted securely.",
        ),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Store the Microsoft Graph access token in the SecondBrain keychain."""
        from brain.secrets import KeyringSecretStore, KeyringUnavailableError

        token_name = str(token_env or "TEAMS_GRAPH_TOKEN").strip() or "TEAMS_GRAPH_TOKEN"
        token_value = value
        if token_value is None:
            token_value = typer.prompt(f"Value for {token_name}", hide_input=True)
        token_value = str(token_value or "").strip()
        if not token_value:
            console.print("[red]Token value must not be empty.[/red]")
            raise typer.Exit(1)

        try:
            KeyringSecretStore().set(token_name, token_value)
        except KeyringUnavailableError as exc:
            console.print(f"[red]Keychain unavailable:[/red] {exc}")
            console.print(f"[dim]Fallback for this shell: export {token_name}=<token>[/dim]")
            raise typer.Exit(1) from exc

        if json_out:
            typer.echo(json.dumps({"stored": True, "token_env": token_name}, ensure_ascii=True))
            return
        console.print(f"[green]Stored[/green] {token_name} in the SecondBrain keychain.")

    @teams_app.command("login")
    def login(json_out: bool = typer.Option(False, "--json")) -> None:
        """Use the signed-in Azure CLI account as the Teams token provider."""
        from brain.connectors.teams import fetch_azure_cli_graph_token

        resolved = fetch_azure_cli_graph_token()
        payload = {
            "configured": bool(resolved.token),
            "provider": "azure_cli",
            "token_source": resolved.source,
            "detail": resolved.detail,
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            if not resolved.token:
                raise typer.Exit(1)
            return
        if resolved.token:
            console.print("[green]Teams can use the signed-in Azure CLI account.[/green]")
            console.print(
                "[dim]Azure CLI manages token refresh; no token was copied. "
                "If Teams chat APIs return 403, use `sb teams device-login` with an "
                "Entra public-client app that has Teams Graph delegated permissions.[/dim]"
            )
            return
        console.print("[red]Azure CLI Graph token is not available.[/red]")
        if resolved.detail:
            console.print(f"[dim]{resolved.detail}[/dim]")
        console.print("[dim]Install Azure CLI if needed, then run: az login[/dim]")
        raise typer.Exit(1)

    @teams_app.command("status")
    def status(json_out: bool = typer.Option(False, "--json")) -> None:
        """Show Microsoft Teams connector configuration status."""
        from brain.connectors.teams import teams_status_snapshot

        payload = teams_status_snapshot(get_settings())
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        icon = "[green]ok[/green]" if payload["ok"] else "[red]missing[/red]"
        console.print(f"Teams Graph: {icon} {payload['detail']}")
        console.print(
            f"[dim]auth_provider={payload['auth_provider']} token_env={payload['token_env']} "
            f"base_url={payload['base_url']}[/dim]"
        )

    @teams_app.command("auth-doctor")
    def auth_doctor(json_out: bool = typer.Option(False, "--json")) -> None:
        """Diagnose Teams Graph authentication setup."""
        from brain.connectors.teams import teams_auth_diagnostics

        payload = teams_auth_diagnostics(get_settings())
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            if not payload["configured"]:
                raise typer.Exit(1)
            return
        icon = "[green]ok[/green]" if payload["configured"] else "[red]missing[/red]"
        console.print(f"Teams Graph auth: {icon} source={payload['token_source']}")
        console.print(
            f"[dim]auth_provider={payload['auth_provider']} token_env={payload['token_env']} "
            f"azure_cli_found={payload['azure_cli_found']}[/dim]"
        )
        if payload["detail"]:
            console.print(f"[dim]{payload['detail']}[/dim]")
        for action in payload["suggested_actions"]:
            console.print(f"- {action}")
        if not payload["configured"]:
            raise typer.Exit(1)

    @teams_app.command("profile")
    def profile(json_out: bool = typer.Option(False, "--json")) -> None:
        """Read the signed-in Microsoft Graph profile."""
        connector = _connector()
        payload = _call(connector.get_profile)
        _emit_payload(payload, json_out=json_out)

    @teams_app.command("chats")
    def chats(
        limit: int = typer.Option(20, "--limit", min=1, max=100),
        all_pages: bool = typer.Option(False, "--all-pages", help="Follow Graph nextLink pages."),
        max_pages: int = typer.Option(5, "--max-pages", min=1, max=25),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """List recent Teams chats."""
        connector = _connector()
        payload = _call(
            lambda: connector.list_chats(limit=limit, all_pages=all_pages, max_pages=max_pages)
        )
        _emit_payload(payload, json_out=json_out)

    @teams_app.command("messages")
    def messages(
        chat_id: str = typer.Argument(..., help="Microsoft Teams chat ID."),
        limit: int = typer.Option(20, "--limit", min=1, max=100),
        all_pages: bool = typer.Option(False, "--all-pages", help="Follow Graph nextLink pages."),
        max_pages: int = typer.Option(5, "--max-pages", min=1, max=25),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Read recent messages from one Teams chat."""
        connector = _connector()
        payload = _call(
            lambda: connector.list_chat_messages(
                chat_id,
                limit=limit,
                all_pages=all_pages,
                max_pages=max_pages,
            )
        )
        _emit_payload(payload, json_out=json_out)

    @teams_app.command("chat-message")
    def chat_message(
        chat_id: str = typer.Argument(..., help="Microsoft Teams chat ID."),
        message_id: str = typer.Argument(..., help="Microsoft Teams chat message ID."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Fetch one Teams chat message by ID."""
        connector = _connector()
        payload = _call(lambda: connector.get_chat_message(chat_id, message_id))
        _emit_payload(payload, json_out=json_out)

    @teams_app.command("joined-teams")
    def joined_teams(
        limit: int = typer.Option(20, "--limit", min=1, max=100),
        all_pages: bool = typer.Option(False, "--all-pages", help="Follow Graph nextLink pages."),
        max_pages: int = typer.Option(5, "--max-pages", min=1, max=25),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """List Microsoft Teams teams joined by the signed-in user."""
        connector = _connector()
        payload = _call(
            lambda: connector.list_joined_teams(
                limit=limit,
                all_pages=all_pages,
                max_pages=max_pages,
            )
        )
        _emit_payload(payload, json_out=json_out)

    @teams_app.command("channels")
    def channels(
        team_id: str = typer.Argument(..., help="Microsoft Teams team ID."),
        limit: int = typer.Option(50, "--limit", min=1, max=100),
        all_pages: bool = typer.Option(False, "--all-pages", help="Follow Graph nextLink pages."),
        max_pages: int = typer.Option(5, "--max-pages", min=1, max=25),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """List channels for one Microsoft Teams team."""
        connector = _connector()
        payload = _call(
            lambda: connector.list_channels(
                team_id,
                limit=limit,
                all_pages=all_pages,
                max_pages=max_pages,
            )
        )
        _emit_payload(payload, json_out=json_out)

    @teams_app.command("channel-messages")
    def channel_messages(
        team_id: str = typer.Argument(..., help="Microsoft Teams team ID."),
        channel_id: str = typer.Argument(..., help="Microsoft Teams channel ID."),
        limit: int = typer.Option(20, "--limit", min=1, max=100),
        all_pages: bool = typer.Option(False, "--all-pages", help="Follow Graph nextLink pages."),
        max_pages: int = typer.Option(5, "--max-pages", min=1, max=25),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Read recent messages from one Teams channel."""
        connector = _connector()
        payload = _call(
            lambda: connector.list_channel_messages(
                team_id,
                channel_id,
                limit=limit,
                all_pages=all_pages,
                max_pages=max_pages,
            )
        )
        _emit_payload(payload, json_out=json_out)

    @teams_app.command("channel-message")
    def channel_message(
        team_id: str = typer.Argument(..., help="Microsoft Teams team ID."),
        channel_id: str = typer.Argument(..., help="Microsoft Teams channel ID."),
        message_id: str = typer.Argument(..., help="Microsoft Teams channel message ID."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Fetch one Teams channel message by ID."""
        connector = _connector()
        payload = _call(lambda: connector.get_channel_message(team_id, channel_id, message_id))
        _emit_payload(payload, json_out=json_out)

    @teams_app.command("channel-replies")
    def channel_replies(
        team_id: str = typer.Argument(..., help="Microsoft Teams team ID."),
        channel_id: str = typer.Argument(..., help="Microsoft Teams channel ID."),
        message_id: str = typer.Argument(..., help="Microsoft Teams channel message ID."),
        limit: int = typer.Option(20, "--limit", min=1, max=50),
        all_pages: bool = typer.Option(False, "--all-pages", help="Follow Graph nextLink pages."),
        max_pages: int = typer.Option(5, "--max-pages", min=1, max=25),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Read replies under one Teams channel message."""
        connector = _connector()
        payload = _call(
            lambda: connector.list_channel_message_replies(
                team_id,
                channel_id,
                message_id,
                limit=limit,
                all_pages=all_pages,
                max_pages=max_pages,
            )
        )
        _emit_payload(payload, json_out=json_out)

    @teams_app.command("resolve-users")
    def resolve_users(
        query: str = typer.Argument(..., help="Display name, email, or user principal prefix."),
        limit: int = typer.Option(10, "--limit", min=1, max=50),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Resolve Microsoft Entra users for Teams routing and mentions."""
        connector = _connector()
        payload = _call(lambda: connector.resolve_users(query, limit=limit))
        _emit_payload(payload, json_out=json_out)

    @teams_app.command("resolve-team")
    def resolve_team(
        query: str = typer.Argument(..., help="Joined team name or ID text to match."),
        limit: int = typer.Option(100, "--limit", min=1, max=100),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Resolve joined Microsoft Teams teams by visible name or ID."""
        connector = _connector()
        payload = _call(lambda: connector.resolve_joined_teams(query, limit=limit))
        _emit_payload(payload, json_out=json_out)

    @teams_app.command("resolve-channel")
    def resolve_channel(
        team_id: str = typer.Argument(..., help="Microsoft Teams team ID."),
        query: str = typer.Argument(..., help="Channel name or ID text to match."),
        limit: int = typer.Option(100, "--limit", min=1, max=100),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Resolve channels inside one Microsoft Teams team."""
        connector = _connector()
        payload = _call(lambda: connector.resolve_channels(team_id, query, limit=limit))
        _emit_payload(payload, json_out=json_out)

    @teams_app.command("resolve-chat")
    def resolve_chat(
        query: str = typer.Argument(..., help="Chat topic, type, or ID text to match."),
        limit: int = typer.Option(100, "--limit", min=1, max=100),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Resolve recent chats by topic, type, or ID."""
        connector = _connector()
        payload = _call(lambda: connector.resolve_chats(query, limit=limit))
        _emit_payload(payload, json_out=json_out)

    @teams_app.command("send-chat")
    def send_chat(
        chat_id: str = typer.Argument(..., help="Microsoft Teams chat ID."),
        message: str = typer.Argument(..., help="Plain-text message to send."),
        html: bool = typer.Option(False, "--html", help="Send the message body as HTML."),
        mentions_raw: list[str] | None = typer.Option(
            None,
            "--mention",
            help="Mention in USER_ID=Display Name form. Repeat for multiple mentions.",
        ),
        attachment_json: list[str] | None = typer.Option(
            None,
            "--attachment-json",
            help="Graph chatMessage attachment JSON object. Repeat for multiple attachments.",
        ),
        dry_run: bool = typer.Option(False, "--dry-run", help="Preview without posting."),
        force: bool = typer.Option(False, "--force", help="Confirm this external write."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Send a message to an existing Teams chat."""
        mentions = parse_mentions(mentions_raw)
        attachments = parse_json_objects(attachment_json, label="attachment")
        content_type = "html" if html else "text"
        if dry_run:
            emit_preview(
                message_preview(
                    "send_chat",
                    chat_id=chat_id,
                    message=message,
                    content_type=content_type,
                    mentions=mentions,
                    attachments=attachments,
                ),
                json_out,
            )
            return
        _require_force(force)
        connector = _connector()
        payload = _call(
            lambda: connector.send_chat_message(
                chat_id,
                message,
                content_type=content_type,
                mentions=mentions,
                attachments=attachments,
            )
        )
        _emit_payload(payload, json_out=json_out)

    @teams_app.command("send-channel")
    def send_channel(
        team_id: str = typer.Argument(..., help="Microsoft Teams team ID."),
        channel_id: str = typer.Argument(..., help="Microsoft Teams channel ID."),
        message: str = typer.Argument(..., help="Plain-text message to send."),
        html: bool = typer.Option(False, "--html", help="Send the message body as HTML."),
        mentions_raw: list[str] | None = typer.Option(None, "--mention"),
        attachment_json: list[str] | None = typer.Option(None, "--attachment-json"),
        dry_run: bool = typer.Option(False, "--dry-run", help="Preview without posting."),
        force: bool = typer.Option(False, "--force", help="Confirm this external write."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Send a message to a Teams channel."""
        mentions = parse_mentions(mentions_raw)
        attachments = parse_json_objects(attachment_json, label="attachment")
        content_type = "html" if html else "text"
        if dry_run:
            emit_preview(
                message_preview(
                    "send_channel",
                    team_id=team_id,
                    channel_id=channel_id,
                    message=message,
                    content_type=content_type,
                    mentions=mentions,
                    attachments=attachments,
                ),
                json_out,
            )
            return
        _require_force(force)
        connector = _connector()
        payload = _call(
            lambda: connector.send_channel_message(
                team_id,
                channel_id,
                message,
                content_type=content_type,
                mentions=mentions,
                attachments=attachments,
            )
        )
        _emit_payload(payload, json_out=json_out)

    @teams_app.command("send-channel-reply")
    def send_channel_reply(
        team_id: str = typer.Argument(..., help="Microsoft Teams team ID."),
        channel_id: str = typer.Argument(..., help="Microsoft Teams channel ID."),
        message_id: str = typer.Argument(..., help="Microsoft Teams channel message ID."),
        message: str = typer.Argument(..., help="Plain-text reply to send."),
        html: bool = typer.Option(False, "--html", help="Send the reply body as HTML."),
        mentions_raw: list[str] | None = typer.Option(None, "--mention"),
        attachment_json: list[str] | None = typer.Option(None, "--attachment-json"),
        dry_run: bool = typer.Option(False, "--dry-run", help="Preview without posting."),
        force: bool = typer.Option(False, "--force", help="Confirm this external write."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Send a reply under one Teams channel message."""
        mentions = parse_mentions(mentions_raw)
        attachments = parse_json_objects(attachment_json, label="attachment")
        content_type = "html" if html else "text"
        if dry_run:
            emit_preview(
                message_preview(
                    "send_channel_reply",
                    team_id=team_id,
                    channel_id=channel_id,
                    message_id=message_id,
                    message=message,
                    content_type=content_type,
                    mentions=mentions,
                    attachments=attachments,
                ),
                json_out,
            )
            return
        _require_force(force)
        connector = _connector()
        payload = _call(
            lambda: connector.reply_to_channel_message(
                team_id,
                channel_id,
                message_id,
                message,
                content_type=content_type,
                mentions=mentions,
                attachments=attachments,
            )
        )
        _emit_payload(payload, json_out=json_out)


def _connector():
    from brain.connectors.teams import TeamsConnector

    return TeamsConnector.from_settings(get_settings().connectors.teams)


def _call(fn):
    try:
        payload = fn()
    except Exception as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    graph_error = graph_error_message(payload)
    if graph_error:
        console.print(f"[red]{graph_error}[/red]")
        raise typer.Exit(1)
    if payload.get("error"):
        console.print(f"[red]{payload['error']}[/red]")
        raise typer.Exit(1)
    return payload


def _emit_payload(payload: dict, *, json_out: bool) -> None:
    if json_out:
        typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
        return
    parsed = payload.get("json")
    if parsed is not None:
        console.print_json(json.dumps(parsed, ensure_ascii=True))
    else:
        console.print(payload.get("body") or payload)


def _require_force(force: bool) -> None:
    if force:
        return
    console.print(
        "[yellow]This command writes to Microsoft Graph.[/yellow] Re-run with --force to confirm."
    )
    raise typer.Exit(1)
