"""The /brief and /prototype slash commands."""

from __future__ import annotations

from typing import Any

from .base import CommandContext


class BriefCommand:
    name = "brief"
    aliases: tuple[str, ...] = ()
    help_text = "/brief [sources]"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        try:
            from brain.config import get_settings
            from brain.research import BriefBuilder

            rc = get_settings().research
            src_list = tokens[1:] if len(tokens) > 1 else rc.sources
            if not src_list:
                ctx.console.print(
                    "[red]No sources configured.[/red] Pass sources or set research.sources in config."  # noqa: E501
                )
                return False

            builder = BriefBuilder(ctx.harness.provider, ctx.event_log, enable_web=rc.enable_web)
            with ctx.console.status("[bold green]Building brief..."):
                brief = builder.build(src_list, rc.charters, max_items=rc.max_items_per_run)
            path = builder.save_brief(brief, rc.briefs_dir)

            for i, item in enumerate(brief.items, 1):
                ctx.console.print(f"\n[bold cyan]{i}. {item.headline}[/bold cyan]")
                ctx.console.print(f"   {item.summary}")
                ctx.console.print(f"   [dim]So what:[/dim] {item.so_what}")
            ctx.console.print(f"\n[green]Saved:[/green] {path}")
        except Exception as exc:
            ctx.console.print(f"[red]Brief failed:[/red] {exc}")
        return False


class PrototypeCommand:
    name = "prototype"
    aliases: tuple[str, ...] = ()
    help_text = "/prototype <url-or-path>"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        if len(tokens) < 2:
            ctx.console.print("[red]Usage:[/red] /prototype <url-or-path>")
            return False
        try:
            from brain.config import get_settings
            from brain.research import PrototypeBuilder

            rc = get_settings().research
            source = tokens[1]
            slug = tokens[2] if len(tokens) > 2 else None
            builder = PrototypeBuilder(ctx.harness.provider, ctx.event_log)
            with ctx.console.status(f"[bold green]Analyzing {source}..."):
                artifact = builder.analyze(
                    source,
                    slug=slug,
                    scaffold=True,
                    spikes_dir=rc.spikes_dir,
                    prototypes_dir=rc.prototypes_dir,
                )
            ctx.console.print(f"\n[bold cyan]{artifact.title}[/bold cyan]")
            ctx.console.print(f"[dim]Problem:[/dim] {artifact.extraction.problem}")
            ctx.console.print(f"[dim]Method:[/dim] {artifact.extraction.method}")
            if artifact.stack_fit.relevant_modules:
                ctx.console.print(
                    f"[dim]Modules:[/dim] {', '.join(artifact.stack_fit.relevant_modules)}"
                )
            ctx.console.print(f"\n[green]Analysis:[/green] {artifact.analysis_path}")
            if artifact.scaffold_path:
                ctx.console.print(f"[green]Scaffold:[/green] {artifact.scaffold_path}")
        except Exception as exc:
            ctx.console.print(f"[red]Prototype failed:[/red] {exc}")
        return False
