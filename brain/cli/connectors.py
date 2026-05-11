"""Connector, backfill, and replay commands."""

from pathlib import Path
from typing import Optional

import typer

from brain.cli._factory import _ensure_initialized, console, get_event_log
from brain.ingest import ReplayService
from brain.runtime.auth_http import AuthProfile, AuthProfileStore, http_request


def register(connectors_app: typer.Typer) -> None:
    @connectors_app.command("status")
    def connectors_status(
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Health check for all configured connectors.

        Reports availability for: Gmail, GCal, Slack, Teams, Discord, Linear,
        Asana, Obsidian, GitHub, Notion.

        Example::

            sb connectors status
            sb connectors status --json
        """
        import json
        import os

        settings = _ensure_initialized()
        results: list[dict] = []

        def _check(name: str, fn) -> dict:
            try:
                ok, detail = fn()
                return {"name": name, "ok": ok, "detail": detail}
            except Exception as exc:
                return {"name": name, "ok": False, "detail": str(exc)}

        # Gmail
        def _gmail():
            creds_path = Path(settings.connectors.gmail.credentials_path)
            token_path = Path(settings.connectors.gmail.token_path)
            if not creds_path.exists():
                return False, "credentials.json not found — run: sb gmail auth"
            if not token_path.exists():
                return False, "not authenticated — run: sb gmail auth"
            return True, "authenticated"

        # GCal
        def _gcal():
            creds_path = Path(settings.connectors.gcal.credentials_path)
            token_path = Path(settings.connectors.gcal.token_path)
            if not creds_path.exists():
                return False, "credentials.json not found — run: sb gcal auth"
            if not token_path.exists():
                return False, "not authenticated — run: sb gcal auth"
            return True, "authenticated"

        # Slack
        def _slack():
            token = os.environ.get(settings.connectors.slack.bot_token_env, "")
            if not token:
                return False, "SLACK_BOT_TOKEN not set — run: sb slack auth"
            return True, "token configured"

        # Teams
        def _teams():
            from brain.connectors.teams import teams_status_snapshot

            snapshot = teams_status_snapshot(settings)
            return bool(snapshot["ok"]), str(snapshot["detail"])

        # Discord
        def _discord():
            webhook = os.environ.get(settings.connectors.discord.webhook_env, "")
            token = os.environ.get(settings.connectors.discord.bot_token_env, "")
            if not webhook and not token:
                return False, "no webhook URL or bot token — run: sb discord auth"
            if webhook:
                try:
                    from brain.connectors.discord import DiscordConnector

                    ok = DiscordConnector(webhook_url=webhook).test_webhook()
                    return ok, "webhook ping OK" if ok else "webhook ping failed"
                except Exception as exc:
                    return False, str(exc)
            return True, "bot token configured (webhook not set)"

        # Linear
        def _linear():
            api_key = os.environ.get(settings.connectors.linear.api_key_env, "")
            if not api_key:
                return False, "LINEAR_API_KEY not set — run: sb linear auth"
            try:
                from brain.connectors.linear import LinearConnector

                me = LinearConnector(api_key=api_key).me()
                return True, f"connected as {me.get('name', '?')}"
            except Exception as exc:
                return False, str(exc)

        # Asana
        def _asana():
            pat = os.environ.get(settings.connectors.asana.pat_env, "")
            if not pat:
                return False, "ASANA_PAT not set — run: sb asana auth"
            try:
                from brain.connectors.asana import AsanaConnector

                me = AsanaConnector(pat=pat).me()
                return True, f"connected as {me.get('name', '?')}"
            except Exception as exc:
                return False, str(exc)

        # Obsidian
        def _obsidian():
            from brain.connectors.obsidian import ObsidianConnector

            c = ObsidianConnector.from_settings(settings.connectors.obsidian)
            if c.is_available():
                return True, f"vault found ({settings.connectors.obsidian.vault_path})"
            return False, f"vault not found: {settings.connectors.obsidian.vault_path}"

        # GitHub
        def _github():
            token = os.environ.get(settings.connectors.github.token_env, "")
            repos = settings.connectors.github.repos
            if not repos:
                return False, "no repos configured"
            return (True, f"{len(repos)} repos configured") if token else (False, "no GitHub token")

        # Notion
        def _notion():
            token = os.environ.get(settings.connectors.notion.token_env, "")
            if not token:
                return False, f"{settings.connectors.notion.token_env} not set"
            return True, "token configured"

        checks = [
            ("gmail", _gmail),
            ("gcal", _gcal),
            ("slack", _slack),
            ("teams", _teams),
            ("discord", _discord),
            ("linear", _linear),
            ("asana", _asana),
            ("obsidian", _obsidian),
            ("github", _github),
            ("notion", _notion),
        ]
        for name, fn in checks:
            results.append(_check(name, fn))

        if json_out:
            typer.echo(json.dumps({"connectors": results}, indent=2))
            return

        for r in results:
            icon = "[green]✓[/green]" if r["ok"] else "[red]✗[/red]"
            console.print(f"  {icon}  [bold]{r['name']:<12}[/bold] {r['detail']}")

    @connectors_app.command("auth-list")
    def connectors_auth_list(json_out: bool = typer.Option(False, "--json")):
        settings = _ensure_initialized()
        store = AuthProfileStore(settings.paths.state_dir / "auth_profiles.json")
        rows = [profile.to_dict() for profile in store.list_profiles()]
        if json_out:
            import json

            typer.echo(json.dumps({"profiles": rows}, indent=2, ensure_ascii=True))
            return
        if not rows:
            console.print("[dim]No auth profiles configured.[/dim]")
            return
        for row in rows:
            console.print(
                f"[cyan]{row['name']}[/cyan] provider={row.get('provider') or '-'} base_url={row.get('base_url') or '-'}"  # noqa: E501
            )

    @connectors_app.command("auth-show")
    def connectors_auth_show(
        name: str = typer.Argument(...), json_out: bool = typer.Option(False, "--json")
    ):
        settings = _ensure_initialized()
        store = AuthProfileStore(settings.paths.state_dir / "auth_profiles.json")
        profile = store.get_profile(name)
        if profile is None:
            console.print(f"[red]Unknown auth profile:[/red] {name}")
            raise typer.Exit(1)
        payload = profile.to_dict()
        if json_out:
            import json

            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        console.print(payload)

    @connectors_app.command("auth-set")
    def connectors_auth_set(
        name: str = typer.Argument(...),
        base_url: str = typer.Option("", "--base-url"),
        provider: str = typer.Option("", "--provider"),
        token_env: str = typer.Option("", "--token-env"),
        auth_scheme: str = typer.Option("bearer", "--auth-scheme"),
        header: Optional[list[str]] = typer.Option(None, "--header", help="Repeatable KEY=VALUE"),
        query_param: Optional[list[str]] = typer.Option(
            None, "--query-param", help="Repeatable KEY=VALUE"
        ),
    ):
        settings = _ensure_initialized()
        store = AuthProfileStore(settings.paths.state_dir / "auth_profiles.json")
        headers = _parse_kv_pairs(header or [])
        query_params = _parse_kv_pairs(query_param or [])
        profile = store.upsert_profile(
            AuthProfile(
                name=name,
                base_url=base_url,
                provider=provider,
                token_env=token_env,
                auth_scheme=auth_scheme,
                headers=headers,
                query_params=query_params,
            )
        )
        console.print(f"[green]Saved auth profile:[/green] {profile.name}")

    @connectors_app.command("auth-delete")
    def connectors_auth_delete(name: str = typer.Argument(...)):
        settings = _ensure_initialized()
        store = AuthProfileStore(settings.paths.state_dir / "auth_profiles.json")
        if not store.delete_profile(name):
            console.print(f"[red]Unknown auth profile:[/red] {name}")
            raise typer.Exit(1)
        console.print(f"[green]Deleted auth profile:[/green] {name}")

    @connectors_app.command("auth-test")
    def connectors_auth_test(
        name: str = typer.Argument(...),
        path: str = typer.Argument(...),
        method: str = typer.Option("GET", "--method"),
        json_out: bool = typer.Option(False, "--json"),
    ):
        settings = _ensure_initialized()
        store = AuthProfileStore(settings.paths.state_dir / "auth_profiles.json")
        profile = store.get_profile(name)
        if profile is None:
            console.print(f"[red]Unknown auth profile:[/red] {name}")
            raise typer.Exit(1)
        payload = http_request(profile=profile, path_or_url=path, method=method)
        if json_out:
            import json

            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            if payload.get("error"):
                raise typer.Exit(1)
            return
        status = payload.get("status_code", "-")
        console.print(f"[bold]Status:[/bold] {status}")
        if payload.get("error"):
            console.print(f"[red]Error:[/red] {payload['error']}")
            raise typer.Exit(1)
        console.print(f"[green]Resolved URL:[/green] {payload.get('url', '')}")

    @connectors_app.command("export-events")
    def connectors_export_events(
        output: Path = typer.Argument(...),
        event_type: Optional[str] = typer.Option(None, "--event-type"),
        limit: int = typer.Option(500, "--limit"),
    ):
        svc = ReplayService(get_event_log())
        out = svc.export_events(output, event_type=event_type, limit=limit)
        console.print(f"[green]Exported events to:[/green] {out}")

    @connectors_app.command("replay-events")
    def connectors_replay_events(input_path: Path = typer.Argument(...)):
        svc = ReplayService(get_event_log())
        count = svc.replay_jsonl(input_path)
        console.print(f"[green]Replayed events:[/green] {count}")

    @connectors_app.command("notion-sync")
    def connectors_notion_sync(
        json_out: bool = typer.Option(False, "--json"),
        write_vault: bool = typer.Option(True, "--write-vault/--no-write-vault"),
    ):
        """Sync Notion pages into the vault (incremental)."""
        import os

        settings = _ensure_initialized()
        token = os.environ.get(settings.connectors.notion.token_env, "")
        if not token:
            console.print(
                f"[red]Set ${settings.connectors.notion.token_env} to your Notion integration token.[/red]"  # noqa: E501
            )
            raise typer.Exit(1)

        from brain.connectors.notion import NotionConnector
        from brain.connectors.state import ConnectorStateStore

        state_store = ConnectorStateStore(settings.paths.state_dir / "connector_state.db")
        connector = NotionConnector(
            token=token,
            root_page_ids=settings.connectors.notion.root_pages,
            state_store=state_store,
        )
        items = connector.sync()
        paths = []
        if write_vault and items:
            paths = connector.write_items_to_vault(items, settings.paths.vault)

        if json_out:
            import json as _json

            typer.echo(
                _json.dumps(
                    {"synced": len(items), "paths": [str(p) for p in paths]},
                    indent=2,
                )
            )
            return
        console.print(f"[green]Synced {len(items)} Notion pages.[/green]")
        for p in paths[:10]:
            console.print(f"  [dim]{p}[/dim]")

    @connectors_app.command("github-sync")
    def connectors_github_sync(
        json_out: bool = typer.Option(False, "--json"),
        write_vault: bool = typer.Option(True, "--write-vault/--no-write-vault"),
        what: Optional[str] = typer.Option(
            "issues", "--what", help="Comma-separated: issues,wiki,discussions"
        ),
    ):
        """Sync GitHub issues/wiki into the vault (incremental)."""
        import os

        settings = _ensure_initialized()
        token = os.environ.get(settings.connectors.github.token_env, "")
        repos = settings.connectors.github.repos
        if not repos:
            console.print("[red]No repos configured. Set connectors.github.repos in config.[/red]")
            raise typer.Exit(1)

        from brain.connectors.github import GitHubConnector
        from brain.connectors.state import ConnectorStateStore

        state_store = ConnectorStateStore(settings.paths.state_dir / "connector_state.db")
        connector = GitHubConnector(token=token, repos=repos, state_store=state_store)
        sync_what = set(what.split(",")) if what else {"issues"}
        items = connector.sync(what=sync_what)
        paths = []
        if write_vault and items:
            paths = connector.write_items_to_vault(items, settings.paths.vault)

        if json_out:
            import json as _json

            typer.echo(
                _json.dumps(
                    {"synced": len(items), "paths": [str(p) for p in paths]},
                    indent=2,
                )
            )
            return
        console.print(f"[green]Synced {len(items)} GitHub items.[/green]")
        for p in paths[:10]:
            console.print(f"  [dim]{p}[/dim]")


def _parse_kv_pairs(values: list[str]) -> dict[str, str]:
    data: dict[str, str] = {}
    for item in values:
        if "=" not in item:
            raise typer.BadParameter(f"Expected KEY=VALUE, got: {item}")
        key, value = item.split("=", 1)
        data[key.strip()] = value.strip()
    return data
