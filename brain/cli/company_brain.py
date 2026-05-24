"""Company Brain CLI.

Surface:

* Compile-time:   ``compile``, ``skills-write``, ``snapshot``, ``baselines``, ``diff``
* Substrate:      ``init``, ``workspaces {list,remove}``, ``ingest {run,from-dir}``,
                  ``answer``, ``context-build run``, ``skills validate``

Storage is per-workspace under ``<state_dir>/company_brain/<workspace_id>/``
— see :func:`brain.company_brain.workspace.workspace_storage_dir`. The legacy
standalone datastore has been removed; every read/write now flows through
:class:`brain.company_brain.adapters.CompanyBrainAdapter`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal, Optional

import typer
from rich.json import JSON
from rich.table import Table

from brain.cli._factory import _ensure_initialized, console
from brain.company_brain import (
    CompanyBrainReport,
    build_company_brain_capability_bundle,
    compile_company_brain,
    diff_company_brain_reports,
    list_company_brain_baselines,
    load_company_brain_baseline,
    render_company_brain_diff_markdown,
    render_company_brain_markdown,
    save_company_brain_baseline,
    write_company_brain_skill_files,
)

OutputFormat = Literal["summary", "json", "markdown", "capability-bundle"]
DiffOutputFormat = Literal["summary", "json", "markdown"]


def register(company_brain_app: typer.Typer) -> None:
    skills_app = typer.Typer(help="Company Brain skill operations.")
    company_brain_app.add_typer(skills_app, name="skills")

    # ── compile ─────────────────────────────────────────────────────────

    @company_brain_app.command("compile")
    def company_brain_compile(
        target: Optional[Path] = typer.Argument(
            None,
            help="Markdown file or directory to compile. Defaults to the configured vault.",
        ),
        company: Optional[str] = typer.Option(
            None, "--company", help="Company/workspace name for the compiled report."
        ),
        glob: str = typer.Option("*.md", "--glob", help="Markdown glob for directory inputs."),
        recursive: bool = typer.Option(
            True, "--recursive/--flat", help="Recurse through directory inputs."
        ),
        max_files: int = typer.Option(
            200, "--max-files", min=1, help="Maximum Markdown files to inspect."
        ),
        max_entries: int = typer.Option(
            200, "--max-entries", min=1, help="Maximum operating-map entries to emit."
        ),
        output_format: OutputFormat = typer.Option("summary", "--format", help="Output format."),
        json_out: bool = typer.Option(False, "--json", help="Shortcut for --format json."),
        out: Optional[Path] = typer.Option(None, "--out", help="Write output to this file."),
        mirror_to_workspace: Optional[str] = typer.Option(
            None,
            "--mirror-to-workspace",
            help=(
                "Also mirror the compiled report into the named Company Brain "
                "workspace's substrate (MemoryStore + DecisionCatalog). Idempotent."
            ),
        ),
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

        mirror_payload: dict[str, Any] | None = None
        if mirror_to_workspace:
            from brain.company_brain.adapters import CompanyBrainAdapter
            from brain.company_brain.compile_bridge import mirror_report_to_workspace

            try:
                adapter = CompanyBrainAdapter.for_workspace(
                    mirror_to_workspace, state_dir=settings.paths.state_dir
                )
                result = mirror_report_to_workspace(report, adapter)
                mirror_payload = result.to_dict()
                console.print(
                    f"[green]Mirrored {result.entries_ingested} entries[/green] "
                    f"to workspace {result.workspace_id} "
                    f"(decisions={result.decisions_recorded}, dedup_hits={result.dedup_hits})"
                )
            except (KeyError, RuntimeError) as exc:
                console.print(f"[red]Mirror failed:[/red] {exc}")
                raise typer.Exit(1)

        selected_format: OutputFormat = "json" if json_out else output_format
        text = _render_output(report, selected_format)
        if out is not None:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text, encoding="utf-8")
            console.print(f"[green]Wrote Company Brain {selected_format}:[/green] {out}")
            if mirror_payload and json_out:
                typer.echo(json.dumps({"mirror": mirror_payload}, indent=2, ensure_ascii=True))
            return
        if selected_format == "summary":
            _render_summary(report.model_dump(mode="json"))
            if mirror_payload:
                typer.echo(json.dumps({"mirror": mirror_payload}, indent=2, ensure_ascii=True))
            return
        if selected_format in {"json", "capability-bundle"}:
            typer.echo(text)
        else:
            console.print(text.rstrip())

    # ── skills-write ─────────────────────────────────────────────────────

    @company_brain_app.command("skills-write")
    def company_brain_skills_write(
        target: Optional[Path] = typer.Argument(
            None, help="Markdown file or directory to compile."
        ),
        output_dir: Path = typer.Option(
            Path("skills/company-brain"),
            "--out",
            help="Directory where generated SKILL.md folders should be written.",
        ),
        company: Optional[str] = typer.Option(None, "--company"),
        glob: str = typer.Option("*.md", "--glob"),
        recursive: bool = typer.Option(True, "--recursive/--flat"),
        force: bool = typer.Option(False, "--force", help="Overwrite existing skills."),
        json_out: bool = typer.Option(False, "--json"),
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

    # ── snapshot ─────────────────────────────────────────────────────────

    @company_brain_app.command("snapshot")
    def company_brain_snapshot(
        target: Optional[Path] = typer.Argument(None, help="Markdown file or directory."),
        name: str = typer.Option("active", "--name", help="Named baseline."),
        company: Optional[str] = typer.Option(None, "--company"),
        glob: str = typer.Option("*.md", "--glob"),
        recursive: bool = typer.Option(True, "--recursive/--flat"),
        max_files: int = typer.Option(200, "--max-files", min=1),
        max_entries: int = typer.Option(200, "--max-entries", min=1),
        json_out: bool = typer.Option(False, "--json"),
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

    # ── baselines ────────────────────────────────────────────────────────

    @company_brain_app.command("baselines")
    def company_brain_baselines(
        json_out: bool = typer.Option(False, "--json"),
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
        table.add_column("Company")
        table.add_column("Generated")
        table.add_column("Sources")
        table.add_column("Skills")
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

    # ── diff ─────────────────────────────────────────────────────────────

    @company_brain_app.command("diff")
    def company_brain_diff(
        baseline: Path = typer.Argument(
            ..., help="Baseline report path, or a named baseline from `snapshot`."
        ),
        target: Optional[Path] = typer.Argument(None),
        company: Optional[str] = typer.Option(None, "--company"),
        glob: str = typer.Option("*.md", "--glob"),
        recursive: bool = typer.Option(True, "--recursive/--flat"),
        max_files: int = typer.Option(200, "--max-files", min=1),
        max_entries: int = typer.Option(200, "--max-entries", min=1),
        output_format: DiffOutputFormat = typer.Option("summary", "--format"),
        json_out: bool = typer.Option(False, "--json"),
        out: Optional[Path] = typer.Option(None, "--out"),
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

    _register_substrate_commands(company_brain_app, skills_app)


# ── substrate commands ───────────────────────────────────────────────────


def _register_substrate_commands(company_brain_app: typer.Typer, skills_app: typer.Typer) -> None:
    """Register the workspace-scoped substrate commands.

    Every command routes through
    :class:`brain.company_brain.adapters.CompanyBrainAdapter`, which owns a
    per-workspace ``MemoryStore`` + ``DecisionCatalog`` rooted at
    ``<state_dir>/company_brain/<workspace_id>/``.
    """
    workspaces_app = typer.Typer(help="Manage Company Brain workspaces.")
    ingest_app = typer.Typer(help="Workspace ingestion via the per-workspace memory store.")
    context_build_app = typer.Typer(help="Workspace-scoped context packs.")
    company_brain_app.add_typer(workspaces_app, name="workspaces")
    company_brain_app.add_typer(ingest_app, name="ingest")
    company_brain_app.add_typer(context_build_app, name="context-build")

    # ── init ────────────────────────────────────────────────────────────

    @company_brain_app.command("init")
    def company_brain_init(
        workspace_id: str = typer.Argument(..., help="Workspace id (kebab-case)."),
        name: str = typer.Option(..., "--name", help="Human-readable name."),
        root_path: Path = typer.Option(..., "--root", help="Source root directory."),
        connectors: Optional[str] = typer.Option(
            None, "--connectors", help="Comma-separated connector list."
        ),
        sensitivity_floor: int = typer.Option(
            1,
            "--sensitivity-floor",
            min=0,
            max=3,
            help="0=public, 1=internal, 2=confidential, 3=restricted.",
        ),
        owner: Optional[str] = typer.Option(None, "--owner"),
        description: Optional[str] = typer.Option(None, "--description"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Register a workspace and materialise its dedicated SQLite stores."""
        from brain.company_brain.policies import SensitivityLevel
        from brain.company_brain.workspace import (
            CompanyBrainWorkspaceConfig,
            CompanyBrainWorkspaceRegistry,
            ensure_workspace_storage,
        )

        settings = _ensure_initialized()
        registry = CompanyBrainWorkspaceRegistry(settings.paths.state_dir)
        connector_list: list[str] = []
        if connectors:
            connector_list = [c.strip() for c in connectors.split(",") if c.strip()]
        try:
            workspace = CompanyBrainWorkspaceConfig(
                workspace_id=workspace_id,
                name=name,
                root_path=str(Path(root_path).expanduser().resolve()),
                connectors=tuple(connector_list),
                sensitivity_floor=SensitivityLevel(int(sensitivity_floor)),
                owner=owner,
                description=description,
            )
        except (ValueError, TypeError) as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        saved = registry.upsert(workspace)
        storage_root = ensure_workspace_storage(settings.paths.state_dir, workspace_id)
        payload = saved.to_dict()
        payload["registry_path"] = str(registry.path)
        payload["storage_root"] = str(storage_root)
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        console.print(
            f"[green]Registered workspace[/green] {saved.workspace_id} → {saved.root_path}"
        )
        console.print(f"[dim]storage:[/dim] {storage_root}")

    # ── workspaces ──────────────────────────────────────────────────────

    @workspaces_app.command("list")
    def workspaces_list(json_out: bool = typer.Option(False, "--json")) -> None:
        """List registered Company Brain workspaces."""
        from brain.company_brain.workspace import (
            CompanyBrainWorkspaceRegistry,
            workspace_storage_dir,
        )

        settings = _ensure_initialized()
        registry = CompanyBrainWorkspaceRegistry(settings.paths.state_dir)
        workspaces = []
        for ws in registry.list():
            payload = ws.to_dict()
            payload["storage_root"] = str(
                workspace_storage_dir(settings.paths.state_dir, ws.workspace_id)
            )
            workspaces.append(payload)
        if json_out:
            typer.echo(json.dumps({"workspaces": workspaces}, indent=2, ensure_ascii=True))
            return
        if not workspaces:
            console.print(
                "[yellow]No workspaces registered yet. Try `sb company-brain init`.[/yellow]"
            )
            return
        table = Table(title="Company Brain Workspaces")
        table.add_column("Workspace", style="cyan")
        table.add_column("Name")
        table.add_column("Root")
        table.add_column("Connectors")
        table.add_column("Storage")
        for ws in workspaces:
            table.add_row(
                ws["workspace_id"],
                ws["name"],
                ws["root_path"],
                ", ".join(ws.get("connectors") or []) or "-",
                ws["storage_root"],
            )
        console.print(table)

    @workspaces_app.command("remove")
    def workspaces_remove(
        workspace_id: str = typer.Argument(...),
        delete_storage: bool = typer.Option(
            False,
            "--delete-storage",
            help="Also remove the workspace's storage directory on disk.",
        ),
    ) -> None:
        """Remove a workspace from the registry (storage stays unless --delete-storage)."""
        import shutil

        from brain.company_brain.workspace import (
            CompanyBrainWorkspaceRegistry,
            workspace_storage_dir,
        )

        settings = _ensure_initialized()
        registry = CompanyBrainWorkspaceRegistry(settings.paths.state_dir)
        removed = registry.remove(workspace_id)
        if not removed:
            console.print(f"[yellow]No workspace named {workspace_id!r}.[/yellow]")
            raise typer.Exit(1)
        if delete_storage:
            storage = workspace_storage_dir(settings.paths.state_dir, workspace_id)
            if storage.exists():
                shutil.rmtree(storage)
                console.print(f"[red]Deleted storage:[/red] {storage}")
        console.print(f"[green]Removed workspace[/green] {workspace_id}")

    # ── ingest ──────────────────────────────────────────────────────────

    @ingest_app.command("run")
    def ingest_run(
        workspace_id: str = typer.Argument(...),
        source_ref: str = typer.Argument(..., help="Stable source reference."),
        source_kind: str = typer.Option("doc", "--kind"),
        content_path: Optional[Path] = typer.Option(None, "--from-file"),
        content_inline: Optional[str] = typer.Option(None, "--content"),
        anchor: str = typer.Option("", "--anchor"),
        no_memory: bool = typer.Option(False, "--no-memory"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Ingest one source unit into the workspace's memory + evidence stores."""
        from brain.company_brain.adapters import CompanyBrainAdapter

        settings = _ensure_initialized()
        if content_path is not None:
            content = Path(content_path).expanduser().read_text(encoding="utf-8")
        elif content_inline is not None:
            content = content_inline
        else:
            console.print("[red]Provide --from-file or --content.[/red]")
            raise typer.Exit(1)
        try:
            adapter = CompanyBrainAdapter.for_workspace(
                workspace_id, state_dir=settings.paths.state_dir
            )
            result = adapter.ingest_source(
                source_ref=source_ref,
                source_kind=source_kind,
                content=content,
                anchor=anchor,
                promote_to_memory=not no_memory,
            )
        except KeyError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        except RuntimeError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = {
            "workspace_id": result.workspace_id,
            "source_ref": result.source_ref,
            "evidence_ids": list(result.evidence_ids),
            "memory_id": result.memory_id,
            "authority": result.authority.name.lower(),
            "sensitivity": result.sensitivity.name.lower(),
            "safe": result.safe,
            "dedup_hit": result.dedup_hit,
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        marker = "[yellow](dedup hit)[/yellow]" if result.dedup_hit else "[green](new)[/green]"
        console.print(
            f"Ingested {result.source_ref} {marker} authority={payload['authority']} "
            f"sensitivity={payload['sensitivity']} memory_id={result.memory_id}"
        )

    @ingest_app.command("from-dir")
    def ingest_from_dir(
        workspace_id: str = typer.Argument(...),
        root: Path = typer.Argument(..., help="Directory to ingest recursively."),
        glob: str = typer.Option("**/*.md", "--glob"),
        source_kind_default: str = typer.Option("doc", "--kind"),
        max_files: int = typer.Option(500, "--max-files", min=1, max=10000),
        chunk_size: int = typer.Option(1100, "--chunk-size", min=200, max=8000),
        chunk_overlap: int = typer.Option(180, "--chunk-overlap", min=0, max=1000),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Recursively ingest a directory through brain/ingest/parser + chunker."""
        from brain.company_brain.adapters import CompanyBrainAdapter
        from brain.ingest.chunker import chunk_document
        from brain.ingest.parser import parse_file

        settings = _ensure_initialized()
        root_path = Path(root).expanduser().resolve()
        if not root_path.exists() or not root_path.is_dir():
            console.print(f"[red]Directory not found:[/red] {root_path}")
            raise typer.Exit(1)
        try:
            adapter = CompanyBrainAdapter.for_workspace(
                workspace_id, state_dir=settings.paths.state_dir
            )
        except KeyError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        except RuntimeError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

        files = [p for p in root_path.glob(glob) if p.is_file()][:max_files]
        files_ingested = 0
        chunks_ingested = 0
        dedup_hits = 0
        failures: list[dict[str, str]] = []

        for path in files:
            try:
                doc = parse_file(path)
            except Exception as exc:
                failures.append({"path": str(path), "stage": "parse", "error": str(exc)})
                continue
            try:
                chunks = chunk_document(doc, max_chunk_size=chunk_size, overlap=chunk_overlap)
            except Exception as exc:
                failures.append({"path": str(path), "stage": "chunk", "error": str(exc)})
                continue

            kind = _kind_for_doc_type(doc.doc_type, fallback=source_kind_default)
            for chunk in chunks:
                if not chunk.content.strip():
                    continue
                source_ref = f"{path.relative_to(root_path)}#{chunk.chunk_index}"
                try:
                    result = adapter.ingest_source(
                        source_ref=source_ref,
                        source_kind=kind,
                        content=chunk.content,
                        anchor=chunk.heading or f"{path.name}#{chunk.chunk_index}",
                        entities=list(
                            getattr(chunk, "extra_metadata", {}).get("entities", []) or []
                        ),
                        extra_metadata={
                            "doc_type": doc.doc_type,
                            "doc_title": chunk.doc_title or doc.title,
                            "chunk_index": chunk.chunk_index,
                            "heading": chunk.heading,
                        },
                    )
                except Exception as exc:
                    failures.append({"path": str(path), "stage": "ingest", "error": str(exc)})
                    continue
                chunks_ingested += 1
                if result.dedup_hit:
                    dedup_hits += 1
            files_ingested += 1

        payload = {
            "workspace_id": workspace_id,
            "root": str(root_path),
            "files_ingested": files_ingested,
            "chunks_ingested": chunks_ingested,
            "dedup_hits": dedup_hits,
            "failures": failures,
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        console.print(
            f"[green]Ingested[/green] {files_ingested} files / "
            f"{chunks_ingested} chunks ({dedup_hits} dedup hits, "
            f"{len(failures)} failures) into [cyan]{workspace_id}[/cyan]"
        )
        if failures:
            console.print("[yellow]First failure:[/yellow] " + json.dumps(failures[0]))

    # ── answer ──────────────────────────────────────────────────────────

    @company_brain_app.command("answer")
    def company_brain_answer(
        workspace_id: str = typer.Argument(...),
        question: str = typer.Argument(...),
        top_k: int = typer.Option(8, "--top-k", min=1, max=50),
        min_authority: Optional[int] = typer.Option(
            None,
            "--min-authority",
            min=1,
            max=8,
            help="Minimum SourceAuthority floor (1=scratch, 8=policy).",
        ),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Workspace-scoped retrieval-grounded answer."""
        from brain.company_brain.adapters import CompanyBrainAdapter
        from brain.company_brain.policies import SourceAuthority

        settings = _ensure_initialized()
        try:
            adapter = CompanyBrainAdapter.for_workspace(
                workspace_id, state_dir=settings.paths.state_dir
            )
            floor = SourceAuthority(int(min_authority)) if min_authority else None
            hits = adapter.search(question, top_k=top_k, min_authority=floor)
        except KeyError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        except RuntimeError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = {
            "workspace_id": workspace_id,
            "question": question,
            "hits": [
                {
                    "memory_id": hit.memory_id,
                    "content": hit.content,
                    "authority": hit.authority.name.lower(),
                    "weighted_score": hit.weighted_score,
                    "raw_score": hit.raw_score,
                    "reason": hit.reason,
                }
                for hit in hits
            ],
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        if not hits:
            console.print("[yellow]No evidence found in this workspace.[/yellow]")
            return
        console.print(f"[bold]Top hits for[/bold] {question}\n")
        for hit in hits:
            console.print(
                f"[cyan]{hit.authority.name.lower()}[/cyan] "
                f"score={hit.weighted_score:.3f}: {hit.content[:200]}"
            )

    # ── context build ──────────────────────────────────────────────────

    @context_build_app.command("run")
    def context_build_run(
        workspace_id: str = typer.Argument(...),
        task: str = typer.Option(..., "--task", help="Task / intent driving the pack."),
        top_k: int = typer.Option(12, "--top-k", min=1, max=50),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Build a ContextPackV2 scoped to the workspace."""
        from brain.company_brain.adapters import CompanyBrainAdapter

        settings = _ensure_initialized()
        try:
            adapter = CompanyBrainAdapter.for_workspace(
                workspace_id, state_dir=settings.paths.state_dir
            )
            pack = adapter.build_context_pack(task, top_k=top_k)
        except KeyError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        except RuntimeError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        payload = pack.model_dump(mode="json") if hasattr(pack, "model_dump") else pack
        if json_out:
            typer.echo(json.dumps({"workspace_id": workspace_id, "pack": payload}, indent=2))
            return
        console.print(JSON.from_data(payload))

    # ── skills validate ───────────────────────────────────────────────

    @skills_app.command("validate")
    def skills_validate(
        agent_yaml: Path = typer.Argument(..., help="Kernel AgentDefinition YAML."),
        strict: bool = typer.Option(True, "--strict/--lenient"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Validate a kernel AgentDefinition YAML used as a Company Brain skill."""
        from brain.kernel.yaml_loader import load_agent_from_yaml

        path = Path(agent_yaml).expanduser().resolve()
        if not path.exists():
            console.print(f"[red]File not found:[/red] {path}")
            raise typer.Exit(1)
        try:
            agent_def = load_agent_from_yaml(path, strict=strict)
        except Exception as exc:
            console.print(f"[red]Invalid agent YAML:[/red] {exc}")
            raise typer.Exit(1)
        payload = {
            "agent_yaml": str(path),
            "name": agent_def.name,
            "tools": [tool.name for tool in agent_def.tools],
            "handoffs": [getattr(h, "agent_name", str(h)) for h in agent_def.handoffs],
            "valid": True,
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2, ensure_ascii=True))
            return
        console.print(
            f"[green]Valid agent:[/green] {agent_def.name} ({len(agent_def.tools)} tools)"
        )


# ── helpers ──────────────────────────────────────────────────────────────


def _kind_for_doc_type(doc_type: str, *, fallback: str = "doc") -> str:
    """Translate a :class:`ParsedDocument.doc_type` into a SourceAuthority kind."""
    mapping = {
        "markdown": "doc",
        "html": "doc",
        "pdf": "doc",
        "docx": "doc",
        "pptx": "doc",
        "xlsx": "doc",
        "csv": "doc",
        "epub": "doc",
        "text": "scratch",
    }
    return mapping.get((doc_type or "").lower(), fallback)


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
