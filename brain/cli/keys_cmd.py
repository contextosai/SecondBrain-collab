"""``sb keys`` — OS keychain management for provider API keys.

Stores, retrieves, and removes provider API keys from the system keychain
(macOS Keychain, Linux Secret Service, Windows Credential Manager).  Keys
stored here are automatically injected into the process environment at
SecondBrain startup, eliminating the need for plaintext ``.env`` files.

Examples::

    sb keys set ANTHROPIC_API_KEY            # prompts for value
    sb keys set ANTHROPIC_API_KEY sk-ant-…  # inline (avoid shell history)
    sb keys get ANTHROPIC_API_KEY            # prints masked value
    sb keys delete ANTHROPIC_API_KEY
    sb keys list                             # stored key names only
    sb keys status                           # all known keys + source
"""

from __future__ import annotations

from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

console = Console()


def register(keys_app: typer.Typer) -> None:
    @keys_app.command("set")
    def keys_set(
        name: str = typer.Argument(..., help="Environment variable name, e.g. ANTHROPIC_API_KEY"),
        value: Optional[str] = typer.Argument(
            None,
            help="Secret value (omit to be prompted — safer for shell history)",
        ),
    ) -> None:
        """Store an API key in the OS keychain.

        If VALUE is omitted you will be prompted securely (input is hidden).

        \b
        Examples:
            sb keys set ANTHROPIC_API_KEY
            sb keys set OPENAI_API_KEY sk-...
        """
        from brain.secrets import KeyringSecretStore, KeyringUnavailableError

        if value is None:
            value = typer.prompt(f"Value for {name}", hide_input=True)

        store = KeyringSecretStore()
        try:
            store.set(name, value)
            console.print(f"[green]Stored[/green] {name} in keychain.")
        except KeyringUnavailableError as exc:
            console.print(f"[red]Keychain unavailable:[/red] {exc}")
            console.print("[dim]Falling back to .env file — set the key there instead.[/dim]")
            raise typer.Exit(1) from exc

    @keys_app.command("get")
    def keys_get(
        name: str = typer.Argument(..., help="Key name to retrieve"),
        reveal: bool = typer.Option(False, "--reveal", help="Show full value (not masked)"),
    ) -> None:
        """Show the stored value for a key (masked by default).

        \b
        Example:
            sb keys get ANTHROPIC_API_KEY
            sb keys get ANTHROPIC_API_KEY --reveal
        """
        from brain.secrets import get_secret
        from brain.secrets.keyring_store import _mask

        val = get_secret(name)
        if val is None:
            console.print(f"[yellow]{name}[/yellow] not found in keychain.")
            raise typer.Exit(1)
        display = val if reveal else _mask(val)
        console.print(f"{name} = {display}")

    @keys_app.command("delete")
    def keys_delete(
        name: str = typer.Argument(..., help="Key name to remove"),
        yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation"),
    ) -> None:
        """Remove a key from the OS keychain.

        \b
        Example:
            sb keys delete ANTHROPIC_API_KEY
        """
        from brain.secrets import KeyringSecretStore, KeyringUnavailableError

        if not yes:
            typer.confirm(f"Remove {name} from keychain?", abort=True)

        store = KeyringSecretStore()
        try:
            store.delete(name)
            console.print(f"[green]Deleted[/green] {name} from keychain.")
        except KeyringUnavailableError as exc:
            console.print(f"[red]Keychain unavailable:[/red] {exc}")
            raise typer.Exit(1) from exc

    @keys_app.command("list")
    def keys_list(
        json_out: bool = typer.Option(False, "--json", help="Emit JSON"),
    ) -> None:
        """List key names stored via SecondBrain (values are never shown).

        \b
        Example:
            sb keys list
        """
        import json

        from brain.secrets import list_secret_keys

        keys = list_secret_keys()
        if json_out:
            typer.echo(json.dumps(keys))
            return
        if not keys:
            console.print("[dim]No keys stored in keychain yet.[/dim]")
            console.print("[dim]Use `sb keys set KEY_NAME` to add one.[/dim]")
            return
        for k in keys:
            console.print(f"  {k}")

    @keys_app.command("status")
    def keys_status(
        json_out: bool = typer.Option(False, "--json", help="Emit JSON"),
    ) -> None:
        """Show all known provider keys and where each is loaded from.

        Sources: [green]keychain[/green] (secure) · [yellow]env[/yellow] (process
        env / .env file) · [red]missing[/red] (not configured).

        \b
        Example:
            sb keys status
        """
        import json

        from brain.secrets import KeyringSecretStore

        store = KeyringSecretStore()
        rows = store.status()

        if json_out:
            typer.echo(json.dumps(rows))
            return

        table = Table(title="Provider Key Status", show_lines=False)
        table.add_column("Key", style="bold")
        table.add_column("Source")
        table.add_column("Preview", style="dim")

        _COLOR = {
            "keychain": "[green]keychain[/green]",
            "env": "[yellow]env[/yellow]",
            "missing": "[red]missing[/red]",
        }

        for row in rows:
            table.add_row(row["name"], _COLOR.get(row["source"], row["source"]), row["preview"])

        console.print(table)

        n_secure = sum(1 for r in rows if r["source"] == "keychain")
        n_env = sum(1 for r in rows if r["source"] == "env")
        n_missing = sum(1 for r in rows if r["source"] == "missing")

        parts = []
        if n_secure:
            parts.append(f"[green]{n_secure} in keychain[/green]")
        if n_env:
            parts.append(f"[yellow]{n_env} from env[/yellow]")
        if n_missing:
            parts.append(f"[red]{n_missing} missing[/red]")
        console.print("\n" + "  ".join(parts))

        if n_env > 0 and not store.available():
            console.print(
                "\n[dim]Tip: run `sb keys set KEY_NAME` to move env keys into the keychain.[/dim]"
            )
