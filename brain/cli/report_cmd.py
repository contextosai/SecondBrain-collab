"""sb report — generate stakeholder reports from external data files.

Commands:
  sb report analyze "<question>" --source <file>   — LLM-synthesized analysis
  sb report profile <file>                         — render dataset profile report
  sb report join <left> <right> --on <key>         — render join coverage report
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console

from brain.reports.models import Report

console = Console()


def register(report_app: typer.Typer) -> None:
    # ----------------------------------------------------------------- analyze
    @report_app.command("analyze")
    def report_analyze(  # noqa: C901
        question: str = typer.Argument(..., help="Natural-language question about the dataset."),
        source: str = typer.Option(
            ..., "--source", "-s", help="Path to dataset file (CSV/Excel/JSON)."
        ),
        format: str = typer.Option("md", "--format", "-f", help="Output format: md, html, docx."),
        output: Optional[str] = typer.Option(
            None, "--output", "-o", help="Write report to this path (stdout if omitted)."
        ),
        provider: Optional[str] = typer.Option(None, "--provider", "-p", help="LLM provider."),
        model: Optional[str] = typer.Option(None, "--model", "-m", help="Model override."),
        no_llm: bool = typer.Option(
            False,
            "--no-llm",
            help="Skip LLM synthesis; build a structural profile report instead.",
        ),
    ) -> None:
        """Analyze an external dataset file and generate a stakeholder report.

        Loads the file into a temporary SQLite database, then uses DataAgent to
        answer the question with SQL + LLM synthesis, and renders the result as
        a structured report.
        """
        from brain.datasets.profiler import profile_dataset
        from brain.datasets.sqlite_loader import load_file_into_sqlite
        from brain.reports.builder import report_from_profile
        from brain.reports.renderer import export as rexport
        from brain.reports.renderer import render_markdown

        src = Path(source)
        if not src.exists():
            console.print(f"[red]File not found:[/red] {source}")
            raise typer.Exit(1)

        console.print(f"[dim]Loading {src.name} …[/dim]")

        if no_llm:
            # Structural profile only
            profile = profile_dataset(src)
            r = report_from_profile(profile, title=f"Analysis: {question}")
            # Add question as summary prefix
            r = r.__class__(
                title=r.title,
                summary=f"**Question:** {question}\n\n{r.summary}",
                sections=r.sections,
                caveats=r.caveats,
                generated_at=r.generated_at,
                source=r.source,
                author=r.author,
            )
            _output_report(r, output, format, render_markdown, rexport)
            return

        # Load into temp SQLite
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "dataset.db"
            try:
                db_path_result, table_name = load_file_into_sqlite(src, db_path=db_path)
            except Exception as exc:
                console.print(f"[red]Failed to load file:[/red] {exc}")
                raise typer.Exit(1) from exc

            console.print(f"[dim]Loaded {table_name!r} into temp SQLite ({db_path_result})[/dim]")

            # Call DataAgent
            try:
                answer_text = _run_data_agent(
                    question=question,
                    db_path=db_path_result,
                    table_name=table_name,
                    source_path=src,
                    provider=provider,
                    model=model,
                )
            except Exception as exc:
                console.print(
                    f"[yellow]LLM synthesis failed ({exc}), falling back to profile.[/yellow]"
                )
                profile = profile_dataset(src)
                r = report_from_profile(profile, title=f"Analysis: {question}")
                _output_report(r, output, format, render_markdown, rexport)
                return

            # Build report from answer
            r = _build_report_from_answer(question, answer_text, source)
            _output_report(r, output, format, render_markdown, rexport)

    # ----------------------------------------------------------------- profile
    @report_app.command("profile")
    def report_profile(
        file: str = typer.Argument(..., help="Path to dataset file (CSV/Excel/JSON/JSONL)."),
        title: Optional[str] = typer.Option(None, "--title", "-t", help="Report title override."),
        format: str = typer.Option("md", "--format", "-f", help="Output format: md, html, docx."),
        output: Optional[str] = typer.Option(
            None, "--output", "-o", help="Write to this path (stdout if omitted)."
        ),
    ) -> None:
        """Generate a data-quality profile report for a dataset file."""
        from brain.datasets.profiler import profile_dataset
        from brain.reports.builder import report_from_profile
        from brain.reports.renderer import export as rexport
        from brain.reports.renderer import render_markdown

        try:
            profile = profile_dataset(file)
        except Exception as exc:
            console.print(f"[red]Error:[/red] {exc}")
            raise typer.Exit(1) from exc

        r = report_from_profile(profile, title=title)
        _output_report(r, output, format, render_markdown, rexport)

    # -------------------------------------------------------------------- join
    @report_app.command("join")
    def report_join(
        left: str = typer.Argument(..., help="Path to the left dataset file."),
        right: str = typer.Argument(..., help="Path to the right dataset file."),
        on: str = typer.Option(..., "--on", help="Join key column name."),
        title: Optional[str] = typer.Option(None, "--title", "-t", help="Report title override."),
        format: str = typer.Option("md", "--format", "-f", help="Output format: md, html, docx."),
        output: Optional[str] = typer.Option(
            None, "--output", "-o", help="Write to this path (stdout if omitted)."
        ),
    ) -> None:
        """Generate a join-coverage report before merging two datasets."""
        from brain.datasets.joiner import check_join
        from brain.reports.builder import report_from_join
        from brain.reports.renderer import export as rexport
        from brain.reports.renderer import render_markdown

        try:
            jr = check_join(left, right, on)
        except Exception as exc:
            console.print(f"[red]Error:[/red] {exc}")
            raise typer.Exit(1) from exc

        r = report_from_join(jr, title=title)
        _output_report(r, output, format, render_markdown, rexport)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _output_report(
    report: object, output: str | None, format: str, render_markdown: object, rexport: object
) -> None:  # type: ignore[type-arg]
    """Write report to file or stdout."""
    from brain.reports.models import Report
    from brain.reports.renderer import export as _exp
    from brain.reports.renderer import render_markdown as _md

    assert isinstance(report, Report)

    if output:
        fmt = format.lower()
        _exp(report, output, format=fmt)  # type: ignore[arg-type]
        console.print(f"[green]Report saved → {output}[/green]")
    else:
        typer.echo(_md(report))


def _run_data_agent(
    *,
    question: str,
    db_path: Path,
    table_name: str,
    source_path: Path,
    provider: str | None,
    model: str | None,
) -> str:
    """Run DataAgent against the temp SQLite and return the answer text."""
    from brain.config import get_settings
    from brain.data_agent.agent import DataAgent
    from brain.state import EventLog

    settings = get_settings()
    event_log = EventLog(db_path=settings.paths.runtime_db_path)

    # Build context hint: describe the loaded table
    schema_hint = f"The dataset is in table `{table_name}` in SQLite. Answer using SQL against it."

    agent = DataAgent(
        settings,
        event_log,
        provider_name=provider,
        model=model,
        db_path=db_path,
        top_k=8,
        token_budget=2400,
        agentic_mode="on",
        max_iterations=1,
    )

    # Prepend schema hint to question
    augmented_question = f"{schema_hint}\n\nQuestion: {question}"
    result = agent.answer(augmented_question)
    return result.answer


def _build_report_from_answer(question: str, answer: str, source: str) -> Report:
    """Wrap a DataAgent answer into a structured Report."""
    from brain.reports.builder import ReportBuilder

    return (
        ReportBuilder(
            title="Data Analysis Report",
            summary=f"**Question:** {question}",
            source=source,
        )
        .add_section("Answer", answer)
        .build()
    )
