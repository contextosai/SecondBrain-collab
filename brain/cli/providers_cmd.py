"""``sb providers`` — LLM provider health and diagnostics."""

from __future__ import annotations

import json
from typing import Any

import typer
from rich.console import Console
from rich.table import Table

console = Console()


def _append_unique(items: list[str], value: Any) -> None:
    normalized = str(value or "").strip().lower()
    if normalized and normalized not in items:
        items.append(normalized)


def _health_provider_names(settings: Any) -> list[str]:
    from brain.providers.provider_registry import chat_provider_names
    from brain.providers.setup_hints import provider_requirement_status

    providers: list[str] = []
    _append_unique(providers, getattr(getattr(settings, "chat", None), "default_provider", ""))
    for name in getattr(getattr(settings, "resilience", None), "providers", ()) or ():
        _append_unique(providers, name)
    for name in chat_provider_names():
        ready, _detail = provider_requirement_status(name)
        if ready:
            _append_unique(providers, name)
    return providers


def _percentile(values: list[int | float], ratio: float) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(len(ordered) * ratio)))
    return int(ordered[idx])


def _format_gib(value: int | None) -> str:
    if value is None:
        return "unknown"
    return f"{value / (1024**3):.1f} GiB"


def register(app: typer.Typer) -> None:
    """Register provider health commands."""

    @app.command("matrix")
    def providers_matrix(
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show provider capabilities and setup requirements."""
        from brain.runtime.provider_diagnostics import provider_matrix_payload

        payload = provider_matrix_payload()
        providers = payload["providers"]
        if json_out:
            console.print_json(json.dumps(payload))
            return
        table = Table(title="Provider Capability Matrix")
        table.add_column("Provider", style="cyan")
        table.add_column("Family", style="white")
        table.add_column("Default Model", style="dim")
        table.add_column("Tools", style="green")
        table.add_column("Structured", style="green")
        table.add_column("Local", style="yellow")
        table.add_column("Ready", style="magenta")
        for row in providers:
            setup = (
                row.get("setup_requirements")
                if isinstance(row.get("setup_requirements"), dict)
                else {}
            )
            table.add_row(
                str(row["provider"]),
                str(row["family"]),
                str(row.get("default_model") or "-"),
                "yes" if row.get("tool_calls") else "no",
                "yes" if row.get("structured_output") else "no",
                "yes" if row.get("local_offline") else "no",
                "yes" if setup.get("ready") else "no",
            )
        console.print(table)

    @app.command("routes")
    def providers_routes(
        since_hours: int = typer.Option(24, "--since", help="Look back N hours"),
        limit: int = typer.Option(50, "--limit", min=1, max=500, help="Events to return"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show provider routing, fallback, failure, and cost observations."""
        from brain.config import get_settings
        from brain.obs import RuntimeObservationStore
        from brain.runtime.provider_diagnostics import provider_routes_payload

        settings = get_settings()
        store = RuntimeObservationStore(settings.paths.db_path)
        payload = provider_routes_payload(store, since_hours=since_hours, limit=limit)
        routes = payload["routes"]
        if json_out:
            console.print_json(json.dumps(payload))
            return
        if not routes:
            console.print("[dim]No provider route observations found.[/dim]")
            return
        table = Table(title=f"Provider Routes (last {since_hours}h)")
        table.add_column("Time", style="dim")
        table.add_column("Requested", style="cyan")
        table.add_column("Actual", style="green")
        table.add_column("Fallbacks", justify="right")
        table.add_column("Cost", justify="right")
        for row in routes[:12]:
            table.add_row(
                str(row.get("created_at") or ""),
                f"{row.get('requested_provider')}/{row.get('requested_model')}",
                f"{row.get('actual_provider')}/{row.get('actual_model')}",
                str(row.get("fallback_count") or 0),
                f"{float(row.get('cost_usd') or 0.0):.4f}",
            )
        console.print(table)

    @app.command("health")
    def providers_health(
        since_hours: int = typer.Option(24, "--since", help="Look back N hours"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Show provider health stats: call counts, errors, and latency."""
        from brain.config import get_settings
        from brain.obs import RuntimeObservationStore

        settings = get_settings()
        db_path = settings.paths.db_path

        if not db_path.is_file():
            console.print("[red]No event database found.[/red]")
            raise typer.Exit(1)

        # Aggregate provider stats from the same configured-provider surface the web app uses,
        # while preserving explicit default/failover providers even if they are not ready.
        providers = _health_provider_names(settings)
        observation_stats, observation_failures = RuntimeObservationStore(
            db_path
        ).provider_health_snapshot(
            since_hours=since_hours,
            providers=providers,
        )

        stats: dict[str, dict] = {}
        for p in providers:
            stats[p] = {"calls": 0, "errors": 0, "latencies": []}

        for provider_name, row in observation_stats.items():
            stats[provider_name] = {
                "calls": int(row.get("calls", 0) or 0),
                "errors": int(row.get("errors", 0) or 0),
                "latencies": list(row.get("latencies", []) or []),
            }
        recent_failures = sorted(
            observation_failures,
            key=lambda item: item.get("created_at", ""),
            reverse=True,
        )

        if json_out:
            output = {}
            for p, s in stats.items():
                output[p] = {
                    "calls": s["calls"],
                    "errors": s["errors"],
                    "p50_ms": _percentile(s["latencies"], 0.5),
                    "p95_ms": _percentile(s["latencies"], 0.95),
                }
            console.print_json(json.dumps({"providers": output, "since_hours": since_hours}))
            return

        table = Table(title=f"Provider Health (last {since_hours}h)")
        table.add_column("Provider", style="cyan")
        table.add_column("Calls", style="green", justify="right")
        table.add_column("Errors", style="red", justify="right")
        table.add_column("p50 (ms)", style="yellow", justify="right")
        table.add_column("p95 (ms)", style="yellow", justify="right")
        table.add_column("Status", style="white")

        for p in providers:
            s = stats.get(p, {"calls": 0, "errors": 0, "latencies": []})
            p50_value = _percentile(s["latencies"], 0.5)
            p95_value = _percentile(s["latencies"], 0.95)
            p50 = str(p50_value) if p50_value is not None else "-"
            p95 = str(p95_value) if p95_value is not None else "-"
            error_rate = s["errors"] / s["calls"] if s["calls"] > 0 else 0
            if s["calls"] == 0:
                status_str = "[dim]no data[/dim]"
            elif error_rate > 0.5:
                status_str = "[red]unhealthy[/red]"
            elif error_rate > 0.1:
                status_str = "[yellow]degraded[/yellow]"
            else:
                status_str = "[green]healthy[/green]"
            table.add_row(p, str(s["calls"]), str(s["errors"]), p50, p95, status_str)

        console.print(table)

        if recent_failures:
            console.print(f"\n[yellow]Recent failures ({len(recent_failures)}):[/yellow]")
            for failure in recent_failures[:5]:
                console.print(
                    "  "
                    f"{failure.get('created_at', '')} "
                    f"({failure.get('provider', 'unknown')}) "
                    f"{failure.get('description', '')}"
                )

    @app.command("local-profiles")
    def providers_local_profiles(
        min_context_tokens: int = typer.Option(
            0,
            "--context",
            min=0,
            help="Minimum context tokens required for the task.",
        ),
        requires_tools: bool = typer.Option(
            False,
            "--requires-tools",
            help="Require native tool/function calling support.",
        ),
        allow_cpu: bool = typer.Option(
            True,
            "--allow-cpu/--no-cpu",
            help="Allow CPU fallback when no suitable accelerator memory is detected.",
        ),
        preferred_profile: str = typer.Option(
            "",
            "--profile",
            help="Prefer a specific local model profile id when it is available.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Rank local model profiles against detected hardware and task needs."""
        from brain.providers.model_profiles import ModelProfileRequirement, rank_model_profiles
        from brain.runtime.hardware import detect_hardware_snapshot

        hardware = detect_hardware_snapshot()
        requirement = ModelProfileRequirement(
            min_context_tokens=min_context_tokens,
            requires_tools=requires_tools,
            allow_cpu=allow_cpu,
            preferred_profile_id=preferred_profile or None,
        )
        decisions = rank_model_profiles(hardware=hardware, requirement=requirement)
        payload = {
            "hardware": hardware.to_dict(),
            "requirement": {
                "require_local": requirement.require_local,
                "min_context_tokens": requirement.min_context_tokens,
                "requires_tools": requirement.requires_tools,
                "prefer_native_tool_calling": requirement.prefer_native_tool_calling,
                "allow_cpu": requirement.allow_cpu,
                "preferred_profile_id": requirement.preferred_profile_id,
            },
            "profiles": [decision.to_dict() for decision in decisions],
        }
        if json_out:
            console.print_json(json.dumps(payload))
            return

        console.print(
            "[bold]Hardware:[/bold] "
            f"{hardware.system}/{hardware.machine}, "
            f"RAM={_format_gib(hardware.total_ram_bytes)}, "
            f"effective VRAM={_format_gib(hardware.effective_vram_bytes())}"
        )
        table = Table(title="Local Model Profiles")
        table.add_column("Profile", style="cyan")
        table.add_column("Provider / Model", style="white")
        table.add_column("Quant", style="magenta")
        table.add_column("Context", justify="right")
        table.add_column("Status", style="green")
        table.add_column("Score", justify="right")
        table.add_column("Reason", style="dim")
        for decision in decisions:
            profile = decision.profile
            status = {
                "fit": "[green]fit[/green]",
                "degraded": "[yellow]degraded[/yellow]",
                "unavailable": "[red]unavailable[/red]",
            }[decision.status]
            reason = decision.reasons[0] if decision.reasons else ""
            if decision.warnings:
                reason = f"{reason}; {decision.warnings[0]}" if reason else decision.warnings[0]
            table.add_row(
                profile.profile_id,
                f"{profile.provider} / {profile.model}",
                f"{profile.weight_format}:{profile.quantization}",
                str(decision.effective_context_tokens),
                status,
                str(decision.score),
                reason,
            )
        console.print(table)
