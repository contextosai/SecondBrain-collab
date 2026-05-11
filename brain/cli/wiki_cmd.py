"""sb wiki — LLM-maintained personal wiki commands."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table

console = Console()


def _get_wiki_dir(settings) -> Path:
    from brain.config import get_vault_dir, get_wiki_dir

    if os.environ.get("SB_WIKI_DIR"):
        return Path(os.environ["SB_WIKI_DIR"])

    configured = Path(settings.paths.wiki_dir)
    default_wiki_dir = get_wiki_dir()
    default_vault_dir = get_vault_dir()
    current_vault_dir = Path(settings.paths.vault)

    if configured == default_wiki_dir and current_vault_dir != default_vault_dir:
        return current_vault_dir.parent / "wiki"

    return configured


def _make_provider(settings, provider_name: Optional[str], model: Optional[str]):
    from brain.providers import make_provider

    name = provider_name or getattr(settings, "chat", None) and settings.chat.default_provider
    if not name:
        try:
            name = settings.resilience.providers[0]
        except (AttributeError, IndexError):
            name = "anthropic"
    return make_provider(name, model)


def register(app: typer.Typer) -> None:
    # ------------------------------------------------------------------
    # sb wiki ingest <source>
    # ------------------------------------------------------------------

    @app.command("ingest")
    def wiki_ingest(
        source: str = typer.Argument(..., help="File path or HTTP(S) URL to ingest"),
        title: Optional[str] = typer.Option(None, "--title", "-t", help="Override source title"),
        provider: Optional[str] = typer.Option(None, "--provider", "-p", help="LLM provider name"),
        model: Optional[str] = typer.Option(None, "--model", "-m", help="LLM model name"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Ingest a source document or URL into the wiki.

        The LLM reads the source, extracts entities and concepts, and
        writes/updates 5-15 wiki pages integrating the new knowledge.

        Examples:
          sb wiki ingest path/to/article.md
          sb wiki ingest https://example.com/article --title "My Article"
        """
        from brain.config import get_settings
        from brain.wiki import WikiIndex, WikiIngestor, WikiService

        settings = get_settings()
        wiki_dir = _get_wiki_dir(settings)
        svc = WikiService(wiki_dir)
        idx = WikiIndex(wiki_dir)
        llm = _make_provider(settings, provider, model)

        if not json_out:
            console.print(f"[bold]Ingesting:[/bold] {source}")
            console.print(f"[dim]Wiki dir: {wiki_dir}[/dim]")
            with console.status(
                "[cyan]Analysing source and updating wiki pages…[/cyan]", spinner="dots"
            ):
                result = WikiIngestor(svc, idx, llm).ingest(source, title)
        else:
            result = WikiIngestor(svc, idx, llm).ingest(source, title)

        if json_out:
            import json

            typer.echo(json.dumps(result.model_dump(), indent=2, default=str))
            return

        table = Table(title=f"Wiki Ingest — {result.source_title}", show_header=True)
        table.add_column("Field", style="bold")
        table.add_column("Value")
        table.add_row("Source", result.source_path)
        table.add_row("Title", result.source_title)
        table.add_row("Pages created", ", ".join(result.pages_created) or "—")
        table.add_row("Pages updated", ", ".join(result.pages_updated) or "—")
        table.add_row("Entities", ", ".join(result.entities_found) or "—")
        table.add_row("Concepts", ", ".join(result.concepts_found) or "—")
        table.add_row("LLM calls", str(result.llm_calls))
        table.add_row("Duration", f"{result.duration_s}s")
        console.print(table)
        console.print(f"\n[green]Wiki updated.[/green] Browse: [cyan]{wiki_dir}[/cyan]")

    # ------------------------------------------------------------------
    # sb wiki query "<question>"
    # ------------------------------------------------------------------

    @app.command("query")
    def wiki_query(
        question: str = typer.Argument(..., help="Question to answer from the wiki"),
        file: bool = typer.Option(False, "--file", "-f", help="File answer back into the wiki"),
        provider: Optional[str] = typer.Option(None, "--provider", "-p", help="LLM provider name"),
        model: Optional[str] = typer.Option(None, "--model", "-m", help="LLM model name"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Answer a question by searching and synthesising wiki pages.

        Use --file to save the answer as a new wiki page.

        Examples:
          sb wiki query "What is the transformer architecture?"
          sb wiki query "Compare BERT and GPT" --file
        """
        from brain.config import get_settings
        from brain.wiki import WikiIndex, WikiQuerier, WikiService

        settings = get_settings()
        wiki_dir = _get_wiki_dir(settings)
        svc = WikiService(wiki_dir)
        idx = WikiIndex(wiki_dir)
        llm = _make_provider(settings, provider, model)

        if not json_out:
            with console.status(
                "[cyan]Searching wiki and synthesising answer…[/cyan]", spinner="dots"
            ):
                result = WikiQuerier(svc, idx, llm).query(question, file_answer=file)
        else:
            result = WikiQuerier(svc, idx, llm).query(question, file_answer=file)

        if json_out:
            import json

            typer.echo(json.dumps(result.model_dump(), indent=2, default=str))
            return

        console.print(
            Panel(
                Markdown(result.answer),
                title=f"[bold]Q: {question[:80]}[/bold]",
                border_style="blue",
            )
        )
        if result.pages_consulted:
            console.print(f"[dim]Pages consulted: {', '.join(result.pages_consulted)}[/dim]")
        if result.filed_as:
            console.print(f"[green]Answer filed as:[/green] {result.filed_as}")

    # ------------------------------------------------------------------
    # sb wiki lint
    # ------------------------------------------------------------------

    @app.command("lint")
    def wiki_lint(
        fix: bool = typer.Option(
            False,
            "--fix",
            help="Apply safe repairs after linting (LLM-planned when a provider is available).",
        ),
        no_llm: bool = typer.Option(
            False, "--no-llm", help="Skip LLM-based checks (structural only)"
        ),
        provider: Optional[str] = typer.Option(None, "--provider", "-p", help="LLM provider name"),
        model: Optional[str] = typer.Option(None, "--model", "-m", help="LLM model name"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Health-check the wiki: orphans, missing pages, contradictions, gaps.

        Examples:
          sb wiki lint
          sb wiki lint --no-llm
          sb wiki lint --fix
        """
        from brain.config import get_settings
        from brain.wiki import WikiIndex, WikiLinter, WikiService

        settings = get_settings()
        wiki_dir = _get_wiki_dir(settings)
        svc = WikiService(wiki_dir)
        idx = WikiIndex(wiki_dir)
        llm = None if no_llm else _make_provider(settings, provider, model)

        status_msg = (
            "[cyan]Linting wiki…[/cyan]" if not fix else "[cyan]Linting and repairing wiki…[/cyan]"
        )
        with console.status(status_msg, spinner="dots"):
            result = WikiLinter(svc, idx, llm).lint(auto_fix=fix)

        if json_out:
            import json

            typer.echo(json.dumps(result.model_dump(), indent=2, default=str))
            return

        status = "[green]Healthy[/green]" if result.healthy else "[red]Issues found[/red]"
        console.print(f"\nWiki health: {status} ({result.total_pages} pages)\n")

        if not result.issues:
            console.print("[green]No issues found.[/green]")
            return

        _SEVERITY_STYLE = {"error": "red", "warning": "yellow", "info": "blue"}
        for issue in result.issues:
            style = _SEVERITY_STYLE.get(issue.severity, "white")
            label = f"[{style}]{issue.severity.upper()}[/{style}]"
            page_str = f" ({issue.page})" if issue.page else ""
            console.print(f"  {label} [{issue.kind}]{page_str} {issue.detail}")

        if result.suggestions:
            console.print("\n[bold]Suggestions:[/bold]")
            for s in result.suggestions:
                console.print(f"  • {s}")

        if result.repair_actions:
            console.print("\n[bold]Repairs Applied:[/bold]")
            for action in result.repair_actions:
                console.print(f"  • {action}")

    # ------------------------------------------------------------------
    # sb wiki list
    # ------------------------------------------------------------------

    @app.command("list")
    def wiki_list(
        page_type: Optional[str] = typer.Option(
            None, "--type", "-t", help="Filter by type: entity|concept|source|synthesis|answer"
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """List all pages in the wiki."""
        from brain.config import get_settings
        from brain.wiki import WikiPageType, WikiService

        settings = get_settings()
        wiki_dir = _get_wiki_dir(settings)
        svc = WikiService(wiki_dir)

        pages = list(svc.all_pages())
        if page_type:
            try:
                pt = WikiPageType(page_type)
                pages = [p for p in pages if p.page_type == pt]
            except ValueError:
                console.print(
                    f"[red]Unknown type '{page_type}'. Use: entity, concept, source, synthesis, answer[/red]"  # noqa: E501
                )
                raise typer.Exit(1)

        if json_out:
            import json

            data = [
                {
                    "slug": p.slug,
                    "title": p.title,
                    "type": p.page_type.value,
                    "updated": p.updated_at.isoformat(),
                }
                for p in pages
            ]
            typer.echo(json.dumps(data, indent=2))
            return

        if not pages:
            console.print("[dim]No pages found. Run `sb wiki ingest` first.[/dim]")
            return

        table = Table(title=f"Wiki Pages ({len(pages)})", show_header=True)
        table.add_column("Type", style="dim")
        table.add_column("Title")
        table.add_column("Slug", style="dim")
        table.add_column("Updated", style="dim")

        _TYPE_STYLE = {
            "entity": "cyan",
            "concept": "green",
            "source": "yellow",
            "synthesis": "magenta",
            "answer": "blue",
        }
        for page in sorted(pages, key=lambda p: (p.page_type.value, p.title.lower())):
            style = _TYPE_STYLE.get(page.page_type.value, "white")
            table.add_row(
                f"[{style}]{page.page_type.value}[/{style}]",
                page.title,
                page.slug,
                page.updated_at.strftime("%Y-%m-%d"),
            )
        console.print(table)

    # ------------------------------------------------------------------
    # sb wiki show <slug>
    # ------------------------------------------------------------------

    @app.command("show")
    def wiki_show(
        slug: str = typer.Argument(..., help="Page slug"),
        raw: bool = typer.Option(False, "--raw", help="Show raw markdown (no rendering)"),
    ) -> None:
        """Show a wiki page."""
        from brain.config import get_settings
        from brain.wiki import WikiService

        settings = get_settings()
        wiki_dir = _get_wiki_dir(settings)
        svc = WikiService(wiki_dir)

        page = svc.read(slug)
        if page is None:
            console.print(f"[red]Page not found: {slug}[/red]")
            raise typer.Exit(1)

        if raw:
            console.print(page.body)
            return

        meta = f"type={page.page_type.value} | tags={', '.join(page.tags) or '—'} | updated={page.updated_at.strftime('%Y-%m-%d')}"  # noqa: E501
        console.print(
            Panel(
                Markdown(page.body),
                title=f"[bold]{page.title}[/bold]",
                subtitle=f"[dim]{meta}[/dim]",
                border_style="cyan",
            )
        )

    # ------------------------------------------------------------------
    # sb wiki stats
    # ------------------------------------------------------------------

    @app.command("stats")
    def wiki_stats(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show wiki statistics."""
        from brain.config import get_settings
        from brain.wiki import WikiPageType, WikiService

        settings = get_settings()
        wiki_dir = _get_wiki_dir(settings)
        svc = WikiService(wiki_dir)

        pages = list(svc.all_pages())
        counts = {pt.value: 0 for pt in WikiPageType}
        for p in pages:
            counts[p.page_type.value] += 1

        if json_out:
            import json

            typer.echo(
                json.dumps(
                    {"total": len(pages), "by_type": counts, "wiki_dir": str(wiki_dir)}, indent=2
                )
            )
            return

        console.print(
            Panel(
                f"[bold]Wiki:[/bold] {wiki_dir}\n\n"
                + "\n".join(f"  [cyan]{pt}[/cyan]: {n}" for pt, n in counts.items())
                + f"\n\n[bold]Total:[/bold] {len(pages)} pages",
                title="Wiki Stats",
                border_style="cyan",
            )
        )

    # ------------------------------------------------------------------
    # sb wiki graph
    # ------------------------------------------------------------------

    @app.command("graph")
    def wiki_graph(
        god_nodes: int = typer.Option(5, "--god-nodes", "-g", help="Number of god nodes to show"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Analyse the wiki as a knowledge graph.

        Shows: node/edge counts, communities, god nodes (most connected pages),
        surprising cross-community connections, and suggested questions.

        Examples:
          sb wiki graph
          sb wiki graph --god-nodes 10
          sb wiki graph --json
        """
        from brain.config import get_settings
        from brain.wiki import WikiGraph, WikiService

        settings = get_settings()
        wiki_dir = _get_wiki_dir(settings)
        svc = WikiService(wiki_dir)

        pages = list(svc.all_pages())
        if not pages:
            console.print("[dim]No pages found. Run `sb wiki ingest` first.[/dim]")
            raise typer.Exit(0)

        with console.status("[cyan]Building wiki graph…[/cyan]", spinner="dots"):
            wg = WikiGraph(svc)
            G = wg.build()
            communities = wg.communities(G)
            wg.assign_communities(G, communities)
            stats = wg.stats(G, communities)
            stats["god_nodes"] = wg.god_nodes(G, top_n=god_nodes)

        if json_out:
            import json

            typer.echo(json.dumps(stats, indent=2, default=str))
            return

        from rich.table import Table

        console.print(f"\n[bold]Wiki Knowledge Graph[/bold] — {wiki_dir}\n")
        console.print(
            f"  [cyan]{stats['total_pages']}[/cyan] pages  "
            f"[cyan]{stats['total_edges']}[/cyan] edges  "
            f"[cyan]{stats['num_communities']}[/cyan] communities\n"
        )

        if stats["god_nodes"]:
            t = Table(title="God Nodes (most connected)", show_header=True)
            t.add_column("Page", style="bold")
            t.add_column("Type", style="dim")
            t.add_column("Connections", justify="right")
            for gn in stats["god_nodes"]:
                _TYPE_STYLE = {
                    "entity": "cyan",
                    "concept": "green",
                    "source": "yellow",
                    "synthesis": "magenta",
                    "answer": "blue",
                }
                style = _TYPE_STYLE.get(gn["type"], "white")
                t.add_row(
                    gn["title"],
                    f"[{style}]{gn['type']}[/{style}]",
                    str(gn["connections"]),
                )
            console.print(t)

        if stats["surprising_connections"]:
            console.print("\n[bold]Surprising Cross-Community Links:[/bold]")
            for sc in stats["surprising_connections"]:
                console.print(
                    f"  [cyan]{sc['source_title']}[/cyan] ({sc['source_type']}) ↔ "
                    f"[green]{sc['target_title']}[/green] ({sc['target_type']})"
                )

        if stats["suggested_questions"]:
            console.print("\n[bold]Suggested Questions:[/bold]")
            for q in stats["suggested_questions"]:
                console.print(f"  • {q['question']}")
                console.print(f"    [dim]{q['why']}[/dim]")

        if stats["isolated_pages"]:
            console.print(
                f"\n[yellow]{len(stats['isolated_pages'])} isolated page(s) "
                f"(no connections):[/yellow] " + ", ".join(stats["isolated_pages"][:5])
            )

    # ------------------------------------------------------------------
    # sb wiki compare <slug-a> <slug-b>
    # ------------------------------------------------------------------

    @app.command("compare")
    def wiki_compare(
        slug_a: str = typer.Argument(..., help="First page slug (or title)"),
        slug_b: str = typer.Argument(..., help="Second page slug (or title)"),
        provider: Optional[str] = typer.Option(None, "--provider", "-p", help="LLM provider name"),
        model: Optional[str] = typer.Option(None, "--model", "-m", help="LLM model name"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Compare two wiki topics using graph context and LLM synthesis.

        Finds the graph distance and shared context between the two pages,
        then synthesises a structured comparison.

        Examples:
          sb wiki compare bert gpt
          sb wiki compare transformer-architecture attention-mechanism
        """
        from brain.config import get_settings
        from brain.wiki import WikiCompareResult, WikiGraph, WikiService
        from brain.wiki.prompts import COMPARE_PAGES, WIKI_SYSTEM

        settings = get_settings()
        wiki_dir = _get_wiki_dir(settings)
        svc = WikiService(wiki_dir)
        llm = _make_provider(settings, provider, model)

        page_a = svc.read(slug_a) or svc.read(svc.slugify(slug_a))
        page_b = svc.read(slug_b) or svc.read(svc.slugify(slug_b))

        if page_a is None:
            console.print(f"[red]Page not found: {slug_a}[/red]")
            raise typer.Exit(1)
        if page_b is None:
            console.print(f"[red]Page not found: {slug_b}[/red]")
            raise typer.Exit(1)

        with console.status(
            "[cyan]Building graph and synthesising comparison…[/cyan]", spinner="dots"
        ):
            wg = WikiGraph(svc)
            G = wg.build()
            communities = wg.communities(G)
            wg.assign_communities(G, communities)

            dist = wg.shortest_path_length(G, page_a.slug, page_b.slug)
            shared = wg.shared_neighbors(G, page_a.slug, page_b.slug)

            # Gather context: both pages + shared neighbours + BFS expansion
            context_slugs = [page_a.slug, page_b.slug] + shared[:4]
            expanded = wg.bfs_neighborhood(G, [page_a.slug, page_b.slug], depth=1)
            for s in expanded:
                if s not in context_slugs:
                    context_slugs.append(s)
            context_slugs = context_slugs[:8]

            pages_read: list[tuple[str, str, str]] = []
            for slug in context_slugs:
                p = svc.read(slug)
                if p:
                    pages_read.append((p.slug, p.title, p.body[:2000]))

            wiki_context = "\n\n---\n\n".join(
                f"### {title} (slug: {s})\n\n{body}" for s, title, body in pages_read
            )
            shared_titles = []
            for s in shared[:4]:
                p = svc.read(s)
                if p:
                    shared_titles.append(p.title)

            dist_str = str(dist) if dist is not None else "disconnected"
            prompt = COMPARE_PAGES.format(
                title_a=page_a.title,
                title_b=page_b.title,
                graph_distance=dist_str,
                shared_neighbors=", ".join(shared_titles) or "none",
                wiki_context=wiki_context,
            )
            result_text = llm.generate(
                messages=[{"role": "user", "content": WIKI_SYSTEM + "\n\n" + prompt}],
                tools=[],
                tool_choice="none",
                timeout_s=90,
            ).text.strip()

        result = WikiCompareResult(
            slug_a=page_a.slug,
            title_a=page_a.title,
            slug_b=page_b.slug,
            title_b=page_b.title,
            graph_distance=dist,
            shared_neighbors=shared[:4],
            comparison=result_text,
            pages_consulted=[s for s, _, _ in pages_read],
        )

        if json_out:
            import json

            typer.echo(json.dumps(result.model_dump(), indent=2, default=str))
            return

        from rich.markdown import Markdown
        from rich.panel import Panel

        console.print(
            Panel(
                Markdown(result.comparison),
                title=f"[bold]{page_a.title} vs {page_b.title}[/bold]",
                subtitle=(
                    f"[dim]graph distance: {dist_str}  |  "
                    f"shared context: {', '.join(shared_titles) or 'none'}[/dim]"
                ),
                border_style="blue",
            )
        )

    # ------------------------------------------------------------------
    # sb wiki synthesize
    # ------------------------------------------------------------------

    @app.command("synthesize")
    def wiki_synthesize(
        provider: Optional[str] = typer.Option(None, "--provider", "-p", help="LLM provider name"),
        model: Optional[str] = typer.Option(None, "--model", "-m", help="LLM model name"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Generate a synthesis page bridging the two most distinct wiki communities.

        Finds the most surprising cross-community connection and asks the LLM
        to produce a synthesis page that explains why those topics relate.
        The page is saved to the wiki as a synthesis type.

        Examples:
          sb wiki synthesize
        """
        from brain.config import get_settings
        from brain.wiki import WikiGraph, WikiPageType, WikiService
        from brain.wiki.prompts import SYNTHESIZE_CROSS_COMMUNITY, WIKI_SYSTEM

        settings = get_settings()
        wiki_dir = _get_wiki_dir(settings)
        svc = WikiService(wiki_dir)
        llm = _make_provider(settings, provider, model)

        pages = list(svc.all_pages())
        if len(pages) < 4:
            console.print(
                "[dim]Need at least 4 wiki pages to synthesize. Run `sb wiki ingest` first.[/dim]"
            )
            raise typer.Exit(0)

        with console.status(
            "[cyan]Analysing wiki graph and generating synthesis…[/cyan]", spinner="dots"
        ):
            wg = WikiGraph(svc)
            G = wg.build()
            communities = wg.communities(G)
            wg.assign_communities(G, communities)

            surprises = wg.surprising_connections(G, communities, top_n=1)
            if not surprises:
                console.print(
                    "[dim]No cross-community connections found yet. Ingest more sources to build richer links.[/dim]"  # noqa: E501
                )
                raise typer.Exit(0)

            bridge = surprises[0]
            cid_a = G.nodes.get(bridge["source_slug"], {}).get("community", 0)
            cid_b = G.nodes.get(bridge["target_slug"], {}).get("community", 0)

            community_a_slugs = communities.get(cid_a, [bridge["source_slug"]])
            community_b_slugs = communities.get(cid_b, [bridge["target_slug"]])

            label_a = bridge["source_title"]
            label_b = bridge["target_title"]

            # Gather page content from both communities (up to 4 each)
            context_slugs = community_a_slugs[:4] + community_b_slugs[:4]
            pages_read: list[tuple[str, str, str]] = []
            for slug in context_slugs:
                p = svc.read(slug)
                if p:
                    pages_read.append((p.slug, p.title, p.body[:2000]))

            wiki_context = "\n\n---\n\n".join(
                f"### {title}\n\n{body}" for _, title, body in pages_read
            )

            pages_a_str = ", ".join(
                f"[[{svc.read(s).title}]]" for s in community_a_slugs[:4] if svc.read(s)
            )
            pages_b_str = ", ".join(
                f"[[{svc.read(s).title}]]" for s in community_b_slugs[:4] if svc.read(s)
            )

            prompt = SYNTHESIZE_CROSS_COMMUNITY.format(
                label_a=label_a,
                label_b=label_b,
                pages_a=pages_a_str,
                pages_b=pages_b_str,
                title_a=label_a,
                title_b=label_b,
                wiki_context=wiki_context,
            )
            body = llm.generate(
                messages=[{"role": "user", "content": WIKI_SYSTEM + "\n\n" + prompt}],
                tools=[],
                tool_choice="none",
                timeout_s=120,
            ).text.strip()

            page = svc.create(
                f"Synthesis: {label_a} × {label_b}",
                WikiPageType.SYNTHESIS,
                body,
                tags=["synthesis", "cross-community"],
                sources=[bridge["source_slug"], bridge["target_slug"]],
            )

        if json_out:
            import json

            typer.echo(
                json.dumps(
                    {
                        "slug": page.slug,
                        "title": page.title,
                        "bridge": bridge,
                    },
                    indent=2,
                )
            )
            return

        from rich.markdown import Markdown
        from rich.panel import Panel

        console.print(
            Panel(
                Markdown(body[:2000] + ("…" if len(body) > 2000 else "")),
                title=f"[bold]Synthesis: {label_a} × {label_b}[/bold]",
                subtitle=f"[dim]Saved as: {page.slug}[/dim]",
                border_style="magenta",
            )
        )
        console.print(f"\n[green]Synthesis page saved:[/green] {page.slug}")

    # ------------------------------------------------------------------
    # sb wiki new <title>
    # ------------------------------------------------------------------

    @app.command("new")
    def wiki_new(
        title: str = typer.Argument(..., help="Page title"),
        page_type: str = typer.Option(
            "concept", "--type", "-t", help="Page type: entity|concept|synthesis"
        ),
        tags: Optional[str] = typer.Option(None, "--tags", help="Comma-separated tags"),
    ) -> None:
        """Create a blank wiki page manually."""
        from brain.config import get_settings
        from brain.wiki import WikiPageType, WikiService

        settings = get_settings()
        wiki_dir = _get_wiki_dir(settings)
        svc = WikiService(wiki_dir)

        try:
            pt = WikiPageType(page_type)
        except ValueError:
            console.print(f"[red]Unknown type '{page_type}'. Use: entity, concept, synthesis[/red]")
            raise typer.Exit(1)

        tag_list = [t.strip() for t in tags.split(",")] if tags else []
        body = f"# {title}\n\n*Add content here.*\n\n## Related\n\n## Sources\n"
        page = svc.create(title, pt, body, tags=tag_list)
        console.print(f"[green]Created:[/green] {page.slug}")
        console.print(f"[dim]{svc.page_path(page.slug, pt)}[/dim]")
