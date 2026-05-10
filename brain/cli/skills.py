"""Skill discovery and lifecycle commands."""

import json
import shutil
import zipfile
from pathlib import Path
from typing import Optional

import typer
from rich.panel import Panel
from rich.json import JSON
from rich.table import Table

from brain.cli._factory import _ensure_initialized, console
from brain.registry.agents_skills import (
    build_skill_registry_payload,
    build_skill_registry_payload_for_roots,
)
from brain.skills import discover_skills, resolve_skill_roots
from brain.skills.validator import validate_skill_folder, SkillValidationSeverity
from brain.skills.loader import scan_skill_roots, load_skill_body
from brain.skills.reference_docs import DEFAULT_SKILLS_REFERENCE, write_skills_reference


def register(skills_app: typer.Typer) -> None:
    @skills_app.command("registry-refresh")
    def skills_registry_refresh(
        path: Optional[list[Path]] = typer.Option(
            None,
            "--path",
            help="Skill root directory (repeatable). Defaults to configured skill roots",
        ),
        include_codex_home: bool = typer.Option(
            False, "--include-codex-home/--no-include-codex-home"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Refresh skill discovery and persist the current manifest set."""
        settings = _ensure_initialized()
        roots = resolve_skill_roots(
            path or list(settings.skills.roots),
            include_codex_home=include_codex_home or settings.skills.include_codex_home,
        )
        payload = build_skill_registry_payload_for_roots(settings, roots=roots, cwd=Path.cwd())
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            f"[green]Skill registry refreshed:[/green] {payload.get('count', 0)} skills "
            f"across {len(payload.get('roots', []))} roots"
        )

    @skills_app.command("registry-export")
    def skills_registry_export(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Export the current skill registry payload."""
        settings = _ensure_initialized()
        payload = build_skill_registry_payload(settings, cwd=Path.cwd())
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(JSON(json.dumps(payload, indent=2)))

    @skills_app.command("docs-write")
    def skills_docs_write(
        path: Optional[list[Path]] = typer.Option(
            None,
            "--path",
            help="Skill root directory (repeatable). Defaults to configured skill roots",
        ),
        output: Path = typer.Option(
            DEFAULT_SKILLS_REFERENCE,
            "--output",
            help="Markdown file to write",
        ),
        include_codex_home: bool = typer.Option(
            False,
            "--include-codex-home/--no-include-codex-home",
            help="Also scan $CODEX_HOME/skills if configured",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Generate docs/reference/skills.md from SKILL.md frontmatter."""
        settings = _ensure_initialized()
        roots = resolve_skill_roots(
            path or list(settings.skills.roots),
            include_codex_home=include_codex_home or settings.skills.include_codex_home,
        )
        out = write_skills_reference(roots, output=output)
        payload = {
            "output": str(out),
            "roots": [str(root) for root in roots],
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(f"[green]Wrote skills reference:[/green] {out}")

    @skills_app.command("list")
    def skills_list(
        path: Optional[list[Path]] = typer.Option(
            None,
            "--path",
            help="Skill root directory (repeatable). Defaults to ./skills",
        ),
        include_codex_home: bool = typer.Option(
            False,
            "--include-codex-home/--no-include-codex-home",
            help="Also scan $CODEX_HOME/skills if set",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Discover local skill packs from skill roots."""
        deduped_roots = resolve_skill_roots(path, include_codex_home=include_codex_home)

        records = discover_skills(deduped_roots)

        payload = {
            "roots": [str(p) for p in deduped_roots],
            "count": len(records),
            "skills": [record.to_dict() for record in records],
        }
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return

        console.print("[bold]Skill roots:[/bold]")
        for root in deduped_roots:
            exists_note = "" if root.exists() else " (missing)"
            console.print(f"- {root}{exists_note}")

        if not records:
            console.print("[dim]No skills found.[/dim]")
            return

        table = Table(title="Discovered Skills")
        table.add_column("Name", style="cyan")
        table.add_column("Source", style="magenta")
        table.add_column("Valid", style="green")
        table.add_column("Description", style="white")
        for record in records:
            table.add_row(
                record.name,
                str(record.source_dir),
                "yes" if record.valid else "no",
                (record.description or "")[:100],
            )
        console.print(table)

        invalid = [record for record in records if not record.valid]
        if invalid:
            err_table = Table(title="Skill Parse Errors")
            err_table.add_column("Name", style="cyan")
            err_table.add_column("Errors", style="red")
            for record in invalid:
                err_table.add_row(record.name, "; ".join(record.errors))
            console.print(err_table)

    @skills_app.command("validate")
    def skills_validate(
        path: Optional[list[Path]] = typer.Option(
            None,
            "--path",
            help="Skill root directory (repeatable). Defaults to ./skills",
        ),
        strict: bool = typer.Option(False, "--strict", help="Enable strict validation rules"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Validate skill folders against SKILL.md spec rules."""
        roots = resolve_skill_roots(path)
        all_results: list[dict] = []
        total_errors = 0
        total_warnings = 0

        for root in roots:
            root = root.expanduser().resolve()
            if not root.is_dir():
                continue
            for child in sorted(root.iterdir()):
                if not child.is_dir():
                    continue
                skill_md = child / "SKILL.md"
                skill_yaml = child / "skill.yaml"
                if not skill_md.exists() and not skill_yaml.exists():
                    continue

                errors = validate_skill_folder(child, strict=strict)
                err_list = [str(e) for e in errors if e.severity == SkillValidationSeverity.ERROR]
                warn_list = [
                    str(e) for e in errors if e.severity == SkillValidationSeverity.WARNING
                ]
                total_errors += len(err_list)
                total_warnings += len(warn_list)
                all_results.append(
                    {
                        "folder": str(child),
                        "valid": len(err_list) == 0,
                        "errors": err_list,
                        "warnings": warn_list,
                    }
                )

        if json_out:
            typer.echo(
                json.dumps(
                    {
                        "results": all_results,
                        "total_errors": total_errors,
                        "total_warnings": total_warnings,
                    },
                    indent=2,
                )
            )
            raise typer.Exit(1 if total_errors > 0 else 0)

        if not all_results:
            console.print("[dim]No skill folders found to validate.[/dim]")
            return

        for result in all_results:
            status = "[green]PASS[/green]" if result["valid"] else "[red]FAIL[/red]"
            console.print(f"  {status}  {result['folder']}")
            for err in result["errors"]:
                console.print(f"        [red]{err}[/red]")
            for warn in result["warnings"]:
                console.print(f"        [yellow]{warn}[/yellow]")

        console.print()
        console.print(
            f"[bold]Summary:[/bold] {total_errors} error(s), {total_warnings} warning(s) "
            f"across {len(all_results)} skill(s)"
        )
        if total_errors > 0:
            raise typer.Exit(1)

    @skills_app.command("show")
    def skills_show(
        skill_name: str = typer.Argument(..., help="Name of the skill to show"),
        path: Optional[list[Path]] = typer.Option(
            None,
            "--path",
            help="Skill root directory (repeatable)",
        ),
        meta_only: bool = typer.Option(False, "--meta-only", help="Show frontmatter only"),
        full: bool = typer.Option(False, "--full", help="Show full SKILL.md content"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Show details for a specific skill."""
        roots = resolve_skill_roots(path)
        manifests = scan_skill_roots(roots)
        match = next((m for m in manifests if m.name == skill_name), None)
        if match is None:
            console.print(f"[red]Skill '{skill_name}' not found.[/red]")
            raise typer.Exit(1)

        if json_out:
            payload: dict = {
                "name": match.name,
                "description": match.description,
                "path": str(match.path),
                "content_hash": match.content_hash,
                "frontmatter": match.frontmatter.model_dump(),
            }
            if not meta_only:
                loaded = load_skill_body(match)
                payload["body"] = loaded.body
                payload["linked_files"] = dict(loaded.linked_files)
            typer.echo(json.dumps(payload, indent=2))
            return

        console.print(
            Panel(
                f"[bold]{match.name}[/bold]\n{match.description}\n\n"
                f"Path: {match.path}\nHash: {match.content_hash}",
                title="Skill Metadata",
            )
        )
        if meta_only:
            fm_data = match.frontmatter.model_dump()
            console.print_json(json.dumps(fm_data, indent=2))
            return
        if full or not meta_only:
            loaded = load_skill_body(match)
            if loaded.body:
                console.print(Panel(loaded.body, title="SKILL.md Body"))
            for rel_path, content in sorted(loaded.linked_files.items()):
                console.print(Panel(content, title=f"Linked File: {rel_path}"))

    @skills_app.command("run")
    def skills_run(
        skill_name: str = typer.Argument(..., help="Name of the skill to run"),
        task: str = typer.Argument(..., help="Task text to pair with the skill"),
        path: Optional[list[Path]] = typer.Option(
            None,
            "--path",
            help="Skill root directory (repeatable)",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Prepare a skill-scoped agent prompt package for a task."""
        roots = resolve_skill_roots(path)
        manifests = scan_skill_roots(roots)
        match = next((m for m in manifests if m.name == skill_name), None)
        if match is None:
            console.print(f"[red]Skill '{skill_name}' not found.[/red]")
            raise typer.Exit(1)
        loaded = load_skill_body(match)
        prompt = (
            f"Use the `{match.name}` skill for this task.\n\n"
            f"Skill description:\n{match.description}\n\n"
            f"Skill instructions:\n{loaded.body.strip()}\n\n"
            f"Task:\n{task.strip()}\n"
        )
        payload = {
            "status": "prepared",
            "skill": {
                "name": match.name,
                "description": match.description,
                "path": str(match.path),
                "content_hash": match.content_hash,
                "frontmatter": match.frontmatter.model_dump(mode="json"),
            },
            "task": task,
            "prompt": prompt,
            "linked_files": dict(loaded.linked_files),
        }
        _ensure_initialized()
        from brain.cli._factory import get_event_log

        get_event_log().log_event(
            event_type="skills.run.prepare",
            actor="user",
            inputs={"skill": match.name, "task": task},
            outputs={"status": "prepared", "content_hash": match.content_hash},
            status="completed",
        )
        if json_out:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            Panel(
                prompt,
                title=f"Skill Run Package: {match.name}",
            )
        )

    @skills_app.command("add")
    def skills_add(
        source: Path = typer.Argument(..., help="Path to skill folder or .zip archive"),
        path: Optional[Path] = typer.Option(
            None,
            "--path",
            help="Target skill root directory (default: ./skills)",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Import a skill folder or zip archive into the skill root."""
        target_root = (path or Path.cwd() / "skills").expanduser().resolve()
        target_root.mkdir(parents=True, exist_ok=True)

        if source.suffix == ".zip" and source.is_file():
            import tempfile

            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                with zipfile.ZipFile(source, "r") as zf:
                    zf.extractall(tmp_path)
                extracted = [d for d in tmp_path.iterdir() if d.is_dir()]
                if len(extracted) != 1:
                    console.print("[red]Zip must contain exactly one skill folder.[/red]")
                    raise typer.Exit(1)
                skill_dir = extracted[0]
                errors = validate_skill_folder(skill_dir)
                err_list = [e for e in errors if e.severity == SkillValidationSeverity.ERROR]
                if err_list:
                    console.print("[red]Validation failed:[/red]")
                    for e in err_list:
                        console.print(f"  {e}")
                    raise typer.Exit(1)
                dest = target_root / skill_dir.name
                if dest.exists():
                    console.print(f"[red]Skill folder already exists: {dest}[/red]")
                    raise typer.Exit(1)
                shutil.copytree(skill_dir, dest)
        elif source.is_dir():
            errors = validate_skill_folder(source)
            err_list = [e for e in errors if e.severity == SkillValidationSeverity.ERROR]
            if err_list:
                console.print("[red]Validation failed:[/red]")
                for e in err_list:
                    console.print(f"  {e}")
                raise typer.Exit(1)
            dest = target_root / source.name
            if dest.exists():
                console.print(f"[red]Skill folder already exists: {dest}[/red]")
                raise typer.Exit(1)
            shutil.copytree(source, dest)
        else:
            console.print("[red]Source must be a directory or .zip file.[/red]")
            raise typer.Exit(1)

        result = {"added": str(dest), "name": dest.name}
        if json_out:
            typer.echo(json.dumps(result, indent=2))
        else:
            console.print(f"[green]Added skill '{dest.name}' to {target_root}[/green]")

    @skills_app.command("create")
    def skills_create(
        name: str = typer.Argument(..., help="Skill name (kebab-case)"),
        path: Optional[Path] = typer.Option(
            None,
            "--path",
            help="Target skill root directory (default: ./skills)",
        ),
        description: Optional[str] = typer.Option(
            None,
            "--description",
            "-d",
            help="Skill description",
        ),
    ):
        """Scaffold a new skill folder with SKILL.md template."""
        import re

        if not re.match(r"^[a-z0-9]+(-[a-z0-9]+)*$", name):
            console.print("[red]Skill name must be kebab-case (e.g. my-skill).[/red]")
            raise typer.Exit(1)

        target_root = (path or Path.cwd() / "skills").expanduser().resolve()
        skill_dir = target_root / name
        if skill_dir.exists():
            console.print(f"[red]Skill folder already exists: {skill_dir}[/red]")
            raise typer.Exit(1)

        desc = description or f"Describe what {name} does and when to use it."
        skill_dir.mkdir(parents=True, exist_ok=True)
        (skill_dir / "SKILL.md").write_text(
            f"---\n"
            f"name: {name}\n"
            f"description: >-\n"
            f"  {desc}\n"
            f'version: "1.0.0"\n'
            f"triggers:\n"
            f"  - TODO add trigger phrase\n"
            f"negative_triggers: []\n"
            f"allowed_tools: []\n"
            f"required_tools: []\n"
            f"trust_level: local\n"
            f"safety_class: standard\n"
            f"examples:\n"
            f"  - input: TODO example input\n"
            f"    expected: TODO expected behavior\n"
            f"tests:\n"
            f"  - command: TODO validation command\n"
            f"performance:\n"
            f"  invocations: 0\n"
            f"  success_rate: null\n"
            f"---\n"
            f"\n"
            f"# {name.replace('-', ' ').title()}\n"
            f"\n"
            f"## Instructions\n"
            f"\n"
            f"1. Step one\n"
            f"2. Step two\n"
            f"\n"
            f"## Examples\n"
            f"\n"
            f"TODO: Add examples.\n"
            f"\n"
            f"## Troubleshooting\n"
            f"\n"
            f"TODO: Add troubleshooting guidance.\n",
            encoding="utf-8",
        )
        (skill_dir / "scripts").mkdir(exist_ok=True)
        (skill_dir / "references").mkdir(exist_ok=True)
        (skill_dir / "rules").mkdir(exist_ok=True)

        console.print(f"[green]Created skill scaffold at {skill_dir}[/green]")
        console.print("Next steps:")
        console.print("  1. Edit SKILL.md with your instructions")
        console.print("  2. Run: sb skills validate --path " + str(target_root) + " --strict")

    @skills_app.command("install")
    def skills_install(
        package: str = typer.Argument(
            ..., help="PyPI package name to install (e.g. secondbrain-skill-travel)"
        ),
        upgrade: bool = typer.Option(False, "--upgrade", "-U", help="Pass --upgrade to pip"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Install a skill pack from PyPI and discover its registered skills."""
        import subprocess
        import sys

        pip_cmd = [sys.executable, "-m", "pip", "install", package]
        if upgrade:
            pip_cmd.append("--upgrade")

        console.print(f"[dim]Installing {package}...[/dim]")
        result = subprocess.run(pip_cmd, capture_output=True, text=True)  # noqa: S603
        if result.returncode != 0:
            console.print(f"[red]pip install failed:[/red]\n{result.stderr.strip()}")
            raise typer.Exit(1)

        console.print(f"[green]Installed {package}[/green]")

        # Discover newly registered skills
        from brain.skills.entrypoints import list_installed_plugins

        plugins = list_installed_plugins()
        relevant = [p for p in plugins if package.lower() in (p.get("package") or "").lower()]

        if json_out:
            typer.echo(json.dumps({"package": package, "plugins": plugins}, indent=2))
            return

        if relevant:
            console.print("\n[bold]Registered skill(s):[/bold]")
            for p in relevant:
                status = "[green]ok[/green]" if p["ok"] else "[red]error[/red]"
                console.print(f"  {status}  {p['skill_name']}  [dim]{p.get('root', '')}[/dim]")
            console.print("\nRun [bold]sb skills list[/bold] to see all available skills.")
        else:
            console.print(
                f"[yellow]No brain.skills entry points found for '{package}'.[/yellow]\n"
                "The package may not declare entry points, or you may need to restart your shell."
            )

    @skills_app.command("installed")
    def skills_installed(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """List skill packs installed via PyPI entry points (brain.skills group)."""
        from brain.skills.entrypoints import list_installed_plugins

        plugins = list_installed_plugins()

        if json_out:
            typer.echo(json.dumps({"count": len(plugins), "plugins": plugins}, indent=2))
            return

        if not plugins:
            console.print("[dim]No installed skill plugins found.[/dim]")
            console.print("Install one with: [bold]sb skills install <package>[/bold]")
            return

        table = Table(title="Installed Skill Plugins (brain.skills entry points)")
        table.add_column("Skill Name", style="cyan")
        table.add_column("Package", style="magenta")
        table.add_column("Root", style="dim")
        table.add_column("Status", style="green")
        for p in plugins:
            status = "[green]ok[/green]" if p["ok"] else f"[red]{p.get('error', 'error')}[/red]"
            table.add_row(
                p["skill_name"],
                p.get("package") or "—",
                p.get("root") or "—",
                status,
            )
        console.print(table)

    @skills_app.command("pack")
    def skills_pack(
        skill_name: str = typer.Argument(..., help="Name of the skill to pack"),
        path: Optional[list[Path]] = typer.Option(
            None,
            "--path",
            help="Skill root directory (repeatable)",
        ),
        output: Optional[Path] = typer.Option(
            None,
            "-o",
            "--output",
            help="Output zip path (default: <name>.zip)",
        ),
    ):
        """Pack a skill folder into a zip archive for sharing."""
        roots = resolve_skill_roots(path)
        manifests = scan_skill_roots(roots)
        match = next((m for m in manifests if m.name == skill_name), None)
        if match is None:
            console.print(f"[red]Skill '{skill_name}' not found.[/red]")
            raise typer.Exit(1)

        errors = validate_skill_folder(match.path)
        err_list = [e for e in errors if e.severity == SkillValidationSeverity.ERROR]
        if err_list:
            console.print("[red]Validation failed -- fix errors before packing:[/red]")
            for e in err_list:
                console.print(f"  {e}")
            raise typer.Exit(1)

        out_path = output or Path(f"{skill_name}.zip")
        with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for file in sorted(match.path.rglob("*")):
                if file.is_file():
                    arcname = str(file.relative_to(match.path.parent))
                    zf.write(file, arcname)

        console.print(f"[green]Packed '{skill_name}' -> {out_path}[/green]")
