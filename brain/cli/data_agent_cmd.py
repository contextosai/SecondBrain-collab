"""CLI commands for the Data Agent (`sb data-agent`)."""

from __future__ import annotations

import json

import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table

from brain.readiness_guidance import offline_index_guidance, promoted_knowledge_guidance

console = Console()


def register(app: typer.Typer) -> None:
    @app.command("ask")
    def data_agent_ask(
        question: str = typer.Argument(..., help="Question to answer"),
        provider: str = typer.Option(
            None, "--provider", "-p", help="LLM provider (anthropic, ollama, …)"
        ),
        model: str = typer.Option(None, "--model", "-m", help="Model name override"),
        top_k: int = typer.Option(
            12, "--top-k", "-k", help="Maximum runtime context items to retrieve"
        ),
        token_budget: int = typer.Option(3600, "--budget", help="Token budget for context"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON result"),
        show_debug: bool = typer.Option(False, "--debug", help="Show debug info"),
        no_sql: bool = typer.Option(False, "--no-sql", help="Skip SQL execution even if detected"),
        agentic: bool = typer.Option(
            True,
            "--agentic/--no-agentic",
            help="Enable agentic planning/execution loop (default: on)",
        ),
        max_iterations: int = typer.Option(
            2,
            "--max-iterations",
            min=1,
            max=4,
            help="Maximum planner/repair iterations for agentic mode",
        ),
        llm_intent: bool = typer.Option(
            True,
            "--llm-intent/--heuristic-intent",
            help="Use LLM-assisted hybrid intent classification",
        ),
    ) -> None:
        """Advanced question-answering interface with full context, planning, and debug detail.

        The Data Agent automatically:
        \\b
        - Classifies your question (sql / workflow / synthesis / code)
        - Retrieves compiled runtime context from promoted knowledge first, then bounded backfill
        - Executes SQL via ExecutionGuard when data questions are detected
        - Runs registered workflows when requested
        - Synthesizes a grounded answer citing all sources
        """
        from brain.cli._factory import get_event_log
        from brain.config import get_settings
        from brain.data_agent import DataAgent

        settings = get_settings()
        event_log = get_event_log()

        agent = DataAgent(
            settings=settings,
            event_log=event_log,
            provider_name=provider,
            model=model,
            top_k=top_k,
            token_budget=token_budget,
            agentic_mode="on" if agentic else "off",
            max_iterations=max_iterations,
            llm_intent=llm_intent,
        )

        with console.status("[bold green]Thinking…[/bold green]"):
            result = agent.answer(question)

        if json_out:
            typer.echo(json.dumps(result.to_dict(), indent=2, default=str))
            return

        intent_colour = {
            "sql": "yellow",
            "workflow": "cyan",
            "synthesis": "green",
            "code": "blue",
        }.get(result.intent, "white")
        console.print(
            f"[dim]Intent:[/dim] [{intent_colour}]{result.intent}[/{intent_colour}] "
            f"(confidence={result.confidence:.0%}, strategy={result.intent_strategy})"
        )
        if result.workflow_id:
            console.print(f"[dim]Workflow target:[/dim] {result.workflow_id}")

        # ---- Rich display ------------------------------------------------
        console.print(Panel(f"[bold]{question}[/bold]", title="Question", border_style="blue"))

        console.print()
        console.print(Markdown(result.answer))
        console.print()

        # Meta table
        meta = Table.grid(padding=(0, 2))
        meta.add_column(style="dim")
        meta.add_column()
        meta.add_row("Run ID", result.run_id)
        meta.add_row("Intent", result.intent)
        meta.add_row("Intent strategy", result.intent_strategy)
        meta.add_row("Confidence", f"{result.confidence:.0%}")
        analysis_type = str((result.semantic_plan or {}).get("analysis_type") or "unknown")
        meta.add_row("Analysis type", analysis_type)
        meta.add_row("Agentic", "yes" if result.agentic else "no")
        meta.add_row("Iterations", str(result.iterations))
        meta.add_row("Runtime context", str(result.context_items_used))
        if result.sql_executed:
            meta.add_row("Data rows", str(result.data_rows))
        if result.workflow_run:
            meta.add_row("Workflow", result.workflow_id or "auto-selected")
        if result.anomalies:
            meta.add_row("Anomalies", ", ".join(result.anomalies[:3]))
        if result.corrections:
            meta.add_row("Auto-corrections", str(len(result.corrections)))
        console.print(meta)

        # Transparency: plan + assumptions
        if result.plan:
            console.print(f"\n[dim]Plan:[/dim] [dim]{result.plan}[/dim]")
        if result.assumptions:
            console.print("\n[yellow]Assumptions:[/yellow]")
            for a in result.assumptions:
                console.print(f"  [yellow]⚠[/yellow] [dim]{a}[/dim]")
        if result.corrections:
            console.print("\n[cyan]Auto-corrections applied:[/cyan]")
            for c in result.corrections[:3]:
                reason = c.get("reason", "unknown")
                action = c.get("action", "")
                console.print(f"  [cyan]✎[/cyan] [dim]{reason}: {action}[/dim]")
        if result.verification_checks:
            console.print("\n[dim]Verification:[/dim]")
            for check in result.verification_checks[:5]:
                console.print(
                    f"  [dim]• {check.get('name')} = {check.get('status')} "
                    f"({check.get('detail', '')})[/dim]"
                )
        if result.suggested_actions:
            console.print("\n[dim]Suggested actions:[/dim]")
            for action in result.suggested_actions[:3]:
                console.print(f"  [dim]• {action.get('label')} — {action.get('reason', '')}[/dim]")

        # Sources
        if result.sources:
            console.print("\n[dim]Sources:[/dim]")
            for src in result.sources[:8]:
                console.print(f"  [dim]• {src}[/dim]")
            if len(result.sources) > 8:
                console.print(f"  [dim]… and {len(result.sources) - 8} more[/dim]")

        # "Save this learning?" prompt when corrections were applied
        if result.corrections and not no_sql:
            console.print(
                "\n[dim]Auto-corrections were applied. "
                "Run [bold]sb data-agent save-learning[/bold] to persist them as memory.[/dim]"
            )

        # Debug info
        if show_debug:
            console.print("\n[dim]Debug:[/dim]")
            console.print(json.dumps(result.debug, indent=2, default=str))

    @app.command("save-learning")
    def data_agent_save_learning(
        content: str = typer.Argument(..., help="Learning/correction to save"),
        scope: str = typer.Option(
            "global",
            "--scope",
            "-s",
            help="Memory scope: global (shared) or personal (session-bound)",
        ),
        category: str = typer.Option(
            "data_agent.correction",
            "--category",
            "-c",
            help="Memory category tag (e.g. data_agent.correction, query.pattern)",
        ),
    ) -> None:
        """Save a correction or learning to the memory system.

        Global scope: shared across all sessions (corrections, definitions, edge cases).
        Personal scope: session-specific preferences.

        Examples::

        \\b
            sb data-agent save-learning "Always filter status='completed' in events queries"
            sb data-agent save-learning "My project uses UTC dates" --scope personal
        """
        from brain.cli._factory import get_event_log
        from brain.config import get_settings
        from brain.data_agent import DataAgent

        settings = get_settings()
        event_log = get_event_log()
        agent = DataAgent(settings=settings, event_log=event_log)

        ok = agent.save_learning(content, category=category, scope=scope)
        if ok:
            console.print(
                f"[green]✓[/green] Saved to [{scope}] memory "
                f"(category: [cyan]{scope}.{category}[/cyan])"
            )
            console.print(
                "[dim]This will be retrieved automatically in future Data Agent queries.[/dim]"
            )
        else:
            console.print("[red]Failed to save — is memory enabled? Check sb doctor[/red]")
            raise typer.Exit(1)

    @app.command("plan")
    def data_agent_plan(
        question: str = typer.Argument(..., help="Question to inspect"),
    ) -> None:
        """Show the execution plan without running it.

        Displays intent classification, matched subsystems, and runtime-context preview.
        """
        from brain.cli._factory import get_event_log
        from brain.config import get_settings
        from brain.data_agent import DataAgent, classify_query

        settings = get_settings()
        event_log = get_event_log()

        classified = classify_query(question)
        agent = DataAgent(
            settings=settings,
            event_log=event_log,
            agentic_mode="off",
            llm_intent=False,
        )
        semantic_plan = agent._resolve_semantics(question, classified)

        console.print(Panel(f"[bold]{question}[/bold]", title="Plan Preview", border_style="cyan"))
        console.print()

        plan_table = Table("Field", "Value", show_header=False, box=None, padding=(0, 2))
        plan_table.add_row("[bold]Intent[/bold]", classified.intent.value)
        plan_table.add_row("[bold]Confidence[/bold]", f"{classified.confidence:.0%}")
        if classified.workflow_id:
            plan_table.add_row("[bold]Workflow ID[/bold]", classified.workflow_id)
        if classified.signals:
            plan_table.add_row("[bold]Signals[/bold]", str(classified.signals[:3]))
        plan_table.add_row("[bold]Analysis[/bold]", semantic_plan.analysis_type)
        plan_table.add_row("[bold]Audience[/bold]", semantic_plan.audience)
        if semantic_plan.metrics:
            plan_table.add_row("[bold]Metrics[/bold]", ", ".join(semantic_plan.metrics))
        if semantic_plan.dimensions:
            plan_table.add_row("[bold]Dimensions[/bold]", ", ".join(semantic_plan.dimensions))
        if semantic_plan.candidate_sources:
            plan_table.add_row("[bold]Sources[/bold]", ", ".join(semantic_plan.candidate_sources))
        console.print(plan_table)

        console.print("\n[bold]Steps that would execute:[/bold]")
        steps = [
            "1. Resolve semantic frame (analysis type, metrics, dimensions, time window, candidate datasets)",  # noqa: E501
            "2. Fetch compiled runtime context (promoted knowledge first, offline-index/evidence backfill as needed)",  # noqa: E501
        ]
        if classified.intent.value == "sql":
            steps.append(
                "3. Inspect candidate datasets and generate/execute SQL via ExecutionGuard"
            )
            steps.append(
                "4. Run verification checks (reconciliation, anomaly review, source match)"
            )
        elif classified.intent.value == "workflow":
            wid = classified.workflow_id or "auto-detect"
            steps.append(f"3. Run workflow '{wid}' via WorkflowRunner")
        elif classified.intent.value == "code":
            steps.append("3. Prioritize code-enriched runtime context and relevant subsystem hints")
        steps.append("5. Route to relevant subsystems via CodifiedContextService")
        steps.append("6. Synthesize grounded answer via LLM")
        steps.append("7. Return result with citations and confidence")
        for step in steps:
            console.print(f"  [dim]{step}[/dim]")

        # Try subsystem hints
        try:
            from brain.context.codified_context import CodifiedContextService

            registry_path = settings.paths.state_dir.parent / "ops" / "context_registry.yaml"
            if registry_path.exists():
                svc = CodifiedContextService(registry_path=registry_path)
                matches = svc.find_relevant_context(question, top_k=3)
                if matches:
                    console.print("\n[bold]Matched subsystems:[/bold]")
                    for m in matches:
                        console.print(f"  [cyan]{m.subsystem_id}[/cyan] score={m.score:.1f}")
        except Exception:
            pass

        console.print("\n[dim]Run [bold]sb data-agent ask[/bold] to execute this plan.[/dim]")

    @app.command("status")
    def data_agent_status() -> None:
        """Show advanced answer-path readiness: promoted knowledge, index, provider, and memory."""
        from brain.config import get_settings
        from brain.runtime.readiness import (
            collect_cli_readiness,
            context_index_layers,
            default_synthesis_provider_status,
        )

        settings = get_settings()
        readiness = collect_cli_readiness()

        status_table = Table("Component", "Status", "Detail", title="Data Agent Status")

        if readiness.promoted_knowledge_ready:
            status_table.add_row(
                "Promoted knowledge",
                "[green]ready[/green]",
                f"{readiness.promoted_knowledge_count} promoted records",
            )
        else:
            status_table.add_row(
                "Promoted knowledge",
                "[yellow]empty[/yellow]",
                promoted_knowledge_guidance(),
            )

        # Offline context index
        offline_layers = context_index_layers(settings.paths.db_path)
        layer_str = ", ".join(f"{layer}={count}" for layer, count in offline_layers)
        status_table.add_row(
            "Offline context index",
            "[green]ready[/green]" if readiness.context_index_ready else "[yellow]empty[/yellow]",
            (
                f"{readiness.context_item_count} items ({layer_str})"
                if readiness.context_index_ready and layer_str
                else (
                    f"{readiness.context_item_count} items"
                    if readiness.context_index_ready
                    else offline_index_guidance()
                )
            ),
        )

        # LLM provider
        provider_name, provider_ready, provider_detail = default_synthesis_provider_status(settings)
        if provider_ready:
            status_table.add_row(
                "LLM Provider",
                "[green]configured[/green]",
                provider_detail,
            )
        else:
            status_table.add_row(
                "LLM Provider",
                "[red]unavailable[/red]" if provider_name else "[yellow]not set[/yellow]",
                provider_detail,
            )

        # Workflow registry
        try:
            from brain.workflows import WorkflowRegistry

            registry = WorkflowRegistry(settings=settings, db_path=settings.paths.db_path)
            wfs = registry.list_workflows()
            status_table.add_row(
                "Workflows",
                "[green]ready[/green]",
                f"{len(wfs)} enabled",
            )
        except Exception as exc:
            status_table.add_row("Workflows", "[yellow]none[/yellow]", str(exc)[:80])

        # Memory
        mem_status = "[green]enabled[/green]" if settings.memory.enabled else "[dim]disabled[/dim]"
        status_table.add_row("Memory", mem_status, "long_term_memories")

        # Execution guard
        status_table.add_row(
            "ExecutionGuard",
            "[green]ready[/green]",
            "anomaly detection + auto-correction",
        )

        console.print(status_table)
        console.print('\n[dim]Run [bold]sb data-agent ask "<question>"[/bold] to query.[/dim]')
