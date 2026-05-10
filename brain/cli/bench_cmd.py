"""``sb bench`` — latency benchmarking for chat and provider calls."""

from __future__ import annotations

import json
import statistics
import time
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

console = Console()


def register(app: typer.Typer) -> None:
    """Register bench commands."""

    @app.command("provider")
    def bench_provider(
        prompt: str = typer.Option("Respond with OK.", "--prompt", help="Test prompt"),
        turns: int = typer.Option(5, "--turns", "-n", help="Number of calls"),
        provider: Optional[str] = typer.Option(None, "--provider", help="Provider name"),
        model: Optional[str] = typer.Option(None, "--model", help="Model name"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Benchmark LLM provider latency with N calls."""
        from brain.config import get_settings
        from brain.providers.router import get_provider

        settings = get_settings()
        resolved_provider = provider or (
            settings.resilience.providers[0] if settings.resilience.providers else "anthropic"
        )

        prov = get_provider(resolved_provider, model=model)
        latencies: list[float] = []

        console.print(f"[dim]Benchmarking {resolved_provider} with {turns} calls...[/dim]")

        for i in range(turns):
            start = time.perf_counter()
            try:
                prov.generate([{"role": "user", "content": prompt}])
                elapsed = (time.perf_counter() - start) * 1000
                latencies.append(elapsed)
                console.print(f"  [dim]call {i + 1}/{turns}: {elapsed:.0f}ms[/dim]")
            except Exception as exc:
                elapsed = (time.perf_counter() - start) * 1000
                console.print(
                    f"  [yellow]call {i + 1}/{turns}: {elapsed:.0f}ms (error: {exc})[/yellow]"
                )

        if not latencies:
            console.print("[red]All calls failed.[/red]")
            raise typer.Exit(1)

        latencies.sort()
        result = {
            "provider": resolved_provider,
            "model": model or "default",
            "calls": turns,
            "successful": len(latencies),
            "p50_ms": round(latencies[len(latencies) // 2], 1),
            "p95_ms": round(latencies[int(len(latencies) * 0.95)], 1),
            "min_ms": round(min(latencies), 1),
            "max_ms": round(max(latencies), 1),
            "mean_ms": round(statistics.mean(latencies), 1),
        }

        if json_out:
            console.print_json(json.dumps(result))
            return

        table = Table(title=f"Provider Benchmark: {resolved_provider}")
        table.add_column("Metric", style="cyan")
        table.add_column("Value", style="green", justify="right")
        for k, v in result.items():
            if k not in ("provider", "model"):
                table.add_row(k, str(v))
        console.print(table)

    @app.command("retrieval")
    def bench_retrieval(
        query: str = typer.Option("test query", "--query", help="Test query"),
        turns: int = typer.Option(5, "--turns", "-n", help="Number of retrievals"),
        top_k: int = typer.Option(5, "--top-k", help="Top-k chunks"),
        json_out: bool = typer.Option(False, "--json", help="Output JSON"),
    ) -> None:
        """Benchmark retrieval pipeline latency."""
        from brain.config import get_settings
        from brain.retrieve.retriever import ContextRetriever

        settings = get_settings()
        retriever = ContextRetriever(settings)
        latencies: list[float] = []

        console.print(f"[dim]Benchmarking retrieval with {turns} calls...[/dim]")

        for i in range(turns):
            start = time.perf_counter()
            try:
                retriever.retrieve(query, top_k=top_k)
                elapsed = (time.perf_counter() - start) * 1000
                latencies.append(elapsed)
                console.print(f"  [dim]call {i + 1}/{turns}: {elapsed:.0f}ms[/dim]")
            except Exception as exc:
                console.print(f"  [yellow]call {i + 1}/{turns}: error ({exc})[/yellow]")

        if not latencies:
            console.print("[red]All retrievals failed.[/red]")
            return

        latencies.sort()
        result = {
            "query": query,
            "top_k": top_k,
            "calls": turns,
            "successful": len(latencies),
            "p50_ms": round(latencies[len(latencies) // 2], 1),
            "p95_ms": round(latencies[int(len(latencies) * 0.95)], 1),
            "min_ms": round(min(latencies), 1),
            "max_ms": round(max(latencies), 1),
            "mean_ms": round(statistics.mean(latencies), 1),
        }

        if json_out:
            console.print_json(json.dumps(result))
            return

        table = Table(title="Retrieval Benchmark")
        table.add_column("Metric", style="cyan")
        table.add_column("Value", style="green", justify="right")
        for k, v in result.items():
            table.add_row(k, str(v))
        console.print(table)
