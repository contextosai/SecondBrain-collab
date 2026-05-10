"""CLI helpers for managing the local serve bearer token."""

from __future__ import annotations

import json
import shlex
from typing import Any

import typer

from brain.serve.tokens import (
    active_auth_token,
    init_managed_auth_token,
    inspect_local_auth_token,
    rotate_managed_auth_token,
    token_fingerprint,
)

from ._factory import console


serve_token_app = typer.Typer(
    help="Manage the local serve bearer token without exposing it by default."
)


def register(app: typer.Typer) -> None:
    app.add_typer(serve_token_app, name="serve-token")


def _emit_json(payload: dict[str, Any]) -> None:
    typer.echo(json.dumps(payload, ensure_ascii=True, indent=2))


def _managed_payload(
    *,
    token: str,
    path: object,
    source: str,
    include_token: bool,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "path": str(path),
        "source": source,
        "token_fingerprint": token_fingerprint(token),
    }
    if include_token:
        payload["token"] = token
    return payload


def _handle_value_error(exc: ValueError) -> None:
    console.print(f"[red]{exc}[/red]")
    raise typer.Exit(code=2) from exc


@serve_token_app.command("status")
def status_cmd(
    json_out: bool = typer.Option(False, "--json", help="Emit JSON output."),
) -> None:
    """Inspect serve-token state without revealing the token."""
    inspection = inspect_local_auth_token()
    payload = inspection.to_dict()
    if json_out:
        _emit_json(payload)
        return

    console.print(f"[dim]Auth token file:[/dim] {inspection.path}")
    console.print(f"[dim]Active source:[/dim] {inspection.active_source}")
    if inspection.active_fingerprint:
        console.print(f"[dim]Active fingerprint:[/dim] {inspection.active_fingerprint}")
    console.print(f"[dim]Env token present:[/dim] {inspection.env_token_present}")
    console.print(f"[dim]File token present:[/dim] {inspection.file_token_present}")
    if inspection.file_mode is not None:
        console.print(f"[dim]File mode:[/dim] {inspection.file_mode}")
    if inspection.env_overrides_file:
        console.print("[yellow]SB_SERVE_TOKEN is set and overrides the auth file.[/yellow]")
    if inspection.issues:
        for issue in inspection.issues:
            console.print(f"[yellow]Issue:[/yellow] {issue}")
    else:
        console.print("[green]Serve token state looks usable.[/green]")


@serve_token_app.command("init")
def init_cmd(
    token: str | None = typer.Option(
        None,
        "--token",
        help="Explicit token to persist; must be strong enough for managed use.",
    ),
    print_token: bool = typer.Option(
        False,
        "--print-token",
        help="Print the secret token after initializing.",
    ),
    json_out: bool = typer.Option(False, "--json", help="Emit JSON output."),
) -> None:
    """Create the local auth file if needed, preserving a strong existing token."""
    try:
        managed_token, path, source = init_managed_auth_token(explicit_token=token)
    except ValueError as exc:
        _handle_value_error(exc)
    payload = _managed_payload(
        token=managed_token,
        path=path,
        source=source,
        include_token=print_token,
    )
    if json_out:
        _emit_json(payload)
        return
    console.print(f"[green]Serve token ready.[/green] source={source} path={path}")
    console.print(f"[dim]Fingerprint:[/dim] {payload['token_fingerprint']}")
    if print_token:
        typer.echo(managed_token)


@serve_token_app.command("rotate")
def rotate_cmd(
    token: str | None = typer.Option(
        None,
        "--token",
        help="Explicit replacement token; omit to generate a new one.",
    ),
    print_token: bool = typer.Option(
        False,
        "--print-token",
        help="Print the new secret token after rotation.",
    ),
    json_out: bool = typer.Option(False, "--json", help="Emit JSON output."),
) -> None:
    """Rotate the persisted local serve token."""
    try:
        managed_token, path = rotate_managed_auth_token(explicit_token=token)
    except ValueError as exc:
        _handle_value_error(exc)
    inspection = inspect_local_auth_token()
    payload = _managed_payload(
        token=managed_token,
        path=path,
        source="explicit" if token is not None else "generated",
        include_token=print_token,
    )
    payload["env_overrides_file"] = inspection.env_overrides_file
    if json_out:
        _emit_json(payload)
        return
    console.print(f"[green]Serve token rotated.[/green] path={path}")
    console.print(f"[dim]Fingerprint:[/dim] {payload['token_fingerprint']}")
    if inspection.env_token_present:
        console.print(
            "[yellow]SB_SERVE_TOKEN is set in this shell; export the new token or "
            "unset the env var before restarting env-backed daemons.[/yellow]"
        )
    if print_token:
        typer.echo(managed_token)


@serve_token_app.command("show")
def show_cmd(
    create: bool = typer.Option(
        False,
        "--create",
        help="Create and persist a token if none exists.",
    ),
) -> None:
    """Print the active secret token for scripts. Use intentionally."""
    token, _, _ = active_auth_token(create=create)
    if not token:
        console.print("[red]No serve token found. Run `sb serve-token init` first.[/red]")
        raise typer.Exit(code=1)
    typer.echo(token)


@serve_token_app.command("env")
def env_cmd(
    create: bool = typer.Option(
        True,
        "--create/--no-create",
        help="Create and persist a token if none exists.",
    ),
) -> None:
    """Print a shell export line for Docker Compose or one-off clients."""
    token, _, _ = active_auth_token(create=create)
    if not token:
        console.print("[red]No serve token found. Run `sb serve-token init` first.[/red]")
        raise typer.Exit(code=1)
    typer.echo(f"export SB_SERVE_TOKEN={shlex.quote(token)}")
