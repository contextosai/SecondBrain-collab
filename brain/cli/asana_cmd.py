"""sb asana — Asana project management integration."""

from __future__ import annotations

import json

import typer

from brain.cli._factory import console, get_settings


def register(app: typer.Typer) -> None:
    asana_app = typer.Typer(help="Asana — read tasks and projects.")
    app.add_typer(asana_app, name="asana")

    @asana_app.command("auth")
    def auth() -> None:
        """Save your Asana personal access token to keys.env.

        Generate a PAT at: https://app.asana.com/0/my-apps

        Example::

            sb asana auth
        """
        from pathlib import Path

        keys_path = Path.home() / ".config" / "secondbrain" / "keys.env"
        keys_path.parent.mkdir(parents=True, exist_ok=True)

        console.print("Paste your Asana personal access token: ", end="")
        pat = input().strip()

        lines = keys_path.read_text().splitlines() if keys_path.exists() else []
        lines = [line for line in lines if not line.startswith("ASANA_PAT=")]
        lines.append(f"ASANA_PAT={pat}")
        keys_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

        try:
            import os

            from brain.connectors.asana import AsanaConnector

            os.environ["ASANA_PAT"] = pat
            me = AsanaConnector().me()
            console.print(f"[green]Authenticated as: {me.get('name')} ({me.get('email')})[/green]")
        except Exception as exc:
            console.print(f"[yellow]Saved token but verification failed: {exc}[/yellow]")

    @asana_app.command("tasks")
    def tasks(
        workspace: str = typer.Option(
            "", "--workspace", help="Workspace GID (auto-detect if blank)"
        ),
        completed: bool = typer.Option(False, "--completed", help="Include completed tasks"),
        limit: int = typer.Option(50, "--limit", "-n"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """List my Asana tasks.

        Examples::

            sb asana tasks
            sb asana tasks --completed
        """
        from rich.table import Table

        from brain.connectors.asana import AsanaConnector

        connector = AsanaConnector.from_settings(get_settings().connectors.asana)
        completed_since = None if completed else "now"

        try:
            with console.status("Fetching tasks..."):
                items = connector.list_my_tasks(
                    workspace_gid=workspace,
                    completed_since=completed_since or "now",
                    limit=limit,
                )

            if json_out:
                typer.echo(json.dumps([vars(t) for t in items], indent=2))
                return

            if not items:
                console.print("[dim]No tasks found.[/dim]")
                return

            table = Table("Status", "Task", "Project", "Due")
            for task in items:
                status = "✅" if task.completed else "⬜"
                table.add_row(
                    status,
                    task.name[:50],
                    ", ".join(task.project_names[:2]),
                    task.due_on[:10] if task.due_on else "",
                )
            console.print(table)
        except Exception as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

    @asana_app.command("projects")
    def projects(
        workspace: str = typer.Option("", "--workspace", help="Workspace GID"),
        limit: int = typer.Option(30, "--limit", "-n"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """List Asana projects.

        Example::

            sb asana projects
        """
        from rich.table import Table

        from brain.connectors.asana import AsanaConnector

        connector = AsanaConnector.from_settings(get_settings().connectors.asana)
        try:
            with console.status("Fetching projects..."):
                items = connector.list_projects(workspace_gid=workspace, limit=limit)

            if json_out:
                typer.echo(json.dumps([vars(p) for p in items], indent=2))
                return

            if not items:
                console.print("[dim]No projects found.[/dim]")
                return

            table = Table("Name", "Status", "Notes")
            for p in items:
                table.add_row(p.name[:40], p.status[:30], p.notes[:40])
            console.print(table)
        except Exception as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

    @asana_app.command("ingest")
    def ingest(
        workspace: str = typer.Option("", "--workspace", help="Workspace GID"),
        limit: int = typer.Option(100, "--limit", "-n"),
    ) -> None:
        """Ingest Asana tasks into SecondBrain memory.

        Example::

            sb asana ingest
        """
        import tempfile
        from pathlib import Path

        from brain.cli._factory import get_event_log, get_file_hash_store, get_vector_store
        from brain.connectors.asana import AsanaConnector
        from brain.ingest import IngestOptions, IngestService

        connector = AsanaConnector.from_settings(get_settings().connectors.asana)
        try:
            with console.status("Fetching Asana tasks..."):
                items = connector.list_my_tasks(workspace_gid=workspace, limit=limit)

            if not items:
                console.print("[dim]No tasks to ingest.[/dim]")
                return

            md = connector.to_markdown(items)

            with tempfile.NamedTemporaryFile(
                mode="w", suffix=".md", prefix="asana_tasks_", delete=False, encoding="utf-8"
            ) as f:
                f.write(md)
                tmp_path = Path(f.name)

            settings = get_settings()
            svc = IngestService(get_vector_store(), get_file_hash_store(), get_event_log())
            opts = IngestOptions(
                supported_extensions=(".md",),
                recursive=False,
                incremental=False,
                force=True,
                max_chunk_size=settings.chunking.max_chunk_size,
                overlap=settings.chunking.overlap,
            )
            summary = svc.ingest_path(tmp_path, opts)
            tmp_path.unlink(missing_ok=True)

            console.print(
                f"[green]Ingested {len(items)} Asana tasks → {summary.total_chunks} chunks[/green]"
            )
        except Exception as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

    @asana_app.command("workspaces")
    def workspaces() -> None:
        """List Asana workspaces.

        Example::

            sb asana workspaces
        """
        from rich.table import Table

        from brain.connectors.asana import AsanaConnector

        connector = AsanaConnector.from_settings(get_settings().connectors.asana)
        try:
            items = connector.list_workspaces()
            table = Table("GID", "Name")
            for w in items:
                table.add_row(w.get("gid", ""), w.get("name", ""))
            console.print(table)
        except Exception as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
