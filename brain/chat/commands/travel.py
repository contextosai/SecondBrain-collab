"""The /travel slash command for cognitive travel planning in the chat REPL."""

from __future__ import annotations

import json
from typing import Any

from rich.table import Table

from .base import CommandContext, confirm_mutating_command
from .parsing import FlagSpec, parse_flags


class TravelCommand:
    name = "travel"
    aliases: tuple[str, ...] = ()
    help_text = "/travel <cognitive|flights|hotels|intents|decisions|semantic|ask|plan|midway|goals|goal|simulate|recommend|book|monitor|preferences|kg-seed|kg-query|view>"  # noqa: E501

    def __init__(self, ctx: CommandContext) -> None:
        _ = ctx

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "help": None,
            "cognitive": {
                "--origin": None,
                "--destination": None,
                "--dates": None,
                "--budget": None,
                "--max-results": None,
                "--trace": None,
                "--view": None,
                "--show": None,
                "--hide": None,
            },
            "view": {
                "user": None,
                "debug": None,
                "ops": None,
                "audit": None,
                "show": None,
                "hide": None,
                "redact": None,
                "reset": None,
                "status": None,
            },
            "flights": {
                "search": {"--cabin-class": None},
                "calendar": {"--cabin-class": None},
                "review": None,
                "status": None,
            },
            "hotels": {
                "search": {"--check-in": None, "--check-out": None, "--guests": None},
                "detail": None,
                "reviews": None,
                "highlights": None,
                "status": None,
            },
            "intents": None,
            "decisions": {"--type": None, "--limit": None},
            "semantic": {
                "--origin": None,
                "--destination": None,
                "--dates": None,
                "--budget": None,
                "--max-results": None,
            },
            "ask": {
                "--origin": None,
                "--destination": None,
                "--dates": None,
                "--budget": None,
                "--max-results": None,
            },
            "plan": {"--origin": None, "--dates": None, "--budget": None, "--currency": None},
            "midway": {
                "--dates": None,
                "--budget": None,
                "--min-stars": None,
                "--max-results": None,
            },
            "goals": {"--status": None},
            "goal": None,
            "simulate": {"--runs": None},
            "recommend": None,
            "book": {"--confirm": None, "--yes": None},
            "monitor": None,
            "preferences": {"--category": None},
            "kg-seed": None,
            "kg-query": {"--query": None},
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        if len(tokens) == 1 or tokens[1] in {"help", "-h", "--help"}:
            self._print_help(ctx)
            return False

        action = tokens[1].lower()
        args = tokens[2:]
        handlers = {
            "cognitive": self._cognitive,
            "flights": self._flights,
            "hotels": self._hotels,
            "intents": self._intents,
            "decisions": self._decisions,
            "semantic": self._semantic,
            "ask": self._ask,
            "plan": self._plan,
            "midway": self._midway,
            "goals": self._goals,
            "goal": self._goal,
            "simulate": self._simulate,
            "recommend": self._recommend,
            "book": self._book,
            "monitor": self._monitor,
            "preferences": self._preferences,
            "kg-seed": self._kg_seed,
            "kg-query": self._kg_query,
            "view": self._view,
        }
        handler = handlers.get(action)
        if handler is None:
            ctx.console.print(f"[red]Unknown /travel action:[/red] {action}")
            self._print_help(ctx)
            return False
        return handler(args, state, ctx)

    def _print_help(self, ctx: CommandContext) -> None:
        from rich.panel import Panel as _Panel

        ctx.console.print(
            _Panel(
                "\n".join(
                    [
                        "[bold cyan]★ /travel cognitive[/bold cyan] <query> — Multi-agent AI planner (Think→Plan→Act→Reflect)",  # noqa: E501
                        "  /travel ask <query> — Single-intent holistic planner",
                        "  /travel flights <search|calendar|review|status> — Live flights via MCP",
                        "  /travel hotels <search|detail|reviews|highlights|status> — Live hotels via MCP",  # noqa: E501
                        "",
                        "[dim]Planning & Booking[/dim]",
                        "  /travel plan <dest> [--origin] [--dates] [--budget]",
                        "  /travel simulate <goal_id>  →  /travel recommend <goal_id>",
                        "  /travel book <goal_id> <plan_id> --confirm",
                        "",
                        "[dim]Research[/dim]",
                        "  /travel midway <origin> <dest> [--dates] [--budget]",
                        "  /travel intents  |  /travel decisions  |  /travel semantic <query>",
                        "",
                        "[dim]Monitoring & Preferences[/dim]",
                        "  /travel goals  |  /travel goal <id>  |  /travel monitor",
                        "  /travel preferences  |  /travel kg-seed  |  /travel kg-query",
                        "",
                        "[dim]Output View Control[/dim]",
                        "  /travel view [user|debug|ops|audit]  — set session ViewSpec preset",
                        "  /travel view show <sections>         — add sections (comma-list)",
                        "  /travel view hide <sections>         — remove sections",
                        "  /travel view redact on|off           — toggle embedding redaction",
                        "  /travel view reset                   — revert to default",
                        "  /travel cognitive … --view debug     — per-call override",
                    ]
                ),
                title="🧳 Travel Agent",
                border_style="cyan",
            )
        )

    # ── cognitive (multi-agent) ──────────────────────────────────────

    def _cognitive(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        from rich.panel import Panel as _Panel

        from brain.travel.renderer import render_turn
        from brain.travel.turn_report import resolve_view

        specs = [
            FlagSpec("--origin", True, str, ""),
            FlagSpec("--destination", True, str, ""),
            FlagSpec("--dates", True, str, ""),
            FlagSpec("--budget", True, float, 0.0),
            FlagSpec("--max-results", True, int, 5),
            FlagSpec("--view", True, str, ""),
            FlagSpec("--show", True, str, ""),
            FlagSpec("--hide", True, str, ""),
        ]
        try:
            flags, positional = parse_flags(args, specs, boolean_flags={"--trace"})
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        query = " ".join(positional).strip()
        if not query:
            ctx.console.print(
                "[red]Usage:[/red] /travel cognitive <query> "
                "[--origin <city>] [--destination <city>] "
                "[--dates <start,end>] [--budget <amount>] [--max-results <n>] "
                "[--trace] [--view user|debug|ops|audit] [--show <sections>] [--hide <sections>]"
            )
            return False

        date_start, date_end = "", ""
        dates_str = str(flags["--dates"])
        if dates_str and "," in dates_str:
            date_start, date_end = [part.strip() for part in dates_str.split(",", 1)]

        show_trace = bool(flags.get("--trace", False))

        # Resolve ViewSpec: session base + per-call overrides
        session_view = getattr(state, "travel_view_spec", None)
        view = resolve_view(
            preset=str(flags.get("--view") or "") or None,
            show=str(flags.get("--show") or "") or None,
            hide=str(flags.get("--hide") or "") or None,
            base_spec=session_view,
        )
        # --trace implies "composition" section (backwards compat)
        if show_trace:
            from dataclasses import replace as _dc_replace

            view = _dc_replace(view, sections=view.sections | {"composition", "plan"})

        from brain.travel.assistant import TravelPocketAssistant

        ctx.console.print("[dim]🧠 Cognitive travel planner starting...[/dim]")
        session_id = getattr(state, "session_id", "") or ""
        # Pass web search client from harness tools if available
        web_client = getattr(getattr(ctx, "tools", None), "web_search_client", None)
        # Pass the active session provider so /provider switches propagate
        _prov = getattr(state, "provider_name", None)
        _mdl = getattr(state, "model", None)
        active_provider = _prov if isinstance(_prov, str) else None
        active_model = _mdl if isinstance(_mdl, str) else None
        assistant = TravelPocketAssistant(
            ctx.settings.paths.db_path,
            event_log=ctx.event_log,
            web_search_client=web_client,
            provider_name=active_provider,
            model=active_model,
        )
        answer = assistant.answer_cognitive(
            query=query,
            origin=str(flags["--origin"]),
            destination=str(flags["--destination"]),
            date_start=date_start,
            date_end=date_end,
            budget_amount=float(flags["--budget"]),
            max_results=max(1, int(flags["--max-results"])),
            session_id=session_id,
            include_runtime_diagnostics=bool({"composition", "context"} & set(view.sections)),
        )

        # ── Summary / Answer panel — routed through ViewSpec ──
        intent = answer.get("intent", "?")
        confidence = float(answer.get("confidence", 0))
        summary = str(answer.get("summary", ""))
        conf_color = "green" if confidence >= 0.7 else ("yellow" if confidence >= 0.5 else "red")

        turn_report = answer.get("_turn_report")
        if turn_report is not None:
            # Augment final_answer with intent/confidence metadata for the answer panel
            from dataclasses import replace as _dc_replace

            enriched_answer = (
                f"{summary}\n\n"
                f"[bold]Intent:[/bold] {intent}  |  "
                f"[bold]Confidence:[/bold] [{conf_color}]{confidence:.0%}[/{conf_color}]"
            )
            turn_report = _dc_replace(turn_report, final_answer=enriched_answer)
            render_turn(turn_report, view)
        else:
            ctx.console.print(
                _Panel(
                    f"{summary}\n\n"
                    f"[bold]Intent:[/bold] {intent}  |  "
                    f"[bold]Confidence:[/bold] [{conf_color}]{confidence:.0%}[/{conf_color}]",
                    title="🧳 Cognitive Travel Result",
                    border_style="green",
                )
            )

        # ── Recommendations table ──
        recommendations = list(answer.get("recommendations", []))
        if recommendations:
            first = recommendations[0]
            if "flight" in first and "hotel" in first:
                table = Table(title=f"Trip Plans ({len(recommendations)})")
                table.add_column("#", style="dim", justify="right")
                table.add_column("Flight", style="cyan", max_width=18)
                table.add_column("Hotel", style="green", max_width=22)
                table.add_column("Total", justify="right", style="bold")
                table.add_column("Score", justify="right")
                table.add_column("Risk", justify="right")
                for i, row in enumerate(recommendations, 1):
                    flight = row.get("flight", {})
                    hotel = row.get("hotel", {})
                    risk = row.get("risk", {})
                    risk_level = risk.get("risk_level", "-") if isinstance(risk, dict) else "-"
                    risk_style = {"low": "green", "medium": "yellow", "high": "red"}.get(
                        risk_level, ""
                    )
                    risk_text = (
                        f"[{risk_style}]{risk_level}[/{risk_style}]" if risk_style else risk_level
                    )
                    table.add_row(
                        str(i),
                        str(flight.get("airline", "")),
                        str(hotel.get("name", ""))[:22],
                        f"₹{float(row.get('total_cost', 0)):,.0f}",
                        f"{float(row.get('score', 0)):.3f}",
                        risk_text,
                    )
                ctx.console.print(table)
            elif "stop_city" in first:
                table = Table(title=f"Midway Stays ({len(recommendations)})")
                table.add_column("Stop", style="cyan")
                table.add_column("Hotel", style="green", max_width=24)
                table.add_column("Drive", justify="right")
                table.add_column("Cost", justify="right")
                table.add_column("Score", justify="right", style="bold")
                for row in recommendations:
                    table.add_row(
                        str(row.get("stop_city", "")),
                        str(row.get("hotel_name", "")),
                        f"{row.get('drive_hours_from_origin', '?')}h+{row.get('drive_hours_to_destination', '?')}h",  # noqa: E501
                        f"₹{float(row.get('price_total', 0)):,.0f}",
                        f"{float(row.get('overall_score', 0)):.3f}",
                    )
                ctx.console.print(table)
            elif "day" in first:
                table = Table(title=f"Itinerary ({len(recommendations)} days)")
                table.add_column("Day", style="bold", justify="right")
                table.add_column("Morning", style="cyan", max_width=30)
                table.add_column("Afternoon", style="green", max_width=30)
                table.add_column("Evening", style="yellow", max_width=30)
                for row in recommendations:
                    table.add_row(
                        str(row.get("day", "")),
                        str(row.get("morning", ""))[:30],
                        str(row.get("afternoon", ""))[:30],
                        str(row.get("evening", ""))[:30],
                    )
                ctx.console.print(table)
            elif "city" in first and "themes" in first:
                table = Table(title=f"Destinations ({len(recommendations)})")
                table.add_column("#", style="dim", justify="right")
                table.add_column("City", style="bold cyan")
                table.add_column("Type", style="green")
                table.add_column("Themes")
                table.add_column("Budget", justify="right")
                table.add_column("Best Months", style="dim")
                table.add_column("Score", justify="right", style="bold")
                for i, row in enumerate(recommendations, 1):
                    table.add_row(
                        str(i),
                        str(row.get("city", "")),
                        str(row.get("trip_type", "")),
                        ", ".join(row.get("themes", []))[:28],
                        f"₹{float(row.get('estimated_budget', 0)):,.0f}",
                        str(row.get("best_months", "")),
                        f"{float(row.get('score', 0)):.3f}",
                    )
                ctx.console.print(table)
            elif "bucket" in first:
                table = Table(title="Budget Split")
                table.add_column("Category", style="cyan")
                table.add_column("Share", justify="right")
                table.add_column("Amount", justify="right", style="bold")
                table.add_column("Per Day", justify="right", style="dim")
                for row in recommendations:
                    table.add_row(
                        str(row.get("bucket", "")).replace("_", " ").title(),
                        f"{float(row.get('share_percent', 0)):.1f}%",
                        f"₹{float(row.get('amount', 0)):,.0f}",
                        f"₹{float(row.get('amount_per_day', 0)):,.0f}",
                    )
                ctx.console.print(table)
            elif "topic" in first:
                for row in recommendations:
                    risk = str(row.get("risk_level", "medium"))
                    risk_style = {"low": "green", "medium": "yellow", "high": "red"}.get(risk, "")
                    ctx.console.print(
                        f"  [{risk_style}]●[/{risk_style}] "
                        f"[bold]{row.get('topic', '')}[/bold]: {row.get('guidance', '')}"
                    )
                    for step in row.get("actionable_steps", []):
                        ctx.console.print(f"    → {step}")
            elif "priority" in first or "action" in first:
                for row in recommendations:
                    prio = row.get("priority", "")
                    action_text = row.get("action", row.get("step", ""))
                    ctx.console.print(f"  [bold]{prio}.[/bold] {action_text}")
            elif "airline" in first or "flight_number" in first:
                table = Table(title=f"Flights ({len(recommendations)})")
                table.add_column("Airline", style="cyan", max_width=18)
                table.add_column("Route", style="green", max_width=16)
                table.add_column("Stops", justify="right")
                table.add_column("Price", justify="right")
                table.add_column("Refund", justify="right")
                table.add_column("Score", justify="right", style="bold")
                for row in recommendations:
                    origin = str(row.get("origin", "")).strip()
                    destination = str(row.get("destination", "")).strip()
                    route = "-"
                    if origin and destination:
                        route = f"{origin}->{destination}"
                    elif origin or destination:
                        route = origin or destination
                    price = float(row.get("price", row.get("total_price", 0)))
                    currency = str(row.get("currency", "INR") or "INR")
                    refundable = "yes" if bool(row.get("refundable", False)) else "no"
                    score = float(row.get("score", row.get("overall_score", 0)))
                    table.add_row(
                        str(row.get("airline", row.get("flight_number", "")))[:18],
                        route,
                        str(int(row.get("stops", 0) or 0)),
                        f"{currency} {price:,.0f}" if price > 0 else "-",
                        refundable,
                        f"{score:.3f}",
                    )
                ctx.console.print(table)
            else:
                # Detect whether all results are simulated (mock fallback)
                is_all_mock = recommendations and all(
                    row.get("source", "mcp") == "mock" for row in recommendations
                )
                title_suffix = " [dim](simulated data)[/dim]" if is_all_mock else ""
                table = Table(title=f"Results ({len(recommendations)}){title_suffix}")
                table.add_column("Name", style="green", max_width=28)
                table.add_column("₹/night", justify="right")
                table.add_column("Total", justify="right")
                table.add_column("Score", justify="right", style="bold")
                for row in recommendations:
                    name = str(row.get("name", row.get("hotel_name", row.get("airline", ""))))[:28]
                    ppn = float(row.get("price_per_night", row.get("price", 0)))
                    total = float(row.get("total_price", ppn))
                    score = float(row.get("score", row.get("overall_score", 0)))
                    ppn_str = f"₹{ppn:,.0f}" if ppn else "-"
                    total_str = f"₹{total:,.0f}" if total else "-"
                    table.add_row(name, ppn_str, total_str, f"{score:.3f}")
                ctx.console.print(table)
                if is_all_mock:
                    ctx.console.print(
                        "[yellow dim]⚠ Hotels MCP unavailable — showing simulated results. "
                        "Check SB_HOTELS_MCP_URL in .env.[/yellow dim]"
                    )

        # ── Web verification results ──
        sub_outputs = answer.get("sub_agent_outputs", {})
        web_data = sub_outputs.get("web_verifier", {}).get("data", {})
        verifications = web_data.get("verifications", []) if isinstance(web_data, dict) else []
        if verifications:
            ctx.console.print()
            web_table = Table(title="🌐 Live Web Verification", show_lines=True)
            web_table.add_column("Aspect", style="cyan", max_width=20)
            web_table.add_column("Finding", max_width=50)
            web_table.add_column("Sources", justify="right", style="dim")
            for v in verifications:
                answer_text = str(v.get("answer", ""))[:100]
                if len(str(v.get("answer", ""))) > 100:
                    answer_text += "..."
                web_table.add_row(
                    str(v.get("aspect", "")),
                    answer_text,
                    str(v.get("source_count", 0)),
                )
            ctx.console.print(web_table)
            web_sources = web_data.get("web_sources", [])
            if web_sources:
                ctx.console.print("[dim]Sources:[/dim]")
                for src in web_sources[:4]:
                    url = src.get("url", "")
                    ctx.console.print(f"  [dim]→ {url}[/dim]")

        # ── Sub-agent activity panel ──
        if sub_outputs:
            agent_lines: list[str] = []
            for agent_name, data in sub_outputs.items():
                status = data.get("status", "?")
                conf = float(data.get("confidence", 0))
                icon = "✓" if status == "ok" else ("◐" if status == "partial" else "✗")
                color = "green" if status == "ok" else ("yellow" if status == "partial" else "red")
                agent_lines.append(
                    f"  [{color}]{icon}[/{color}] {agent_name}: "
                    f"[{color}]{status}[/{color}] ({conf:.0%})"
                )
            ctx.console.print(
                _Panel(
                    "\n".join(agent_lines),
                    title="Sub-Agent Activity",
                    border_style="dim",
                )
            )

        # ── Follow-up questions ──
        followups = list(answer.get("follow_up_questions", []))
        if followups:
            ctx.console.print("[dim]Suggested follow-ups:[/dim]")
            for q in followups[:4]:
                ctx.console.print(f"  [dim]→[/dim] {q}")

        # ── Cognitive trace (if --trace flag; phases also visible via --view debug) ──
        cog_trace = answer.get("cognitive_trace")
        if show_trace and isinstance(cog_trace, dict):
            trace_table = Table(title="Cognitive Trace", show_lines=True)
            trace_table.add_column("Phase", style="bold")
            trace_table.add_column("Duration", justify="right")
            trace_table.add_column("Details", max_width=60)
            for phase in cog_trace.get("phases", []):
                phase_name = phase.get("phase", "?")
                dur = phase.get("duration_ms", 0)
                details = phase.get("data", {})
                detail_str = ", ".join(f"{k}={v}" for k, v in list(details.items())[:4])
                if len(detail_str) > 60:
                    detail_str = detail_str[:57] + "..."
                trace_table.add_row(phase_name, f"{dur}ms", detail_str)
            ctx.console.print(trace_table)
            ctx.console.print(
                f"[dim]Trace: {cog_trace.get('trace_id')} | "
                f"Iterations: {cog_trace.get('iterations')} | "
                f"Total: {cog_trace.get('total_duration_ms')}ms | "
                f"Memory recalled: {cog_trace.get('memory_items_recalled', 0)}[/dim]"
            )

        # ── Inject result into conversation history so LLM has context ──
        # Without this, the next user turn has no memory of what was planned.
        history = getattr(state, "history", None)
        if history is not None:
            # Reconstruct the slash command the user typed as a user turn.
            cmd_parts = ["/travel cognitive", query]
            if flags.get("--origin"):
                cmd_parts += ["--origin", str(flags["--origin"])]
            if flags.get("--destination"):
                cmd_parts += ["--destination", str(flags["--destination"])]
            if dates_str:
                cmd_parts += ["--dates", dates_str]
            if flags.get("--budget"):
                cmd_parts += ["--budget", str(flags["--budget"])]
            history.append({"role": "user", "content": " ".join(cmd_parts)})

            # Build a compact plain-text summary of the result for the assistant turn.
            lines: list[str] = [summary]
            if recommendations:
                first = recommendations[0]
                if "flight" in first and "hotel" in first:
                    lines.append(f"\nTop {len(recommendations)} trip plan(s) found:")
                    for i, row in enumerate(recommendations[:5], 1):
                        fl = row.get("flight", {})
                        ht = row.get("hotel", {})
                        cost = float(row.get("total_cost", 0))
                        score = float(row.get("score", 0))
                        lines.append(
                            f"  {i}. Flight: {fl.get('airline', '?')} "
                            f"({fl.get('flight_number', '')}), "
                            f"Hotel: {ht.get('name', '?')}, "
                            f"Total: ₹{cost:,.0f}, Score: {score:.3f}"
                        )
            if followups:
                lines.append("\nSuggested follow-ups: " + "; ".join(followups[:3]))
            history.append({"role": "assistant", "content": "\n".join(lines)})

        return False

    # ── view control ────────────────────────────────────────────────────

    def _view(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        from dataclasses import replace as _dc_replace

        from brain.travel.turn_report import PRESETS, ViewSpec, resolve_view

        current: ViewSpec = getattr(state, "travel_view_spec", None) or ViewSpec()

        if not args or args[0] == "status":
            ctx.console.print(
                f"[dim]Current travel view:[/dim] sections={set(current.sections)}, redact={current.redact}"  # noqa: E501
            )
            return False

        sub = args[0].lower()

        if sub in PRESETS:
            state.travel_view_spec = resolve_view(preset=sub)
            ctx.console.print(f"[green]Travel view set to preset:[/green] {sub}")
        elif sub == "show" and len(args) > 1:
            state.travel_view_spec = resolve_view(show=args[1], base_spec=current)
            ctx.console.print(f"[green]Added sections:[/green] {args[1]}")
        elif sub == "hide" and len(args) > 1:
            state.travel_view_spec = resolve_view(hide=args[1], base_spec=current)
            ctx.console.print(f"[yellow]Hidden sections:[/yellow] {args[1]}")
        elif sub == "redact":
            on = len(args) < 2 or args[1].lower() != "off"
            state.travel_view_spec = _dc_replace(current, redact=on)
            ctx.console.print(f"[dim]Redaction:[/dim] {'on' if on else 'off'}")
        elif sub == "reset":
            state.travel_view_spec = None
            ctx.console.print("[dim]Travel view reset to default (user preset per call).[/dim]")
        else:
            ctx.console.print(
                "[red]Usage:[/red] /travel view "
                "[user|debug|ops|audit|show <sections>|hide <sections>|redact on|off|reset]"
            )
        return False

    # ── flights (MCP) ─────────────────────────────────────────────────

    def _flights(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        if not args or args[0] in {"help", "-h", "--help"}:
            ctx.console.print(
                "[bold]Usage:[/bold]\n"
                "  /travel flights search <query> [--cabin-class E]\n"
                "  /travel flights calendar <intent> [--cabin-class E]\n"
                "  /travel flights review <contextHashKey>\n"
                "  /travel flights status"
            )
            return False

        sub = args[0].lower()
        sub_args = args[1:]

        if sub == "status":
            return self._flights_status(ctx)
        elif sub == "search":
            return self._flights_search(sub_args, state, ctx)
        elif sub == "calendar":
            return self._flights_calendar(sub_args, ctx)
        elif sub == "review":
            return self._flights_review(sub_args, ctx)
        else:
            ctx.console.print(f"[red]Unknown flights action:[/red] {sub}")
            return False

    def _flights_status(self, ctx: CommandContext) -> bool:
        from brain.travel.flights_mcp import FlightsMCPClient

        client = FlightsMCPClient()
        available = client.is_available()
        if available:
            ctx.console.print("[green]Flights MCP server is available.[/green]")
        else:
            ctx.console.print("[red]Flights MCP server is not reachable.[/red]")
        return False

    def _flights_search(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        specs = [
            FlagSpec("--cabin-class", True, str, "E"),
            FlagSpec("--origin", True, str, ""),
            FlagSpec("--destination", True, str, ""),
            FlagSpec("--date", True, str, ""),
            FlagSpec("--adults", True, int, 1),
        ]
        try:
            flags, positional = parse_flags(args, specs)
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False

        origin = str(flags["--origin"]).strip()
        destination = str(flags["--destination"]).strip()
        date_str = str(flags["--date"]).strip()
        query = " ".join(positional).strip()

        # If no explicit flags, try to parse "<origin> to <destination> on <date>" from positional
        if (not origin or not destination) and query:
            parts_lower = query.lower()
            if " to " in parts_lower:
                idx = parts_lower.index(" to ")
                origin = origin or query[:idx].strip()
                rest = query[idx + 4 :].strip()
                if " on " in rest.lower():
                    idx2 = rest.lower().index(" on ")
                    destination = destination or rest[:idx2].strip()
                    date_str = date_str or rest[idx2 + 4 :].strip()
                else:
                    destination = destination or rest

        if not origin or not destination:
            ctx.console.print(
                "[red]Usage:[/red] /travel flights search <origin> to <destination> [on <date>]\n"
                "  or: /travel flights search --origin DEL --destination GOI --date 2026-03-15"
            )
            return False

        # Build intent: Origin-Destination-YYYYMMDD
        date_part = ""
        if date_str:
            date_part = self._normalize_date(date_str)
        intent = f"{origin}-{destination}" + (f"-{date_part}" if date_part else "")

        # Build descriptive user_query
        adults = max(1, int(flags["--adults"]))
        cabin = str(flags["--cabin-class"])
        cabin_name = {"E": "economy", "B": "business", "PE": "premium economy", "F": "first"}.get(
            cabin, cabin
        )
        user_query = (
            f"Flights from {origin} to {destination}"
            + (f" on {date_str}" if date_str else "")
            + f", {adults} adult{'s' if adults > 1 else ''}, {cabin_name}"
        )

        import uuid as _uuid

        from brain.travel.flights_mcp import FlightsMCPClient

        ctx.console.print(f"[dim]Searching: {user_query}[/dim]")
        client = FlightsMCPClient.from_config()
        session_id = getattr(state, "session_id", "") or _uuid.uuid4().hex[:8]
        result = client.search_flights(
            session_id=str(session_id),
            user_id="secondbrain",
            user_query=user_query,
            intent=intent,
            cabin_class=cabin,
        )

        if not result.ok:
            ctx.console.print(f"[red]MCP error:[/red] {result.error_message}")
            return False

        # Parse MCP response
        output = result.output or {}
        content = output.get("content", [])
        if not content:
            ctx.console.print("[yellow]No response content from MCP server.[/yellow]")
            return False

        text_payload = content[0].get("text", "{}") if content else "{}"
        try:
            data = json.loads(text_payload)
        except json.JSONDecodeError:
            ctx.console.print("[yellow]Could not parse MCP response.[/yellow]")
            return False

        status = data.get("status", "")
        if "ERROR" in status:
            errors = data.get("errors", [])
            msg = errors[0].get("error_message", status) if errors else status
            ctx.console.print(f"[red]Search error:[/red] {msg}")
            return False

        # Display results
        intent_text = data.get("intent_text", "")
        cr_id = data.get("cr_id", "")
        flight_data = data.get("data", {})
        meta = flight_data.get("meta_context", {})
        gc_data = meta.get("general_context", {}).get("data", {})
        pagination = flight_data.get("pagination", {})
        total = pagination.get("total_results", pagination.get("total", 0))
        min_price = gc_data.get("total_min", "?")

        ctx.console.print(f"\n[bold green]{intent_text}[/bold green]")
        ctx.console.print(f"[dim]cr_id: {cr_id}[/dim]")

        tips = gc_data.get("tips", [])
        if tips:
            for tip in tips[:3]:
                ctx.console.print(f"  [dim]tip:[/dim] {tip}")

        flights_text = flight_data.get("resource_context_data", [])
        if not flights_text:
            ctx.console.print(f"[yellow]No flights found (total: {total}).[/yellow]")
            return False

        table = Table(title=f"Flights ({len(flights_text)} of {total}, from INR {min_price})")
        table.add_column("#", style="dim", justify="right")
        table.add_column("Route", style="cyan", max_width=50)
        table.add_column("Fare", justify="right", style="bold")
        table.add_column("Details", style="dim", max_width=40)

        for i, ft in enumerate(flights_text[:15]):
            parts = ft.split(" || ")
            route = parts[0] if parts else ""
            fare = parts[1] if len(parts) > 1 else ""
            details = " | ".join(parts[2:4]) if len(parts) > 2 else ""
            # Trim FLIGHT: prefix
            if route.startswith("FLIGHT: "):
                route = route[8:]
            table.add_row(str(i + 1), route[:50], fare[:30], details[:40])
        ctx.console.print(table)

        if len(flights_text) > 15:
            ctx.console.print(f"[dim]... and {len(flights_text) - 15} more flights[/dim]")

        return False

    @staticmethod
    def _normalize_date(raw: str) -> str:
        """Try to normalize a date string to YYYYMMDD for MCP intent."""
        import re
        from datetime import datetime

        # Already YYYYMMDD or YYYY-MM-DD
        clean = raw.replace("-", "")
        if re.match(r"^\d{8}$", clean):
            return clean

        # Try common formats
        for fmt in ("%d %b %Y", "%d %B %Y", "%b %d %Y", "%d/%m/%Y", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(raw.strip(), fmt)
                return dt.strftime("%Y%m%d")
            except ValueError:
                continue

        # Fall back: return raw without spaces/dashes
        return re.sub(r"[^a-zA-Z0-9]", "", raw)

    def _flights_calendar(self, args: list[str], ctx: CommandContext) -> bool:
        specs = [FlagSpec("--cabin-class", True, str, "E")]
        try:
            flags, positional = parse_flags(args, specs)
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        intent = " ".join(positional).strip()
        if not intent:
            ctx.console.print(
                "[red]Usage:[/red] /travel flights calendar <intent> [--cabin-class E]"
            )
            return False

        from brain.travel.flights_mcp import FlightsMCPClient

        ctx.console.print("[dim]Fetching fare calendar via MCP...[/dim]")
        client = FlightsMCPClient()
        result = client.fare_calendar(
            intent=intent,
            cabin_class=str(flags["--cabin-class"]),
        )

        if not result.ok:
            ctx.console.print(f"[red]MCP error:[/red] {result.error_message}")
            return False

        output = result.output or {}
        raw_text = json.dumps(output, indent=2, default=str)
        if len(raw_text) > 3000:
            raw_text = raw_text[:3000] + "\n..."
        ctx.console.print(raw_text)
        return False

    def _flights_review(self, args: list[str], ctx: CommandContext) -> bool:
        if not args:
            ctx.console.print("[red]Usage:[/red] /travel flights review <contextHashKey>")
            return False

        context_key = args[0]
        from brain.travel.flights_mcp import FlightsMCPClient

        ctx.console.print("[dim]Reviewing flight via MCP...[/dim]")
        client = FlightsMCPClient()
        result = client.review_flight(contextHashKey=context_key)

        if not result.ok:
            ctx.console.print(f"[red]MCP error:[/red] {result.error_message}")
            return False

        output = result.output or {}
        raw_text = json.dumps(output, indent=2, default=str)
        if len(raw_text) > 3000:
            raw_text = raw_text[:3000] + "\n..."
        ctx.console.print(raw_text)
        return False

    # ── hotels (MCP) ────────────────────────────────────────────────────

    def _hotels(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        if not args or args[0] in {"help", "-h", "--help"}:
            ctx.console.print(
                "[bold]Usage:[/bold]\n"
                "  /travel hotels search <city> [--check-in YYYY-MM-DD] [--check-out YYYY-MM-DD] [--guests N]\n"  # noqa: E501
                "  /travel hotels detail <hotel_id> [--city <city>]\n"
                "  /travel hotels reviews <hotel_id>\n"
                "  /travel hotels highlights <city|hotel_id>\n"
                "  /travel hotels status"
            )
            return False

        sub = args[0].lower()
        sub_args = args[1:]

        if sub == "status":
            return self._hotels_status(ctx)
        elif sub == "search":
            return self._hotels_search(sub_args, state, ctx)
        elif sub == "detail":
            return self._hotels_detail(sub_args, ctx)
        elif sub == "reviews":
            return self._hotels_reviews(sub_args, ctx)
        elif sub == "highlights":
            return self._hotels_highlights(sub_args, ctx)
        else:
            ctx.console.print(f"[red]Unknown hotels action:[/red] {sub}")
            return False

    def _hotels_status(self, ctx: CommandContext) -> bool:
        from brain.travel.hotels_mcp import HotelsMCPClient

        client = HotelsMCPClient.from_config()
        available = client.is_available()
        if available:
            ctx.console.print("[green]Hotels MCP server is available.[/green]")
        else:
            ctx.console.print("[red]Hotels MCP server is not reachable.[/red]")
        return False

    def _hotels_search(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        specs = [
            FlagSpec("--check-in", True, str, ""),
            FlagSpec("--check-out", True, str, ""),
            FlagSpec("--guests", True, int, 1),
            FlagSpec("--rooms", True, int, 1),
        ]
        try:
            flags, positional = parse_flags(args, specs)
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False

        city = " ".join(positional).strip()
        if not city:
            ctx.console.print(
                "[red]Usage:[/red] /travel hotels search <city> "
                "[--check-in YYYY-MM-DD] [--check-out YYYY-MM-DD] [--guests N]"
            )
            return False

        check_in = str(flags["--check-in"]).strip()
        check_out = str(flags["--check-out"]).strip()
        guests = max(1, int(flags["--guests"]))
        rooms = max(1, int(flags["--rooms"]))

        from brain.travel.hotels_mcp import HotelsMCPClient

        rephrased = f"hotels in {city}"
        if check_in:
            rephrased += f" from {check_in}"
        if check_out:
            rephrased += f" to {check_out}"

        ctx.console.print(f"[dim]Searching: {rephrased}[/dim]")
        client = HotelsMCPClient.from_config()
        result = client.search_hotels(
            city=city,
            rephrased_query=rephrased,
            check_in=check_in,
            check_out=check_out,
            guests=guests,
            rooms=rooms,
        )

        if not result.ok:
            ctx.console.print(f"[red]MCP error:[/red] {result.error_message}")
            return False

        # Parse MCP response
        output = result.output or {}
        content = output.get("content", [])
        if content and isinstance(content[0], dict):
            text_payload = content[0].get("text", "{}")
            try:
                data = json.loads(text_payload)
            except json.JSONDecodeError:
                data = output
        else:
            data = output

        hotel_data = data.get("data", data)
        resource_data = (
            (hotel_data.get("resourceContextData") or hotel_data.get("resource_context_data") or [])
            if isinstance(hotel_data, dict)
            else []
        )

        if not resource_data:
            # Try direct hotels list
            hotels_list = hotel_data.get("hotels", []) if isinstance(hotel_data, dict) else []
            if not hotels_list:
                raw = json.dumps(data, indent=2, default=str)
                if len(raw) > 3000:
                    raw = raw[:3000] + "\n..."
                ctx.console.print(raw)
                return False
            resource_data = hotels_list

        ctx.console.print(f"\n[bold green]Hotels in {city}[/bold green]")

        if isinstance(resource_data[0], str):
            # Pipe-delimited text format: Name||ID||Location||Features...
            import re as _re

            table = Table(title=f"Hotels ({len(resource_data)})")
            table.add_column("#", style="dim", justify="right")
            table.add_column("Hotel", style="cyan", max_width=28)
            table.add_column("Stars", justify="right")
            table.add_column("Location", style="dim", max_width=30)
            table.add_column("Features", max_width=35)
            for i, item in enumerate(resource_data[:15]):
                parts = [p.strip() for p in item.split("||")]
                name = parts[0] if parts else "?"
                stars_str = ""
                location = ""
                features: list[str] = []
                for p in parts[2:]:
                    star_m = _re.search(r"(\d+)\s*[Ss]tar", p)
                    if star_m:
                        stars_str = star_m.group(1)
                    elif "km" in p.lower() or "beach" in p.lower() or "," in p:
                        if not location:
                            location = p.strip()
                    elif p.strip():
                        features.append(p.strip())
                table.add_row(
                    str(i + 1),
                    name[:28],
                    f"{stars_str}★" if stars_str else "-",
                    location[:30],
                    ", ".join(features[:3])[:35],
                )
            ctx.console.print(table)
        elif isinstance(resource_data[0], dict):
            # Structured format
            table = Table(title=f"Hotels ({len(resource_data)})")
            table.add_column("#", style="dim", justify="right")
            table.add_column("Name", style="cyan", max_width=30)
            table.add_column("Stars", justify="right")
            table.add_column("Price", justify="right", style="bold")
            table.add_column("Rating", justify="right")
            for i, item in enumerate(resource_data[:15]):
                name = str(item.get("name", item.get("hotel_name", "?")))[:30]
                stars = str(item.get("stars", item.get("star_rating", "-")))
                price = item.get("price", item.get("price_per_night", 0))
                rating = str(item.get("rating", item.get("user_rating", "-")))
                table.add_row(
                    str(i + 1),
                    name,
                    f"{stars}" if stars != "-" else "-",
                    f"INR {float(price):,.0f}" if price else "-",
                    rating,
                )
            ctx.console.print(table)

        if len(resource_data) > 15:
            ctx.console.print(f"[dim]... and {len(resource_data) - 15} more hotels[/dim]")

        return False

    def _hotels_detail(self, args: list[str], ctx: CommandContext) -> bool:
        specs = [FlagSpec("--city", True, str, "")]
        try:
            flags, positional = parse_flags(args, specs)
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if not positional:
            ctx.console.print("[red]Usage:[/red] /travel hotels detail <hotel_id> [--city <city>]")
            return False

        hotel_id = positional[0]
        from brain.travel.hotels_mcp import HotelsMCPClient

        ctx.console.print("[dim]Fetching hotel detail via MCP...[/dim]")
        client = HotelsMCPClient.from_config()
        result = client.hotel_detail(
            hotel_id=hotel_id,
            city=str(flags["--city"]),
        )

        if not result.ok:
            ctx.console.print(f"[red]MCP error:[/red] {result.error_message}")
            return False

        output = result.output or {}
        raw = json.dumps(output, indent=2, default=str)
        if len(raw) > 3000:
            raw = raw[:3000] + "\n..."
        ctx.console.print(raw)
        return False

    def _hotels_reviews(self, args: list[str], ctx: CommandContext) -> bool:
        if not args:
            ctx.console.print("[red]Usage:[/red] /travel hotels reviews <hotel_id>")
            return False

        hotel_id = args[0]
        from brain.travel.hotels_mcp import HotelsMCPClient

        ctx.console.print("[dim]Fetching hotel reviews via MCP...[/dim]")
        client = HotelsMCPClient.from_config()
        result = client.hotel_reviews(hotel_id=hotel_id)

        if not result.ok:
            ctx.console.print(f"[red]MCP error:[/red] {result.error_message}")
            return False

        output = result.output or {}
        raw = json.dumps(output, indent=2, default=str)
        if len(raw) > 3000:
            raw = raw[:3000] + "\n..."
        ctx.console.print(raw)
        return False

    def _hotels_highlights(self, args: list[str], ctx: CommandContext) -> bool:
        if not args:
            ctx.console.print("[red]Usage:[/red] /travel hotels highlights <city|hotel_id>")
            return False

        target = " ".join(args).strip()
        from brain.travel.hotels_mcp import HotelsMCPClient

        ctx.console.print("[dim]Fetching highlights via MCP...[/dim]")
        client = HotelsMCPClient.from_config()

        # Try city highlights first, then hotel highlights
        result = client.city_highlights(city=target)
        if not result.ok:
            result = client.hotel_highlights(hotel_id=target)

        if not result.ok:
            ctx.console.print(f"[red]MCP error:[/red] {result.error_message}")
            return False

        output = result.output or {}
        raw = json.dumps(output, indent=2, default=str)
        if len(raw) > 3000:
            raw = raw[:3000] + "\n..."
        ctx.console.print(raw)
        return False

    # ── intents ────────────────────────────────────────────────────────

    def _intents(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        _ = state
        if args:
            ctx.console.print("[red]Usage:[/red] /travel intents")
            return False
        from brain.travel.intent_catalog import list_travel_intents

        intents = list_travel_intents()
        table = Table(title=f"Travel Intents ({len(intents)})")
        table.add_column("Intent", style="cyan", max_width=24)
        table.add_column("Category")
        table.add_column("Risk")
        table.add_column("Required Slots", max_width=24)
        for item in intents:
            table.add_row(
                str(item.get("intent_id", "")),
                str(item.get("category", "")),
                str(item.get("risk_tier", "")),
                ", ".join(item.get("required_slots", [])) or "-",
            )
        ctx.console.print(table)
        return False

    # ── decisions ──────────────────────────────────────────────────────

    def _decisions(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        _ = state
        specs = [
            FlagSpec("--type", True, str, ""),
            FlagSpec("--limit", True, int, 20),
        ]
        try:
            flags, positional = parse_flags(args, specs)
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if positional:
            ctx.console.print(
                "[red]Usage:[/red] /travel decisions [--type <decision_type>] [--limit <n>]"
            )
            return False

        from brain.travel.decision_catalog import TravelDecisionCatalogService

        svc = TravelDecisionCatalogService(ctx.settings.paths.db_path, event_log=ctx.event_log)
        rows = svc.list(
            decision_type=str(flags["--type"]).strip() or None,
            limit=max(1, int(flags["--limit"])),
        )
        if not rows:
            ctx.console.print("[dim]No travel decisions recorded yet.[/dim]")
            return False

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
        ctx.console.print(table)
        return False

    # ── semantic preview ───────────────────────────────────────────────

    def _semantic(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        _ = state
        specs = [
            FlagSpec("--origin", True, str, ""),
            FlagSpec("--destination", True, str, ""),
            FlagSpec("--dates", True, str, ""),
            FlagSpec("--budget", True, float, 0.0),
            FlagSpec("--max-results", True, int, 5),
        ]
        try:
            flags, positional = parse_flags(args, specs)
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        query = " ".join(positional).strip()
        if not query:
            ctx.console.print(
                "[red]Usage:[/red] /travel semantic <query> [--origin <city>] [--destination <city>] "  # noqa: E501
                "[--dates <start,end>] [--budget <amount>] [--max-results <n>]"
            )
            return False

        date_start, date_end = "", ""
        dates_str = str(flags["--dates"])
        if dates_str and "," in dates_str:
            date_start, date_end = [part.strip() for part in dates_str.split(",", 1)]

        from brain.travel.assistant import TravelPocketAssistant

        _prov = getattr(state, "provider_name", None)
        _mdl = getattr(state, "model", None)
        active_provider = _prov if isinstance(_prov, str) else None
        active_model = _mdl if isinstance(_mdl, str) else None
        assistant = TravelPocketAssistant(
            ctx.settings.paths.db_path,
            event_log=ctx.event_log,
            provider_name=active_provider,
            model=active_model,
        )
        answer = assistant.answer_query(
            query=query,
            origin=str(flags["--origin"]),
            destination=str(flags["--destination"]),
            date_start=date_start,
            date_end=date_end,
            budget_amount=float(flags["--budget"]),
            max_results=max(1, int(flags["--max-results"])),
        )
        ctx.console.print(f"\n[bold green]{answer.get('summary', 'Semantic preview')}[/bold green]")
        ctx.console.print(f"[bold]Intent:[/bold] {answer.get('intent', '-')}")
        layers = answer.get("semantic_layers", {}) or {}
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
        ctx.console.print(table)
        return False

    # ── plan ───────────────────────────────────────────────────────────

    def _plan(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        specs = [
            FlagSpec("--origin", True, str, "DEL"),
            FlagSpec("--dates", True, str, ""),
            FlagSpec("--budget", True, float, 0.0),
            FlagSpec("--currency", True, str, "INR"),
        ]
        try:
            flags, positional = parse_flags(args, specs)
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if not positional:
            ctx.console.print(
                "[red]Usage:[/red] /travel plan <destination> "
                "[--origin <code>] [--dates <start,end>] [--budget <amount>]"
            )
            return False

        destination = positional[0]
        origin = str(flags["--origin"])
        dates_str = str(flags["--dates"])
        date_start, date_end = "", ""
        if dates_str and "," in dates_str:
            date_start, date_end = dates_str.split(",", 1)

        from brain.travel.goal_manager import TravelGoalManager
        from brain.travel.planner import TravelPlanner

        manager = TravelGoalManager(ctx.settings.paths.db_path, event_log=ctx.event_log)
        goal_metadata = {
            "source": "chat.travel.plan",
            "session_id": str(getattr(state, "session_id", "") or ""),
            "provider": str(getattr(state, "provider_name", "") or ""),
            "model": str(getattr(state, "model", "") or ""),
        }
        goal = manager.create_goal(
            destination=destination,
            origin=origin,
            date_start=date_start.strip(),
            date_end=date_end.strip(),
            budget_amount=float(flags["--budget"]),
            budget_currency=str(flags["--currency"]),
            metadata=goal_metadata,
        )
        manager.transition(goal.goal_id, "searching", reason="Plan generation started")

        planner = TravelPlanner(ctx.settings.paths.db_path, event_log=ctx.event_log)
        plans = planner.generate_plans(goal.goal_id)
        manager.transition(goal.goal_id, "optimizing", reason=f"{len(plans)} plans generated")

        ctx.console.print(f"\n[bold green]Travel goal created:[/bold green] {goal.goal_id}")
        ctx.console.print(
            f"  {goal.origin} -> {goal.destination} | "
            f"{goal.date_start} to {goal.date_end} | "
            f"Budget: {goal.budget_currency} {goal.budget_amount}"
        )

        if not plans:
            ctx.console.print("[yellow]No plans found within constraints.[/yellow]")
            return False

        table = Table(title=f"Candidate Plans ({len(plans)})")
        table.add_column("Plan ID", style="dim", max_width=20)
        table.add_column("Rank", justify="right")
        table.add_column("Cost", justify="right", style="cyan")
        table.add_column("Score", justify="right", style="green")
        table.add_column("Flight", max_width=30)
        table.add_column("Hotel", max_width=30)

        for plan in plans:
            flight_info, hotel_info = "", ""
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
        ctx.console.print(table)
        return False

    # ── ask (holistic assistant) ──────────────────────────────────────

    def _ask(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        _ = state
        specs = [
            FlagSpec("--origin", True, str, ""),
            FlagSpec("--destination", True, str, ""),
            FlagSpec("--dates", True, str, ""),
            FlagSpec("--budget", True, float, 0.0),
            FlagSpec("--max-results", True, int, 5),
        ]
        try:
            flags, positional = parse_flags(args, specs)
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        query = " ".join(positional).strip()
        if not query:
            ctx.console.print(
                "[red]Usage:[/red] /travel ask <query> [--origin <city>] [--destination <city>] "
                "[--dates <start,end>] [--budget <amount>] [--max-results <n>]"
            )
            return False

        date_start, date_end = "", ""
        dates_str = str(flags["--dates"])
        if dates_str and "," in dates_str:
            date_start, date_end = [part.strip() for part in dates_str.split(",", 1)]

        from brain.travel.assistant import TravelPocketAssistant

        _prov = getattr(state, "provider_name", None)
        _mdl = getattr(state, "model", None)
        active_provider = _prov if isinstance(_prov, str) else None
        active_model = _mdl if isinstance(_mdl, str) else None
        assistant = TravelPocketAssistant(
            ctx.settings.paths.db_path,
            event_log=ctx.event_log,
            provider_name=active_provider,
            model=active_model,
        )
        answer = assistant.answer_query(
            query=query,
            origin=str(flags["--origin"]),
            destination=str(flags["--destination"]),
            date_start=date_start,
            date_end=date_end,
            budget_amount=float(flags["--budget"]),
            max_results=max(1, int(flags["--max-results"])),
        )

        ctx.console.print(f"\n[bold green]{answer.get('summary', 'Travel answer')}[/bold green]")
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
                ctx.console.print(table)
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
                ctx.console.print(table)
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
                ctx.console.print(table)

        followups = list(answer.get("follow_up_questions", []))
        if followups:
            ctx.console.print("[dim]Next questions:[/dim]")
            for question in followups[:3]:
                ctx.console.print(f"  - {question}")
        return False

    # ── midway stays ───────────────────────────────────────────────────

    def _midway(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        _ = state
        specs = [
            FlagSpec("--dates", True, str, ""),
            FlagSpec("--budget", True, float, 0.0),
            FlagSpec("--min-stars", True, int, 0),
            FlagSpec("--max-results", True, int, 5),
        ]
        try:
            flags, positional = parse_flags(args, specs)
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if len(positional) < 2:
            ctx.console.print(
                "[red]Usage:[/red] /travel midway <origin_city> <destination_city> "
                "[--dates <start,end>] [--budget <amount>] [--min-stars <n>] [--max-results <n>]"
            )
            return False

        origin, destination = positional[0], positional[1]
        date_start, date_end = "", ""
        dates_str = str(flags["--dates"])
        if dates_str and "," in dates_str:
            date_start, date_end = [p.strip() for p in dates_str.split(",", 1)]

        from brain.travel.route_advisor import TravelRouteAdvisor

        advisor = TravelRouteAdvisor()
        result = advisor.recommend_midway_stays(
            origin=origin,
            destination=destination,
            date_start=date_start,
            date_end=date_end,
            budget_amount=float(flags["--budget"]),
            min_hotel_stars=max(0, int(flags["--min-stars"])),
            max_results=max(1, int(flags["--max-results"])),
        )

        options = list(result.get("options", []))
        corridor = result.get("corridor")
        if not options:
            ctx.console.print(
                f"[yellow]{result.get('message', 'No midpoint options found.')}[/yellow]"
            )
            supported = result.get("supported_corridors") or []
            if supported:
                ctx.console.print("[dim]Supported corridors:[/dim]")
                for item in supported:
                    ctx.console.print(f"  - {item}")
            return False

        ctx.console.print(f"\n[bold green]Midway stays for {origin} -> {destination}[/bold green]")
        if corridor:
            ctx.console.print(f"[dim]Corridor:[/dim] {corridor}")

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
        ctx.console.print(table)
        return False

    # ── goals ──────────────────────────────────────────────────────────

    def _goals(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        _ = state
        specs = [FlagSpec("--status", True, str, None)]
        try:
            flags, positional = parse_flags(args, specs)
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if positional:
            ctx.console.print("[red]Usage:[/red] /travel goals [--status <status>]")
            return False

        from brain.travel.goal_store import TravelGoalStore

        store = TravelGoalStore(ctx.settings.paths.db_path, event_log=ctx.event_log)
        goals = store.list_goals(status=flags["--status"])

        if not goals:
            ctx.console.print("[dim]No travel goals found.[/dim]")
            return False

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
        ctx.console.print(table)
        return False

    # ── goal detail ────────────────────────────────────────────────────

    def _goal(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        _ = state
        if not args:
            ctx.console.print("[red]Usage:[/red] /travel goal <goal_id>")
            return False

        goal_id = args[0]

        from brain.travel.goal_manager import TravelGoalManager

        manager = TravelGoalManager(ctx.settings.paths.db_path, event_log=ctx.event_log)
        goal = manager.get_goal(goal_id)
        if goal is None:
            ctx.console.print(f"[red]Goal not found:[/red] {goal_id}")
            return False

        events = manager.get_events(goal_id)

        ctx.console.print(f"\n[bold]Goal:[/bold] {goal.goal_id}")
        ctx.console.print(f"  Status: {goal.status}")
        ctx.console.print(f"  {goal.origin} -> {goal.destination}")
        ctx.console.print(f"  Dates: {goal.date_start} to {goal.date_end}")
        ctx.console.print(f"  Budget: {goal.budget_currency} {goal.budget_amount}")

        if events:
            ctx.console.print(f"\n[bold]Events ({len(events)}):[/bold]")
            for evt in events:
                payload_str = json.dumps(evt.payload, default=str)
                if len(payload_str) > 80:
                    payload_str = payload_str[:77] + "..."
                ctx.console.print(f"  [{evt.created_at}] {evt.event_type}: {payload_str}")
        return False

    # ── simulate ───────────────────────────────────────────────────────

    def _simulate(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        _ = state
        specs = [FlagSpec("--runs", True, int, 100)]
        try:
            flags, positional = parse_flags(args, specs)
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if not positional:
            ctx.console.print("[red]Usage:[/red] /travel simulate <goal_id> [--runs <n>]")
            return False

        goal_id = positional[0]
        runs = max(1, int(flags["--runs"]))

        from brain.travel.simulator import TravelSimulator

        simulator = TravelSimulator(ctx.settings.paths.db_path, event_log=ctx.event_log)
        results = simulator.simulate_all_for_goal(goal_id, runs)

        if not results:
            ctx.console.print("[dim]No candidate plans found for simulation.[/dim]")
            return False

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
        ctx.console.print(table)
        return False

    # ── recommend ──────────────────────────────────────────────────────

    def _recommend(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        _ = state
        if not args:
            ctx.console.print("[red]Usage:[/red] /travel recommend <goal_id>")
            return False

        goal_id = args[0]

        from brain.travel.simulator import TravelSimulator

        simulator = TravelSimulator(ctx.settings.paths.db_path, event_log=ctx.event_log)
        recommended = simulator.re_rank_plans(goal_id)

        if recommended is None:
            ctx.console.print(
                "[yellow]No simulated plans found. Run '/travel simulate' first.[/yellow]"
            )
            return False

        ctx.console.print(f"\n[bold green]Recommended Plan:[/bold green] {recommended.plan_id}")
        ctx.console.print(f"  Total Cost: {recommended.currency} {recommended.total_cost:.0f}")
        adj = recommended.scores.get("adjusted_total", recommended.scores.get("total", 0))
        ctx.console.print(f"  Score: {adj:.4f}")
        for comp in recommended.components:
            ctx.console.print(
                f"  [{comp.component_type.upper()}] {comp.provider} - "
                f"{comp.currency} {comp.cost:.0f}"
            )
        return False

    # ── book ───────────────────────────────────────────────────────────

    def _book(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        try:
            flags, positional = parse_flags(args, [], boolean_flags={"--confirm", "--yes"})
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if len(positional) < 2:
            ctx.console.print(
                "[red]Usage:[/red] /travel book <goal_id> <plan_id> [--confirm] [--yes]"
            )
            return False
        if not flags.get("--confirm"):
            ctx.console.print("[yellow]Booking requires --confirm flag.[/yellow]")
            return False

        if not confirm_mutating_command(
            state,
            ctx,
            command_name="/travel book",
            force_yes=bool(flags.get("--yes")),
        ):
            return False

        goal_id, plan_id = positional[0], positional[1]

        from brain.travel.goal_manager import TravelGoalManager
        from brain.travel.plan_store import TravelPlanStore

        manager = TravelGoalManager(ctx.settings.paths.db_path, event_log=ctx.event_log)
        plan_store = TravelPlanStore(ctx.settings.paths.db_path, event_log=ctx.event_log)

        goal = manager.get_goal(goal_id)
        if goal is None:
            ctx.console.print(f"[red]Goal not found:[/red] {goal_id}")
            return False
        plan = plan_store.get(plan_id)
        if plan is None:
            ctx.console.print(f"[red]Plan not found:[/red] {plan_id}")
            return False

        try:
            if goal.status == "optimizing":
                manager.transition(goal_id, "confirming", reason="Booking initiated")
            goal = manager.get_goal(goal_id)
            if goal and goal.status == "confirming":
                manager.transition(goal_id, "booked", reason=f"Plan {plan_id} booked")
        except ValueError as e:
            ctx.console.print(f"[red]State transition error:[/red] {e}")
            return False

        plan_store.update_status(plan_id, "booked")

        try:
            manager.transition(goal_id, "monitoring", reason="Trip booked, monitoring active")
        except ValueError:
            pass

        ctx.console.print("\n[bold green]Booking confirmed![/bold green]")
        ctx.console.print(f"  Goal: {goal_id}")
        ctx.console.print(f"  Plan: {plan_id}")
        ctx.console.print("  Status: monitoring")
        return False

    # ── monitor ────────────────────────────────────────────────────────

    def _monitor(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        _ = (args, state)

        from brain.travel.monitor import TripMonitor

        monitor = TripMonitor(ctx.settings.paths.db_path, event_log=ctx.event_log)
        alerts = monitor.check_disruptions()

        if not alerts:
            ctx.console.print("[green]No disruptions detected. All trips on track.[/green]")
            return False

        table = Table(title=f"Disruption Alerts ({len(alerts)})")
        table.add_column("Alert ID", style="dim")
        table.add_column("Goal", style="dim")
        table.add_column("Type", style="bold")
        table.add_column("Severity")
        table.add_column("Description")

        sev_styles = {"low": "green", "medium": "yellow", "high": "red", "critical": "bold red"}
        for a in alerts:
            sev_style = sev_styles.get(a.severity, "")
            sev_text = f"[{sev_style}]{a.severity}[/{sev_style}]" if sev_style else a.severity
            table.add_row(a.alert_id, a.goal_id[:16], a.alert_type, sev_text, a.description[:60])
        ctx.console.print(table)
        return False

    # ── preferences ────────────────────────────────────────────────────

    def _preferences(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        _ = state
        specs = [FlagSpec("--category", True, str, None)]
        try:
            flags, positional = parse_flags(args, specs)
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        if positional:
            ctx.console.print("[red]Usage:[/red] /travel preferences [--category <cat>]")
            return False

        from brain.travel.goal_store import TravelGoalStore

        store = TravelGoalStore(ctx.settings.paths.db_path, event_log=ctx.event_log)
        prefs = store.list_preferences(category=flags["--category"])

        if not prefs:
            ctx.console.print("[dim]No travel preferences found.[/dim]")
            return False

        table = Table(title=f"Travel Preferences ({len(prefs)})")
        table.add_column("Category", style="cyan")
        table.add_column("Key")
        table.add_column("Value", style="green")
        table.add_column("Confidence", justify="right")
        table.add_column("Source")

        for p in prefs:
            table.add_row(p.category, p.key, p.value[:40], f"{p.confidence:.2f}", p.source_type)
        ctx.console.print(table)
        return False

    # ── kg-seed ────────────────────────────────────────────────────────

    def _kg_seed(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        _ = (args, state)

        from brain.travel.knowledge_graph import TravelKnowledgeGraph

        kg = TravelKnowledgeGraph(ctx.settings.paths.db_path)
        counts = kg.seed_all()

        ctx.console.print("\n[bold green]Travel KG seeded:[/bold green]")
        ctx.console.print(f"  Airports: {counts['airports']}")
        ctx.console.print(f"  Routes: {counts['routes']}")
        ctx.console.print(f"  Hotels: {counts['hotels']}")
        return False

    # ── kg-query ───────────────────────────────────────────────────────

    def _kg_query(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        _ = state
        specs = [FlagSpec("--query", True, str, None)]
        try:
            flags, positional = parse_flags(args, specs)
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False

        query = flags["--query"] or (" ".join(positional).strip() if positional else "")
        if not query:
            ctx.console.print("[red]Usage:[/red] /travel kg-query --query <query>")
            return False

        from brain.travel.knowledge_graph import TravelKnowledgeGraph

        kg = TravelKnowledgeGraph(ctx.settings.paths.db_path)

        if query.startswith("route:"):
            parts = query.split(":")
            if len(parts) == 3:
                routes = kg.find_routes(parts[1], parts[2])
                if not routes:
                    ctx.console.print(f"[dim]No routes found: {parts[1]} -> {parts[2]}[/dim]")
                    return False
                for r in routes:
                    meta = r.get("metadata", {})
                    ctx.console.print(f"  Route: {parts[1]} -> {parts[2]}")
                    ctx.console.print(f"    Airlines: {', '.join(meta.get('airlines', []))}")
                    ctx.console.print(f"    Duration: {meta.get('duration_min', '?')} min")
                    ctx.console.print(f"    Base price: INR {meta.get('base_price', '?')}")
                return False

        results = kg.graph.query_nodes(query)
        if not results:
            ctx.console.print(f"[dim]No results for: {query}[/dim]")
            return False
        for node in results:
            ctx.console.print(
                f"  [{node.get('node_type', '?')}] {node.get('name', '?')} ({node.get('node_id', '')})"  # noqa: E501
            )
        return False
