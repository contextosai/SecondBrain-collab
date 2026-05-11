"""sb linear — Linear issue tracker integration."""

from __future__ import annotations

import json

import typer

from brain.cli._factory import console, get_settings


def register(app: typer.Typer) -> None:
    linear_app = typer.Typer(help="Linear — read issues and projects.")
    app.add_typer(linear_app, name="linear")

    @linear_app.command("auth")
    def auth() -> None:
        """Save your Linear API key to keys.env.

        Generate a key at: https://linear.app/settings/api

        Example::

            sb linear auth
        """
        from pathlib import Path

        keys_path = Path.home() / ".config" / "secondbrain" / "keys.env"
        keys_path.parent.mkdir(parents=True, exist_ok=True)

        console.print("Paste your Linear API key: ", end="")
        api_key = input().strip()

        lines = keys_path.read_text().splitlines() if keys_path.exists() else []
        lines = [line for line in lines if not line.startswith("LINEAR_API_KEY=")]
        lines.append(f"LINEAR_API_KEY={api_key}")
        keys_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

        try:
            import os

            from brain.connectors.linear import LinearConnector

            os.environ["LINEAR_API_KEY"] = api_key
            me = LinearConnector().me()
            console.print(f"[green]Authenticated as: {me.get('name')} ({me.get('email')})[/green]")
        except Exception as exc:
            console.print(f"[yellow]Saved key but verification failed: {exc}[/yellow]")

    @linear_app.command("issues")
    def issues(
        states: str = typer.Option(
            "Todo,In Progress",
            "--states",
            help="Comma-separated state names to filter",
        ),
        me: bool = typer.Option(False, "--me", help="Only issues assigned to me"),
        team: str = typer.Option("", "--team", help="Filter by team key"),
        limit: int = typer.Option(50, "--limit", "-n"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """List Linear issues.

        Examples::

            sb linear issues
            sb linear issues --me --states "In Progress"
            sb linear issues --team ENG
        """
        from rich.table import Table

        from brain.connectors.linear import LinearConnector

        connector = LinearConnector.from_settings(get_settings().connectors.linear)
        state_list = [s.strip() for s in states.split(",") if s.strip()]

        try:
            with console.status("Fetching issues..."):
                items = connector.list_issues(
                    states=state_list or None,
                    assignee_me=me,
                    limit=limit,
                    team_key=team or None,
                )

            if json_out:
                typer.echo(json.dumps([vars(i) for i in items], indent=2))
                return

            if not items:
                console.print("[dim]No issues found.[/dim]")
                return

            _PRI = {0: "", 1: "🔴", 2: "🟠", 3: "🟡", 4: "🟢"}
            table = Table("ID", "Title", "State", "Pri", "Assignee", "Due")
            for issue in items:
                table.add_row(
                    issue.identifier,
                    issue.title[:45],
                    issue.state,
                    _PRI.get(issue.priority, ""),
                    issue.assignee[:20],
                    issue.due_date[:10] if issue.due_date else "",
                )
            console.print(table)
        except Exception as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

    @linear_app.command("projects")
    def projects(
        limit: int = typer.Option(20, "--limit", "-n"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """List Linear projects.

        Example::

            sb linear projects
        """
        from rich.table import Table

        from brain.connectors.linear import LinearConnector

        connector = LinearConnector.from_settings(get_settings().connectors.linear)
        try:
            with console.status("Fetching projects..."):
                items = connector.list_projects(limit=limit)

            if json_out:
                typer.echo(json.dumps([vars(p) for p in items], indent=2))
                return

            if not items:
                console.print("[dim]No projects found.[/dim]")
                return

            table = Table("Name", "State", "Progress", "Teams")
            for p in items:
                table.add_row(
                    p.name[:40],
                    p.state,
                    f"{p.progress:.0%}",
                    ", ".join(p.team_names[:3]),
                )
            console.print(table)
        except Exception as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

    @linear_app.command("ingest")
    def ingest(
        states: str = typer.Option(
            "Todo,In Progress,Done",
            "--states",
            help="Comma-separated state names to ingest",
        ),
        limit: int = typer.Option(100, "--limit", "-n"),
    ) -> None:
        """Ingest Linear issues into SecondBrain memory.

        Example::

            sb linear ingest
            sb linear ingest --states "Todo,In Progress,In Review"
        """
        import tempfile
        from pathlib import Path

        from brain.cli._factory import get_event_log, get_file_hash_store, get_vector_store
        from brain.connectors.linear import LinearConnector
        from brain.ingest import IngestOptions, IngestService

        connector = LinearConnector.from_settings(get_settings().connectors.linear)
        state_list = [s.strip() for s in states.split(",") if s.strip()]

        try:
            with console.status("Fetching Linear issues..."):
                items = connector.list_issues(states=state_list, limit=limit)

            if not items:
                console.print("[dim]No issues to ingest.[/dim]")
                return

            md = connector.to_markdown(items)

            with tempfile.NamedTemporaryFile(
                mode="w", suffix=".md", prefix="linear_issues_", delete=False, encoding="utf-8"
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
                f"[green]Ingested {len(items)} Linear issues → {summary.total_chunks} chunks[/green]"  # noqa: E501
            )
        except Exception as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

    @linear_app.command("teams")
    def teams() -> None:
        """List Linear teams.

        Example::

            sb linear teams
        """
        from rich.table import Table

        from brain.connectors.linear import LinearConnector

        connector = LinearConnector.from_settings(get_settings().connectors.linear)
        try:
            items = connector.list_teams()
            table = Table("Key", "Name", "ID")
            for t in items:
                table.add_row(t.get("key", ""), t.get("name", ""), t.get("id", "")[:8])
            console.print(table)
        except Exception as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
