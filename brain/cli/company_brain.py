"""Company Brain compile commands."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Literal, Optional

import typer
from rich.json import JSON
from rich.table import Table

from brain.cli._factory import _ensure_initialized, console, get_settings
from brain.company_brain import (
    CompanyBrainDataStore,
    CompanyBrainReport,
    build_company_brain_context_pack,
    build_company_brain_capability_bundle,
    compile_company_brain,
    default_company_brain_db_path,
    diff_company_brain_reports,
    dry_run_company_brain_skill,
    list_company_brain_baselines,
    load_company_brain_baseline,
    render_company_brain_diff_markdown,
    render_company_brain_markdown,
    render_company_brain_context_markdown,
    render_company_brain_search_markdown,
    review_company_brain_hits,
    search_company_brain,
    save_company_brain_baseline,
    write_company_brain_skill_files,
)

OutputFormat = Literal["summary", "json", "markdown", "capability-bundle"]
DiffOutputFormat = Literal["summary", "json", "markdown"]
ContextOutputFormat = Literal["summary", "json", "markdown"]


def register(company_brain_app: typer.Typer) -> None:
    db_app = typer.Typer(help="Standalone Company Brain datastore operations.")
    skills_app = typer.Typer(help="Stored Company Brain procedure skill operations.")
    company_brain_app.add_typer(db_app, name="db")
    company_brain_app.add_typer(skills_app, name="skills")

    @db_app.command("init")
    def company_brain_db_init(
        db_path: Optional[Path] = typer.Option(
            None,
            "--db-path",
            "--db",
            help="Standalone Company Brain DB path. Defaults under the state dir.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
    ) -> None:
        """Initialize the standalone Company Brain datastore."""
        settings = get_settings()
        try:
            resolved_db_path = _resolve_datastore_path(settings.paths.state_dir, db_path=db_path)
            _validate_company_brain_db_path(resolved_db_path, settings)
            existed_before = resolved_db_path.exists()
            store = _datastore(settings.paths.state_dir, db_path=db_path, initialize=False)
            initializer = _initialize_datastore(store)
            payload = _datastore_status_payload(store.db_path)
            payload["created"] = not existed_before and payload["exists"]
            payload["initializer"] = initializer
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        console.print(f"[green]Initialized Company Brain DB:[/green] {payload['db_path']}")

    @db_app.command("status")
    def company_brain_db_status(
        db_path: Optional[Path] = typer.Option(
            None,
            "--db-path",
            "--db",
            help="Standalone Company Brain DB path. Defaults under the state dir.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
    ) -> None:
        """Show standalone Company Brain datastore status."""
        settings = get_settings()
        try:
            resolved_db_path = _resolve_datastore_path(settings.paths.state_dir, db_path=db_path)
            _validate_company_brain_db_path(resolved_db_path, settings)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = _datastore_status_payload(resolved_db_path)
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        _render_db_status(payload)

    @db_app.command("store")
    @db_app.command("ingest-local")
    def company_brain_db_ingest_local(
        target: Optional[Path] = typer.Argument(
            None,
            help="Markdown file or directory to compile and store. Defaults to the configured vault.",
        ),
        company: Optional[str] = typer.Option(
            None,
            "--company",
            help="Company/workspace name for stored objects.",
        ),
        db_path: Optional[Path] = typer.Option(
            None,
            "--db-path",
            "--db",
            help="Standalone Company Brain DB path. Defaults under the state dir.",
        ),
        glob: str = typer.Option("*.md", "--glob", help="Markdown glob for directory inputs."),
        recursive: bool = typer.Option(
            True,
            "--recursive/--flat",
            help="Recurse through directory inputs.",
        ),
        max_files: int = typer.Option(
            200,
            "--max-files",
            min=1,
            help="Maximum Markdown files to inspect.",
        ),
        max_entries: int = typer.Option(
            200,
            "--max-entries",
            min=1,
            help="Maximum operating-map entries to store.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
    ) -> None:
        """Compile local Markdown and store objects in the standalone Company Brain DB."""
        settings = get_settings()
        source = Path(target).expanduser() if target is not None else settings.paths.vault
        if not source.exists():
            console.print(f"[red]Company Brain source not found:[/red] {source}")
            raise typer.Exit(1)
        try:
            resolved_db_path = _resolve_datastore_path(settings.paths.state_dir, db_path=db_path)
            _validate_company_brain_db_path(resolved_db_path, settings)
            store = _datastore(settings.paths.state_dir, db_path=db_path, initialize=False)
            _initialize_datastore(store)
            report = compile_company_brain(
                source,
                company=company,
                glob=glob,
                recursive=recursive,
                max_files=max_files,
                max_entries=max_entries,
            )
            method_name, run = _store_company_brain_report(store, report)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = {
            "stored": {
                "db_path": str(resolved_db_path),
                "company": report.company,
                "source_count": report.summary.source_count,
                "entry_count": len(report.operating_map),
                "skill_count": report.summary.skill_count,
                "method": method_name,
                "result": _jsonable(run),
            },
            "status": _datastore_status_payload(resolved_db_path),
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        console.print(
            f"[green]Stored Company Brain compile:[/green] "
            f"entries={len(report.operating_map)} skills={report.summary.skill_count}"
        )

    @skills_app.command("list")
    def company_brain_skills_list(
        db_path: Optional[Path] = typer.Option(
            None,
            "--db-path",
            "--db",
            help="Standalone Company Brain DB path. Defaults under the state dir.",
        ),
        workspace_id: Optional[str] = typer.Option(
            None,
            "--workspace-id",
            help="Restrict skills to one Company Brain workspace.",
        ),
        limit: int = typer.Option(50, "--limit", min=1, max=200, help="Maximum skills."),
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
    ) -> None:
        """List procedure skills stored in the standalone Company Brain DB."""
        settings = get_settings()
        try:
            resolved_db_path = _resolve_datastore_path(settings.paths.state_dir, db_path=db_path)
            _validate_company_brain_db_path(resolved_db_path, settings)
            store = _datastore(settings.paths.state_dir, db_path=db_path, initialize=False)
            status = store.status()
            skills = (
                store.list_procedure_skills(workspace_id=workspace_id, limit=limit)
                if status.initialized
                else []
            )
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = {
            "schema_version": "secondbrain.company_brain.skills.list.v1",
            "db_path": str(resolved_db_path),
            "workspace_id": workspace_id,
            "skill_count": len(skills),
            "skills": [skill.model_dump(mode="json") for skill in skills],
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        _render_procedure_skills(payload)

    @skills_app.command("get")
    def company_brain_skills_get(
        skill_id: str = typer.Argument(..., help="Stored Company Brain skill id."),
        db_path: Optional[Path] = typer.Option(
            None,
            "--db-path",
            "--db",
            help="Standalone Company Brain DB path. Defaults under the state dir.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
        markdown: bool = typer.Option(False, "--markdown", help="Output Markdown."),
    ) -> None:
        """Fetch one procedure skill from the standalone Company Brain DB."""
        settings = get_settings()
        try:
            resolved_db_path = _resolve_datastore_path(settings.paths.state_dir, db_path=db_path)
            _validate_company_brain_db_path(resolved_db_path, settings)
            store = _datastore(settings.paths.state_dir, db_path=db_path, initialize=False)
            skill = store.get_procedure_skill(skill_id) if store.status().initialized else None
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        if skill is None:
            console.print(f"[yellow]Company Brain skill not found:[/yellow] {skill_id}")
            raise typer.Exit(1)
        payload = {
            "schema_version": "secondbrain.company_brain.skills.get.v1",
            "db_path": str(resolved_db_path),
            "skill": skill.model_dump(mode="json"),
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        if markdown:
            typer.echo(_procedure_skill_markdown(payload["skill"]))
            return
        _render_procedure_skill(payload["skill"])

    @skills_app.command("run")
    def company_brain_skills_run(
        skill_id: str = typer.Argument(..., help="Stored Company Brain skill id."),
        db_path: Optional[Path] = typer.Option(
            None,
            "--db-path",
            "--db",
            help="Standalone Company Brain DB path. Defaults under the state dir.",
        ),
        inputs_json: Optional[str] = typer.Option(
            None,
            "--inputs-json",
            help="JSON object of dry-run inputs to attach to the trace.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
    ) -> None:
        """Dry-run one stored procedure skill and persist its trace."""
        settings = get_settings()
        try:
            resolved_db_path = _resolve_datastore_path(settings.paths.state_dir, db_path=db_path)
            _validate_company_brain_db_path(resolved_db_path, settings)
            store = _datastore(settings.paths.state_dir, db_path=db_path, initialize=False)
            if not store.status().initialized:
                raise ValueError(
                    "Company Brain DB is not initialized. Run `sb company-brain db init` first."
                )
            trace = dry_run_company_brain_skill(
                store,
                skill_id,
                inputs=_parse_inputs_json(inputs_json),
            )
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = {
            "schema_version": "secondbrain.company_brain.skills.run.v1",
            "db_path": str(resolved_db_path),
            "skill_id": skill_id,
            "run": trace.model_dump(mode="json"),
            "status": _datastore_status_payload(resolved_db_path),
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        _render_procedure_skill_run(payload["run"])

    @db_app.command("search")
    def company_brain_db_search(
        query: str = typer.Argument(..., help="Query the standalone Company Brain DB."),
        db_path: Optional[Path] = typer.Option(
            None,
            "--db-path",
            "--db",
            help="Standalone Company Brain DB path. Defaults under the state dir.",
        ),
        workspace_id: Optional[str] = typer.Option(
            None,
            "--workspace-id",
            help="Restrict search to one Company Brain workspace.",
        ),
        kind: Optional[str] = typer.Option(
            None,
            "--kind",
            help="Restrict search to one atom kind such as process, policy, decision, or open_loop.",
        ),
        limit: int = typer.Option(10, "--limit", min=1, max=50, help="Maximum hits."),
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
        markdown: bool = typer.Option(False, "--markdown", help="Output Markdown."),
    ) -> None:
        """Search stored Company Brain atoms without touching shared state DBs."""
        settings = get_settings()
        try:
            resolved_db_path = _resolve_datastore_path(settings.paths.state_dir, db_path=db_path)
            _validate_company_brain_db_path(resolved_db_path, settings)
            store = _datastore(settings.paths.state_dir, db_path=db_path, initialize=False)
            result = search_company_brain(
                store,
                query,
                workspace_id=workspace_id,
                kind=kind,
                limit=limit,
            )
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = result.model_dump(mode="json")
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        if markdown:
            typer.echo(render_company_brain_search_markdown(result))
            return
        _render_db_search(result.model_dump(mode="json"))

    @db_app.command("context")
    def company_brain_db_context(
        task: str = typer.Argument(
            ..., help="Task or question to build Company Brain context for."
        ),
        db_path: Optional[Path] = typer.Option(
            None,
            "--db-path",
            "--db",
            help="Standalone Company Brain DB path. Defaults under the state dir.",
        ),
        workspace_id: Optional[str] = typer.Option(
            None,
            "--workspace-id",
            help="Restrict context to one Company Brain workspace.",
        ),
        kind: Optional[str] = typer.Option(
            None,
            "--kind",
            help="Restrict context to one atom kind such as process, policy, decision, or open_loop.",
        ),
        limit: int = typer.Option(8, "--limit", min=1, max=50, help="Maximum hits to compile."),
        token_budget: int = typer.Option(
            2000,
            "--token-budget",
            min=200,
            help="Approximate token budget for the context pack.",
        ),
        output_format: ContextOutputFormat = typer.Option(
            "summary",
            "--format",
            help="Output format.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Shortcut for --format json."),
    ) -> None:
        """Compile a task-scoped context pack from the standalone Company Brain DB."""
        settings = get_settings()
        try:
            resolved_db_path = _resolve_datastore_path(settings.paths.state_dir, db_path=db_path)
            _validate_company_brain_db_path(resolved_db_path, settings)
            store = _datastore(settings.paths.state_dir, db_path=db_path, initialize=False)
            pack = build_company_brain_context_pack(
                store,
                task,
                workspace_id=workspace_id,
                kind=kind,
                limit=limit,
                token_budget=token_budget,
            )
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        selected_format: ContextOutputFormat = "json" if json_out else output_format
        if selected_format == "json":
            typer.echo(json.dumps(pack.model_dump(mode="json"), indent=2, ensure_ascii=True))
            return
        if selected_format == "markdown":
            typer.echo(render_company_brain_context_markdown(pack))
            return
        _render_db_context(pack.model_dump(mode="json"), resolved_db_path)

    @company_brain_app.command("search")
    def company_brain_search(
        query: str = typer.Argument(..., help="Query the standalone Company Brain datastore."),
        db_path: Optional[Path] = typer.Option(
            None,
            "--db-path",
            "--db",
            help="Standalone Company Brain DB path. Defaults under the state dir.",
        ),
        workspace_id: Optional[str] = typer.Option(
            None,
            "--workspace-id",
            help="Restrict search to one Company Brain workspace.",
        ),
        kind: Optional[str] = typer.Option(
            None,
            "--kind",
            help="Restrict search to one atom kind such as process, policy, decision, or open_loop.",
        ),
        limit: int = typer.Option(10, "--limit", min=1, max=50, help="Maximum hits."),
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
    ) -> None:
        """Search evidence-backed Company Brain atoms from the standalone DB."""
        settings = get_settings()
        try:
            resolved_db_path = _resolve_datastore_path(settings.paths.state_dir, db_path=db_path)
            _validate_company_brain_db_path(resolved_db_path, settings)
            store = _datastore(settings.paths.state_dir, db_path=db_path, initialize=False)
            result = search_company_brain(
                store,
                query,
                workspace_id=workspace_id,
                kind=kind,
                limit=limit,
            )
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = _company_brain_search_payload(
            result.model_dump(mode="json"),
            resolved_db_path,
            review=review_company_brain_hits(query, result.hits).model_dump(mode="json"),
        )
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        _render_company_brain_search_payload(payload)

    @company_brain_app.command("query")
    def company_brain_query(
        query: str = typer.Argument(..., help="Question to answer from Company Brain evidence."),
        db_path: Optional[Path] = typer.Option(
            None,
            "--db-path",
            "--db",
            help="Standalone Company Brain DB path. Defaults under the state dir.",
        ),
        workspace_id: Optional[str] = typer.Option(
            None,
            "--workspace-id",
            help="Restrict query to one Company Brain workspace.",
        ),
        kind: Optional[str] = typer.Option(
            None,
            "--kind",
            help="Restrict query to one atom kind such as process, policy, decision, or open_loop.",
        ),
        limit: int = typer.Option(5, "--limit", min=1, max=25, help="Maximum evidence hits."),
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
    ) -> None:
        """Answer from stored Company Brain evidence without model calls."""
        settings = get_settings()
        try:
            resolved_db_path = _resolve_datastore_path(settings.paths.state_dir, db_path=db_path)
            _validate_company_brain_db_path(resolved_db_path, settings)
            store = _datastore(settings.paths.state_dir, db_path=db_path, initialize=False)
            result = search_company_brain(
                store,
                query,
                workspace_id=workspace_id,
                kind=kind,
                limit=limit,
            )
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        search_payload = _company_brain_search_payload(
            result.model_dump(mode="json"),
            resolved_db_path,
            review=review_company_brain_hits(query, result.hits).model_dump(mode="json"),
        )
        payload = _company_brain_query_payload(query, search_payload)
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        console.print(f"[bold]Answer[/bold]\n{payload['answer']}")
        if payload["evidence"]:
            console.print("\n[bold]Evidence[/bold]")
            for item in payload["evidence"][:5]:
                console.print(f"- [dim]{item['source_path']}:{item.get('line_start')}[/dim]")

    @company_brain_app.command("context")
    def company_brain_context(
        task: str = typer.Argument(..., help="Task to build Company Brain context for."),
        role: Optional[str] = typer.Option(
            None,
            "--role",
            help="Role requesting context, such as engineer, founder, support, or sales.",
        ),
        db_path: Optional[Path] = typer.Option(
            None,
            "--db-path",
            "--db",
            help="Standalone Company Brain DB path. Defaults under the state dir.",
        ),
        workspace_id: Optional[str] = typer.Option(
            None,
            "--workspace-id",
            help="Restrict context to one Company Brain workspace.",
        ),
        kind: Optional[str] = typer.Option(
            None,
            "--kind",
            help="Restrict context to one atom kind such as process, policy, decision, or open_loop.",
        ),
        limit: int = typer.Option(8, "--limit", min=1, max=50, help="Maximum context items."),
        token_budget: int = typer.Option(
            2000,
            "--token-budget",
            min=200,
            help="Approximate token budget for the context pack.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
        markdown: bool = typer.Option(False, "--markdown", help="Output Markdown."),
    ) -> None:
        """Build a compact agent context pack from the standalone Company Brain DB."""
        settings = get_settings()
        try:
            resolved_db_path = _resolve_datastore_path(settings.paths.state_dir, db_path=db_path)
            _validate_company_brain_db_path(resolved_db_path, settings)
            store = _datastore(settings.paths.state_dir, db_path=db_path, initialize=False)
            pack = build_company_brain_context_pack(
                store,
                task,
                workspace_id=workspace_id,
                kind=kind,
                limit=limit,
                token_budget=token_budget,
            )
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = _company_brain_context_payload(
            task,
            role,
            resolved_db_path,
            pack.model_dump(mode="json"),
        )
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        if markdown:
            typer.echo(render_company_brain_context_markdown(pack))
            return
        console.print(f"[bold]Company Brain context[/bold] {payload['task']}")
        for item in payload["items"][:5]:
            console.print(f"- [dim]{item['source_path']}[/dim] {item['text']}")

    @company_brain_app.command("compile")
    def company_brain_compile(
        target: Optional[Path] = typer.Argument(
            None,
            help="Markdown file or directory to compile. Defaults to the configured vault.",
        ),
        company: Optional[str] = typer.Option(
            None,
            "--company",
            help="Company/workspace name for the compiled report.",
        ),
        glob: str = typer.Option("*.md", "--glob", help="Markdown glob for directory inputs."),
        recursive: bool = typer.Option(
            True,
            "--recursive/--flat",
            help="Recurse through directory inputs.",
        ),
        max_files: int = typer.Option(
            200,
            "--max-files",
            min=1,
            help="Maximum Markdown files to inspect.",
        ),
        max_entries: int = typer.Option(
            200,
            "--max-entries",
            min=1,
            help="Maximum operating-map entries to emit.",
        ),
        output_format: OutputFormat = typer.Option(
            "summary",
            "--format",
            help="Output format.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Shortcut for --format json."),
        out: Optional[Path] = typer.Option(None, "--out", help="Write output to this file."),
    ) -> None:
        """Compile company operating knowledge into cited agent skill drafts."""
        settings = _ensure_initialized()
        source = Path(target).expanduser() if target is not None else settings.paths.vault
        if not source.exists():
            console.print(f"[red]Company Brain source not found:[/red] {source}")
            raise typer.Exit(1)

        report = compile_company_brain(
            source,
            company=company,
            glob=glob,
            recursive=recursive,
            max_files=max_files,
            max_entries=max_entries,
        )
        selected_format: OutputFormat = "json" if json_out else output_format
        text = _render_output(report, selected_format)
        if out is not None:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text, encoding="utf-8")
            console.print(f"[green]Wrote Company Brain {selected_format}:[/green] {out}")
            return
        if selected_format == "summary":
            _render_summary(report.model_dump(mode="json"))
            return
        if selected_format in {"json", "capability-bundle"}:
            typer.echo(text)
        else:
            console.print(text.rstrip())

    @company_brain_app.command("skills-write")
    def company_brain_skills_write(
        target: Optional[Path] = typer.Argument(
            None,
            help="Markdown file or directory to compile. Defaults to the configured vault.",
        ),
        output_dir: Path = typer.Option(
            Path("skills/company-brain"),
            "--out",
            help="Directory where generated SKILL.md folders should be written.",
        ),
        company: Optional[str] = typer.Option(
            None,
            "--company",
            help="Company/workspace name for the compiled skills.",
        ),
        glob: str = typer.Option("*.md", "--glob", help="Markdown glob for directory inputs."),
        recursive: bool = typer.Option(
            True,
            "--recursive/--flat",
            help="Recurse through directory inputs.",
        ),
        force: bool = typer.Option(
            False,
            "--force",
            help="Overwrite existing generated SKILL.md files.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
    ) -> None:
        """Write compiled Company Brain skill drafts as SKILL.md folders."""
        settings = _ensure_initialized()
        source = Path(target).expanduser() if target is not None else settings.paths.vault
        if not source.exists():
            console.print(f"[red]Company Brain source not found:[/red] {source}")
            raise typer.Exit(1)
        report = compile_company_brain(source, company=company, glob=glob, recursive=recursive)
        result = write_company_brain_skill_files(report, output_dir, force=force)
        payload = result.model_dump(mode="json")
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        console.print(
            f"[green]Wrote {len(result.written)} Company Brain skill(s)[/green] "
            f"to {result.output_dir}"
        )
        if result.skipped:
            console.print(
                f"[yellow]Skipped {len(result.skipped)} existing skill(s). "
                "Use --force to overwrite.[/yellow]"
            )

    @company_brain_app.command("snapshot")
    def company_brain_snapshot(
        target: Optional[Path] = typer.Argument(
            None,
            help="Markdown file or directory to compile. Defaults to the configured vault.",
        ),
        name: str = typer.Option(
            "active",
            "--name",
            help="Named baseline to write under the local state directory.",
        ),
        company: Optional[str] = typer.Option(
            None,
            "--company",
            help="Company/workspace name for the baseline.",
        ),
        glob: str = typer.Option("*.md", "--glob", help="Markdown glob for directory inputs."),
        recursive: bool = typer.Option(
            True,
            "--recursive/--flat",
            help="Recurse through directory inputs.",
        ),
        max_files: int = typer.Option(
            200,
            "--max-files",
            min=1,
            help="Maximum Markdown files to inspect.",
        ),
        max_entries: int = typer.Option(
            200,
            "--max-entries",
            min=1,
            help="Maximum operating-map entries to emit.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
    ) -> None:
        """Persist the current Company Brain compile as a named local baseline."""
        settings = _ensure_initialized()
        source = Path(target).expanduser() if target is not None else settings.paths.vault
        if not source.exists():
            console.print(f"[red]Company Brain source not found:[/red] {source}")
            raise typer.Exit(1)
        try:
            report = compile_company_brain(
                source,
                company=company,
                glob=glob,
                recursive=recursive,
                max_files=max_files,
                max_entries=max_entries,
            )
            info = save_company_brain_baseline(report, settings.paths.state_dir, name=name)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = {"saved": info.model_dump(mode="json")}
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        console.print(f"[green]Saved Company Brain baseline:[/green] {info.name}")
        console.print(f"[dim]{info.path}[/dim]")

    @company_brain_app.command("baselines")
    def company_brain_baselines(
        json_out: bool = typer.Option(False, "--json", help="Output JSON."),
    ) -> None:
        """List named Company Brain baselines stored under the local state directory."""
        settings = _ensure_initialized()
        baselines = list_company_brain_baselines(settings.paths.state_dir)
        payload = {"baselines": [info.model_dump(mode="json") for info in baselines]}
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        table = Table(title="Company Brain Baselines")
        table.add_column("Name", style="cyan")
        table.add_column("Company", style="white")
        table.add_column("Generated", style="white")
        table.add_column("Sources", style="white")
        table.add_column("Skills", style="white")
        table.add_column("Hash", style="magenta")
        for info in baselines:
            table.add_row(
                info.name,
                info.company,
                info.generated_at,
                str(info.source_count),
                str(info.skill_count),
                info.report_hash,
            )
        console.print(table)

    @company_brain_app.command("diff")
    def company_brain_diff(
        baseline: Path = typer.Argument(
            ...,
            help="Baseline report path, or a named baseline from `company-brain snapshot`.",
        ),
        target: Optional[Path] = typer.Argument(
            None,
            help="Markdown file or directory to compile for the current report.",
        ),
        company: Optional[str] = typer.Option(
            None,
            "--company",
            help="Company/workspace name for the current report.",
        ),
        glob: str = typer.Option("*.md", "--glob", help="Markdown glob for directory inputs."),
        recursive: bool = typer.Option(
            True,
            "--recursive/--flat",
            help="Recurse through directory inputs.",
        ),
        max_files: int = typer.Option(
            200,
            "--max-files",
            min=1,
            help="Maximum Markdown files to inspect.",
        ),
        max_entries: int = typer.Option(
            200,
            "--max-entries",
            min=1,
            help="Maximum operating-map entries to emit.",
        ),
        output_format: DiffOutputFormat = typer.Option(
            "summary",
            "--format",
            help="Output format.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Shortcut for --format json."),
        out: Optional[Path] = typer.Option(None, "--out", help="Write output to this file."),
        fail_on_drift: bool = typer.Option(
            False,
            "--fail-on-drift/--no-fail-on-drift",
            help="Exit non-zero when semantic Company Brain drift is detected.",
        ),
    ) -> None:
        """Diff a saved Company Brain report against current Markdown sources."""
        settings = _ensure_initialized()
        source = Path(target).expanduser() if target is not None else settings.paths.vault
        if not source.exists():
            console.print(f"[red]Company Brain source not found:[/red] {source}")
            raise typer.Exit(1)

        try:
            baseline_report = _load_baseline_report(baseline, settings.paths.state_dir)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        current_report = compile_company_brain(
            source,
            company=company or baseline_report.company,
            glob=glob,
            recursive=recursive,
            max_files=max_files,
            max_entries=max_entries,
        )
        diff = diff_company_brain_reports(baseline_report, current_report)
        selected_format: DiffOutputFormat = "json" if json_out else output_format
        text = _render_diff_output(diff, selected_format)
        if out is not None:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text, encoding="utf-8")
            console.print(f"[green]Wrote Company Brain diff:[/green] {out}")
        elif selected_format == "summary":
            _render_diff_summary(diff.model_dump(mode="json"))
        else:
            typer.echo(text)
        if fail_on_drift and diff.summary.changed:
            raise typer.Exit(1)


def _render_output(report, output_format: OutputFormat) -> str:
    if output_format == "json":
        return json.dumps(report.model_dump(mode="json"), indent=2, ensure_ascii=True)
    if output_format == "markdown":
        return render_company_brain_markdown(report)
    if output_format == "capability-bundle":
        bundle = build_company_brain_capability_bundle(report)
        return json.dumps(bundle.model_dump(mode="json"), indent=2, ensure_ascii=True)
    return json.dumps(report.model_dump(mode="json"), indent=2, ensure_ascii=True)


def _render_diff_output(report, output_format: DiffOutputFormat) -> str:
    if output_format == "json":
        return json.dumps(report.model_dump(mode="json"), indent=2, ensure_ascii=True)
    if output_format == "markdown":
        return render_company_brain_diff_markdown(report)
    return json.dumps(report.model_dump(mode="json"), indent=2, ensure_ascii=True)


def _render_summary(payload: dict) -> None:
    summary = payload["summary"]
    table = Table(title=f"{payload['company']} Company Brain")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="white")
    table.add_row("Sources", str(summary["source_count"]))
    table.add_row("Skill drafts", str(summary["skill_count"]))
    for kind, count in sorted(summary["entry_counts"].items()):
        table.add_row(f"{kind} entries", str(count))
    if summary["warnings"]:
        table.add_row("Warnings", ", ".join(summary["warnings"]))
    console.print(table)
    if payload["skills"]:
        console.print("\n[bold]Skill drafts[/bold]")
        for skill in payload["skills"][:10]:
            console.print(f"- {skill['skill_id']}: {skill['title']}")
    else:
        console.print(JSON(json.dumps(payload, indent=2, ensure_ascii=True)))


def _render_diff_summary(payload: dict) -> None:
    summary = payload["summary"]
    table = Table(title="Company Brain Diff")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="white")
    table.add_row("Changed", str(summary["changed"]).lower())
    table.add_row("Total changes", str(summary["total_changes"]))
    table.add_row("Entries added", str(summary["entry_added"]))
    table.add_row("Entries removed", str(summary["entry_removed"]))
    table.add_row("Entries changed", str(summary["entry_changed"]))
    table.add_row("Skills added", str(summary["skill_added"]))
    table.add_row("Skills removed", str(summary["skill_removed"]))
    table.add_row("Skills changed", str(summary["skill_changed"]))
    console.print(table)
    changes = payload["changes"]
    if changes:
        console.print("\n[bold]Changes[/bold]")
        for change in changes[:10]:
            console.print(
                f"- {change['operation']} {change['subject']} "
                f"{change['item_id']}: {change['title']}"
            )


def _resolve_datastore_path(state_dir: Path, *, db_path: Optional[Path] = None) -> Path:
    if db_path is not None:
        return Path(db_path).expanduser()
    return default_company_brain_db_path(state_dir)


def _validate_company_brain_db_path(db_path: Path, settings: Any) -> None:
    reserved = {
        "runtime": settings.paths.runtime_db_path,
        "memory": settings.paths.memory_db_path,
        "knowledge": settings.paths.knowledge_db_path,
        "work": settings.paths.work_db_path,
        "travel": settings.paths.travel_db_path,
        "antahkarana": settings.paths.antahkarana_db_path,
        "legacy": settings.paths.legacy_events_db_path,
    }
    normalized = _normalize_path(db_path)
    for label, reserved_path in reserved.items():
        if normalized == _normalize_path(reserved_path):
            raise ValueError(
                "Company Brain DB must be standalone; "
                f"{db_path} is the existing SecondBrain {label} DB."
            )


def _normalize_path(path: Path) -> Path:
    return Path(path).expanduser().resolve(strict=False)


def _initialize_datastore(store: CompanyBrainDataStore) -> str:
    for method_name in (
        "initialize",
        "init_schema",
        "ensure_schema",
        "init",
        "init_db",
        "migrate",
        "setup",
        "create_schema",
    ):
        method = getattr(store, method_name, None)
        if callable(method):
            method()
            return method_name
    raise ValueError("CompanyBrainDataStore does not expose a schema initializer.")


def _datastore_status_payload(db_path: Path) -> dict[str, Any]:
    db_path = Path(db_path).expanduser()
    payload: dict[str, Any] = {
        "db_path": str(db_path),
        "exists": db_path.exists(),
        "initialized": False,
        "schema_version": 0,
        "workspace_count": 0,
        "source_document_count": 0,
        "evidence_receipt_count": 0,
        "knowledge_atom_count": 0,
        "procedure_skill_count": 0,
        "procedure_skill_run_count": 0,
        "run_count": 0,
    }
    if not db_path.exists():
        return payload
    try:
        with sqlite3.connect(str(db_path)) as conn:
            tables = {
                str(row[0])
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            payload["initialized"] = {
                "schema_metadata",
                "workspace",
                "source_document",
                "evidence_receipt",
                "knowledge_atom",
                "procedure_skill",
                "procedure_skill_run",
                "company_brain_run",
            }.issubset(tables)
            if "schema_metadata" in tables:
                row = conn.execute(
                    "SELECT value FROM schema_metadata WHERE key = 'schema_version'"
                ).fetchone()
                if row is not None:
                    payload["schema_version"] = int(row[0] or 0)
            payload["workspace_count"] = _count_table(conn, tables, "workspace")
            payload["source_document_count"] = _count_table(conn, tables, "source_document")
            payload["evidence_receipt_count"] = _count_table(conn, tables, "evidence_receipt")
            payload["knowledge_atom_count"] = _count_table(conn, tables, "knowledge_atom")
            payload["procedure_skill_count"] = _count_table(conn, tables, "procedure_skill")
            payload["procedure_skill_run_count"] = _count_table(conn, tables, "procedure_skill_run")
            payload["run_count"] = _count_table(conn, tables, "company_brain_run")
    except sqlite3.Error:
        payload["initialized"] = False
    return payload


def _count_table(conn: sqlite3.Connection, tables: set[str], table_name: str) -> int:
    if table_name not in tables:
        return 0
    return int(conn.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()[0] or 0)


def _store_company_brain_report(
    store: CompanyBrainDataStore,
    report: CompanyBrainReport,
) -> tuple[str, Any]:
    candidates = (
        "ingest_report",
        "store_report",
        "save_report",
        "upsert_report",
        "write_report",
        "ingest",
        "store",
    )
    for method_name in candidates:
        method = getattr(store, method_name, None)
        if callable(method):
            return method_name, method(report)
    raise ValueError(
        "CompanyBrainDataStore does not expose a report storage method "
        f"(expected one of: {', '.join(candidates)})."
    )


def _jsonable(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, dict):
        return {str(key): _jsonable(child) for key, child in value.items()}
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    if isinstance(value, tuple):
        return [_jsonable(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _render_db_status(payload: dict) -> None:
    table = Table(title="Company Brain Datastore")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="white")
    table.add_row("DB path", str(payload["db_path"]))
    table.add_row("Initialized", str(payload["initialized"]).lower())
    table.add_row("Schema version", str(payload["schema_version"]))
    table.add_row("Workspaces", str(payload["workspace_count"]))
    table.add_row("Source documents", str(payload["source_document_count"]))
    table.add_row("Evidence receipts", str(payload["evidence_receipt_count"]))
    table.add_row("Knowledge atoms", str(payload["knowledge_atom_count"]))
    table.add_row("Procedure skills", str(payload["procedure_skill_count"]))
    table.add_row("Procedure skill runs", str(payload["procedure_skill_run_count"]))
    table.add_row("Runs", str(payload["run_count"]))
    console.print(table)


def _render_db_search(payload: dict) -> None:
    table = Table(title=f"Company Brain Search: {payload['query']}")
    table.add_column("Kind", style="cyan")
    table.add_column("Score", style="magenta")
    table.add_column("Title", style="white")
    table.add_column("Source", style="dim")
    for hit in payload.get("hits", []):
        atom = hit["atom"]
        evidence = hit.get("evidence_receipts") or []
        source = ""
        if evidence:
            first = evidence[0]
            source = str(first.get("source_path") or "")
            if first.get("line_start") is not None:
                source = f"{source}:{first['line_start']}"
        elif atom.get("metadata", {}).get("source_path"):
            source = str(atom["metadata"]["source_path"])
        table.add_row(
            str(atom.get("kind") or ""),
            f"{float(hit.get('score') or 0.0):.4f}",
            str(atom.get("title") or atom.get("atom_id") or ""),
            source,
        )
    console.print(table)
    if not payload.get("hits"):
        console.print("[yellow]No Company Brain hits found.[/yellow]")


def _render_db_context(payload: dict, db_path: Path) -> None:
    table = Table(title="Company Brain Context")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="white")
    table.add_row("Pack", str(payload["pack_id"]))
    table.add_row("Intent", str(payload["intent"]))
    table.add_row("DB path", str(db_path))
    table.add_row("Relevant facts", str(len(payload.get("relevant_facts", []))))
    table.add_row("Evidence", str(len(payload.get("evidence", []))))
    table.add_row("Decisions", str(len(payload.get("prior_decisions", []))))
    table.add_row("Open loops", str(len(payload.get("open_loops", []))))
    console.print(table)
    for fact in payload.get("relevant_facts", [])[:5]:
        console.print(f"- [dim]{fact['path']}[/dim] {fact['text']}")


def _render_procedure_skills(payload: dict[str, Any]) -> None:
    table = Table(title="Company Brain Procedure Skills")
    table.add_column("Skill", style="cyan")
    table.add_column("Title", style="white")
    table.add_column("Evidence", style="magenta")
    for skill in payload.get("skills", []):
        table.add_row(
            str(skill.get("skill_id") or ""),
            str(skill.get("title") or ""),
            str(len(skill.get("evidence_receipt_ids") or [])),
        )
    console.print(table)
    if not payload.get("skills"):
        console.print("[yellow]No Company Brain procedure skills found.[/yellow]")


def _render_procedure_skill(skill: dict[str, Any]) -> None:
    console.print(f"[bold]{skill.get('title') or skill.get('skill_id')}[/bold]")
    console.print(f"[dim]{skill.get('skill_id')}[/dim]")
    console.print(f"Trigger: {skill.get('trigger') or ''}")
    if skill.get("instructions"):
        console.print("\n[bold]Instructions[/bold]")
        for idx, instruction in enumerate(skill["instructions"], start=1):
            console.print(f"{idx}. {instruction}")
    if skill.get("safety_notes"):
        console.print("\n[bold]Safety[/bold]")
        for note in skill["safety_notes"]:
            console.print(f"- {note}")


def _render_procedure_skill_run(trace: dict[str, Any]) -> None:
    table = Table(title="Company Brain Skill Dry Run")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="white")
    table.add_row("Run", str(trace.get("run_id") or ""))
    table.add_row("Skill", str(trace.get("skill_id") or ""))
    table.add_row("Status", str(trace.get("status") or ""))
    table.add_row("Mode", str(trace.get("mode") or ""))
    table.add_row("Steps", str(trace.get("step_count") or 0))
    table.add_row("Approval required", str(trace.get("approval_required")).lower())
    console.print(table)
    for step in trace.get("steps") or []:
        marker = "[yellow]approval[/yellow]" if step.get("approval_required") else "planned"
        console.print(f"- {marker}: {step.get('title') or step.get('step_id')}")


def _procedure_skill_markdown(skill: dict[str, Any]) -> str:
    lines = [
        f"# {skill.get('title') or skill.get('skill_id')}",
        "",
        f"- Skill ID: `{skill.get('skill_id')}`",
        f"- Trigger: {skill.get('trigger') or ''}",
        f"- Evidence receipts: {len(skill.get('evidence_receipt_ids') or [])}",
        "",
        "## Instructions",
        "",
    ]
    for idx, instruction in enumerate(skill.get("instructions") or [], start=1):
        lines.append(f"{idx}. {instruction}")
    if skill.get("safety_notes"):
        lines.extend(["", "## Safety Notes", ""])
        for note in skill["safety_notes"]:
            lines.append(f"- {note}")
    if skill.get("source_entry_ids"):
        lines.extend(["", "## Source Entries", ""])
        for entry_id in skill["source_entry_ids"]:
            lines.append(f"- `{entry_id}`")
    return "\n".join(lines).rstrip() + "\n"


def _parse_inputs_json(value: str | None) -> dict[str, Any]:
    if value is None:
        return {}
    try:
        payload = json.loads(value)
    except json.JSONDecodeError as exc:
        raise ValueError(f"--inputs-json must be valid JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("--inputs-json must be a JSON object.")
    return {str(key): item for key, item in payload.items()}


def _company_brain_search_payload(
    result: dict[str, Any],
    db_path: Path,
    *,
    review: dict[str, Any] | None = None,
) -> dict[str, Any]:
    results = [_search_result_item(hit) for hit in result.get("hits", [])]
    return {
        "schema_version": "secondbrain.company_brain.search.v1",
        "db_path": str(db_path),
        "query": result.get("query", ""),
        "workspace_id": result.get("workspace_id"),
        "kind": result.get("kind"),
        "limit": result.get("limit"),
        "result_count": len(results),
        "results": results,
        "review": review or {},
    }


def _company_brain_query_payload(query: str, search_payload: dict[str, Any]) -> dict[str, Any]:
    results = list(search_payload.get("results", []))
    evidence = _dedupe_evidence(item for result in results for item in result.get("evidence", []))
    answer = _grounded_answer(results)
    return {
        "schema_version": "secondbrain.company_brain.query.v1",
        "db_path": search_payload["db_path"],
        "query": query,
        "answer": answer,
        "evidence": evidence,
        "results": results,
        "review": search_payload.get("review") or {},
    }


def _company_brain_context_payload(
    task: str,
    role: str | None,
    db_path: Path,
    pack: dict[str, Any],
) -> dict[str, Any]:
    facts = list(pack.get("relevant_facts", []))
    evidence = [_context_evidence_item(item) for item in pack.get("evidence", [])]
    context = "\n".join(str(item.get("text") or "") for item in facts if item.get("text"))
    review = dict(pack.get("policy_controls", {}).get("evidence_review") or {})
    return {
        "schema_version": "secondbrain.company_brain.context.v1",
        "db_path": str(db_path),
        "task": task,
        "role": role,
        "context": context,
        "items": [_context_fact_item(item) for item in facts],
        "evidence": evidence,
        "review": review,
        "context_pack": pack,
    }


def _search_result_item(hit: dict[str, Any]) -> dict[str, Any]:
    atom = dict(hit.get("atom") or {})
    evidence = [_evidence_item(item) for item in hit.get("evidence_receipts", [])]
    first = evidence[0] if evidence else {}
    return {
        "atom_id": atom.get("atom_id", ""),
        "kind": atom.get("kind", ""),
        "title": atom.get("title", ""),
        "statement": atom.get("statement") or atom.get("content") or "",
        "score": hit.get("score", 0.0),
        "matched_terms": hit.get("matched_terms", []),
        "source_path": first.get("source_path") or atom.get("metadata", {}).get("source_path", ""),
        "line_start": first.get("line_start") or atom.get("metadata", {}).get("line"),
        "evidence": evidence,
    }


def _evidence_item(receipt: dict[str, Any]) -> dict[str, Any]:
    return {
        "receipt_id": receipt.get("receipt_id", ""),
        "source_path": receipt.get("source_path", ""),
        "source_uri": receipt.get("source_uri", ""),
        "line_start": receipt.get("line_start"),
        "line_end": receipt.get("line_end"),
        "anchor": receipt.get("anchor"),
        "excerpt": receipt.get("excerpt") or receipt.get("text_span") or "",
        "chunk_hash": receipt.get("chunk_hash") or receipt.get("evidence_hash") or "",
        "confidence": receipt.get("confidence", 0.0),
    }


def _context_fact_item(item: dict[str, Any]) -> dict[str, Any]:
    path = str(item.get("path") or "")
    return {
        "path": path,
        "source_path": _source_path_from_context_path(path),
        "anchor": item.get("anchor", ""),
        "text": item.get("text", ""),
        "score": item.get("score", 0.0),
        "provenance": item.get("provenance", ""),
    }


def _context_evidence_item(item: dict[str, Any]) -> dict[str, Any]:
    path = str(item.get("path") or "")
    return {
        "path": path,
        "source_path": _source_path_from_context_path(path),
        "anchor": item.get("anchor", ""),
        "excerpt": item.get("text", ""),
        "score": item.get("score", 0.0),
        "provenance": item.get("provenance", ""),
    }


def _source_path_from_context_path(path: str) -> str:
    if ":" not in path:
        return path
    source, line = path.rsplit(":", 1)
    return source if line.isdigit() else path


def _dedupe_evidence(items: Any) -> list[dict[str, Any]]:
    seen: set[str] = set()
    result: list[dict[str, Any]] = []
    for item in items:
        key = str(item.get("receipt_id") or item.get("path") or item)
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def _grounded_answer(results: list[dict[str, Any]]) -> str:
    if not results:
        return "No Company Brain evidence was found for this query."
    statements = [
        str(item.get("statement") or item.get("title") or "").strip()
        for item in results[:3]
        if str(item.get("statement") or item.get("title") or "").strip()
    ]
    if not statements:
        return "Company Brain found matching evidence, but no statement text was available."
    return "Company Brain evidence indicates: " + " ".join(statements)


def _render_company_brain_search_payload(payload: dict[str, Any]) -> None:
    table = Table(title=f"Company Brain Search: {payload['query']}")
    table.add_column("Kind", style="cyan")
    table.add_column("Score", style="magenta")
    table.add_column("Title", style="white")
    table.add_column("Source", style="dim")
    for item in payload.get("results", []):
        source = str(item.get("source_path") or "")
        if item.get("line_start") is not None:
            source = f"{source}:{item['line_start']}"
        table.add_row(
            str(item.get("kind") or ""),
            f"{float(item.get('score') or 0.0):.4f}",
            str(item.get("title") or item.get("atom_id") or ""),
            source,
        )
    console.print(table)
    if not payload.get("results"):
        console.print("[yellow]No Company Brain hits found.[/yellow]")


def _datastore(
    state_dir: Path,
    *,
    db_path: Optional[Path] = None,
    initialize: bool = True,
) -> CompanyBrainDataStore:
    path = _resolve_datastore_path(state_dir, db_path=db_path)
    try:
        return CompanyBrainDataStore(path, initialize=initialize)
    except TypeError:
        return CompanyBrainDataStore(path)


def _load_baseline_report(baseline: Path, state_dir: Path) -> CompanyBrainReport:
    if baseline.exists():
        return _load_report(baseline)
    if len(baseline.parts) == 1:
        try:
            return load_company_brain_baseline(state_dir, name=str(baseline))
        except FileNotFoundError as exc:
            raise ValueError(str(exc)) from exc
        except ValueError as exc:
            raise ValueError(str(exc)) from exc
    raise ValueError(f"Company Brain baseline not found: {baseline}")


def _load_report(path: Path) -> CompanyBrainReport:
    try:
        return CompanyBrainReport.model_validate_json(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ValueError(f"Invalid Company Brain report: {path} ({exc})") from exc
