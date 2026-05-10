"""Additional Microsoft Teams CLI command groups."""

from __future__ import annotations

import json
from typing import Any, Callable

import typer

from brain.cli._factory import console, get_settings
from brain.cli.teams_support import (
    emit_preview,
    parse_json_object,
    planner_details_update_preview,
)


def register_extra_commands(
    teams_app: typer.Typer,
    *,
    connector_factory: Callable[[], Any],
    call: Callable[[Callable[[], Any]], Any],
    emit_payload: Callable[[dict, bool], None],
    require_force: Callable[[bool], None],
) -> None:
    @teams_app.command("device-login")
    def device_login(
        client_id: str = typer.Option("", "--client-id", help="Microsoft Entra app client ID."),
        tenant: str = typer.Option("", "--tenant", help="Tenant, domain, or organizations."),
        scope: list[str] | None = typer.Option(
            None,
            "--scope",
            help="Graph delegated scope. Repeat or use config defaults.",
        ),
        token_env: str = typer.Option("", "--token-env", help="Keychain token name to store."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Sign in with Microsoft identity device-code flow and cache Graph tokens."""
        from brain.connectors.teams_auth import (
            poll_device_code_token,
            request_device_code,
            resolve_client_id,
            store_token_response,
        )

        teams_settings = get_settings().connectors.teams
        resolved_client_id = resolve_client_id(
            client_id=client_id or teams_settings.oauth_client_id,
            client_id_env=teams_settings.oauth_client_id_env,
        )
        if not resolved_client_id:
            console.print(
                "[red]Device login requires a Microsoft Entra public-client app ID.[/red]"
            )
            console.print(
                f"[dim]Set {teams_settings.oauth_client_id_env} or pass --client-id.[/dim]"
            )
            raise typer.Exit(1)
        resolved_tenant = tenant or teams_settings.oauth_tenant
        resolved_scopes = scope or list(teams_settings.oauth_scopes)
        device = _call_auth(
            lambda: request_device_code(
                client_id=resolved_client_id,
                tenant=resolved_tenant,
                scopes=resolved_scopes,
            )
        )
        parsed = _payload_json(device)
        if not parsed.get("device_code"):
            console.print(f"[red]{parsed or device.get('body') or device.get('error')}[/red]")
            raise typer.Exit(1)
        if not json_out:
            console.print(parsed.get("message") or "")
            console.print(f"[dim]Code expires in {parsed.get('expires_in', 900)} seconds.[/dim]")
        token = _call_auth(
            lambda: {
                "json": poll_device_code_token(
                    client_id=resolved_client_id,
                    device_code=str(parsed["device_code"]),
                    tenant=resolved_tenant,
                    interval_s=int(parsed.get("interval") or 5),
                    expires_in_s=int(parsed.get("expires_in") or 900),
                )
            }
        )
        stored = _call_auth(
            lambda: store_token_response(
                token_env or teams_settings.token_env,
                _payload_json(token),
            )
        )
        payload = {
            **stored,
            "tenant": resolved_tenant,
            "scope_count": len(resolved_scopes),
            "provider": "device_code",
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        console.print(f"[green]Stored[/green] Teams Graph token in {payload['token_env']}.")

    @teams_app.command("bot-status")
    def bot_status(json_out: bool = typer.Option(False, "--json")) -> None:
        """Show Teams gateway channel adapter configuration status."""
        from brain.connectors.teams_bot import bot_app_credentials
        from brain.gateway.config import load_gateway_config

        teams = load_gateway_config().channels.teams
        app_id, password = bot_app_credentials(get_settings())
        gateway_ready = bool(
            teams.enabled
            and (teams.auth_mode == "none" or bool(teams.auth_token) or bool(teams.trusted_proxies))
        )
        payload = {
            "enabled": bool(teams.enabled),
            "host": teams.host,
            "port": teams.port,
            "path": teams.path,
            "auth_mode": teams.auth_mode,
            "rate_limit_per_minute": teams.rate_limit_per_minute,
            "allowed_tenant_count": len(teams.allowed_tenant_ids),
            "bot_app_configured": bool(app_id and password),
            "ready": gateway_ready,
            "proactive_ready": bool(gateway_ready and app_id and password),
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        icon = "[green]ready[/green]" if payload["ready"] else "[yellow]not ready[/yellow]"
        console.print(f"Teams gateway adapter: {icon}")
        console.print(
            f"[dim]endpoint=http://{payload['host']}:{payload['port']}{payload['path']} "
            f"auth_mode={payload['auth_mode']}[/dim]"
        )

    @teams_app.command("bot-manifest")
    def bot_manifest(
        app_id: str = typer.Option("", "--app-id", help="Microsoft Bot/Entra app ID."),
        name: str = typer.Option("SecondBrain", "--name", help="Teams app display name."),
        description: str = typer.Option(
            "SecondBrain Teams agent adapter",
            "--description",
            help="Teams app short description.",
        ),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Print a minimal Teams app manifest for the conversational bot adapter."""
        from brain.connectors.teams_bot import bot_app_credentials, teams_manifest_template

        configured_app_id, _ = bot_app_credentials(get_settings())
        payload = teams_manifest_template(
            app_id=app_id or configured_app_id,
            name=name,
            description=description,
        )
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        console.print_json(json.dumps(payload, ensure_ascii=True))

    @teams_app.command("planner-task-details")
    def planner_task_details(
        task_id: str = typer.Argument(..., help="Microsoft Planner task ID."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Fetch one Microsoft Planner task details object."""
        connector = connector_factory()
        payload = call(lambda: connector.get_planner_task_details(task_id))
        emit_payload(payload, json_out)

    @teams_app.command("update-planner-task-details")
    def update_planner_task_details(
        task_id: str = typer.Argument(..., help="Microsoft Planner task ID."),
        etag: str = typer.Option("", "--etag", help="Planner task details ETag."),
        description: str | None = typer.Option(None, "--description"),
        preview_type: str | None = typer.Option(None, "--preview-type"),
        checklist_items: list[str] | None = typer.Option(None, "--checklist-item"),
        checklist_json: str | None = typer.Option(None, "--checklist-json"),
        references_json: str | None = typer.Option(None, "--references-json"),
        dry_run: bool = typer.Option(False, "--dry-run", help="Preview without updating."),
        force: bool = typer.Option(False, "--force", help="Confirm this external write."),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Update Planner task description, preview, checklist, or references."""
        checklist = parse_json_object(checklist_json, label="checklist")
        references = parse_json_object(references_json, label="references")
        if dry_run:
            emit_preview(
                planner_details_update_preview(
                    task_id=task_id,
                    etag=etag,
                    description=description,
                    preview_type=preview_type,
                    checklist_items=checklist_items,
                    checklist=checklist,
                    references=references,
                ),
                json_out,
            )
            return
        require_force(force)
        connector = connector_factory()
        payload = call(
            lambda: connector.update_planner_task_details(
                task_id,
                etag=etag,
                description=description,
                preview_type=preview_type,
                checklist_items=checklist_items,
                checklist=checklist,
                references=references,
            )
        )
        emit_payload(payload, json_out)


def _call_auth(fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    try:
        payload = fn()
    except Exception as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    return payload


def _payload_json(payload: dict[str, Any]) -> dict[str, Any]:
    parsed = payload.get("json")
    if isinstance(parsed, dict):
        return parsed
    try:
        loaded = json.loads(str(payload.get("body") or "{}"))
    except json.JSONDecodeError:
        return {}
    return loaded if isinstance(loaded, dict) else {}
