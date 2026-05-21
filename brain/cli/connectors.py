"""Connector, backfill, and replay commands."""

from pathlib import Path
from typing import Optional

import typer

from brain.cli._factory import _ensure_initialized, console, get_event_log
from brain.cli._factory import get_file_hash_store, get_vector_store
from brain.ingest import ReplayService
from brain.runtime.auth_http import AuthProfile, AuthProfileStore, http_request


def register(connectors_app: typer.Typer) -> None:
    @connectors_app.command("status")
    def connectors_status(
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Health check for all configured connectors.

        Reports availability for: Gmail, GCal, Slack, Teams, Microsoft 365,
        Discord, Linear, Asana, Obsidian, GitHub, Notion.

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

        # Microsoft 365
        def _microsoft365():
            from brain.connectors.microsoft365 import microsoft365_status_snapshot

            snapshot = microsoft365_status_snapshot(settings)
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
            ("microsoft365", _microsoft365),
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

    @connectors_app.command("m365-device-login")
    def connectors_m365_device_login(
        client_id: str = typer.Option("", "--client-id", help="Microsoft Entra app client ID."),
        tenant: str = typer.Option("", "--tenant", help="Tenant, domain, or organizations."),
        scope: Optional[list[str]] = typer.Option(
            None,
            "--scope",
            help="Graph delegated scope. Repeat or use config defaults.",
        ),
        token_env: str = typer.Option("", "--token-env", help="Keychain token name to store."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Sign in with Microsoft identity device-code flow for Microsoft 365 sync."""
        import json as _json

        from brain.connectors.teams_auth import (
            poll_device_code_token,
            request_device_code,
            resolve_client_id,
            store_token_response,
        )

        settings = _ensure_initialized()
        m365_settings = settings.connectors.microsoft365
        resolved_client_id = resolve_client_id(
            client_id=client_id or m365_settings.oauth_client_id,
            client_id_env=m365_settings.oauth_client_id_env,
        )
        if not resolved_client_id:
            console.print(
                "[red]Device login requires a Microsoft Entra public-client app ID.[/red]"
            )
            console.print(
                f"[dim]Set {m365_settings.oauth_client_id_env} or pass --client-id.[/dim]"
            )
            raise typer.Exit(1)
        resolved_tenant = tenant or m365_settings.oauth_tenant
        resolved_scopes = scope or list(m365_settings.oauth_scopes)
        device = request_device_code(
            client_id=resolved_client_id,
            tenant=resolved_tenant,
            scopes=resolved_scopes,
        )
        parsed = _json_payload(device)
        if not parsed.get("device_code"):
            console.print(f"[red]{parsed or device.get('body') or device.get('error')}[/red]")
            raise typer.Exit(1)
        if not json_out:
            console.print(parsed.get("message") or "")
            console.print(f"[dim]Code expires in {parsed.get('expires_in', 900)} seconds.[/dim]")
        token = poll_device_code_token(
            client_id=resolved_client_id,
            device_code=str(parsed["device_code"]),
            tenant=resolved_tenant,
            interval_s=int(parsed.get("interval") or 5),
            expires_in_s=int(parsed.get("expires_in") or 900),
        )
        stored = store_token_response(token_env or m365_settings.token_env, token)
        payload = {
            **stored,
            "tenant": resolved_tenant,
            "scope_count": len(resolved_scopes),
            "provider": "device_code",
        }
        if json_out:
            typer.echo(_json.dumps(payload, indent=2, ensure_ascii=True))
            return
        console.print(f"[green]Stored[/green] Microsoft 365 Graph token in {payload['token_env']}.")

    @connectors_app.command("m365-sync")
    def connectors_m365_sync(
        source: Optional[list[str]] = typer.Option(
            None,
            "--source",
            "-s",
            help="Source to sync: mail, calendar, files, teams. Repeat or comma-separate.",
        ),
        mail_query: Optional[str] = typer.Option(None, "--mail-query"),
        mail_folder: Optional[str] = typer.Option(None, "--mail-folder"),
        limit: Optional[int] = typer.Option(
            None,
            "--limit",
            help="Primary per-source limit for mail, calendar, and files.",
        ),
        chats_limit: Optional[int] = typer.Option(None, "--chats-limit"),
        chat_messages: Optional[int] = typer.Option(None, "--chat-messages"),
        team_channel: Optional[list[str]] = typer.Option(
            None,
            "--team-channel",
            help="Teams channel as TEAM_ID/CHANNEL_ID or TEAM_ID|CHANNEL_ID. Repeatable.",
        ),
        channel_messages: Optional[int] = typer.Option(None, "--channel-messages"),
        days_back: Optional[int] = typer.Option(None, "--days-back"),
        days_ahead: Optional[int] = typer.Option(None, "--days-ahead"),
        download_files: Optional[bool] = typer.Option(
            None,
            "--download-files/--metadata-only",
            help="Download supported OneDrive files instead of writing metadata notes only.",
        ),
        max_file_bytes: Optional[int] = typer.Option(None, "--max-file-bytes"),
        max_pages: int = typer.Option(3, "--max-pages", min=1, max=25),
        dry_run: bool = typer.Option(False, "--dry-run"),
        write_vault: bool = typer.Option(True, "--write-vault/--no-write-vault"),
        ingest: bool = typer.Option(False, "--ingest/--no-ingest"),
        force: bool = typer.Option(False, "--force"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Sync Microsoft 365 mail, calendar, OneDrive files, and Teams into the vault."""
        import json as _json

        from brain.connectors.microsoft365 import Microsoft365Connector, write_items_to_vault

        settings = _ensure_initialized()
        m365 = settings.connectors.microsoft365
        sources = _normalize_m365_sources(source, fallback=list(m365.default_sources))
        connector = Microsoft365Connector.from_settings(m365)
        result = connector.sync(
            sources=tuple(sources),
            mail_folder_id=mail_folder or m365.mail_folder_id,
            mail_query=mail_query if mail_query is not None else m365.mail_query,
            mail_limit=limit or m365.mail_limit,
            calendar_days_back=days_back if days_back is not None else m365.calendar_days_back,
            calendar_days_ahead=days_ahead if days_ahead is not None else m365.calendar_days_ahead,
            calendar_limit=limit or m365.calendar_limit,
            drive_limit=limit or m365.drive_limit,
            chats_limit=chats_limit if chats_limit is not None else m365.chats_limit,
            chat_messages_per_chat=(
                chat_messages if chat_messages is not None else m365.chat_messages_per_chat
            ),
            team_channel_ids=tuple(team_channel or m365.team_channel_ids),
            channel_messages_per_channel=(
                channel_messages
                if channel_messages is not None
                else m365.channel_messages_per_channel
            ),
            download_files=(
                bool(download_files) if download_files is not None else bool(m365.download_files)
            ),
            download_extensions=tuple(m365.download_extensions),
            max_file_bytes=max_file_bytes or m365.max_file_bytes,
            max_pages=max_pages,
        )

        paths: list[Path] = []
        ingest_payload: dict | None = None
        if not dry_run and write_vault and result.items:
            paths = write_items_to_vault(
                result.items,
                settings.paths.vault,
                output_dir=m365.output_dir,
            )
        if not dry_run and ingest and paths:
            ingest_payload = _ingest_written_paths(paths, force=force)

        payload = {
            "synced": len(result.items),
            "counts": result.counts,
            "errors": result.errors,
            "sources": sources,
            "dry_run": dry_run,
            "write_vault": write_vault,
            "paths": [str(path) for path in paths],
            "ingest": ingest_payload,
        }
        if json_out:
            typer.echo(_json.dumps(payload, indent=2, ensure_ascii=True))
            return
        status = "dry-run found" if dry_run else "synced"
        console.print(f"[green]Microsoft 365 {status} {len(result.items)} item(s).[/green]")
        for source_name, count in result.counts.items():
            console.print(f"  {source_name}: {count}")
        for error in result.errors:
            console.print(f"  [red]{error.get('source')}:[/red] {error.get('error')}")
        for path in paths[:10]:
            console.print(f"  [dim]{path}[/dim]")
        if ingest_payload:
            console.print(
                "[green]Ingested[/green] "
                f"{ingest_payload['indexed_count']} file(s), "
                f"chunks={ingest_payload['total_chunks']}"
            )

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


def _json_payload(payload: dict) -> dict:
    parsed = payload.get("json")
    if isinstance(parsed, dict):
        return parsed
    raw = str(payload.get("body") or "")
    if not raw:
        return {}
    import json

    try:
        decoded = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return decoded if isinstance(decoded, dict) else {}


def _normalize_m365_sources(values: list[str] | None, *, fallback: list[str]) -> list[str]:
    sources: list[str] = []
    raw_values = values or fallback
    for raw in raw_values:
        for token in str(raw or "").replace(",", " ").split():
            normalized = token.strip().casefold()
            if normalized == "onedrive":
                normalized = "files"
            if normalized not in {"mail", "calendar", "files", "teams"}:
                raise typer.BadParameter(
                    "Microsoft 365 source must be one of: mail, calendar, files, teams"
                )
            if normalized not in sources:
                sources.append(normalized)
    return sources or ["mail", "calendar", "files", "teams"]


def _ingest_written_paths(paths: list[Path], *, force: bool) -> dict:
    from brain.ingest import IngestOptions, IngestService

    settings = _ensure_initialized()
    service = IngestService(get_vector_store(), get_file_hash_store(), get_event_log())
    options = IngestOptions(
        supported_extensions=tuple(settings.ingest.supported_extensions),
        recursive=False,
        skip_hidden=settings.ingest.skip_hidden,
        incremental=settings.ingest.incremental,
        force=force,
        max_chunk_size=settings.chunking.max_chunk_size,
        overlap=settings.chunking.overlap,
        continue_on_error=True,
    )
    totals = {
        "indexed_count": 0,
        "skipped_count": 0,
        "skipped_unchanged": 0,
        "skipped_hidden": 0,
        "error_count": 0,
        "total_chunks": 0,
    }
    for path in paths:
        if path.suffix.lower() not in {ext.lower() for ext in options.supported_extensions}:
            continue
        summary = service.ingest_path(path, options)
        totals["indexed_count"] += summary.indexed_count
        totals["skipped_count"] += summary.skipped_count
        totals["skipped_unchanged"] += summary.skipped_unchanged
        totals["skipped_hidden"] += summary.skipped_hidden
        totals["error_count"] += summary.error_count
        totals["total_chunks"] += summary.total_chunks
    return totals
