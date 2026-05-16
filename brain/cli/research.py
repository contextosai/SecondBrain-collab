"""Research and synthesis commands."""

import json
from datetime import datetime
from pathlib import Path
from typing import Optional

import typer
from rich.json import JSON

from brain.cli._factory import _ensure_initialized, console, get_event_log, get_retriever
from brain.cli._helpers import _get_provider, _load_previous_brief
from brain.eval import generate_with_prompt
from brain.kernel.tools.local_platform import LocalPlatformToolService, WebFetchRequest
from brain.prompts import PromptStore


def _summarize_locally(text: str, *, style: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    preview = lines[: min(12, len(lines))]
    if style == "executive":
        return " ".join(preview)[:900]
    if style == "detailed":
        return "\n".join(f"- {line[:140]}" for line in preview[:10])
    return "\n".join(f"- {line[:120]}" for line in preview[:8])


_PROMPT_STORE = PromptStore(allow_overrides=False)


def register(research_app: typer.Typer) -> None:
    @research_app.callback(invoke_without_command=True)
    def research_default(
        ctx: typer.Context,
        query: Optional[str] = typer.Option(None, "--query", "-q", help="Research query"),
    ):
        """Research and synthesis operations."""
        if ctx.invoked_subcommand is not None:
            return
        if not query:
            console.print(
                '[yellow]Usage: sb research --query "<query>" or sb research summarize/compare/brief/prototype[/yellow]'  # noqa: E501
            )
            raise typer.Exit(0)
        settings = _ensure_initialized()
        retriever = get_retriever()
        results = retriever.search(query, top_k=settings.retrieval.top_k)
        if not results:
            console.print("[dim]No results found.[/dim]")
            return
        console.print(f"[bold]Research results for:[/bold] {query}\n")
        for i, r in enumerate(results, 1):
            console.print(f"[cyan]{i}.[/cyan] {r.source_path}")
            snippet = r.content[:300].replace("\n", " ")
            console.print(f"   {snippet}\n", markup=False)

    @research_app.command("summarize")
    def research_summarize(
        input_source: str = typer.Argument(..., help="File path or URL to summarize"),
        style: str = typer.Option(
            "bullets", "--style", help="Summary style: bullets|executive|detailed"
        ),
        mode: str = typer.Option("auto", "--mode", help="Summarization mode: auto|llm|stats"),
        output_json: bool = typer.Option(False, "--json", help="Output JSON"),
    ):
        """Summarize a document."""
        settings = _ensure_initialized()
        source_label = input_source
        content = ""

        if input_source.startswith(("http://", "https://")):
            tool_service = LocalPlatformToolService(settings=settings, event_log=get_event_log())
            fetched = tool_service.web_fetch(WebFetchRequest(url=input_source))
            source_label = fetched.canonical_url or input_source
            content = fetched.text
        else:
            path = Path(input_source)
            if not path.exists():
                console.print(f"[red]File not found:[/red] {path}")
                raise typer.Exit(1)
            content = path.read_text(encoding="utf-8", errors="replace")
            source_label = str(path)

        llm_enabled = mode in {"auto", "llm"}
        summary_text = ""
        mode_used = "stats"
        if llm_enabled:
            try:
                provider = _get_provider(settings)
                runtime = generate_with_prompt(
                    provider,
                    prompt_store=_PROMPT_STORE,
                    prompt_id="research.summary",
                    variables={
                        "source": source_label,
                        "style": style,
                        "content": content[:12000],
                    },
                    tools=[],
                    request_text=f"Summarize {source_label} in {style} style",
                    context_text=content[:12000],
                    callsite="cli.research.summarize",
                    event_log=get_event_log(),
                )
                summary_text = runtime.result.text.strip()
                mode_used = "llm"
            except Exception:
                if mode == "llm":
                    raise
        if not summary_text:
            summary_text = _summarize_locally(content, style=style)

        payload = {
            "source": source_label,
            "style": style,
            "mode": mode_used,
            "char_count": len(content),
            "summary": summary_text,
        }
        if output_json:
            typer.echo(json.dumps(payload, indent=2))
            return
        console.print(
            f"[bold]Summary:[/bold] {source_label} ({len(content)} chars, mode={mode_used})\n"
        )
        console.print(summary_text, markup=False)

    @research_app.command("compare")
    def research_compare(
        path1: Path = typer.Argument(..., help="First file"),
        path2: Path = typer.Argument(..., help="Second file"),
    ):
        """Compare two documents."""
        for p in [path1, path2]:
            if not p.exists():
                console.print(f"[red]File not found:[/red] {p}")
                raise typer.Exit(1)
        console.print(f"[bold]Comparing:[/bold] {path1} vs {path2}")
        console.print(
            "[yellow]Use `sb chat --agent-profile researcher` for AI-powered comparisons.[/yellow]"
        )

    @research_app.command("brief")
    def research_brief(
        sources: Optional[str] = typer.Option(None, "--sources", "-s"),
        charter: Optional[list[str]] = typer.Option(None, "--charter", "-c"),
        date_str: Optional[str] = typer.Option(None, "--date"),
        daily: bool = typer.Option(False, "--daily"),
        output_json: bool = typer.Option(False, "--json", help="Output as JSON"),
    ):
        """Generate a daily 'What Matters' brief from configured sources."""
        from brain.research import BriefBuilder

        settings = _ensure_initialized()
        event_log = get_event_log()
        rc = settings.research

        src_list = [s.strip() for s in sources.split(",") if s.strip()] if sources else rc.sources
        if not src_list:
            console.print(
                "[red]Error:[/red] No sources configured. Pass --sources or set research.sources in config."  # noqa: E501
            )
            raise typer.Exit(1)

        charters = list(charter) if charter else rc.charters
        brief_date = datetime.strptime(date_str, "%Y-%m-%d").date() if date_str else None

        provider = _get_provider(settings)
        builder = BriefBuilder(provider, event_log, enable_web=rc.enable_web)

        prev_brief = _load_previous_brief(rc.briefs_dir, brief_date)

        with console.status("[bold green]Building daily brief..."):
            brief = builder.build(
                src_list,
                charters,
                brief_date=brief_date,
                max_items=rc.max_items_per_run,
                previous_brief=prev_brief,
            )

        if output_json:
            console.print(JSON(json.dumps(brief.to_dict(), indent=2)))
        else:
            path = builder.save_brief(brief, rc.briefs_dir)
            for i, item in enumerate(brief.items, 1):
                console.print(f"\n[bold cyan]{i}. {item.headline}[/bold cyan]")
                console.print(f"   {item.summary}")
                console.print(f"   [dim]So what:[/dim] {item.so_what}")
                conf_color = (
                    "green"
                    if item.confidence >= 0.7
                    else "yellow"
                    if item.confidence >= 0.4
                    else "red"
                )
                console.print(
                    f"   [dim]Confidence:[/dim] [{conf_color}]{item.confidence:.0%}[/{conf_color}]"
                )
                if item.citations:
                    console.print(f"   [dim]Sources:[/dim] {', '.join(item.citations[:3])}")

            if brief.delta and (brief.delta.new_entries or brief.delta.dropped_entries):
                console.print("\n[bold]Competitive Intel Delta:[/bold]")
                for e in brief.delta.new_entries:
                    console.print(f"  [green]+[/green] {e}")
                for e in brief.delta.dropped_entries:
                    console.print(f"  [red]-[/red] {e}")
                if brief.delta.why_it_matters:
                    console.print(f"  [dim]{brief.delta.why_it_matters}[/dim]")

            console.print(f"\n[green]Brief saved to:[/green] {path}")

    @research_app.command("deep")
    def research_deep(
        topic: str = typer.Argument(..., help="Topic to research from the internet"),
        slug: Optional[str] = typer.Option(
            None, "--slug", help="Filename slug (auto-derived from topic if omitted)"
        ),
        max_queries: int = typer.Option(
            6, "--max-queries", min=1, max=12, help="Number of web search queries to generate"
        ),
        max_urls: int = typer.Option(
            12, "--max-urls", min=1, max=40, help="Maximum URLs to fetch in total"
        ),
        per_doc_chars: int = typer.Option(
            6000, "--per-doc-chars", min=500, max=20000, help="Max chars to read per source"
        ),
        output_dir: Optional[Path] = typer.Option(
            None,
            "--output-dir",
            help="Output dir for the report (default: vault/05_playbooks/research)",
        ),
        save: bool = typer.Option(
            True, "--save/--no-save", help="Write the report into the vault (default: on)"
        ),
        output_json: bool = typer.Option(False, "--json", help="Print the report as JSON"),
    ):
        """Run deep internet research on a topic and save a cited report into the vault."""
        from brain.research import DeepResearchBuilder

        settings = _ensure_initialized()
        event_log = get_event_log()
        provider = _get_provider(settings)
        builder = DeepResearchBuilder(
            provider,
            event_log,
            settings,
            max_queries=max_queries,
            max_urls=max_urls,
            per_doc_chars=per_doc_chars,
        )

        with console.status(f"[bold green]Deep-researching '{topic}'..."):
            report = builder.research(topic, slug=slug)
            if save:
                target_dir = output_dir or Path("vault/05_playbooks/research")
                builder.save_report(report, target_dir)

        if output_json:
            console.print(JSON(json.dumps(report.to_dict(), indent=2)))
            return

        console.print(f"\n[bold cyan]Deep Research: {report.topic}[/bold cyan]")
        console.print(
            f"[dim]Backends:[/dim] {', '.join(report.backend_names) or 'none'}  "
            f"[dim]Sources:[/dim] {report.fetched_count}  "
            f"[dim]Queries:[/dim] {len(report.queries)}"
        )
        if report.summary:
            console.print("\n[bold]Summary[/bold]")
            console.print(report.summary, markup=False)
        for section in report.sections[:6]:
            console.print(f"\n[bold]{section.get('heading', '')}[/bold]")
            console.print(section.get("body", ""), markup=False)
        if report.open_questions:
            console.print("\n[bold]Open Questions[/bold]")
            for q in report.open_questions:
                console.print(f"  - {q}")
        if report.citations:
            console.print("\n[bold]Sources[/bold]")
            for i, c in enumerate(report.citations, 1):
                console.print(f"  {i}. {c.title} — {c.url}")
        if report.report_path:
            console.print(f"\n[green]Report saved to:[/green] {report.report_path}")

    @research_app.command("prototype")
    def research_prototype(
        input_source: str = typer.Argument(..., help="Paper/blog URL or local file path"),
        name: Optional[str] = typer.Option(None, "--name", "-n"),
        scaffold: bool = typer.Option(False, "--scaffold"),
        output_json: bool = typer.Option(False, "--json", help="Output as JSON"),
    ):
        """Analyze a paper/blog and generate a prototype plan."""
        from brain.research import PrototypeBuilder

        settings = _ensure_initialized()
        event_log = get_event_log()
        rc = settings.research

        provider = _get_provider(settings)
        builder = PrototypeBuilder(provider, event_log)

        with console.status(f"[bold green]Analyzing {input_source}..."):
            artifact = builder.analyze(
                input_source,
                slug=name,
                scaffold=scaffold,
                spikes_dir=rc.spikes_dir,
                prototypes_dir=rc.prototypes_dir,
            )

        if output_json:
            console.print(JSON(json.dumps(artifact.to_dict(), indent=2)))
        else:
            console.print(f"\n[bold cyan]Prototype: {artifact.title}[/bold cyan]")
            console.print(f"[dim]Source:[/dim] {artifact.source}")

            console.print("\n[bold]Core Extraction:[/bold]")
            console.print(f"  [dim]Problem:[/dim] {artifact.extraction.problem}")
            console.print(f"  [dim]Method:[/dim] {artifact.extraction.method}")

            console.print("\n[bold]Stack Fit:[/bold]")
            if artifact.stack_fit.relevant_modules:
                console.print(
                    f"  [dim]Modules:[/dim] {', '.join(artifact.stack_fit.relevant_modules)}"
                )
            for ip in artifact.stack_fit.integration_points[:3]:
                console.print(f"  - {ip}")
            if artifact.stack_fit.risks:
                console.print(
                    f"  [yellow]Risks:[/yellow] {'; '.join(artifact.stack_fit.risks[:3])}"
                )

            if artifact.spike_plan:
                console.print(f"\n[bold]Spike Plan:[/bold] ({artifact.spike_plan.timebox})")
                for ms in artifact.spike_plan.milestones:
                    console.print(f"  [cyan]{ms.title}[/cyan]")
                    for t in ms.tasks[:3]:
                        console.print(f"    - {t}")

            console.print(f"\n[green]Analysis saved to:[/green] {artifact.analysis_path}")
            if artifact.scaffold_path:
                console.print(f"[green]Scaffold created at:[/green] {artifact.scaffold_path}")
