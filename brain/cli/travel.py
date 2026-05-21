"""CLI commands for the cognitive travel system."""

from __future__ import annotations

import importlib
import json
import logging
from pathlib import Path
from typing import Any

import typer
from rich.console import Console
from rich.table import Table

from brain.interactive_prompt import prompt_multiline, prompt_text
from brain.providers.setup_hints import provider_setup_hint

logger = logging.getLogger(__name__)


def _json_output(data: object) -> None:
    typer.echo(json.dumps(data, indent=2, default=str))


def _render_ota_payload(
    console: Console, payload: dict[str, object], *, debug_sections: bool = False
) -> None:
    console.print(f"\n[bold green]{payload.get('summary', 'Travel plan ready')}[/bold green]")
    stage = str(payload.get("journey_stage", ""))
    if stage:
        console.print(f"[bold]Journey Stage:[/bold] {stage}")

    compare_sets = payload.get("compare_sets", [])
    if isinstance(compare_sets, list):
        for item in compare_sets:
            if not isinstance(item, dict):
                continue
            offers = item.get("offers", [])
            if not isinstance(offers, list) or not offers:
                continue
            lob = str(item.get("lob", "travel"))
            table = Table(title=f"{lob.title()} Compare Set ({len(offers)})")
            table.add_column("#", justify="right", style="dim")
            table.add_column("Offer", style="green", max_width=44)
            table.add_column("Provider", style="cyan", max_width=22)
            table.add_column("Price", justify="right")
            table.add_column("Score", justify="right")
            table.add_column("Refundable", justify="right")
            for idx, offer in enumerate(offers, start=1):
                if not isinstance(offer, dict):
                    continue
                table.add_row(
                    str(idx),
                    str(offer.get("title", ""))[:44],
                    str(offer.get("provider", ""))[:22],
                    f"{offer.get('currency', 'INR')} {float(offer.get('total_price', 0) or 0):.0f}",
                    f"{float(offer.get('score', 0) or 0):.3f}",
                    "yes" if bool(offer.get("refundable", False)) else "no",
                )
            console.print(table)

    followups = payload.get("follow_up_questions", [])
    if isinstance(followups, list) and followups:
        console.print("[dim]Next questions:[/dim]")
        for question in followups[:6]:
            console.print(f"  - {question}")

    if bool(payload.get("approval_required", False)):
        approval_items = payload.get("approval_items", [])
        if isinstance(approval_items, list):
            console.print("[yellow]Approval required before side effects:[/yellow]")
            for item in approval_items:
                if isinstance(item, dict):
                    console.print(
                        f"  - {item.get('lob', '')}:{item.get('action', '')} -> {item.get('message', '')}"  # noqa: E501
                    )

    if debug_sections:
        for section in ("Content", "Context", "Composition", "Consideration"):
            if section in payload:
                console.print(f"[bold]{section}[/bold]")
                console.print(json.dumps(payload[section], indent=2, default=str))


def _load_evaluator(spec: str) -> Any:
    """Load evaluator class from module:Class spec and instantiate it."""

    module_name, _, class_name = spec.partition(":")
    if not module_name or not class_name:
        raise ValueError("evaluator must be in module:Class format")
    module = importlib.import_module(module_name)
    evaluator_cls = getattr(module, class_name, None)
    if evaluator_cls is None:
        raise ValueError(f"evaluator class not found: {spec}")
    evaluator = evaluator_cls()
    if not hasattr(evaluator, "evaluate"):
        raise ValueError(f"evaluator does not implement evaluate(): {spec}")
    return evaluator


def register(app: typer.Typer) -> None:
    """Register travel sub-commands on the given Typer app."""

    evolve_app = typer.Typer(help="Mind Evolution + RCC search for travel tasks.")
    app.add_typer(evolve_app, name="evolve")

    @evolve_app.command("run")
    def evolve_run_command(
        ctx: typer.Context,
        task: Path = typer.Option(
            ...,
            "--task",
            exists=True,
            file_okay=True,
            dir_okay=False,
            readable=True,
            resolve_path=True,
            help="Path to task JSON file.",
        ),
        evaluator: str = typer.Option(
            "brain.travel.evolution.evaluator:ToyItineraryEvaluator",
            "--evaluator",
            help="Evaluator class in module:Class format.",
        ),
        llm_backend: str = typer.Option(
            "default",
            "--llm-backend",
            help="LLM backend: default|toy.",
        ),
        output_dir: Path | None = typer.Option(
            None,
            "--output-dir",
            file_okay=False,
            resolve_path=True,
            help="Optional output directory for run artifacts.",
        ),
        dump_pop: bool = typer.Option(False, "--dump-pop", help="Write full population dump."),
        n_gens: int = typer.Option(10, "--n-gens"),
        n_island: int = typer.Option(4, "--n-island"),
        n_convs: int = typer.Option(5, "--n-convs"),
        n_seq: int = typer.Option(4, "--n-seq"),
        n_reset_interval: int = typer.Option(3, "--n-reset-interval"),
        n_reset: int = typer.Option(2, "--n-reset"),
        n_top: int = typer.Option(5, "--n-top"),
        n_candidate: int = typer.Option(15, "--n-candidate"),
        n_parent: int = typer.Option(5, "--n-parent"),
        pr_no_parents: float = typer.Option(1.0 / 6.0, "--pr-no-parents"),
        n_emigrate: int = typer.Option(5, "--n-emigrate"),
        n_retries: int = typer.Option(5, "--n-retries"),
        selection_temperature: float = typer.Option(1.0, "--selection-temperature"),
        reset_strategy: str = typer.Option("llm_diverse", "--reset-strategy"),
        population_cap: int = typer.Option(0, "--population-cap"),
        serial: bool = typer.Option(False, "--serial", help="Run island conversations serially."),
        random_seed: int = typer.Option(0, "--random-seed"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """Run travel Mind Evolution on a JSON task using selected evaluator."""
        from brain.cli._factory import _ensure_initialized, get_event_log
        from brain.travel.evolution import (
            MindEvolutionConfig,
            MindEvolutionRunner,
            ToyHeuristicLLM,
            build_default_llm,
        )
        from brain.travel.evolution.persistence import (
            ensure_run_dir,
            write_best_solution,
            write_population_dump,
            write_run_stats,
            write_trace_events,
        )

        settings = _ensure_initialized()
        try:
            task_payload = json.loads(task.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise typer.BadParameter(f"unable to read task JSON: {exc}") from exc
        if not isinstance(task_payload, dict):
            raise typer.BadParameter("task JSON must be an object")

        evaluator_obj = _load_evaluator(evaluator)

        llm_mode = llm_backend.strip().lower()
        if llm_mode == "toy":
            llm = ToyHeuristicLLM()
        elif llm_mode == "default":
            llm = build_default_llm()
        else:
            raise typer.BadParameter("llm-backend must be one of: default, toy")

        try:
            config = MindEvolutionConfig(
                n_gens=n_gens,
                n_island=n_island,
                n_convs=n_convs,
                n_seq=n_seq,
                n_reset_interval=n_reset_interval,
                n_reset=n_reset,
                n_top=n_top,
                n_candidate=n_candidate,
                n_parent=n_parent,
                pr_no_parents=pr_no_parents,
                n_emigrate=n_emigrate,
                n_retries=n_retries,
                selection_temperature=selection_temperature,
                reset_strategy=str(reset_strategy),
                population_cap=population_cap if population_cap > 0 else None,
                serial=serial,
                random_seed=random_seed,
            )
            config.validate()
        except ValueError as exc:
            raise typer.BadParameter(str(exc)) from exc

        runner = MindEvolutionRunner(
            llm=llm,
            evaluator=evaluator_obj,
            config=config,
            event_log=get_event_log(),
        )
        best, stats, islands = runner.run(task_payload)

        base_dir = output_dir or (settings.paths.state_dir / "travel_evolution_runs")
        run_dir = ensure_run_dir(base_dir, runner.run_id)
        best_path = write_best_solution(run_dir, best)
        stats_path = write_run_stats(run_dir, stats)
        trace_path = write_trace_events(run_dir, runner.trace_events)
        pop_path = write_population_dump(run_dir, islands) if dump_pop else None

        payload = {
            "run_id": runner.run_id,
            "solved": stats.solved,
            "success_generation": stats.success_generation,
            "best_candidate_id": best.candidate_id,
            "best_score": best.score,
            "run_dir": str(run_dir),
            "best_solution_path": str(best_path),
            "run_stats_path": str(stats_path),
            "trace_path": str(trace_path),
            "population_dump_path": str(pop_path) if pop_path else "",
        }
        if json_out or ctx.obj.get("json_mode"):
            _json_output(payload)
            return

        console = Console()
        console.print(f"[bold green]Mind Evolution run complete:[/bold green] {runner.run_id}")
        console.print(f"Solved: {stats.solved} | success_generation: {stats.success_generation}")
        console.print(f"Best score: {best.score:.4f} | candidate: {best.candidate_id}")
        console.print(f"Artifacts: {run_dir}")

    @evolve_app.command("demo")
    def evolve_demo_command(
        ctx: typer.Context,
        output_dir: Path | None = typer.Option(
            None,
            "--output-dir",
            file_okay=False,
            resolve_path=True,
            help="Optional output directory for run artifacts.",
        ),
        dump_pop: bool = typer.Option(False, "--dump-pop", help="Write full population dump."),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """Run deterministic toy travel evolution demo end-to-end."""
        from brain.cli._factory import _ensure_initialized, get_event_log
        from brain.travel.evolution import (
            MindEvolutionConfig,
            MindEvolutionRunner,
            ToyHeuristicLLM,
            ToyItineraryEvaluator,
        )
        from brain.travel.evolution.persistence import (
            ensure_run_dir,
            write_best_solution,
            write_population_dump,
            write_run_stats,
            write_trace_events,
        )

        settings = _ensure_initialized()
        task_payload: dict[str, Any] = {
            "required_cities": ["Goa", "Mumbai"],
            "allowed_cities": ["Goa", "Mumbai", "Pune", "Bengaluru"],
            "min_cities": 2,
            "max_cities": 3,
            "unique_cities": True,
            "min_total_days": 4,
            "max_total_days": 6,
        }
        config = MindEvolutionConfig(
            n_gens=4,
            n_island=2,
            n_convs=3,
            n_seq=2,
            n_reset_interval=3,
            n_reset=1,
            n_top=3,
            n_candidate=6,
            n_parent=3,
            n_emigrate=2,
            serial=True,
            random_seed=7,
        )
        config.validate()

        runner = MindEvolutionRunner(
            llm=ToyHeuristicLLM(),
            evaluator=ToyItineraryEvaluator(),
            config=config,
            event_log=get_event_log(),
        )
        best, stats, islands = runner.run(task_payload)

        base_dir = output_dir or (settings.paths.state_dir / "travel_evolution_runs")
        run_dir = ensure_run_dir(base_dir, runner.run_id)
        best_path = write_best_solution(run_dir, best)
        stats_path = write_run_stats(run_dir, stats)
        trace_path = write_trace_events(run_dir, runner.trace_events)
        pop_path = write_population_dump(run_dir, islands) if dump_pop else None

        payload = {
            "run_id": runner.run_id,
            "task": task_payload,
            "solved": stats.solved,
            "success_generation": stats.success_generation,
            "best_candidate_id": best.candidate_id,
            "best_score": best.score,
            "best_solution": best.solution_text,
            "run_dir": str(run_dir),
            "best_solution_path": str(best_path),
            "run_stats_path": str(stats_path),
            "trace_path": str(trace_path),
            "population_dump_path": str(pop_path) if pop_path else "",
        }
        if json_out or ctx.obj.get("json_mode"):
            _json_output(payload)
            return

        console = Console()
        console.print(f"[bold green]Mind Evolution demo complete:[/bold green] {runner.run_id}")
        console.print(f"Solved: {stats.solved} | success_generation: {stats.success_generation}")
        console.print(f"Best score: {best.score:.4f} | candidate: {best.candidate_id}")
        console.print(f"Best solution: {best.solution_text}")
        console.print(f"Artifacts: {run_dir}")

    # ── intents ────────────────────────────────────────────────────────

    @app.command("intents")
    def intents_command(
        ctx: typer.Context,
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """List all supported travel intents and metadata."""
        from brain.travel.intent_catalog import list_travel_intents

        intents = list_travel_intents()
        if json_out or ctx.obj.get("json_mode"):
            _json_output(intents)
            return

        console = Console()
        table = Table(title=f"Travel Intents ({len(intents)})")
        table.add_column("Intent", style="cyan", max_width=24)
        table.add_column("Category", max_width=16)
        table.add_column("Risk", max_width=18)
        table.add_column("Required Slots", max_width=28)
        table.add_column("Summary", style="dim", max_width=48)
        for item in intents:
            slots = ", ".join(item.get("required_slots", [])) or "-"
            table.add_row(
                str(item.get("intent_id", "")),
                str(item.get("category", "")),
                str(item.get("risk_tier", "")),
                slots,
                str(item.get("description", "")),
            )
        console.print(table)

    # ── decisions ──────────────────────────────────────────────────────

    @app.command("decisions")
    def decisions_command(
        ctx: typer.Context,
        decision_type: str = typer.Option("", "--type", help="Optional decision type filter"),
        limit: int = typer.Option(20, "--limit", help="Maximum records"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """List persisted travel semantic decision records."""
        from brain.cli._factory import _ensure_initialized, get_event_log
        from brain.travel.decision_catalog import TravelDecisionCatalogService

        settings = _ensure_initialized()
        svc = TravelDecisionCatalogService(settings.paths.db_path, event_log=get_event_log())
        rows = svc.list(decision_type=decision_type.strip() or None, limit=max(1, int(limit)))

        if json_out or ctx.obj.get("json_mode"):
            _json_output(rows)
            return

        console = Console()
        if not rows:
            console.print("[dim]No travel decisions recorded yet.[/dim]")
            return
        table = Table(title=f"Travel Decisions ({len(rows)})")
        table.add_column("Decision ID", style="dim", max_width=18)
        table.add_column("Type", style="cyan", max_width=24)
        table.add_column("Intent", max_width=20)
        table.add_column("Chosen", max_width=32)
        table.add_column("Timestamp", max_width=24)
        for row in rows:
            table.add_row(
                str(row.get("decision_id", ""))[:18],
                str(row.get("decision_type", "")),
                str(row.get("intent_id", "")),
                ", ".join([str(v) for v in row.get("chosen", [])[:3]]) or "-",
                str(row.get("timestamp", ""))[:24],
            )
        console.print(table)

    # ── render helpers for semantic command ───────────────────────────

    def _render_midway_stays(
        console: Any, options: list[dict], *, corridor: str | None = None
    ) -> None:
        title = f"Midway Stay Options — {corridor}" if corridor else "Midway Stay Options"
        tbl = Table(title=title)
        tbl.add_column("Stop City", style="cyan")
        tbl.add_column("Hotel", max_width=36)
        tbl.add_column("★", justify="right")
        tbl.add_column("₹/Night", justify="right")
        tbl.add_column("Drive from Origin", justify="right", style="dim")
        tbl.add_column("Drive to Dest", justify="right", style="dim")
        tbl.add_column("Refundable")
        for opt in options:
            price = opt.get("price_total", 0)
            pn = opt.get("price_per_night", price)  # prefer per-night when available
            tbl.add_row(
                str(opt.get("stop_city", "")),
                str(opt.get("hotel_name", "")),
                str(opt.get("stars", "")),
                f"₹{pn:,.0f}" if pn else f"₹{price:,.0f}",
                f"{opt.get('drive_hours_from_origin', 0):.1f}h",
                f"{opt.get('drive_hours_to_destination', 0):.1f}h",
                "✓" if opt.get("refundable") else "✗",
            )
        console.print(tbl)

    def _render_hotel_results(console: Any, hotels: list[dict]) -> None:
        tbl = Table(title="Hotel Options")
        tbl.add_column("Hotel", max_width=36)
        tbl.add_column("Location", max_width=24, style="dim")
        tbl.add_column("★", justify="right")
        tbl.add_column("₹/Night", justify="right")
        tbl.add_column("Total", justify="right")
        tbl.add_column("Refundable")
        for h in hotels:
            tbl.add_row(
                str(h.get("hotel_name", h.get("name", ""))),
                str(h.get("location", "")),
                str(h.get("stars", "")),
                f"₹{h.get('price_per_night', 0):,.0f}",
                f"₹{h.get('total_price', 0):,.0f}",
                "✓" if h.get("refundable") else "✗",
            )
        console.print(tbl)

    def _render_flight_results(console: Any, flights: list[dict]) -> None:
        tbl = Table(title="Flight Options")
        tbl.add_column("Airline", style="cyan")
        tbl.add_column("Flight")
        tbl.add_column("Dep", justify="right")
        tbl.add_column("Arr", justify="right")
        tbl.add_column("Duration", justify="right", style="dim")
        tbl.add_column("Stops", justify="right")
        tbl.add_column("₹ Price", justify="right")
        for f in flights:
            tbl.add_row(
                str(f.get("airline", "")),
                str(f.get("flight_id", f.get("flight", ""))),
                str(f.get("departure", f.get("dep", "")))[-5:] or "-",
                str(f.get("arrival", f.get("arr", "")))[-5:] or "-",
                str(f.get("duration_minutes", f.get("duration", "")))
                + ("m" if isinstance(f.get("duration_minutes"), int) else ""),
                str(f.get("stops", 0)),
                f"₹{f.get('price', f.get('price_inr', 0)):,.0f}",
            )
        console.print(tbl)

    def _render_trip_plans(console: Any, plans: list[dict]) -> None:
        tbl = Table(title="Trip Plan Options")
        tbl.add_column("Flight", style="cyan", max_width=20)
        tbl.add_column("Hotel", max_width=28)
        tbl.add_column("Total ₹", justify="right")
        tbl.add_column("Score", justify="right", style="dim")
        for p in plans:
            fl = p.get("flight", {})
            ht = p.get("hotel", {})
            tbl.add_row(
                f"{fl.get('airline', '')} {fl.get('departure', '')[-5:] if fl.get('departure') else ''}",  # noqa: E501
                str(ht.get("name", ht.get("hotel_name", ""))),
                f"₹{p.get('total_cost', 0):,.0f}",
                f"{p.get('score', 0):.3f}",
            )
        console.print(tbl)

    # ── semantic preview ───────────────────────────────────────────────

    @app.command("semantic")
    def semantic_command(
        ctx: typer.Context,
        query: str = typer.Argument(..., help="Natural language travel question"),
        origin: str = typer.Option("", "--origin", help="Optional origin city/airport"),
        destination: str = typer.Option(
            "", "--destination", help="Optional destination city/airport"
        ),
        dates: str = typer.Option(
            "", "--dates", "-d", help="Start,end dates (YYYY-MM-DD,YYYY-MM-DD)"
        ),
        budget: float = typer.Option(0.0, "--budget", "-b", help="Budget amount"),
        max_results: int = typer.Option(5, "--max-results", help="Maximum recommendation rows"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """Show semantic runtime diagnostics (content/context/composition/consideration)."""
        from brain.cli._factory import _ensure_initialized, get_event_log
        from brain.travel.assistant import TravelPocketAssistant

        settings = _ensure_initialized()
        date_start, date_end = "", ""
        if dates and "," in dates:
            parts = dates.split(",", 1)
            date_start, date_end = parts[0].strip(), parts[1].strip()

        assistant = TravelPocketAssistant(settings.paths.db_path, event_log=get_event_log())
        answer = assistant.answer_query(
            query=query,
            origin=origin,
            destination=destination,
            date_start=date_start,
            date_end=date_end,
            budget_amount=budget,
            max_results=max(1, int(max_results)),
        )
        recommendations = answer.get("recommendations", [])
        payload = {
            "intent": answer.get("intent"),
            "summary": answer.get("summary"),
            "trip_spec": answer.get("trip_spec"),
            "semantic_layers": answer.get("semantic_layers"),
            "recommendation_count": len(recommendations),
            "recommendations": recommendations,
            "corridor": answer.get("corridor"),
        }

        if json_out or ctx.obj.get("json_mode"):
            _json_output(payload)
            return

        console = Console()
        console.print(f"\n[bold green]{payload.get('summary', 'Semantic preview')}[/bold green]")
        console.print(f"[bold]Intent:[/bold] {payload.get('intent', '-')}")
        layers = payload.get("semantic_layers", {}) or {}
        table = Table(title="Semantic Layers")
        table.add_column("Layer", style="cyan")
        table.add_column("Status")
        table.add_column("Key Signals", style="dim")
        content = layers.get("content", {}) if isinstance(layers, dict) else {}
        context = layers.get("context", {}) if isinstance(layers, dict) else {}
        composition = layers.get("composition", {}) if isinstance(layers, dict) else {}
        consideration = layers.get("consideration", {}) if isinstance(layers, dict) else {}
        table.add_row(
            "content",
            "ok" if content else "missing",
            f"entities={len(content.get('entities', [])) if isinstance(content, dict) else 0}, "
            f"facts={len(content.get('facts', [])) if isinstance(content, dict) else 0}",
        )
        table.add_row(
            "context",
            "ok" if context else "missing",
            f"confidence={context.get('quality', {}).get('confidence', '-') if isinstance(context, dict) else '-'}",  # noqa: E501
        )
        table.add_row(
            "composition",
            "ok" if composition else "missing",
            (
                f"steps={len(composition.get('plan', {}).get('steps', [])) if isinstance(composition, dict) else 0}, "  # noqa: E501
                f"status={composition.get('execution_preview', {}).get('status', '-') if isinstance(composition, dict) else '-'}"  # noqa: E501
            ),
        )
        table.add_row(
            "consideration",
            "ok" if consideration else "missing",
            (
                f"decision_id={consideration.get('decision_id', '-') if isinstance(consideration, dict) else '-'}, "  # noqa: E501
                f"chosen={len(consideration.get('chosen', [])) if isinstance(consideration, dict) else 0}"  # noqa: E501
            ),
        )
        console.print(table)

        # Render actual recommendations when available
        intent_val = str(payload.get("intent") or "")
        if recommendations:
            if intent_val == "midway_stay":
                _render_midway_stays(console, recommendations, corridor=payload.get("corridor"))
            elif intent_val == "hotel_search":
                _render_hotel_results(console, recommendations)
            elif intent_val == "flight_search":
                _render_flight_results(console, recommendations)
            elif intent_val in ("trip_plan",):
                _render_trip_plans(console, recommendations)
            else:
                console.print(
                    f"\n[dim]{len(recommendations)} recommendation(s) available. Use --json to see full details.[/dim]"  # noqa: E501
                )

    # ── ask (holistic assistant) ───────────────────────────────────────

    @app.command("ask")
    def ask_command(
        ctx: typer.Context,
        query: str = typer.Argument(..., help="Natural language travel question"),
        origin: str = typer.Option("", "--origin", help="Optional origin city/airport"),
        destination: str = typer.Option(
            "", "--destination", help="Optional destination city/airport"
        ),
        dates: str = typer.Option(
            "", "--dates", "-d", help="Start,end dates (YYYY-MM-DD,YYYY-MM-DD)"
        ),
        budget: float = typer.Option(0.0, "--budget", "-b", help="Budget amount"),
        max_results: int = typer.Option(5, "--max-results", help="Maximum recommendation rows"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """Answer travel questions with ranked recommendations and rationale."""
        from brain.cli._factory import _ensure_initialized, get_event_log

        settings = _ensure_initialized()
        date_start, date_end = "", ""
        if dates and "," in dates:
            parts = dates.split(",", 1)
            date_start, date_end = parts[0].strip(), parts[1].strip()

        from brain.travel.assistant import TravelPocketAssistant

        assistant = TravelPocketAssistant(settings.paths.db_path, event_log=get_event_log())
        answer = assistant.answer_query(
            query=query,
            origin=origin,
            destination=destination,
            date_start=date_start,
            date_end=date_end,
            budget_amount=budget,
            max_results=max(1, int(max_results)),
        )

        if json_out or ctx.obj.get("json_mode"):
            _json_output(answer)
            return

        console = Console()
        console.print(f"\n[bold green]{answer.get('summary', 'Travel answer')}[/bold green]")
        recommendations = list(answer.get("recommendations", []))
        if recommendations:
            first = recommendations[0]
            if "stop_city" in first:
                table = Table(title=f"Midway Recommendations ({len(recommendations)})")
                table.add_column("Stop", style="cyan")
                table.add_column("Hotel", style="green", max_width=28)
                table.add_column("Split", justify="right")
                table.add_column("Cost", justify="right")
                table.add_column("Score", justify="right", style="bold")
                for row in recommendations:
                    table.add_row(
                        str(row.get("stop_city", "")),
                        str(row.get("hotel_name", "")),
                        f"{row.get('drive_hours_from_origin', '?')}h + {row.get('drive_hours_to_destination', '?')}h",  # noqa: E501
                        f"{row.get('currency', 'INR')} {float(row.get('price_total', 0)):.0f}",
                        f"{float(row.get('overall_score', 0)):.3f}",
                    )
                console.print(table)
            elif "flight" in first and "hotel" in first:
                table = Table(title=f"Trip Options ({len(recommendations)})")
                table.add_column("Flight", style="cyan", max_width=18)
                table.add_column("Hotel", style="green", max_width=24)
                table.add_column("Total", justify="right")
                table.add_column("Score", justify="right", style="bold")
                for row in recommendations:
                    flight = row.get("flight", {})
                    hotel = row.get("hotel", {})
                    table.add_row(
                        str(flight.get("airline", "")),
                        str(hotel.get("name", ""))[:24],
                        f"{row.get('currency', 'INR')} {float(row.get('total_cost', 0)):.0f}",
                        f"{float(row.get('score', 0)):.3f}",
                    )
                console.print(table)
            else:
                table = Table(title=f"Recommendations ({len(recommendations)})")
                table.add_column("Name", style="green", max_width=28)
                table.add_column("Cost", justify="right")
                table.add_column("Score", justify="right", style="bold")
                for row in recommendations:
                    table.add_row(
                        str(row.get("hotel_name", row.get("name", "")))[:28],
                        f"{row.get('currency', 'INR')} {float(row.get('total_price', row.get('price_total', 0))):.0f}",  # noqa: E501
                        f"{float(row.get('overall_score', row.get('score', 0))):.3f}",
                    )
                console.print(table)

        followups = list(answer.get("follow_up_questions", []))
        if followups:
            console.print("[dim]Next questions:[/dim]")
            for question in followups[:3]:
                console.print(f"  - {question}")

    # ── cognitive (multi-agent cognitive planner) ──────────────────────

    @app.command("cognitive")
    def cognitive_command(
        ctx: typer.Context,
        query: str = typer.Argument(..., help="Natural language travel question"),
        origin: str = typer.Option("", "--origin", help="Optional origin city/airport"),
        destination: str = typer.Option(
            "", "--destination", help="Optional destination city/airport"
        ),
        dates: str = typer.Option(
            "", "--dates", "-d", help="Start,end dates (YYYY-MM-DD,YYYY-MM-DD)"
        ),
        budget: float = typer.Option(0.0, "--budget", "-b", help="Budget amount"),
        max_results: int = typer.Option(5, "--max-results", help="Maximum recommendation rows"),
        view: str = typer.Option("user", "--view", help="View preset: user|debug|ops|audit"),
        show: str = typer.Option("", "--show", help="Extra sections (comma-separated)"),
        hide: str = typer.Option("", "--hide", help="Sections to hide (comma-separated)"),
        trace: bool = typer.Option(False, "--trace", help="Show composition trace"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """Multi-agent cognitive travel planning with Think → Plan → Act → Reflect."""
        from brain.cli._factory import _ensure_initialized, get_event_log
        from brain.travel.assistant import TravelPocketAssistant
        from brain.travel.renderer import render_turn
        from brain.travel.turn_report import resolve_view

        settings = _ensure_initialized()
        date_start, date_end = "", ""
        if dates and "," in dates:
            parts = dates.split(",", 1)
            date_start, date_end = parts[0].strip(), parts[1].strip()

        view_spec = resolve_view(
            preset=view or "user",
            show=show or None,
            hide=hide or None,
        )
        if trace:
            from dataclasses import replace as _dc_replace

            view_spec = _dc_replace(
                view_spec, sections=view_spec.sections | {"composition", "plan"}
            )

        assistant = TravelPocketAssistant(settings.paths.db_path, event_log=get_event_log())
        answer = assistant.answer_cognitive(
            query=query,
            origin=origin,
            destination=destination,
            date_start=date_start,
            date_end=date_end,
            budget_amount=budget,
            max_results=max(1, int(max_results)),
            include_runtime_diagnostics=bool({"composition", "context"} & set(view_spec.sections)),
        )

        if json_out or ctx.obj.get("json_mode"):
            _json_output(answer)
            return

        turn_report = answer.get("_turn_report")
        intent = answer.get("intent", "?")
        confidence = float(answer.get("confidence", 0))
        summary = str(answer.get("summary", ""))
        conf_color = "green" if confidence >= 0.7 else ("yellow" if confidence >= 0.5 else "red")

        if turn_report is not None:
            from dataclasses import replace as _dc_replace

            enriched = (
                f"{summary}\n\n"
                f"[bold]Intent:[/bold] {intent}  |  "
                f"[bold]Confidence:[/bold] [{conf_color}]{confidence:.0%}[/{conf_color}]"
            )
            turn_report = _dc_replace(turn_report, final_answer=enriched)
            render_turn(turn_report, view_spec)
        else:
            from rich.panel import Panel

            console = Console()
            console.print(
                Panel(
                    f"{summary}\n\n"
                    f"[bold]Intent:[/bold] {intent}  |  "
                    f"[bold]Confidence:[/bold] [{conf_color}]{confidence:.0%}[/{conf_color}]",
                    title="Cognitive Travel Result",
                    border_style="green",
                )
            )
            recs = answer.get("recommendations", [])
            if recs:
                console.print(
                    f"\n[dim]{len(recs)} recommendation(s). Use --json for full details.[/dim]"
                )

    # ── meditate (Antahkarana-powered travel) ───────────────────────────

    @app.command("meditate")
    def meditate_command(
        ctx: typer.Context,
        query: str = typer.Argument(..., help="Natural language travel question"),
        origin: str = typer.Option("", "--origin", help="Optional origin city/airport"),
        destination: str = typer.Option(
            "", "--destination", help="Optional destination city/airport"
        ),
        dates: str = typer.Option(
            "", "--dates", "-d", help="Start,end dates (YYYY-MM-DD,YYYY-MM-DD)"
        ),
        budget: float = typer.Option(0.0, "--budget", "-b", help="Budget amount"),
        max_results: int = typer.Option(5, "--max-results", help="Maximum recommendation rows"),
        provider: str = typer.Option(
            "", "--provider", "-p", help="LLM provider for layer enrichment"
        ),
        model: str = typer.Option("", "--model", "-m", help="LLM model for layer enrichment"),
        show_layers: bool = typer.Option(False, "--show-layers", help="Show per-layer insights"),
        show_trace: bool = typer.Option(False, "--trace", help="Show full impression trace"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """Antahkarana-powered travel — runtime responsibility loop + LLM enrichment.

        Runs your travel query through the Vedic-inspired engineering loop:
        Prana -> Indriya -> Dharana/Dhyana -> Manas -> Ahamkara/Sankalpa ->
        Buddhi -> Viveka -> Travel Execution -> Karma -> Chitta ->
        Witness/Sakshi.

        Each layer adds depth: attention scoring, identity awareness,
        goal alignment, policy gating, outcome learning, and audit reflection.
        """
        from brain.cli._factory import _ensure_initialized, get_event_log
        from brain.travel.antahkarana_bridge import AntahkaranaTravelBridge

        settings = _ensure_initialized()
        date_start, date_end = "", ""
        if dates and "," in dates:
            parts = dates.split(",", 1)
            date_start, date_end = parts[0].strip(), parts[1].strip()

        bridge = AntahkaranaTravelBridge(
            settings.paths.antahkarana_db_path,
            event_log=get_event_log(),
        )
        result = bridge.process(
            query=query,
            origin=origin,
            destination=destination,
            date_start=date_start,
            date_end=date_end,
            budget_amount=budget,
            max_results=max(1, int(max_results)),
            provider_name=provider or None,
            model=model or None,
        )

        if json_out or ctx.obj.get("json_mode"):
            full = result.to_dict()
            if show_trace:
                full["impressions"] = result.impressions
            _json_output(full)
            return

        console = Console()

        # Header
        conf_color = (
            "green"
            if result.confidence >= 0.7
            else ("yellow" if result.confidence >= 0.5 else "red")
        )
        console.print(
            f"\n[bold magenta]Antahkarana Travel Result[/bold magenta]  "
            f"[dim](trace={result.trace_id})[/dim]"
        )
        if result.blocked:
            console.print(f"[bold red]Blocked:[/bold red] {result.block_reason}")
            return

        console.print(f"[bold]{result.summary or 'Travel analysis complete'}[/bold]")
        console.print(
            f"Tier: [cyan]{result.tier_used}[/cyan]  |  "
            f"Strategy: [cyan]{result.strategy}[/cyan]  |  "
            f"Confidence: [{conf_color}]{result.confidence:.0%}[/{conf_color}]"
        )

        # Recommendations
        recs = result.recommendations
        if recs:
            first = recs[0]
            if "day" in first and "morning" in first:
                # Itinerary format
                table = Table(title=f"Itinerary ({len(recs)} days)")
                table.add_column("Day", justify="right", style="bold")
                table.add_column("Morning", style="green", max_width=36)
                table.add_column("Afternoon", style="cyan", max_width=36)
                table.add_column("Evening", style="magenta", max_width=36)
                for row in recs:
                    table.add_row(
                        str(row.get("day", "")),
                        str(row.get("morning", ""))[:36],
                        str(row.get("afternoon", ""))[:36],
                        str(row.get("evening", ""))[:36],
                    )
            elif "stop_city" in first:
                table = Table(title=f"Recommendations ({len(recs)})")
                table.add_column("Stop", style="cyan")
                table.add_column("Hotel", style="green", max_width=28)
                table.add_column("Cost", justify="right")
                table.add_column("Score", justify="right", style="bold")
                for row in recs:
                    table.add_row(
                        str(row.get("stop_city", "")),
                        str(row.get("hotel_name", ""))[:28],
                        f"{row.get('currency', 'INR')} {float(row.get('price_total', 0)):.0f}",
                        f"{float(row.get('overall_score', 0)):.3f}",
                    )
            elif "flight" in first and "hotel" in first:
                table = Table(title=f"Recommendations ({len(recs)})")
                table.add_column("Flight", style="cyan", max_width=18)
                table.add_column("Hotel", style="green", max_width=24)
                table.add_column("Total", justify="right")
                table.add_column("Score", justify="right", style="bold")
                for row in recs:
                    flight = row.get("flight", {})
                    hotel = row.get("hotel", {})
                    table.add_row(
                        str(flight.get("airline", "")),
                        str(hotel.get("name", ""))[:24],
                        f"{row.get('currency', 'INR')} {float(row.get('total_cost', 0)):.0f}",
                        f"{float(row.get('score', 0)):.3f}",
                    )
            elif "airline" in first or "flight_id" in first:
                # Flight results
                table = Table(title=f"Flights ({len(recs)})")
                table.add_column("Airline", style="cyan", max_width=20)
                table.add_column("Price", justify="right")
                table.add_column("Refundable", justify="right")
                table.add_column("Score", justify="right", style="bold")
                for row in recs:
                    table.add_row(
                        str(row.get("airline", ""))[:20],
                        f"{row.get('currency', 'INR')} {float(row.get('price', 0)):.0f}",
                        "yes" if row.get("refundable") else "no",
                        f"{float(row.get('score', row.get('overall_score', 0))):.3f}",
                    )
            elif "stars" in first or "hotel_name" in first or "hotel_id" in first:
                # Hotel results
                table = Table(title=f"Hotels ({len(recs)})")
                table.add_column("Hotel", style="green", max_width=28)
                table.add_column("Stars", justify="right")
                table.add_column("Price", justify="right")
                table.add_column("Score", justify="right", style="bold")
                for row in recs:
                    table.add_row(
                        str(row.get("hotel_name", row.get("name", "")))[:28],
                        str(row.get("stars", "")),
                        f"{row.get('currency', 'INR')} {float(row.get('total_price', row.get('price', 0))):.0f}",  # noqa: E501
                        f"{float(row.get('overall_score', row.get('score', 0))):.3f}",
                    )
            elif "destination" in first or "suggested_destination" in first:
                # Destination discovery
                table = Table(title=f"Destinations ({len(recs)})")
                table.add_column("Destination", style="green", max_width=24)
                table.add_column("Themes", style="cyan", max_width=30)
                table.add_column("Score", justify="right", style="bold")
                for row in recs:
                    table.add_row(
                        str(row.get("destination", row.get("suggested_destination", "")))[:24],
                        str(row.get("themes", ""))[:30],
                        f"{float(row.get('score', row.get('overall_score', 0))):.3f}",
                    )
            else:
                # Generic fallback
                table = Table(title=f"Results ({len(recs)})")
                table.add_column("Item", style="green", max_width=40)
                table.add_column("Details", style="cyan", max_width=40)
                for row in recs:
                    label = str(row.get("name", row.get("hotel_name", row.get("title", ""))))[:40]
                    detail = str(row.get("summary", row.get("description", "")))[:40]
                    if not label and not detail:
                        # Show first 2 key-value pairs
                        pairs = [(k, v) for k, v in row.items() if k not in ("currency",)][:2]
                        label = str(pairs[0][1]) if pairs else ""
                        detail = str(pairs[1][1]) if len(pairs) > 1 else ""
                    table.add_row(label, detail)
            console.print(table)

        # Sub-agent outputs: itinerary, hotels, flights (from cognitive tier)
        sub_outputs = result.answer.get("sub_agent_outputs", {})

        # ── Itinerary from itinerary_designer agent ──
        itin_data = sub_outputs.get("itinerary_designer", {}).get("data", {})
        itin_days = itin_data.get("itinerary", [])
        if itin_days:
            dest = itin_data.get("destination", "")
            title = f"Itinerary — {dest}" if dest else "Itinerary"
            it_table = Table(title=f"{title} ({len(itin_days)} days)")
            it_table.add_column("Day", justify="right", style="bold", width=5)
            it_table.add_column("Date", style="dim", width=12)
            it_table.add_column("Morning", style="green", max_width=30)
            it_table.add_column("Afternoon", style="cyan", max_width=30)
            it_table.add_column("Evening", style="magenta", max_width=30)
            it_table.add_column("Pace", style="dim", width=10)
            for day in itin_days:
                it_table.add_row(
                    str(day.get("day", "")),
                    str(day.get("date", "")),
                    str(day.get("morning", ""))[:30],
                    str(day.get("afternoon", ""))[:30],
                    str(day.get("evening", ""))[:30],
                    str(day.get("pace", ""))[:10],
                )
            console.print(it_table)

        # ── Hotels from hotel_researcher agent ──
        hotel_data = sub_outputs.get("hotel_researcher", {}).get("data", {})
        hotels = hotel_data.get("hotels", [])
        if hotels:
            source_label = (
                f" [{hotel_data.get('source', 'mcp')}]" if hotel_data.get("source") else ""
            )
            ht_table = Table(title=f"Hotels ({len(hotels)}){source_label}")
            ht_table.add_column("Hotel", style="green", max_width=28)
            ht_table.add_column("Stars", justify="right", width=6)
            ht_table.add_column("Price/Night", justify="right")
            ht_table.add_column("Total", justify="right")
            ht_table.add_column("Score", justify="right", style="bold")
            for h in hotels:
                ht_table.add_row(
                    str(h.get("hotel_name", h.get("name", "")))[:28],
                    str(h.get("stars", h.get("star_rating", ""))),
                    f"{h.get('currency', 'INR')} {float(h.get('price_per_night', h.get('price', 0))):.0f}",  # noqa: E501
                    f"{h.get('currency', 'INR')} {float(h.get('total_price', h.get('price', 0))):.0f}",  # noqa: E501
                    f"{float(h.get('overall_score', h.get('score', 0))):.3f}",
                )
            console.print(ht_table)

        # ── Flights from flight_researcher agent ──
        flight_data = sub_outputs.get("flight_researcher", {}).get("data", {})
        flights = flight_data.get("flights", [])
        if flights and not recs:
            # Only show if not already shown in recommendations
            fl_table = Table(title=f"Flights ({len(flights)})")
            fl_table.add_column("Airline", style="cyan", max_width=20)
            fl_table.add_column("Route", style="dim", max_width=18)
            fl_table.add_column("Price", justify="right")
            fl_table.add_column("Refundable", justify="right")
            fl_table.add_column("Score", justify="right", style="bold")
            for f in flights:
                fl_table.add_row(
                    str(f.get("airline", ""))[:20],
                    f"{f.get('origin', '')}→{f.get('destination', '')}",
                    f"{f.get('currency', 'INR')} {float(f.get('price', 0)):.0f}",
                    "yes" if f.get("refundable") else "no",
                    f"{float(f.get('overall_score', f.get('score', 0))):.3f}",
                )
            console.print(fl_table)

        # Layer insights
        if show_layers:
            console.print("\n[bold magenta]Layer Insights[/bold magenta]")
            console.print(f"  [dim]Manas salience:[/dim] {result.salience_score:.3f}")
            if result.identity_context:
                console.print(
                    f"  [dim]Ahamkara identity:[/dim] {json.dumps(result.identity_context, default=str)[:120]}"  # noqa: E501
                )
            if result.goal_alignment:
                console.print(f"  [dim]Sankalpa goals:[/dim] {len(result.goal_alignment)} active")
            if result.reasoning_plan:
                strategy = result.reasoning_plan.get("strategy", "?")
                console.print(f"  [dim]Buddhi strategy:[/dim] {strategy}")
            if result.ethics_verdict:
                approved = result.ethics_verdict.get("approved", True)
                console.print(
                    f"  [dim]Viveka verdict:[/dim] {'approved' if approved else 'concerns raised'}"
                )
            if result.karma_id:
                console.print(f"  [dim]Karma action:[/dim] {result.karma_id}")
            if result.memory_recalled:
                console.print(
                    f"  [dim]Chitta recalled:[/dim] {len(result.memory_recalled)} memories"
                )
            if result.atman_report:
                quality = result.atman_report.get("quality", 0)
                console.print(f"  [dim]Witness quality:[/dim] {quality:.2f}")
            console.print(f"  [dim]Total impressions:[/dim] {len(result.impressions)}")

        # Follow-up questions from travel answer
        followups = list(result.answer.get("follow_up_questions", []))
        if followups:
            console.print("[dim]Next questions:[/dim]")
            for question in followups[:3]:
                console.print(f"  - {question}")

        if show_trace:
            console.print(f"\n[dim]Full trace ({len(result.impressions)} impressions):[/dim]")
            for imp in result.impressions:
                layer = imp.get("layer", "?")
                outcome = imp.get("outcome", "?")
                conf = imp.get("confidence", 0)
                console.print(f"  [{layer}] {outcome} (confidence={conf:.2f})")

    # ── chat (interactive OTA planner) ─────────────────────────────────

    @app.command("chat")
    def chat_command(
        ctx: typer.Context,
        user_id: str = typer.Option("default", "--user-id", help="Traveler profile id"),
        agentic_mode: str = typer.Option(
            "auto",
            "--agentic-mode",
            help="Combined planner mode: auto|off|force.",
        ),
        debug_sections: bool = typer.Option(
            False,
            "--debug-sections",
            help="Include Content/Context/Composition/Consideration sections.",
        ),
        confirm_side_effects: bool = typer.Option(
            False,
            "--confirm-side-effects",
            help="Allow booking/change/cancel side effects for this chat session.",
        ),
        consent_save_prefs: bool = typer.Option(
            False,
            "--consent-save-prefs",
            help="Allow saving stable travel preferences into local travel vault.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """Interactive unified travel planner chat mode (OTA + cognitive)."""
        from brain.cli._factory import _ensure_initialized, get_event_log
        from brain.travel.combined_planner import CombinedTravelPlannerService

        settings = _ensure_initialized()
        service = CombinedTravelPlannerService(
            settings.paths.db_path,
            event_log=get_event_log(),
        )

        console = Console()
        console.print("[dim]Travel chat mode. Type 'exit' to leave.[/dim]")
        console.print(
            "[dim]Tip: append '\\' then Enter to switch to multiline input, or use Ctrl-X Ctrl-E.[/dim]"  # noqa: E501
        )
        while True:
            try:
                query = prompt_text(
                    console=console,
                    prompt="travel",
                    required=False,
                    history_name="travel_chat",
                )
            except (EOFError, typer.Abort):
                break
            query = str(query or "").strip()
            if query.endswith("\\"):
                seed = query[:-1].rstrip()
                try:
                    query = prompt_multiline(
                        console=console,
                        prompt="travel (multiline)",
                        default=seed,
                        required=True,
                        history_name="travel_chat_multiline",
                    ).strip()
                except (EOFError, typer.Abort):
                    break
            if not query:
                continue
            if query.lower() in {"exit", "quit", "q"}:
                break
            payload = service.plan(
                query,
                user_id=user_id,
                confirm_side_effects=confirm_side_effects,
                consent_save_prefs=consent_save_prefs,
                debug_sections=debug_sections,
                agentic_mode=agentic_mode,
            )
            if json_out or ctx.obj.get("json_mode"):
                _json_output(payload)
            else:
                _render_ota_payload(console, payload, debug_sections=debug_sections)

    # ── plan ───────────────────────────────────────────────────────────

    @app.command("plan")
    def plan_command(
        ctx: typer.Context,
        user_text: str = typer.Argument(..., help="Natural-language travel request or destination"),
        origin: str = typer.Option("DEL", "--origin", "-o", help="Origin airport code"),
        destination: str = typer.Option("", "--destination", help="Optional destination override"),
        dates: str = typer.Option(
            "", "--dates", "-d", help="Start,end dates (YYYY-MM-DD,YYYY-MM-DD)"
        ),
        budget: float = typer.Option(0.0, "--budget", "-b", help="Budget amount"),
        currency: str = typer.Option("INR", "--currency", help="Budget currency"),
        agentic_mode: str = typer.Option(
            "auto",
            "--agentic-mode",
            help="Combined planner mode: auto|off|force.",
        ),
        debug_sections: bool = typer.Option(
            False,
            "--debug-sections",
            help="Include Content/Context/Composition/Consideration sections.",
        ),
        confirm_side_effects: bool = typer.Option(
            False,
            "--confirm-side-effects",
            help="Allow booking/change/cancel side effects for this request.",
        ),
        consent_save_prefs: bool = typer.Option(
            False,
            "--consent-save-prefs",
            help="Allow saving stable travel preferences into local travel vault.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """Plan travel from natural language (unified mode) or run legacy destination planning."""
        from brain.cli._factory import _ensure_initialized, get_event_log

        settings = _ensure_initialized()
        event_log = get_event_log()

        date_start, date_end = "", ""
        if dates and "," in dates:
            parts = dates.split(",", 1)
            date_start, date_end = parts[0].strip(), parts[1].strip()

        lowered = user_text.lower()
        looks_like_legacy_destination = (
            " " not in user_text.strip()
            and "+" not in user_text
            and lowered not in {"book", "change", "cancel", "refund"}
            and not any(
                token in lowered
                for token in (
                    "flight",
                    "hotel",
                    "package",
                    "train",
                    "bus",
                    "cab",
                    "activity",
                    "visa",
                    "forex",
                    "insurance",
                    "cruise",
                    "corporate",
                    "mybiz",
                )
            )
        )

        if looks_like_legacy_destination:
            from brain.travel.goal_manager import TravelGoalManager
            from brain.travel.planner import TravelPlanner

            manager = TravelGoalManager(settings.paths.db_path, event_log=event_log)
            goal = manager.create_goal(
                destination=user_text,
                origin=origin,
                date_start=date_start,
                date_end=date_end,
                budget_amount=budget,
                budget_currency=currency,
            )

            manager.transition(goal.goal_id, "searching", reason="Plan generation started")
            planner = TravelPlanner(settings.paths.db_path, event_log=event_log)
            plans = planner.generate_plans(goal.goal_id)
            manager.transition(goal.goal_id, "optimizing", reason=f"{len(plans)} plans generated")

            if json_out or ctx.obj.get("json_mode"):
                _json_output({"goal": goal.to_dict(), "plans": [p.to_dict() for p in plans]})
                return

            console = Console()
            console.print(f"\n[bold green]Travel goal created:[/bold green] {goal.goal_id}")
            console.print(
                f"  {goal.origin} -> {goal.destination} | {goal.date_start} to {goal.date_end} | "
                f"Budget: {goal.budget_currency} {goal.budget_amount}"
            )
            if not plans:
                console.print("[yellow]No plans found within constraints.[/yellow]")
                return

            table = Table(title=f"Candidate Plans ({len(plans)})")
            table.add_column("Plan ID", style="dim", max_width=20)
            table.add_column("Rank", justify="right")
            table.add_column("Cost", justify="right", style="cyan")
            table.add_column("Score", justify="right", style="green")
            table.add_column("Flight", max_width=25)
            table.add_column("Hotel", max_width=25)
            for plan in plans:
                flight_info = ""
                hotel_info = ""
                for comp in plan.components:
                    if comp.component_type == "flight":
                        flight_info = f"{comp.provider} ({comp.currency} {comp.cost:.0f})"
                    elif comp.component_type == "hotel":
                        hotel_info = f"{comp.provider[:20]} ({comp.currency} {comp.cost:.0f})"
                table.add_row(
                    plan.plan_id[:20],
                    str(plan.metadata.get("rank", plan.plan_version)),
                    f"{plan.currency} {plan.total_cost:.0f}",
                    f"{plan.scores.get('total', 0):.3f}",
                    flight_info,
                    hotel_info,
                )
            console.print(table)
            return

        from brain.travel.combined_planner import CombinedTravelPlannerService

        query = user_text
        if destination and " to " not in query.lower():
            query = f"{query} to {destination}"
        if origin and " from " not in query.lower():
            query = f"{query} from {origin}"
        if date_start:
            query = f"{query} {date_start}"
        if date_end:
            query = f"{query} {date_end}"
        if budget > 0 and "budget" not in query.lower():
            query = f"{query} budget {currency} {int(budget)}"

        service = CombinedTravelPlannerService(
            settings.paths.db_path,
            event_log=event_log,
        )
        payload = service.plan(
            query,
            confirm_side_effects=confirm_side_effects,
            consent_save_prefs=consent_save_prefs,
            debug_sections=debug_sections,
            max_results=5,
            agentic_mode=agentic_mode,
        )

        if json_out or ctx.obj.get("json_mode"):
            _json_output(payload)
            return

        console = Console()
        _render_ota_payload(console, payload, debug_sections=debug_sections)

    # ── midway stays ───────────────────────────────────────────────────

    @app.command("midway")
    def midway_command(
        ctx: typer.Context,
        origin_city: str = typer.Argument(..., help="Road-trip origin city (e.g. Gurgaon)"),
        destination_city: str = typer.Argument(
            ..., help="Road-trip destination city (e.g. Dharamshala)"
        ),
        dates: str = typer.Option(
            "", "--dates", "-d", help="Check-in/out dates (YYYY-MM-DD,YYYY-MM-DD)"
        ),
        budget: float = typer.Option(0.0, "--budget", "-b", help="Per-stopover budget cap"),
        min_stars: int = typer.Option(0, "--min-stars", help="Minimum hotel stars"),
        max_results: int = typer.Option(5, "--max-results", help="Maximum recommendations"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """Recommend midpoint stopover stays for known road corridors."""
        from brain.travel.route_advisor import TravelRouteAdvisor

        date_start, date_end = "", ""
        if dates and "," in dates:
            parts = dates.split(",", 1)
            date_start, date_end = parts[0].strip(), parts[1].strip()

        advisor = TravelRouteAdvisor()
        result = advisor.recommend_midway_stays(
            origin=origin_city,
            destination=destination_city,
            date_start=date_start,
            date_end=date_end,
            budget_amount=budget,
            min_hotel_stars=max(0, int(min_stars)),
            max_results=max(1, int(max_results)),
        )

        if json_out or ctx.obj.get("json_mode"):
            _json_output(result)
            return

        console = Console()
        options = list(result.get("options", []))
        if not options:
            console.print(f"[yellow]{result.get('message', 'No midpoint options found.')}[/yellow]")
            supported = result.get("supported_corridors") or []
            if supported:
                console.print("[dim]Supported corridors:[/dim]")
                for item in supported:
                    console.print(f"  - {item}")
            return

        console.print(
            f"\n[bold green]Midway stays for {origin_city} -> {destination_city}[/bold green]"
        )
        if result.get("corridor"):
            console.print(f"[dim]Corridor:[/dim] {result['corridor']}")

        table = Table(title=f"Midway Recommendations ({len(options)})")
        table.add_column("Stop", style="cyan")
        table.add_column("Hotel", style="green", max_width=28)
        table.add_column("Drive Split", justify="right")
        table.add_column("Cost", justify="right")
        table.add_column("Stars", justify="right")
        table.add_column("Score", justify="right", style="bold")
        for row in options:
            table.add_row(
                str(row.get("stop_city", "")),
                str(row.get("hotel_name", "")),
                f"{row.get('drive_hours_from_origin', '?')}h + {row.get('drive_hours_to_destination', '?')}h",  # noqa: E501
                f"{row.get('currency', 'INR')} {float(row.get('price_total', 0)):.0f}",
                str(row.get("stars", "")),
                f"{float(row.get('overall_score', 0)):.3f}",
            )
        console.print(table)

    # ── goals ──────────────────────────────────────────────────────────

    @app.command("goals")
    def goals_command(
        ctx: typer.Context,
        status: str | None = typer.Option(None, "--status", "-s", help="Filter by status"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """List travel goals."""
        from brain.cli._factory import _ensure_initialized, get_event_log

        settings = _ensure_initialized()
        from brain.travel.goal_store import TravelGoalStore

        store = TravelGoalStore(settings.paths.db_path, event_log=get_event_log())
        goals = store.list_goals(status=status)

        if json_out or ctx.obj.get("json_mode"):
            _json_output([g.to_dict() for g in goals])
            return

        console = Console()
        if not goals:
            console.print("[dim]No travel goals found.[/dim]")
            return

        table = Table(title=f"Travel Goals ({len(goals)})")
        table.add_column("ID", style="dim", max_width=20)
        table.add_column("Destination", style="green")
        table.add_column("Origin")
        table.add_column("Dates")
        table.add_column("Budget", justify="right", style="cyan")
        table.add_column("Status", style="bold")

        for g in goals:
            table.add_row(
                g.goal_id[:20],
                g.destination,
                g.origin,
                f"{g.date_start} - {g.date_end}" if g.date_start else "-",
                f"{g.budget_currency} {g.budget_amount:.0f}" if g.budget_amount else "-",
                g.status,
            )
        console.print(table)

    # ── goal detail ────────────────────────────────────────────────────

    @app.command("goal")
    def goal_detail_command(
        ctx: typer.Context,
        goal_id: str = typer.Argument(..., help="Goal ID"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """Show goal detail and event history."""
        from brain.cli._factory import _ensure_initialized, get_event_log

        settings = _ensure_initialized()
        from brain.travel.goal_manager import TravelGoalManager

        manager = TravelGoalManager(settings.paths.db_path, event_log=get_event_log())
        goal = manager.get_goal(goal_id)
        if goal is None:
            typer.echo(f"Goal not found: {goal_id}", err=True)
            raise typer.Exit(1)

        events = manager.get_events(goal_id)

        if json_out or ctx.obj.get("json_mode"):
            _json_output(
                {
                    "goal": goal.to_dict(),
                    "events": [e.to_dict() for e in events],
                }
            )
            return

        console = Console()
        console.print(f"\n[bold]Goal:[/bold] {goal.goal_id}")
        console.print(f"  Status: {goal.status}")
        console.print(f"  {goal.origin} -> {goal.destination}")
        console.print(f"  Dates: {goal.date_start} to {goal.date_end}")
        console.print(f"  Budget: {goal.budget_currency} {goal.budget_amount}")

        if events:
            console.print(f"\n[bold]Events ({len(events)}):[/bold]")
            for evt in events:
                console.print(
                    f"  [{evt.created_at}] {evt.event_type}: {json.dumps(evt.payload, default=str)[:80]}"  # noqa: E501
                )

    # ── simulate ───────────────────────────────────────────────────────

    @app.command("simulate")
    def simulate_command(
        ctx: typer.Context,
        goal_id: str = typer.Argument(..., help="Goal ID to simulate plans for"),
        runs: int = typer.Option(100, "--runs", "-n", help="Number of Monte Carlo runs"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """Run Monte Carlo simulation on candidate plans."""
        from brain.cli._factory import _ensure_initialized, get_event_log

        settings = _ensure_initialized()
        from brain.travel.simulator import TravelSimulator

        simulator = TravelSimulator(settings.paths.db_path, event_log=get_event_log())
        results = simulator.simulate_all_for_goal(goal_id, runs)

        if json_out or ctx.obj.get("json_mode"):
            _json_output([r.to_dict() for r in results])
            return

        console = Console()
        if not results:
            console.print("[dim]No candidate plans found for simulation.[/dim]")
            return

        table = Table(title=f"Simulation Results ({len(results)} plans, {runs} runs each)")
        table.add_column("Plan ID", style="dim", max_width=20)
        table.add_column("Delay %", justify="right")
        table.add_column("Cancel %", justify="right")
        table.add_column("Avg Delay", justify="right")
        table.add_column("Risk Penalty", justify="right", style="red")
        table.add_column("Adjusted Score", justify="right", style="green")

        for r in results:
            table.add_row(
                r.plan_id[:20],
                f"{r.delay_probability * 100:.1f}%",
                f"{r.cancellation_probability * 100:.1f}%",
                f"{r.avg_delay_minutes:.0f} min",
                f"{r.risk_penalty:.4f}",
                f"{r.adjusted_score:.4f}",
            )
        console.print(table)

    # ── recommend ──────────────────────────────────────────────────────

    @app.command("recommend")
    def recommend_command(
        ctx: typer.Context,
        goal_id: str = typer.Argument(..., help="Goal ID"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """Show top recommended plan after simulation."""
        from brain.cli._factory import _ensure_initialized, get_event_log

        settings = _ensure_initialized()
        from brain.travel.simulator import TravelSimulator

        simulator = TravelSimulator(settings.paths.db_path, event_log=get_event_log())
        recommended = simulator.re_rank_plans(goal_id)

        if recommended is None:
            typer.echo("No simulated plans found. Run 'sb travel simulate' first.", err=True)
            raise typer.Exit(1)

        if json_out or ctx.obj.get("json_mode"):
            _json_output(recommended.to_dict())
            return

        console = Console()
        console.print(f"\n[bold green]Recommended Plan:[/bold green] {recommended.plan_id}")
        console.print(f"  Total Cost: {recommended.currency} {recommended.total_cost:.0f}")
        console.print(
            f"  Score: {recommended.scores.get('adjusted_total', recommended.scores.get('total', 0)):.4f}"  # noqa: E501
        )
        for comp in recommended.components:
            console.print(
                f"  [{comp.component_type.upper()}] {comp.provider} - {comp.currency} {comp.cost:.0f}"  # noqa: E501
            )

    # ── book ───────────────────────────────────────────────────────────

    @app.command("book")
    def book_command(
        ctx: typer.Context,
        goal_id: str = typer.Argument(..., help="Goal ID"),
        plan_id: str = typer.Argument(..., help="Plan ID to book"),
        confirm: bool = typer.Option(False, "--confirm", help="Confirm booking (required)"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """Mock-book a travel plan (requires --confirm)."""
        if not confirm:
            typer.echo("Booking requires --confirm flag.", err=True)
            raise typer.Exit(1)

        from brain.cli._factory import _ensure_initialized, get_event_log

        settings = _ensure_initialized()
        event_log = get_event_log()

        from brain.travel.goal_manager import TravelGoalManager
        from brain.travel.plan_store import TravelPlanStore

        manager = TravelGoalManager(settings.paths.db_path, event_log=event_log)
        plan_store = TravelPlanStore(settings.paths.db_path, event_log=event_log)

        goal = manager.get_goal(goal_id)
        if goal is None:
            typer.echo(f"Goal not found: {goal_id}", err=True)
            raise typer.Exit(1)

        plan = plan_store.get(plan_id)
        if plan is None:
            typer.echo(f"Plan not found: {plan_id}", err=True)
            raise typer.Exit(1)

        # Transition goal through confirming -> booked -> monitoring
        try:
            if goal.status == "optimizing":
                manager.transition(goal_id, "confirming", reason="Booking initiated")
            if goal.status in ("optimizing", "confirming"):
                goal = manager.get_goal(goal_id)  # refresh
                if goal and goal.status == "confirming":
                    manager.transition(goal_id, "booked", reason=f"Plan {plan_id} booked")
        except ValueError as e:
            typer.echo(f"State transition error: {e}", err=True)
            raise typer.Exit(1)

        plan_store.update_status(plan_id, "booked")

        # Move to monitoring
        try:
            manager.transition(goal_id, "monitoring", reason="Trip booked, monitoring active")
        except ValueError:
            pass  # Already in monitoring or other valid state

        if json_out or ctx.obj.get("json_mode"):
            _json_output({"status": "booked", "goal_id": goal_id, "plan_id": plan_id})
            return

        console = Console()
        console.print("\n[bold green]Booking confirmed![/bold green]")
        console.print(f"  Goal: {goal_id}")
        console.print(f"  Plan: {plan_id}")
        console.print("  Status: monitoring")

    # ── monitor ────────────────────────────────────────────────────────

    @app.command("monitor")
    def monitor_command(
        ctx: typer.Context,
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """Check active trips for disruptions."""
        from brain.cli._factory import _ensure_initialized, get_event_log

        settings = _ensure_initialized()
        from brain.travel.monitor import TripMonitor

        monitor = TripMonitor(settings.paths.db_path, event_log=get_event_log())
        alerts = monitor.check_disruptions()

        if json_out or ctx.obj.get("json_mode"):
            _json_output([a.to_dict() for a in alerts])
            return

        console = Console()
        if not alerts:
            console.print("[green]No disruptions detected. All trips on track.[/green]")
            return

        table = Table(title=f"Disruption Alerts ({len(alerts)})")
        table.add_column("Alert ID", style="dim")
        table.add_column("Goal", style="dim")
        table.add_column("Type", style="bold")
        table.add_column("Severity")
        table.add_column("Description")

        for a in alerts:
            sev_style = {
                "low": "green",
                "medium": "yellow",
                "high": "red",
                "critical": "bold red",
            }.get(a.severity, "")
            table.add_row(
                a.alert_id,
                a.goal_id[:16],
                a.alert_type,
                f"[{sev_style}]{a.severity}[/{sev_style}]" if sev_style else a.severity,
                a.description[:60],
            )
        console.print(table)

    # ── preferences ────────────────────────────────────────────────────

    @app.command("preferences")
    def preferences_command(
        ctx: typer.Context,
        category: str | None = typer.Option(None, "--category", "-c", help="Filter by category"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """List travel preferences."""
        from brain.cli._factory import _ensure_initialized, get_event_log

        settings = _ensure_initialized()
        from brain.travel.goal_store import TravelGoalStore

        store = TravelGoalStore(settings.paths.db_path, event_log=get_event_log())
        prefs = store.list_preferences(category=category)

        if json_out or ctx.obj.get("json_mode"):
            _json_output([p.to_dict() for p in prefs])
            return

        console = Console()
        if not prefs:
            console.print("[dim]No travel preferences found.[/dim]")
            return

        table = Table(title=f"Travel Preferences ({len(prefs)})")
        table.add_column("Category", style="cyan")
        table.add_column("Key")
        table.add_column("Value", style="green")
        table.add_column("Confidence", justify="right")
        table.add_column("Source")

        for p in prefs:
            table.add_row(p.category, p.key, p.value[:40], f"{p.confidence:.2f}", p.source_type)
        console.print(table)

    # ── kg seed ────────────────────────────────────────────────────────

    @app.command("kg-seed")
    def kg_seed_command(
        ctx: typer.Context,
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """Seed the travel knowledge graph with airports, routes, and hotels."""
        from brain.cli._factory import _ensure_initialized

        settings = _ensure_initialized()
        from brain.travel.knowledge_graph import TravelKnowledgeGraph

        kg = TravelKnowledgeGraph(settings.paths.db_path)
        counts = kg.seed_all()

        if json_out or ctx.obj.get("json_mode"):
            _json_output(counts)
            return

        console = Console()
        console.print("\n[bold green]Travel KG seeded:[/bold green]")
        console.print(f"  Airports: {counts['airports']}")
        console.print(f"  Routes: {counts['routes']}")
        console.print(f"  Hotels: {counts['hotels']}")

    # ── kg query ───────────────────────────────────────────────────────

    @app.command("kg-query")
    def kg_query_command(
        ctx: typer.Context,
        query: str = typer.Option(..., "--query", "-q", help="Query string (e.g. 'route:DEL:GOI')"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """Query the travel knowledge graph."""
        from brain.cli._factory import _ensure_initialized

        settings = _ensure_initialized()
        from brain.travel.knowledge_graph import TravelKnowledgeGraph

        kg = TravelKnowledgeGraph(settings.paths.db_path)

        if query.startswith("route:"):
            parts = query.split(":")
            if len(parts) == 3:
                routes = kg.find_routes(parts[1], parts[2])
                if json_out or ctx.obj.get("json_mode"):
                    _json_output(routes)
                    return
                console = Console()
                if not routes:
                    console.print(f"[dim]No routes found: {parts[1]} -> {parts[2]}[/dim]")
                    return
                for r in routes:
                    meta = r.get("metadata", {})
                    console.print(f"  Route: {parts[1]} -> {parts[2]}")
                    console.print(f"    Airlines: {', '.join(meta.get('airlines', []))}")
                    console.print(f"    Duration: {meta.get('duration_min', '?')} min")
                    console.print(f"    Base price: INR {meta.get('base_price', '?')}")
                return

        # Generic node query
        results = kg.graph.query_nodes(query)
        if json_out or ctx.obj.get("json_mode"):
            _json_output(results)
            return

        console = Console()
        if not results:
            console.print(f"[dim]No results for: {query}[/dim]")
            return

        for node in results:
            console.print(
                f"  [{node.get('node_type', '?')}] {node.get('name', '?')} ({node.get('node_id', '')})"  # noqa: E501
            )

    # ── maps-ground (Gemini Grounding with Google Maps) ────────────────

    @app.command("maps-ground")
    def maps_ground_command(
        ctx: typer.Context,
        query: str = typer.Argument(..., help="Location or place query to ground"),
        lat: float = typer.Option(None, "--lat", help="Latitude for location context"),
        lng: float = typer.Option(None, "--lng", help="Longitude for location context"),
        widget: bool = typer.Option(False, "--widget", help="Request a Maps widget context token"),
        user_context: str = typer.Option("", "--context", help="Non-PII preference context"),
        force: bool = typer.Option(
            False, "--force", help="Force grounding even if geo intent not detected"
        ),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON output"),
    ) -> None:
        """Ground a location query against Google Maps via Gemini API.

        Fetches fresh, factual POI data with citations.
        Requires Gemini API access to be configured.

        Examples
        --------
        sb travel maps-ground "Best vegetarian restaurants near Connaught Place"
        sb travel maps-ground "Cafes open now in Bandra" --lat 19.06 --lng 72.83
        sb travel maps-ground "Things to do in Dharamshala" --widget --json
        """
        from brain.config import get_settings
        from brain.travel.grounding import (
            GeminiMapsGrounder,
            GroundingCache,
            MapsGroundingRequest,
            needs_maps_grounding,
        )

        settings = get_settings()
        cfg = settings.maps_grounding

        # Gate check (unless --force)
        if not force and not needs_maps_grounding(query):
            console = Console()
            console.print(
                "[yellow]Geo intent not detected in query. "
                "Use --force to run grounding anyway.[/yellow]"
            )
            return

        # Build grounder
        import os

        api_key = os.environ.get("GEMINI_API_KEY", "")
        if not api_key:
            console = Console()
            setup_hint = provider_setup_hint("gemini")
            if setup_hint:
                console.print(
                    "[red]Gemini API key is not set.[/red]\n"
                    f"Configure Gemini via `{setup_hint}` to use Maps Grounding."
                )
            else:
                console.print("[red]Gemini API key is not set.[/red]")
            raise typer.Exit(code=1)

        cache_path = settings.paths.state_dir / "maps_grounding_cache.db"
        cache = GroundingCache(
            db_path=cache_path,
            default_ttl_seconds=cfg.cache_ttl_seconds,
        )
        grounder = GeminiMapsGrounder(
            api_key=api_key,
            model=os.environ.get("SB_TRAVEL_MAPS_GROUNDING_MODEL", cfg.model),
            timeout_s=cfg.timeout_seconds,
            enable_widget_default=widget,
            max_retries=cfg.max_retries,
            cache=cache,
        )

        req = MapsGroundingRequest(
            query=query,
            lat=lat if lat != 0.0 else None,
            lng=lng if lng != 0.0 else None,
            user_context=user_context or None,
            enable_widget=widget,
        )

        resp = grounder.ground(req)

        if json_out or ctx.obj.get("json_mode"):
            _json_output(resp.to_dict())
            return

        console = Console()
        if resp.error_type:
            console.print(f"[red]Grounding error ({resp.error_type}):[/red] {resp.error_message}")
            return

        console.print(
            f"\n[bold green]Maps Grounding Result[/bold green]  "
            f"[dim](model={resp.model}, latency={resp.latency_ms:.0f}ms, "
            f"grounded={resp.grounded})[/dim]"
        )
        console.print()
        console.print(resp.text or "[dim](no text)[/dim]")

        if resp.citations:
            console.print(f"\n[bold]Sources ({len(resp.citations)}):[/bold]")
            for c in resp.citations:
                place = f"  place_id={c.place_id}" if c.place_id else ""
                console.print(f"  • {c.title or '(no title)'} — {c.uri}{place}")

        if resp.widget_context_token:
            console.print(f"\n[bold]Widget Context Token:[/bold] {resp.widget_context_token}")
