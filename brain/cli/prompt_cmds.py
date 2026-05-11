"""Prompt management commands."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import typer
from rich.table import Table

from brain.cli._factory import console


def register(prompts_app: typer.Typer) -> None:
    @prompts_app.command("list")
    def prompts_list(
        tag: Optional[str] = typer.Option(None, "--tag", "-t", help="Filter by tag"),
        kind: Optional[str] = typer.Option(None, "--kind", help="Filter by kind"),
        status: Optional[str] = typer.Option(None, "--status", help="Filter by status"),
        engine: Optional[str] = typer.Option(None, "--engine", help="Filter by engine"),
    ):
        """List known prompts with version, source, tags, and engine."""
        from brain.config import get_settings
        from brain.prompts import PromptStore

        settings = get_settings()
        store = PromptStore.from_settings(settings)
        rows = store.list(kind=kind, tag=tag, status=status, engine=engine)

        if not rows:
            console.print("[yellow]No prompts found.[/yellow]")
            return

        table = Table(title="Prompts", show_lines=False)
        table.add_column("ID", style="cyan", no_wrap=True)
        table.add_column("Version", justify="right")
        table.add_column("Kind")
        table.add_column("Engine")
        table.add_column("Status")
        table.add_column("Tags")
        table.add_column("Source", style="dim")

        for template in rows:
            table.add_row(
                template.prompt_id,
                template.version,
                template.kind,
                template.engine,
                template.status,
                ", ".join(sorted(template.tags)) if template.tags else "-",
                template.source,
            )
        console.print(table)

    @prompts_app.command("show")
    def prompts_show(
        prompt_id: str = typer.Argument(..., help="Prompt ID"),
        version: Optional[str] = typer.Option(None, "--version", help="Prompt version"),
    ):
        """Print the prompt spec content."""
        from brain.config import get_settings
        from brain.prompts import PromptStore

        settings = get_settings()
        store = PromptStore.from_settings(settings)
        try:
            template = store.get(prompt_id, version=version)
        except KeyError as e:
            console.print(f"[red]{e}[/red]")
            raise typer.Exit(1)

        console.print(
            f"[bold cyan]{template.prompt_id}[/bold cyan] "
            f"v{template.version} [{template.kind}/{template.engine}/{template.status}] "
            f"[dim]({template.source})[/dim]"
        )
        if template.tags:
            console.print(f"[dim]tags: {', '.join(sorted(template.tags))}[/dim]")
        if template.variables:
            console.print(
                "[dim]variables: "
                + ", ".join(
                    f"{var.name}:{var.type}{'' if var.required else '?'}"
                    for var in template.variables
                )
                + "[/dim]"
            )
        if template.judges:
            console.print(
                "[dim]judges: "
                + ", ".join(
                    f"{judge.prompt}@{judge.version}" if judge.version else judge.prompt
                    for judge in template.judges
                )
                + "[/dim]"
            )
        console.print()
        if template.text:
            console.print(template.text)
            return
        for message in template.messages:
            console.print(f"[bold]{message.role}[/bold]")
            console.print(message.content)
            console.print()

    @prompts_app.command("render")
    def prompts_render(
        prompt_id: str = typer.Argument(..., help="Prompt ID"),
        vars_json: str = typer.Option("{}", "--vars", help='JSON variables, e.g. {"k":"v"}'),
        version: Optional[str] = typer.Option(None, "--version", help="Prompt version"),
    ):
        """Render a prompt with variables."""
        from brain.config import get_settings
        from brain.prompts import PromptStore

        try:
            variables = json.loads(vars_json)
        except json.JSONDecodeError as exc:
            console.print(f"[red]Invalid --vars JSON:[/red] {exc}")
            raise typer.Exit(1)
        if not isinstance(variables, dict):
            console.print("[red]--vars must be a JSON object.[/red]")
            raise typer.Exit(1)

        settings = get_settings()
        store = PromptStore.from_settings(settings)
        try:
            rendered = store.render(prompt_id, variables=variables, version=version)
        except Exception as exc:  # noqa: BLE001
            console.print(f"[red]Render failed:[/red] {exc}")
            raise typer.Exit(1)

        console.print(
            f"[bold cyan]{rendered.prompt_id}[/bold cyan] "
            f"v{rendered.version} [{rendered.engine}] "
            f"[dim]hash={rendered.render_hash[:12]}[/dim]"
        )
        if rendered.variables_used:
            console.print(f"[dim]variables used: {', '.join(rendered.variables_used)}[/dim]")
        console.print()
        if rendered.rendered_text is not None:
            console.print(rendered.rendered_text)
            return
        for message in rendered.rendered_messages:
            console.print(f"[bold]{message['role']}[/bold]")
            console.print(message["content"])
            console.print()

    @prompts_app.command("validate")
    def prompts_validate(
        prompt_id: Optional[str] = typer.Argument(None, help="Optional prompt ID"),
    ):
        """Validate bundled and local prompt specs."""
        from brain.config import get_settings
        from brain.prompts import PromptStore

        settings = get_settings()
        store = PromptStore.from_settings(settings)
        issues = store.validate(prompt_id=prompt_id)
        if issues:
            for issue in issues:
                console.print(f"[red]- {issue}[/red]")
            raise typer.Exit(1)
        console.print("[green]Prompt validation passed.[/green]")

    @prompts_app.command("grep")
    def prompts_grep(
        text: str = typer.Argument(..., help="Search text"),
    ):
        """Search prompt bodies for text."""
        from brain.config import get_settings
        from brain.prompts import PromptStore

        settings = get_settings()
        store = PromptStore.from_settings(settings)
        hits = store.grep(text)
        if not hits:
            console.print("[yellow]No prompt matches found.[/yellow]")
            return
        for hit in hits:
            console.print(f"{hit['prompt_id']} v{hit['version']} [dim]({hit['source']})[/dim]")

    @prompts_app.command("find-legacy")
    def prompts_find_legacy(
        root: Path = typer.Option(Path.cwd(), "--root", help="Root directory to scan"),
    ):
        """Find likely inline prompt anti-patterns in Python files."""
        from brain.prompts import PromptStore

        store = PromptStore(allow_overrides=False)
        findings = store.find_legacy(root=root)
        if not findings:
            console.print("[green]No legacy inline prompt findings.[/green]")
            return
        for finding in findings:
            console.print(f"{finding['path']}: {finding['reason']}")
        raise typer.Exit(1)

    @prompts_app.command("promote")
    def prompts_promote(
        prompt_id: str = typer.Argument(..., help="Prompt ID to check"),
        tag: str = typer.Option("production", "--tag", "-t", help="Required tag for promotion"),
    ):
        """Assert a prompt carries a required tag."""
        from brain.config import get_settings
        from brain.prompts import PromptStore

        settings = get_settings()
        store = PromptStore.from_settings(settings)
        try:
            template = store.resolve_by_tag(prompt_id, tag)
        except KeyError as e:
            console.print(f"[red]Prompt not found: {e}[/red]")
            raise typer.Exit(1)
        except LookupError as e:
            console.print(f"[red]Promotion gate failed: {e}[/red]")
            raise typer.Exit(1)

        console.print(
            f"[green]Promotion gate passed:[/green] {template.prompt_id} v{template.version} carries tag {tag!r}."  # noqa: E501
        )

    @prompts_app.command("fingerprint")
    def prompts_fingerprint(
        prompt_id: str = typer.Argument(..., help="Prompt ID"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Show fingerprint metadata for a prompt."""
        from brain.config import get_settings
        from brain.prompts.registry import PromptRegistryV2

        settings = get_settings()
        reg = PromptRegistryV2.from_settings(settings)
        try:
            fp = reg.fingerprint(prompt_id)
        except KeyError as e:
            console.print(f"[red]{e}[/red]")
            raise typer.Exit(1)

        if json_out:
            from rich.json import JSON

            console.print(JSON.from_data(fp.model_dump(mode="json")))
            return

        console.print(
            f"[bold cyan]{fp.prompt_id}[/bold cyan]  v{fp.version}\n"
            f"sha256: [dim]{fp.sha256}[/dim]\n"
            f"last_changed: {fp.last_changed.isoformat()}"
        )

    @prompts_app.command("diff")
    def prompts_diff(
        prompt_id: str = typer.Argument(..., help="Prompt ID"),
        v1: str = typer.Argument(..., help="First version label"),
        v2: str = typer.Argument(..., help="Second version label"),
    ):
        """Show a unified diff between two versions of a prompt."""
        from brain.config import get_settings
        from brain.prompts import PromptStore

        settings = get_settings()
        store = PromptStore.from_settings(settings)
        try:
            diff = store.diff(prompt_id, v1, v2)
        except KeyError as e:
            console.print(f"[red]{e}[/red]")
            raise typer.Exit(1)

        if not diff:
            console.print(
                f"[dim]No differences between {prompt_id}@{v1} and {prompt_id}@{v2}.[/dim]"
            )
            return
        console.print(diff, markup=False)

    @prompts_app.command("versions")
    def prompts_versions(
        prompt_id: str = typer.Argument(..., help="Prompt ID"),
    ):
        """List known versions for a prompt."""
        from brain.config import get_settings
        from brain.prompts import PromptStore

        settings = get_settings()
        store = PromptStore.from_settings(settings)
        versions = store.versions(prompt_id)
        if not versions:
            console.print(f"[yellow]No versions found for {prompt_id!r}.[/yellow]")
            return
        for version in versions:
            console.print(version)

    @prompts_app.command("registry-list")
    def prompts_registry_list(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """List prompts in PromptRegistryV2."""
        from brain.config import get_settings
        from brain.prompts.registry import PromptRegistryV2

        settings = get_settings()
        reg = PromptRegistryV2.from_settings(settings)
        fingerprints = reg.list_prompts()
        if not fingerprints:
            console.print("[yellow]No prompts registered in PromptRegistryV2.[/yellow]")
            return

        if json_out:
            from rich.json import JSON

            console.print(JSON.from_data([fp.model_dump(mode="json") for fp in fingerprints]))
            return

        table = Table(title="PromptRegistryV2", show_lines=False)
        table.add_column("ID", style="cyan", no_wrap=True)
        table.add_column("Version", justify="right")
        table.add_column("SHA-256 (short)", style="dim")
        table.add_column("Last Changed", style="white")
        for fp in fingerprints:
            table.add_row(
                fp.prompt_id,
                fp.version,
                fp.sha256[:12] + "…",
                fp.last_changed.strftime("%Y-%m-%d %H:%M"),
            )
        console.print(table)

    @prompts_app.command("replay")
    def prompts_replay(
        prompt_id: str = typer.Argument(..., help="Prompt ID to replay"),
        input_text: str = typer.Option("", "--input", "-i", help="Input text to replay"),
        vars_json: str = typer.Option("{}", "--vars", help="JSON variables for prompt rendering"),
        tag: Optional[str] = typer.Option(
            None, "--tag", "-t", help="Require this tag before replay"
        ),
    ):
        """Replay a prompt against the configured provider."""
        from brain.cli._factory import get_event_log
        from brain.config import get_settings
        from brain.eval import generate_with_prompt, render_prompt_invocation
        from brain.prompts import PromptStore
        from brain.providers import make_provider

        try:
            variables = json.loads(vars_json)
        except json.JSONDecodeError as exc:
            console.print(f"[red]Invalid --vars JSON:[/red] {exc}")
            raise typer.Exit(1)
        if not isinstance(variables, dict):
            console.print("[red]--vars must be a JSON object.[/red]")
            raise typer.Exit(1)

        settings = get_settings()
        store = PromptStore.from_settings(settings)
        try:
            invocation = render_prompt_invocation(
                store,
                prompt_id=prompt_id,
                variables=variables,
            )
        except KeyError as e:
            console.print(f"[red]{e}[/red]")
            raise typer.Exit(1)
        except Exception as exc:  # noqa: BLE001
            console.print(f"[red]Replay render failed:[/red] {exc}")
            raise typer.Exit(1)

        template = invocation.template

        if tag and tag not in template.tags:
            console.print(
                f"[red]Replay blocked: prompt {prompt_id!r} does not carry tag {tag!r}. "
                f"Available tags: {sorted(template.tags)}[/red]"
            )
            raise typer.Exit(1)

        if not input_text and not invocation.messages and not invocation.rendered_text.strip():
            input_text = typer.prompt("Input")

        console.print(f"\n[dim]Replaying {template.prompt_id} v{template.version} ...[/dim]\n")
        try:
            provider = make_provider()
            messages = [dict(message) for message in invocation.messages]
            if input_text:
                messages.append({"role": "user", "content": input_text})
            runtime = generate_with_prompt(
                provider,
                prompt_store=store,
                prompt_id=prompt_id,
                variables=variables,
                override_messages=messages,
                tools=[],
                request_text=input_text or invocation.rendered_text,
                context_text=invocation.rendered_text,
                callsite="cli.prompts.replay",
                session_id="prompts.replay",
                trace_id="prompts.replay",
                event_log=get_event_log(),
            )
            console.print(runtime.result.text or "[dim](empty response)[/dim]")
        except Exception as exc:
            console.print(f"[red]Replay failed: {exc}[/red]")
