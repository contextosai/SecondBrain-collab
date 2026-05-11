"""First-run detection and welcome / returning-user banners."""

from __future__ import annotations

from pathlib import Path

from rich.console import Console
from rich.panel import Panel

from brain import __version__
from brain.runtime.readiness import collect_cli_readiness, default_synthesis_provider_status


def detect_first_run() -> bool:
    """Return True when the shared readiness model reports a first-run state."""
    return collect_cli_readiness().first_run


def show_welcome_screen(console: Console) -> None:
    """Display a first-run welcome panel with quick-start guidance."""
    console.print(
        Panel(
            f"[bold]SecondBrain[/bold] v{__version__}\n"
            "\n"
            "No vault or config detected. Quick start:\n"
            "  [cyan]sb onboard[/cyan]         Guided setup and environment summary\n"
            "  [cyan]sb home[/cyan]            Guided launcher\n"
            "  [cyan]sb doctor[/cyan]          Check your environment\n"
            "  [cyan]sb capture note[/cyan]    Capture context immediately\n"
            "  [cyan]sb today[/cyan]           Review what matters now\n"
            "  [cyan]sb inbox brief[/cyan]     Triage email and calendar context\n"
            "  [cyan]sb meeting prep[/cyan]    Prepare for the next meeting\n"
            "\n"
            "Run [cyan]sb home[/cyan] for the guided flow, or [cyan]sb --help[/cyan] for all commands.",  # noqa: E501
            title="Welcome",
            border_style="green",
        )
    )


def show_returning_banner(console: Console) -> None:
    """Print a compact one-line status before entering the REPL."""
    readiness = collect_cli_readiness()
    provider_name, provider_ready, _provider_detail = default_synthesis_provider_status()
    provider = provider_name if provider_ready and provider_name else "not ready"
    vault_label = str(readiness.vault_path).replace(str(Path.home()), "~")
    console.print(
        f"[bold]SecondBrain[/bold]  "
        f"vault: {vault_label} ({readiness.vault_doc_count} docs)  "
        f"provider: {provider}"
    )
    console.print("[dim]Tip: run sb home for guided actions, or sb --help for all commands.[/dim]")
