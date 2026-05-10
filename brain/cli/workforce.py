"""AI workforce platform commands."""

from __future__ import annotations

import json
from pathlib import Path

import typer
import yaml
from rich.table import Table

from brain.cli._factory import _ensure_initialized, console
from brain.serve.services import build_services
from brain.workforce import (
    WorkforceAuthoringService,
    WorkforceRegistry,
    WorkforceRunner,
    WorkforceStore,
    lint_workforce_file,
)


def _load_spec_payload(path: Path) -> dict:
    suffix = path.suffix.lower()
    text = path.read_text(encoding="utf-8")
    if suffix in {".yaml", ".yml"}:
        payload = yaml.safe_load(text) or {}
    elif suffix == ".json":
        payload = json.loads(text)
    else:
        raise typer.BadParameter("workforce spec must be YAML or JSON")
    if not isinstance(payload, dict):
        raise typer.BadParameter("workforce spec must be a mapping")
    return payload


def _set_workforce_enabled(workforce_id: str, enabled: bool) -> dict:
    registry = WorkforceRegistry()
    row = registry.get_workforce(workforce_id, include_disabled=True)
    if row is None:
        console.print(f"[red]Unknown workforce:[/red] {workforce_id}")
        raise typer.Exit(1)
    registry.set_enabled(workforce_id, enabled)
    return {"workforce_id": workforce_id, "enabled": enabled}


def register(workforce_app: typer.Typer) -> None:
    lessons_app = typer.Typer(help="Workforce lesson review operations.")
    proposals_app = typer.Typer(help="Workforce review proposal operations.")
    workforce_app.add_typer(lessons_app, name="lessons")
    workforce_app.add_typer(proposals_app, name="proposals")

    @workforce_app.command("list")
    def workforce_list(
        include_disabled: bool = typer.Option(False, "--all", help="Include disabled workforces"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List workforce specs from committed + overlay paths."""

        _ensure_initialized()
        registry = WorkforceRegistry()
        authoring = WorkforceAuthoringService(registry=registry)
        rows = registry.list_workforces(include_disabled=include_disabled)
        payload = [
            {
                "id": row.spec.id,
                "version": row.spec.version,
                "title": row.spec.title,
                "tags": row.spec.tags,
                "schedule": row.spec.schedule,
                "roles": [role.id for role in row.spec.roles],
                "role_count": len(row.spec.roles),
                "source_path": row.source_path,
                "source_type": authoring.source_type(row.source_path),
                "enabled": registry.is_enabled(row.spec.id),
            }
            for row in rows
        ]
        if json_out:
            typer.echo(json.dumps({"workforces": payload, "errors": registry.errors}, indent=2))
            return
        if not payload:
            console.print("[dim]No workforces found.[/dim]")
            return
        table = Table(title=f"Workforces ({len(payload)})")
        table.add_column("ID", style="cyan")
        table.add_column("Version", style="magenta")
        table.add_column("Title", style="white")
        table.add_column("Schedule", style="green")
        table.add_column("Roles", style="dim")
        for row in payload:
            table.add_row(
                row["id"],
                row["version"],
                row["title"],
                row.get("schedule") or "",
                str(len(row["roles"])),
            )
        console.print(table)
        for error in registry.errors:
            console.print(f"[red]Spec error:[/red] {error}")

    @workforce_app.command("show")
    def workforce_show(
        workforce_id: str = typer.Argument(..., help="Workforce id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show one workforce spec."""

        _ensure_initialized()
        registry = WorkforceRegistry()
        row = registry.get_workforce(workforce_id, include_disabled=True)
        if row is None:
            console.print(f"[red]Unknown workforce:[/red] {workforce_id}")
            raise typer.Exit(1)
        payload = row.spec.model_dump(mode="json")
        payload["source_path"] = row.source_path
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[bold]{row.spec.id}[/bold] v{row.spec.version}")
        console.print(row.spec.title)
        if row.spec.description:
            console.print(f"[dim]{row.spec.description}[/dim]")
        console.print(f"Roles: {len(row.spec.roles)}")
        console.print(f"Schedule: {row.spec.schedule or '-'}")
        console.print(f"Source: {row.source_path}")

    @workforce_app.command("capabilities")
    def workforce_capabilities(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show workforce authoring capabilities."""

        _ensure_initialized()
        payload = WorkforceAuthoringService().capabilities()
        if json_out:
            typer.echo(json.dumps(payload, indent=2, default=str))
            return
        console.print("[bold]Workforce Authoring Capabilities[/bold]")
        console.print(f"Overlay: {payload['overlay_dir']}")
        console.print(f"Toolsets: {', '.join(payload['toolsets'])}")
        console.print(f"Workflow skills: {len(payload['workflow_skills'])}")

    @workforce_app.command("templates")
    def workforce_templates(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List workforce authoring templates."""

        _ensure_initialized()
        templates = WorkforceAuthoringService().templates()
        payload = {"count": len(templates), "templates": templates}
        if json_out:
            typer.echo(json.dumps(payload, indent=2, default=str))
            return
        table = Table(title=f"Workforce Templates ({len(templates)})")
        table.add_column("Template", style="cyan")
        table.add_column("Title", style="white")
        table.add_column("Source", style="dim")
        for row in templates:
            table.add_row(
                str(row["template_id"]),
                str(row["title"]),
                str(row.get("source_workforce_id") or ""),
            )
        console.print(table)

    @workforce_app.command("validate")
    def workforce_validate(
        file: Path = typer.Option(..., "--file", exists=True, help="YAML/JSON workforce spec"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Validate a user-authored review-first workforce spec."""

        _ensure_initialized()
        payload = _load_spec_payload(file)
        result = WorkforceAuthoringService().validate_payload(payload)
        if json_out:
            typer.echo(json.dumps(result, indent=2, default=str))
            if not result["valid"]:
                raise typer.Exit(1)
            return
        style = "green" if result["valid"] else "red"
        console.print(f"[{style}]{'PASS' if result['valid'] else 'FAIL'}[/{style}] {file}")
        for error in result.get("errors") or []:
            console.print(f"  - {error}")
        if not result["valid"]:
            raise typer.Exit(1)

    @workforce_app.command("create")
    def workforce_create(
        file: Path = typer.Option(..., "--file", exists=True, help="YAML/JSON workforce spec"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Create a local overlay workforce from a reviewed spec file."""

        _ensure_initialized()
        payload = _load_spec_payload(file)
        result = WorkforceAuthoringService().create(payload, overwrite=False)
        if json_out:
            typer.echo(json.dumps(result, indent=2, default=str))
            if not result.get("valid") or not result.get("created"):
                raise typer.Exit(1)
            return
        if not result.get("valid") or not result.get("created"):
            for error in result.get("errors") or []:
                console.print(f"[red]{error}[/red]")
            raise typer.Exit(1)
        console.print(f"[green]Created workforce:[/green] {result.get('path')}")

    @workforce_app.command("enable")
    def workforce_enable(
        workforce_id: str = typer.Argument(..., help="Workforce id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Enable a workforce in the local registry."""

        _ensure_initialized()
        result = _set_workforce_enabled(workforce_id, True)
        if json_out:
            typer.echo(json.dumps(result, indent=2, default=str))
            return
        console.print(f"[green]Enabled workforce:[/green] {workforce_id}")

    @workforce_app.command("disable")
    def workforce_disable(
        workforce_id: str = typer.Argument(..., help="Workforce id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Disable a workforce in the local registry."""

        _ensure_initialized()
        result = _set_workforce_enabled(workforce_id, False)
        if json_out:
            typer.echo(json.dumps(result, indent=2, default=str))
            return
        console.print(f"[yellow]Disabled workforce:[/yellow] {workforce_id}")

    @workforce_app.command("lint")
    def workforce_lint(
        path: str | None = typer.Option(None, "--path", help="Workforce file or directory"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Lint workforce specs."""

        settings = _ensure_initialized()
        files: list[Path] = []
        if path:
            candidate = Path(path)
            if candidate.is_dir():
                for suffix in ("*.yaml", "*.yml", "*.json"):
                    files.extend(candidate.rglob(suffix))
            else:
                files = [candidate]
        else:
            registry = WorkforceRegistry()
            files = [
                Path(row.source_path) for row in registry.list_workforces(include_disabled=True)
            ]
        files = sorted({file.resolve() for file in files if file.exists()})
        results = [lint_workforce_file(file, settings=settings) for file in files]
        payload = [row.model_dump(mode="json") for row in results]
        ok = all(row.valid for row in results)
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            if not ok:
                raise typer.Exit(1)
            return
        if not results:
            console.print("[yellow]No workforce files to lint.[/yellow]")
            return
        for row in results:
            style = "green" if row.valid else "red"
            console.print(f"[{style}]{'PASS' if row.valid else 'FAIL'}[/{style}] {row.path}")
            for error in row.errors:
                console.print(f"  - {error}")
        if not ok:
            raise typer.Exit(1)

    @workforce_app.command("run")
    def workforce_run(
        workforce_id: str = typer.Argument(..., help="Workforce id"),
        project_ids: list[str] = typer.Option(
            [], "--project", help="Limit run to a project id", show_default=False
        ),
        dry_run: bool = typer.Option(False, "--dry-run", help="Preview without launching roles"),
        detach: bool = typer.Option(True, "--detach/--no-detach", help="Run roles in background"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Run one workforce by id."""

        _ensure_initialized()
        registry = WorkforceRegistry()
        row = registry.get_workforce(workforce_id)
        if row is None:
            console.print(f"[red]Unknown or disabled workforce:[/red] {workforce_id}")
            raise typer.Exit(1)
        services = build_services(enforce_approvals=True)
        result = WorkforceRunner(services=services).run(
            spec=row.spec,
            project_ids=project_ids,
            dry_run=dry_run,
            detach=detach,
        )
        if json_out:
            typer.echo(json.dumps(result, indent=2, default=str))
            return
        status = str(result.get("status") or "unknown")
        style = "green" if status in {"completed", "dry_run"} else "red"
        console.print(f"[{style}]Workforce {workforce_id}: {status}[/{style}]")
        console.print(f"Run id: {result.get('run_id')}")
        if result.get("dashboard_uri"):
            console.print(f"Dashboard: {result.get('dashboard_uri')}")
        if result.get("error"):
            console.print(f"[red]Error:[/red] {result['error']}")
        if status == "failed":
            raise typer.Exit(1)

    @workforce_app.command("continue")
    def workforce_continue(
        run_id: str = typer.Argument(..., help="Workforce run id"),
        detach: bool = typer.Option(
            True,
            "--detach/--no-detach",
            help="Launch newly ready roles in background",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Continue a dependency-aware detached workforce run."""

        _ensure_initialized()
        services = build_services(enforce_approvals=True)
        try:
            result = WorkforceRunner(services=services).continue_run(
                run_id=run_id,
                detach=detach,
            )
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc
        if json_out:
            typer.echo(json.dumps(result, indent=2, default=str))
            return
        status = str(result.get("status") or "unknown")
        style = "green" if status == "completed" else "yellow" if status == "running" else "red"
        metadata = dict(result.get("metadata") or {})
        console.print(f"[{style}]Workforce run {run_id}: {status}[/{style}]")
        if result.get("dashboard_uri"):
            console.print(f"Dashboard: {result.get('dashboard_uri')}")
        pending = metadata.get("pending_role_ids") or []
        waiting = metadata.get("waiting_role_ids") or []
        if pending:
            console.print(f"Pending roles: {', '.join(str(item) for item in pending)}")
        if waiting:
            console.print(f"Waiting roles: {', '.join(str(item) for item in waiting)}")
        if result.get("error"):
            console.print(f"[red]Error:[/red] {result['error']}")
        if status == "failed":
            raise typer.Exit(1)

    @workforce_app.command("deploy")
    def workforce_deploy(
        workforce_id: str = typer.Argument(..., help="Workforce id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Create or update the recurring session automation for a workforce."""

        _ensure_initialized()
        registry = WorkforceRegistry()
        row = registry.get_workforce(workforce_id)
        if row is None:
            console.print(f"[red]Unknown or disabled workforce:[/red] {workforce_id}")
            raise typer.Exit(1)
        services = build_services(enforce_approvals=True)
        try:
            result = WorkforceRunner(services=services).deploy(spec=row.spec)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc
        if json_out:
            typer.echo(json.dumps(result, indent=2, default=str))
            return
        automation = result.get("automation") or {}
        console.print("[green]Workforce automation ready.[/green]")
        console.print(f"Automation id: {automation.get('automation_id')}")
        console.print(f"Schedule: {automation.get('schedule')}")

    @workforce_app.command("dashboard")
    def workforce_dashboard(
        workforce_id: str | None = typer.Option(None, "--workforce", help="Filter by workforce id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show workforce run and lesson dashboard state."""

        settings = _ensure_initialized()
        services = build_services(enforce_approvals=True)
        payload = WorkforceRunner(services=services).dashboard(workforce_id=workforce_id)
        if json_out:
            typer.echo(json.dumps(payload, indent=2, default=str))
            return
        summary = payload.get("summary") or {}
        console.print("[bold]Workforce Dashboard[/bold]")
        console.print(f"Runs: {summary.get('run_count', 0)}")
        console.print(f"Lessons: {summary.get('lesson_count', 0)}")
        console.print(f"Proposals: {summary.get('proposal_count', 0)}")
        console.print(f"State: {settings.paths.state_dir / 'workforce'}")

    @lessons_app.command("list")
    def lessons_list(
        workforce_id: str | None = typer.Option(None, "--workforce", help="Filter by workforce id"),
        status: str | None = typer.Option(None, "--status", help="Filter by status"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List workforce lessons."""

        settings = _ensure_initialized()
        lessons = WorkforceStore(settings.paths.db_path).list_lessons(
            workforce_id=workforce_id,
            status=status,
            limit=200,
        )
        if json_out:
            typer.echo(json.dumps({"lessons": lessons}, indent=2, default=str))
            return
        if not lessons:
            console.print("[dim]No workforce lessons found.[/dim]")
            return
        table = Table(title=f"Workforce Lessons ({len(lessons)})")
        table.add_column("ID", style="cyan")
        table.add_column("Workforce", style="magenta")
        table.add_column("Status", style="green")
        table.add_column("Title", style="white")
        for lesson in lessons:
            table.add_row(
                lesson["lesson_id"],
                lesson["workforce_id"],
                lesson["status"],
                lesson["title"],
            )
        console.print(table)

    @lessons_app.command("review")
    def lessons_review(
        lesson_id: str = typer.Argument(..., help="Lesson id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Mark a workforce lesson reviewed."""

        _ensure_initialized()
        services = build_services(enforce_approvals=True)
        try:
            result = WorkforceRunner(services=services).review_lesson(lesson_id)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc
        if json_out:
            typer.echo(json.dumps(result, indent=2, default=str))
            return
        console.print(f"[green]Reviewed lesson:[/green] {lesson_id}")

    @lessons_app.command("promote")
    def lessons_promote(
        lesson_id: str = typer.Argument(..., help="Lesson id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Promote a workforce lesson into the generated lessons register."""

        _ensure_initialized()
        services = build_services(enforce_approvals=True)
        try:
            result = WorkforceRunner(services=services).promote_lesson(lesson_id)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc
        if json_out:
            typer.echo(json.dumps(result, indent=2, default=str))
            return
        console.print(f"[green]Promoted lesson:[/green] {lesson_id}")

    @proposals_app.command("list")
    def proposals_list(
        workforce_id: str | None = typer.Option(None, "--workforce", help="Filter by workforce id"),
        status: str | None = typer.Option(None, "--status", help="Filter by status"),
        kind: str | None = typer.Option(None, "--kind", help="Filter by proposal kind"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List workforce review proposals."""

        settings = _ensure_initialized()
        proposals = WorkforceStore(settings.paths.db_path).list_proposals(
            workforce_id=workforce_id,
            status=status,
            kind=kind,
            limit=200,
        )
        if json_out:
            typer.echo(json.dumps({"proposals": proposals}, indent=2, default=str))
            return
        if not proposals:
            console.print("[dim]No workforce proposals found.[/dim]")
            return
        table = Table(title=f"Workforce Proposals ({len(proposals)})")
        table.add_column("ID", style="cyan")
        table.add_column("Workforce", style="magenta")
        table.add_column("Kind", style="blue")
        table.add_column("Status", style="green")
        table.add_column("Title", style="white")
        for proposal in proposals:
            table.add_row(
                proposal["proposal_id"],
                proposal["workforce_id"],
                proposal["kind"],
                proposal["status"],
                proposal["title"],
            )
        console.print(table)

    @proposals_app.command("review")
    def proposals_review(
        proposal_id: str = typer.Argument(..., help="Proposal id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Mark a workforce proposal reviewed."""

        _ensure_initialized()
        services = build_services(enforce_approvals=True)
        try:
            result = WorkforceRunner(services=services).review_proposal(proposal_id)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc
        if json_out:
            typer.echo(json.dumps(result, indent=2, default=str))
            return
        console.print(f"[green]Reviewed proposal:[/green] {proposal_id}")

    @proposals_app.command("reject")
    def proposals_reject(
        proposal_id: str = typer.Argument(..., help="Proposal id"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Reject a workforce proposal."""

        _ensure_initialized()
        services = build_services(enforce_approvals=True)
        try:
            result = WorkforceRunner(services=services).reject_proposal(proposal_id)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc
        if json_out:
            typer.echo(json.dumps(result, indent=2, default=str))
            return
        console.print(f"[green]Rejected proposal:[/green] {proposal_id}")
