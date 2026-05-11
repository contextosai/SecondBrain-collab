"""Agent profile commands."""

import json
from pathlib import Path
from typing import Optional

import typer
from rich.json import JSON
from rich.table import Table

from brain.agent import ADKAgentBuilder, adk_builder_runtime_available
from brain.agent.instructions import load_layered_instructions
from brain.cli._factory import (
    _ensure_initialized,
    console,
    get_event_log,
    get_registry_snapshot_store,
)
from brain.config import get_settings
from brain.registry.agents_skills import (
    build_agents_skills_snapshot,
    persist_agents_skills_snapshot,
)


def _load_agent_manifest_payload(file: Path) -> dict:
    text = file.read_text(encoding="utf-8")
    suffix = file.suffix.lower()
    if suffix == ".json":
        payload = json.loads(text)
    elif suffix in {".yaml", ".yml"}:
        import yaml

        payload = yaml.safe_load(text) or {}
    else:
        raise ValueError("Manifest file must use .json, .yaml, or .yml")
    if not isinstance(payload, dict):
        raise ValueError("Manifest file must contain a mapping/object")
    return payload


def _print_agent_validation_error(exc, *, output_json: bool = False) -> None:  # noqa: ANN001
    if output_json:
        console.print(json.dumps({"validation": exc.to_dict()}, indent=2))
        return
    console.print("[red]Agent validation failed:[/red]")
    for issue in exc.errors:
        console.print(f"  [red]{issue.field}[/red] ({issue.code}): {issue.message}")


def register(agents_app: typer.Typer) -> None:
    @agents_app.command("instructions")
    def agents_instructions(
        cwd: Optional[Path] = typer.Option(None, "--cwd", help="Workspace path to inspect"),
        full: bool = typer.Option(False, "--full", help="Include full instruction text"),
        output_json: bool = typer.Option(
            False, "--json", help="Emit machine-readable JSON output."
        ),
    ) -> None:
        """Show the effective layered AGENTS instructions for a workspace."""
        layered = load_layered_instructions(cwd=cwd)
        payload = {
            "cwd": str(layered.cwd),
            "repo_root": str(layered.repo_root) if layered.repo_root is not None else None,
            "fingerprint": layered.fingerprint,
            "layers": [
                {
                    "path": str(layer.path),
                    "kind": layer.kind,
                    "content_hash": layer.content_hash,
                    "content": layer.content if full else None,
                }
                for layer in layered.layers
            ],
        }
        if output_json:
            typer.echo(json.dumps(payload, indent=2))
            return
        if not layered.layers:
            console.print("[dim]No AGENTS instruction layers found.[/dim]")
            return
        table = Table(title="AGENTS Instruction Layers")
        table.add_column("Kind", style="cyan")
        table.add_column("Hash", style="magenta")
        table.add_column("Path", style="white")
        for layer in layered.layers:
            table.add_row(layer.kind, layer.content_hash, str(layer.path))
        console.print(table)
        console.print(f"[dim]Fingerprint:[/dim] {layered.fingerprint}")
        if full:
            console.print(layered.to_prompt_section())

    @agents_app.command("registry-snapshot")
    def agents_registry_snapshot(
        cwd: Optional[Path] = typer.Option(None, "--cwd", help="Workspace path to inspect"),
        snapshot: str = typer.Option("active", "--snapshot", help="Snapshot name when persisting"),
        persist: bool = typer.Option(
            False, "--persist/--no-persist", help="Persist to registry_snapshots"
        ),
        include_archived: bool = typer.Option(False, "--include-archived"),
        output_json: bool = typer.Option(
            False, "--json", help="Emit machine-readable JSON output."
        ),
    ) -> None:
        """Build a combined AGENTS / skills / agents registry snapshot."""
        settings = _ensure_initialized()
        combined = build_agents_skills_snapshot(
            settings,
            cwd=cwd,
            include_archived_agents=include_archived,
        )
        payload = combined.model_dump(mode="json")
        if persist:
            persist_agents_skills_snapshot(
                settings,
                combined,
                snapshot_name=snapshot,
                source="sb.agents.registry-snapshot",
                description="Combined AGENTS / skills / agents registry snapshot",
            )
            get_event_log().log_event(
                event_type="registry.agents_skills.snapshot_built",
                actor="user",
                inputs={"snapshot": snapshot, "persist": True},
                outputs={
                    "instruction_layers": len(combined.instruction_layers),
                    "skills": len(combined.skills),
                    "agents": len(combined.agents),
                },
                status="completed",
            )
            persisted = get_registry_snapshot_store().get(
                scope=combined.scope, snapshot_name=snapshot
            )
            if persisted is not None:
                payload["persisted_snapshot"] = {
                    "scope": persisted.scope,
                    "snapshot_name": persisted.snapshot_name,
                    "source": persisted.source,
                    "updated_at": persisted.updated_at,
                }
        if output_json:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(JSON(json.dumps(payload, indent=2)))

    @agents_app.command("list")
    def agents_list():
        """List available agent profiles."""
        settings = get_settings()
        default_profile = settings.agents.default_profile
        profiles = settings.agents.profiles

        if not profiles:
            console.print("[yellow]No agent profiles configured.[/yellow]")
            raise typer.Exit(0)

        table = Table(title="Agent Profiles")
        table.add_column("Name", style="cyan")
        table.add_column("Defaults", style="green")
        table.add_column("Tool Sets", style="magenta")
        table.add_column("Description", style="white")

        for name, profile in sorted(profiles.items()):
            defaults = (
                f"think={profile.think_level}, web={profile.web_mode}, top_k={profile.top_k}, "
                f"steps={profile.max_steps}, timeout={profile.timeout_s}s, lane={profile.lane}"
            )
            label = f"{name} (default)" if name == default_profile else name
            table.add_row(label, defaults, ",".join(profile.tool_sets), profile.description)

        console.print(table)

    @agents_app.command("build")
    def agents_build(
        auto: bool = typer.Option(
            False, "--auto", help="Use LLM to auto-generate the agent from a description."
        ),
        description: Optional[str] = typer.Option(
            None, "--description", "-d", help="One-line description (required with --auto)."
        ),
        name: Optional[str] = typer.Option(
            None, "--name", "-n", help="Optional PascalCase name hint (used with --auto)."
        ),
        demo: bool = typer.Option(
            False, "--demo", help="Run a demo via the A2A bus after building."
        ),
        dry_run: bool = typer.Option(
            False, "--dry-run", help="Show the planned manifest without writing files."
        ),
        force: bool = typer.Option(False, "--force", help="Overwrite existing agent files."),
        output_json: bool = typer.Option(
            False, "--json", help="Emit machine-readable JSON output."
        ),
    ) -> None:
        """Build a new SecondBrain agent (interactive wizard or LLM auto-mode)."""

        from brain.agent_builder.agent import AgentBuilderAgent
        from brain.agent_builder.auto_builder import AutoAgentBuilder, AutoBuildError
        from brain.agent_builder.validation import AgentValidationError, validate_agent_registration

        settings = _ensure_initialized()
        event_log = get_event_log()

        if not auto:
            # Launch interactive wizard (unchanged behaviour)
            builder = AgentBuilderAgent.from_settings(
                settings, console=console, event_log=event_log
            )
            try:
                builder.build(force=force)
            except AgentValidationError as exc:
                _print_agent_validation_error(exc, output_json=output_json)
                raise typer.Exit(1)
            return

        # --auto path
        if not description:
            console.print("[red]--description is required when using --auto.[/red]")
            raise typer.Exit(1)

        auto_builder = AutoAgentBuilder()

        try:
            auto_result = auto_builder.expand(description, name=name)
        except AutoBuildError as exc:
            console.print(f"[red]AutoBuild failed:[/red] {exc}")
            console.print(f"[dim]LLM output (first 2000 chars):[/dim]\n{exc.raw_output[:2000]}")
            raise typer.Exit(1)

        manifest = auto_result.manifest
        validation = validate_agent_registration(
            manifest,
            auto_result.prompt_pack,
            prompt_contents=auto_result.prompt_contents,
        )
        if not validation.ok:
            exc = AgentValidationError(validation)
            _print_agent_validation_error(exc, output_json=output_json)
            raise typer.Exit(1)

        if dry_run:
            if output_json:
                import json as _json

                console.print(
                    _json.dumps(
                        {
                            "dry_run": True,
                            "manifest": manifest.model_dump(mode="json"),
                            "validation": validation.to_dict(),
                        },
                        indent=2,
                    )
                )
                return
            console.print(f"[bold cyan]Auto-build plan:[/bold cyan] {manifest.name}")
            console.print(f"[dim]Description:[/dim] {manifest.description}")
            console.print(f"[dim]Intents:[/dim] {', '.join(manifest.capabilities.intents)}")
            console.print(f"[dim]Tags:[/dim] {', '.join(manifest.capabilities.tags)}")
            console.print("[dim](dry-run: no files written)[/dim]")
            return

        # Build (scaffold + register)
        try:
            builder = AgentBuilderAgent.from_settings(
                settings, console=console, event_log=event_log
            )
            built_manifest = builder.build_from_auto(auto_result, force=force)
        except AgentValidationError as exc:
            _print_agent_validation_error(exc, output_json=output_json)
            raise typer.Exit(1)
        except Exception as exc:
            console.print(f"[red]Build failed:[/red] {exc}")
            raise typer.Exit(1)

        # Optional demo
        demo_result = None
        if demo:
            from brain.agent_builder.demo_runner import AgentDemoRunner

            runner = AgentDemoRunner(
                db_path=settings.paths.db_path,
                event_log=event_log,
            )
            demo_result = runner.run_demo(
                built_manifest, prompt_contents=auto_result.prompt_contents
            )
            if not output_json:
                console.print(f"\n[bold cyan]Demo:[/bold cyan] {demo_result.agent_name}")
                if demo_result.message_id:
                    console.print(f"[dim]Message ID:[/dim] {demo_result.message_id}")
                if demo_result.error:
                    console.print(f"[yellow]Demo error:[/yellow] {demo_result.error}")
                if demo_result.demo_response:
                    console.print(
                        f"\n[bold]Simulated response:[/bold]\n{demo_result.demo_response}"
                    )

        if output_json:
            import json as _json

            payload: dict = {"manifest": built_manifest.model_dump(mode="json")}
            if demo_result is not None:
                payload["demo"] = {
                    "agent_name": demo_result.agent_name,
                    "sample_payload": demo_result.sample_payload,
                    "message_id": demo_result.message_id,
                    "demo_response": demo_result.demo_response,
                    "error": demo_result.error,
                }
            console.print(_json.dumps(payload, indent=2))

    @agents_app.command("build-adk")
    def agents_build_adk(
        objective: str = typer.Argument(
            ..., help="Objective for the generated multi-agent builder team."
        ),
        name: Optional[str] = typer.Option(
            None, "--name", "-n", help="Optional name/slug override."
        ),
        model: str = typer.Option("gemini-2.5-flash", "--model", help="Default ADK model."),
        output_dir: Optional[Path] = typer.Option(
            None,
            "--output-dir",
            help="Directory where the builder bundle will be created.",
        ),
        force: bool = typer.Option(False, "--force", help="Overwrite existing generated files."),
        dry_run: bool = typer.Option(
            False, "--dry-run", help="Show planned outputs without writing files."
        ),
        check_runtime: bool = typer.Option(
            False,
            "--check-runtime",
            help="Validate ADK runtime imports before generating the scaffold.",
        ),
        output_json: bool = typer.Option(
            False, "--json", help="Emit machine-readable JSON output."
        ),
    ) -> None:
        """Generate an ADK-native multi-agent builder blueprint and scaffold."""
        settings = _ensure_initialized()
        resolved_output_dir = output_dir or (
            settings.paths.vault / "05_playbooks" / "agent_builders"
        )
        builder = ADKAgentBuilder(event_log=get_event_log())
        blueprint = builder.design(objective, name=name, model=model)

        runtime_status: dict[str, object] | None = None
        if check_runtime:
            ok, reason = adk_builder_runtime_available(require_api_key=False)
            runtime_status = {"ok": ok, "reason": reason}
            if not ok:
                console.print(f"[yellow]ADK runtime check:[/yellow] {reason}")

        planned_files = builder.planned_paths(blueprint, output_dir=resolved_output_dir)
        payload: dict[str, object] = {
            "blueprint": blueprint.to_dict(),
            "output_dir": str(resolved_output_dir),
            "planned_files": planned_files,
            "dry_run": dry_run,
        }
        if runtime_status is not None:
            payload["runtime"] = runtime_status

        if dry_run:
            if output_json:
                console.print(JSON(json.dumps(payload, indent=2)))
                return
            console.print(f"[bold cyan]ADK Builder Plan:[/bold cyan] {blueprint.name}")
            console.print(f"[dim]Output dir:[/dim] {resolved_output_dir / blueprint.slug}")
            for file_path in planned_files:
                console.print(f"  - {file_path}")
            if runtime_status is not None:
                state = "ok" if runtime_status.get("ok") else "failed"
                console.print(f"[dim]Runtime check:[/dim] {state}")
            return

        result = builder.scaffold(blueprint, output_dir=resolved_output_dir, force=force)
        payload["result"] = result.to_dict()

        if output_json:
            console.print(JSON(json.dumps(payload, indent=2)))
            return

        console.print(f"[bold cyan]ADK Builder Bundle:[/bold cyan] {blueprint.name}")
        console.print(f"[green]Bundle path:[/green] {result.bundle_dir}")
        console.print(f"[green]Blueprint:[/green] {result.blueprint_path}")
        console.print(f"[dim]Written files:[/dim] {len(result.written_files)}")
        if result.skipped_files:
            console.print(f"[dim]Skipped existing:[/dim] {len(result.skipped_files)}")

    # ------------------------------------------------------------------
    # Agent Registry CLI commands (sb agents registry-*)
    # ------------------------------------------------------------------

    @agents_app.command("registry-list")
    def agents_registry_list(
        tag: Optional[str] = typer.Option(None, "--tag", help="Filter by tag."),
        intent: Optional[str] = typer.Option(None, "--intent", help="Filter by intent."),
        domain: Optional[str] = typer.Option(None, "--domain", help="Filter by domain."),
        pattern: Optional[str] = typer.Option(None, "--pattern", help="Filter by agent pattern."),
        modality: Optional[str] = typer.Option(None, "--modality", help="Filter by modality."),
        safety_profile: Optional[str] = typer.Option(
            None, "--safety-profile", help="Filter by safety profile."
        ),
        all_status: bool = typer.Option(False, "--all", help="Include non-active agents."),
        output_json: bool = typer.Option(False, "--json", help="JSON output."),
    ) -> None:
        """List agents in the AgentBuilder registry."""
        from brain.agent_builder.registry import AgentRegistry

        settings = _ensure_initialized()
        registry = AgentRegistry.from_settings(settings)
        status = None if all_status else "active"
        agents = registry.list_agents(
            tags=[tag] if tag else None,
            intents=[intent] if intent else None,
            domains=[domain] if domain else None,
            patterns=[pattern] if pattern else None,
            modalities=[modality] if modality else None,
            safety_profiles=[safety_profile] if safety_profile else None,
            status=status,
        )

        if output_json:
            typer.echo(json.dumps([a.model_dump(mode="json") for a in agents], indent=2))
            return

        if not agents:
            console.print("[dim]No agents registered.[/dim]")
            return

        table = Table(title=f"Agent Registry ({len(agents)})", show_lines=True)
        table.add_column("Name", style="cyan")
        table.add_column("Slug", style="dim")
        table.add_column("Version")
        table.add_column("Intents", style="yellow")
        table.add_column("Tags", style="magenta")
        table.add_column("Domains", style="green")
        table.add_column("Patterns", style="blue")
        table.add_column("Description", style="white")
        for m in agents:
            table.add_row(
                m.name,
                m.slug,
                m.version,
                ", ".join(m.capabilities.intents[:4]),
                ", ".join(m.capabilities.tags[:3]),
                ", ".join(m.capabilities.domains[:3]),
                ", ".join(m.capabilities.patterns[:3]),
                m.description[:60],
            )
        console.print(table)

    @agents_app.command("registry-info")
    def agents_registry_info(
        name: str = typer.Argument(..., help="Agent name, slug, or ID."),
        output_json: bool = typer.Option(False, "--json", help="JSON output."),
    ) -> None:
        """Show full manifest for a registered agent."""
        from brain.agent_builder.registry import AgentRegistry

        settings = _ensure_initialized()
        registry = AgentRegistry.from_settings(settings)
        manifest = registry.get_agent(name)
        if manifest is None:
            console.print(f"[red]Agent not found:[/red] {name}")
            raise typer.Exit(1)

        if output_json:
            typer.echo(manifest.model_dump_json(indent=2))
            return
        console.print(JSON(manifest.model_dump_json(indent=2)))

    @agents_app.command("registry-prompts")
    def agents_registry_prompts(
        name: str = typer.Argument(..., help="Agent name, slug, or ID."),
    ) -> None:
        """Show prompt pack contents for a registered agent."""
        from pathlib import Path as _Path

        from rich.markdown import Markdown

        from brain.agent_builder.prompt_pack import load_prompt_pack
        from brain.agent_builder.registry import AgentRegistry

        settings = _ensure_initialized()
        registry = AgentRegistry.from_settings(settings)
        agents_dir = _Path(settings.paths.state_dir) / "agents"

        manifest = registry.get_agent(name)
        if manifest is None:
            console.print(f"[red]Agent not found:[/red] {name}")
            raise typer.Exit(1)

        pack_manifest = registry.get_prompt_pack_for_agent(manifest.id)
        if pack_manifest is None:
            console.print(f"[yellow]No prompt pack found for {name}.[/yellow]")
            return

        pack = load_prompt_pack(pack_manifest, agents_dir)
        console.print(f"\n[bold cyan]Prompt Pack:[/bold cyan] {pack.pack_id} (v{pack.version})")
        for label, content in [
            ("system.md", pack.system),
            ("instructions.md", pack.instructions),
            ("examples.md", pack.examples),
            ("tool_guides.md", pack.tool_guides),
        ]:
            if content:
                console.print(f"\n[bold]── {label} ──[/bold]")
                console.print(Markdown(content))

    @agents_app.command("registry-seed")
    def agents_registry_seed(
        force: bool = typer.Option(False, "--force", help="Re-seed even if already done."),
        output_json: bool = typer.Option(False, "--json", help="JSON output."),
    ) -> None:
        """Seed built-in agents into the registry (idempotent)."""
        from brain.agent_builder.seed import seed_builtin_agents

        settings = _ensure_initialized()
        count = seed_builtin_agents(settings, force=force)

        if output_json:
            console.print(json.dumps({"seeded": count, "force": force}))
            return

        if count == 0:
            console.print("[dim]Built-in agents already seeded (use --force to re-seed).[/dim]")
        else:
            console.print(f"[green]Seeded {count} built-in agents.[/green]")

    @agents_app.command("registry-archive")
    def agents_registry_archive(
        name: str = typer.Argument(..., help="Agent name, slug, or ID."),
        output_json: bool = typer.Option(False, "--json", help="JSON output."),
    ) -> None:
        """Archive (soft-delete) an agent — keeps the record but hides it from active listings."""
        from brain.agent_builder.registry import AgentRegistry

        settings = _ensure_initialized()
        registry = AgentRegistry.from_settings(settings)
        manifest = registry.get_agent(name)
        if manifest is None:
            console.print(f"[red]Agent not found:[/red] {name}")
            raise typer.Exit(1)

        registry.set_status(manifest.id, "archived")

        if output_json:
            console.print(
                json.dumps({"id": manifest.id, "name": manifest.name, "status": "archived"})
            )
            return
        console.print(f"[yellow]Archived:[/yellow] {manifest.name} ({manifest.id})")

    @agents_app.command("registry-restore")
    def agents_registry_restore(
        name: str = typer.Argument(..., help="Agent name, slug, or ID."),
        output_json: bool = typer.Option(False, "--json", help="JSON output."),
    ) -> None:
        """Restore an archived agent back to active status."""
        from brain.agent_builder.registry import AgentRegistry

        settings = _ensure_initialized()
        registry = AgentRegistry.from_settings(settings)
        manifest = registry.get_agent(name)
        if manifest is None:
            console.print(f"[red]Agent not found:[/red] {name}")
            raise typer.Exit(1)

        registry.set_status(manifest.id, "active")

        if output_json:
            console.print(
                json.dumps({"id": manifest.id, "name": manifest.name, "status": "active"})
            )
            return
        console.print(f"[green]Restored:[/green] {manifest.name} ({manifest.id})")

    @agents_app.command("registry-update")
    def agents_registry_update(
        file: Path = typer.Argument(..., help="Path to a manifest YAML or JSON file."),
        output_json: bool = typer.Option(False, "--json", help="JSON output."),
    ) -> None:
        """Upsert an agent manifest from a YAML or JSON file."""
        from brain.agent_builder.models import AgentManifest
        from brain.agent_builder.registry import AgentRegistry
        from brain.agent_builder.validation import AgentValidationError

        if not file.exists():
            console.print(f"[red]File not found:[/red] {file}")
            raise typer.Exit(1)

        try:
            manifest = AgentManifest.model_validate(_load_agent_manifest_payload(file))
        except Exception as exc:
            console.print(f"[red]Invalid manifest:[/red] {exc}")
            raise typer.Exit(1)

        settings = _ensure_initialized()
        registry = AgentRegistry.from_settings(settings)
        try:
            registry.register_agent(manifest, prompt_pack=None)
        except AgentValidationError as exc:
            _print_agent_validation_error(exc, output_json=output_json)
            raise typer.Exit(1)

        if output_json:
            console.print(
                json.dumps({"id": manifest.id, "name": manifest.name, "status": "active"})
            )
            return
        console.print(f"[green]Updated:[/green] {manifest.name} ({manifest.id})")

    @agents_app.command("registry-export")
    def agents_registry_export(
        output_dir: Path = typer.Argument(..., help="Directory to write manifest files into."),
        tag: Optional[str] = typer.Option(None, "--tag", help="Only export agents with this tag."),
        all_status: bool = typer.Option(False, "--all", help="Include archived agents."),
        output_json: bool = typer.Option(
            False, "--json", help="Print a JSON summary instead of a table."
        ),
    ) -> None:
        """Export each registered agent as <slug>.json into a directory."""
        from brain.agent_builder.registry import AgentRegistry

        settings = _ensure_initialized()
        registry = AgentRegistry.from_settings(settings)
        status = None if all_status else "active"
        agents = registry.list_agents(tags=[tag] if tag else None, status=status)

        if not agents:
            console.print("[dim]No agents to export.[/dim]")
            return

        output_dir.mkdir(parents=True, exist_ok=True)

        written: list[dict] = []
        for manifest in agents:
            dest = output_dir / f"{manifest.slug}.json"
            dest.write_text(manifest.model_dump_json(indent=2))
            written.append({"slug": manifest.slug, "name": manifest.name, "file": str(dest)})

        if output_json:
            console.print(
                json.dumps({"exported": len(written), "dir": str(output_dir), "files": written})
            )
            return

        from rich.table import Table as _Table

        table = _Table(title=f"Exported {len(written)} agents → {output_dir}", show_lines=False)
        table.add_column("File", style="cyan")
        table.add_column("Name", style="white")
        for entry in written:
            table.add_row(entry["file"], entry["name"])
        console.print(table)

    @agents_app.command("registry-integrity")
    def agents_registry_integrity() -> None:
        """Check agent registry for orphaned records."""
        from brain.agent_builder.registry import AgentRegistry

        settings = _ensure_initialized()
        registry = AgentRegistry.from_settings(settings)
        issues = registry.validate_registry_integrity()
        if not issues:
            console.print("[green]Registry integrity OK.[/green]")
        else:
            for issue in issues:
                console.print(f"[red]Issue:[/red] {issue}")
            raise typer.Exit(1)
