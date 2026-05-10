"""``sb workspace`` CLI — multi-tenant workspace registry management.

Subcommands:

* ``sb workspace create <slug> [--display-name "..."]``
* ``sb workspace list``
* ``sb workspace token issue --workspace <slug> [--actor <id>]``
* ``sb workspace token revoke <token_id>``

The registry lives at ``<state_dir>/_registry.db`` (a single global SQLite
file), separate from per-workspace state.
"""

from __future__ import annotations

import json
from typing import List

import typer

from brain.cli._factory import console
from brain.config import _base_state_dir, _base_vault_dir
from brain.workspaces.registry import WorkspaceRegistry


def _registry() -> WorkspaceRegistry:
    return WorkspaceRegistry(_base_state_dir() / "_registry.db")


def register(app: typer.Typer) -> None:
    token_app = typer.Typer(help="Workspace bearer token operations.")
    app.add_typer(token_app, name="token")

    @app.command("create")
    def workspace_create(
        slug: str = typer.Argument(..., help="Workspace slug (e.g. 'team-platform')."),
        display_name: str = typer.Option(
            "",
            "--display-name",
            help="Human-readable display name (defaults to the slug).",
        ),
        json_output: bool = typer.Option(
            False, "--json", help="Emit machine-readable JSON instead of a table."
        ),
    ) -> None:
        """Register a new workspace.

        State and vault dirs are computed as ``<state_dir>/<slug>/`` and
        ``<vault_dir>/<slug>/`` respectively. The directories are created on
        first use; this command only writes the registry row.
        """
        reg = _registry()
        try:
            ws = reg.register_workspace(
                slug,
                display_name=display_name or None,
                state_root=_base_state_dir(),
                vault_root=_base_vault_dir(),
            )
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc

        # Pre-create the per-workspace dirs so first-touch doesn't surprise.
        ws.state_dir.mkdir(parents=True, exist_ok=True)
        ws.vault_dir.mkdir(parents=True, exist_ok=True)

        if json_output:
            typer.echo(
                json.dumps(
                    {
                        "workspace_id": ws.workspace_id,
                        "display_name": ws.display_name,
                        "state_dir": str(ws.state_dir),
                        "vault_dir": str(ws.vault_dir),
                        "created_at": ws.created_at.isoformat(),
                    }
                )
            )
        else:
            console.print(f"[green]Created workspace[/green] {ws.workspace_id}")
            console.print(f"  display_name: {ws.display_name}")
            console.print(f"  state_dir:    {ws.state_dir}")
            console.print(f"  vault_dir:    {ws.vault_dir}")

    @app.command("list")
    def workspace_list(
        json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
    ) -> None:
        """List all registered workspaces."""
        reg = _registry()
        items = reg.list_workspaces()
        if json_output:
            typer.echo(
                json.dumps(
                    [
                        {
                            "workspace_id": ws.workspace_id,
                            "display_name": ws.display_name,
                            "state_dir": str(ws.state_dir),
                            "vault_dir": str(ws.vault_dir),
                            "created_at": ws.created_at.isoformat(),
                        }
                        for ws in items
                    ]
                )
            )
            return
        if not items:
            console.print("[dim]No workspaces registered.[/dim]")
            return
        for ws in items:
            console.print(f"[bold]{ws.workspace_id}[/bold]  {ws.display_name}")
            console.print(f"  state: {ws.state_dir}")
            console.print(f"  vault: {ws.vault_dir}")

    @token_app.command("issue")
    def token_issue(
        workspace: str = typer.Option(
            ..., "--workspace", "-w", help="Workspace slug to bind the token to."
        ),
        actor: List[str] = typer.Option(
            [],
            "--actor",
            help=(
                "Optional allowed-actor-id. Pass once per actor. When set, the "
                "x-sb-actor-id header is required and must match one of these."
            ),
        ),
        scope: List[str] = typer.Option(
            [], "--scope", help="Optional scope tag (free-form, repeatable)."
        ),
        json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
    ) -> None:
        """Issue a fresh bearer token. The raw token is shown ONCE.

        Tokens are stored as SHA-256 hashes; the raw value cannot be recovered
        after this command exits.
        """
        reg = _registry()
        try:
            raw, record = reg.issue_token(
                workspace,
                allowed_actor_ids=list(actor),
                scopes=list(scope),
            )
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc

        if json_output:
            typer.echo(
                json.dumps(
                    {
                        "token": raw,
                        "token_id": record.token_id,
                        "workspace_id": record.workspace_id,
                        "allowed_actor_ids": record.allowed_actor_ids,
                        "scopes": record.scopes,
                        "created_at": record.created_at.isoformat(),
                    }
                )
            )
            return
        console.print("[green]Token issued (shown ONCE — store it now):[/green]")
        console.print(raw)
        console.print(
            f"[dim]token_id={record.token_id} workspace={record.workspace_id} "
            f"actors={record.allowed_actor_ids} scopes={record.scopes}[/dim]"
        )

    @token_app.command("revoke")
    def token_revoke(
        token_id: int = typer.Argument(..., help="Token id (from `sb workspace token list`)."),
    ) -> None:
        """Revoke a token by id."""
        reg = _registry()
        ok = reg.revoke_token(token_id)
        if not ok:
            console.print(f"[yellow]No active token with id={token_id}[/yellow]")
            raise typer.Exit(1)
        console.print(f"[green]Revoked token[/green] id={token_id}")

    @token_app.command("list")
    def token_list(
        workspace: str = typer.Option("", "--workspace", "-w", help="Filter by workspace slug."),
        json_output: bool = typer.Option(False, "--json", help="Emit JSON."),
    ) -> None:
        """List tokens (hashes only — raw values are never recoverable)."""
        reg = _registry()
        rows = reg.list_tokens(workspace or None)
        if json_output:
            typer.echo(
                json.dumps(
                    [
                        {
                            "token_id": r.token_id,
                            "workspace_id": r.workspace_id,
                            "allowed_actor_ids": r.allowed_actor_ids,
                            "scopes": r.scopes,
                            "created_at": r.created_at.isoformat(),
                            "last_used_at": (
                                r.last_used_at.isoformat() if r.last_used_at else None
                            ),
                            "revoked_at": (r.revoked_at.isoformat() if r.revoked_at else None),
                        }
                        for r in rows
                    ]
                )
            )
            return
        if not rows:
            console.print("[dim]No tokens.[/dim]")
            return
        for r in rows:
            state = "revoked" if r.revoked_at else "active"
            console.print(
                f"[bold]{r.token_id}[/bold]  ws={r.workspace_id} state={state} "
                f"actors={r.allowed_actor_ids} scopes={r.scopes}"
            )
