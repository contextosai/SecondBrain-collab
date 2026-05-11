"""Dataset profiling, join coverage, and cleaning commands.

Adds to the existing ``sb dataset`` sub-app:
  sb dataset profile <file>       — per-column statistics, candidate keys, caveats
  sb dataset join-check <l> <r>  — join coverage analysis between two files
  sb dataset clean <file>         — dedup / null-fill / whitespace normalisation
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

console = Console()


def register(dataset_app: typer.Typer) -> None:  # noqa: C901
    # ------------------------------------------------------------------ profile
    @dataset_app.command("profile")
    def dataset_profile(  # noqa: C901
        file: str = typer.Argument(..., help="Path to CSV, TSV, Excel, JSON, or JSONL file."),
        json_out: bool = typer.Option(False, "--json", help="Output raw JSON profile."),
        report: bool = typer.Option(
            False, "--report", help="Generate a structured report instead of a table."
        ),
        format: str = typer.Option(
            "md",
            "--format",
            "-f",
            help="Report format: md, html, docx (only with --report).",
        ),
        output: Optional[str] = typer.Option(
            None, "--output", "-o", help="Write report/JSON to this path."
        ),
    ) -> None:
        """Profile a dataset file — null rates, types, candidate keys, and data-quality caveats."""
        from brain.datasets.profiler import profile_dataset

        try:
            profile = profile_dataset(file)
        except Exception as exc:
            console.print(f"[red]Error:[/red] {exc}")
            raise typer.Exit(1) from exc

        if json_out:
            payload = profile.to_json()
            if output:
                Path(output).write_text(payload, encoding="utf-8")
                console.print(f"[green]Saved profile JSON → {output}[/green]")
            else:
                typer.echo(payload)
            return

        if report:
            from brain.reports.builder import report_from_profile
            from brain.reports.renderer import export as rexport
            from brain.reports.renderer import render_markdown

            r = report_from_profile(profile)
            if output:
                fmt = format.lower()
                rexport(r, output, format=fmt)  # type: ignore[arg-type]
                console.print(f"[green]Report saved → {output}[/green]")
            else:
                typer.echo(render_markdown(r))
            return

        # Default: Rich table
        p = Path(file)
        console.print(
            f"\n[bold cyan]Dataset Profile[/bold cyan]  [dim]{p.name}[/dim]  "
            f"[dim]{profile.rows:,} rows × {profile.cols} cols[/dim]\n"
        )

        tbl = Table(show_header=True, header_style="bold blue")
        tbl.add_column("Column", style="cyan")
        tbl.add_column("Type", justify="center")
        tbl.add_column("Nulls", justify="right")
        tbl.add_column("Null %", justify="right")
        tbl.add_column("Unique", justify="right")
        tbl.add_column("Key?", justify="center")
        tbl.add_column("Sample values")

        for col in profile.columns:
            null_style = "red" if col.null_rate > 0.5 else ("yellow" if col.null_rate > 0.1 else "")
            tbl.add_row(
                col.name,
                col.dtype,
                str(col.null_count),
                f"[{null_style}]{col.null_rate:.1%}[/{null_style}]"
                if null_style
                else f"{col.null_rate:.1%}",
                str(col.unique_count),
                "[green]yes[/green]" if col.is_candidate_key else "",
                ", ".join(str(v) for v in col.sample_values[:3]),
            )

        console.print(tbl)

        if profile.candidate_keys:
            console.print(f"\n[green]Candidate key(s):[/green] {', '.join(profile.candidate_keys)}")
        else:
            console.print("\n[yellow]No candidate key detected.[/yellow]")

        if profile.caveats:
            console.print("\n[bold yellow]Caveats[/bold yellow]")
            for cav in profile.caveats:
                console.print(f"  [yellow]⚠[/yellow]  {cav}")

        if output:
            payload = profile.to_json()
            Path(output).write_text(payload, encoding="utf-8")
            console.print(f"\n[green]Profile JSON saved → {output}[/green]")

    # --------------------------------------------------------------- join-check
    @dataset_app.command("join-check")
    def dataset_join_check(
        left: str = typer.Argument(..., help="Path to the left dataset file."),
        right: str = typer.Argument(..., help="Path to the right dataset file."),
        on: str = typer.Option(..., "--on", help="Column name to join on."),
        json_out: bool = typer.Option(False, "--json", help="Output raw JSON report."),
        report: bool = typer.Option(False, "--report", help="Generate a structured report."),
        format: str = typer.Option("md", "--format", "-f", help="Report format: md, html, docx."),
        output: Optional[str] = typer.Option(None, "--output", "-o", help="Write output to path."),
    ) -> None:
        """Analyse join coverage between two datasets before merging."""
        from brain.datasets.joiner import check_join

        try:
            join_report = check_join(left, right, on)
        except Exception as exc:
            console.print(f"[red]Error:[/red] {exc}")
            raise typer.Exit(1) from exc

        if json_out:
            payload = join_report.to_json()
            if output:
                Path(output).write_text(payload, encoding="utf-8")
                console.print(f"[green]Saved join report JSON → {output}[/green]")
            else:
                typer.echo(payload)
            return

        if report:
            from brain.reports.builder import report_from_join
            from brain.reports.renderer import export as rexport
            from brain.reports.renderer import render_markdown

            r = report_from_join(join_report)
            if output:
                fmt = format.lower()
                rexport(r, output, format=fmt)  # type: ignore[arg-type]
                console.print(f"[green]Report saved → {output}[/green]")
            else:
                typer.echo(render_markdown(r))
            return

        # Default: Rich summary
        jr = join_report
        left_pct = f"{jr.match_rate_left:.1%}"
        right_pct = f"{jr.match_rate_right:.1%}"

        tbl = Table(
            title=f"Join Coverage  [{jr.join_key}]", show_header=True, header_style="bold blue"
        )
        tbl.add_column("Metric", style="cyan")
        tbl.add_column("Value", justify="right")

        rate_style_l = "red" if jr.match_rate_left < 0.8 else "green"
        rate_style_r = "red" if jr.match_rate_right < 0.8 else "green"

        tbl.add_row("Left rows", str(jr.left_rows))
        tbl.add_row("Right rows", str(jr.right_rows))
        tbl.add_row("Matched unique keys", str(jr.matched_rows))
        tbl.add_row("Left orphans", str(jr.left_orphans))
        tbl.add_row("Right orphans", str(jr.right_orphans))
        tbl.add_row("Left match rate", f"[{rate_style_l}]{left_pct}[/{rate_style_l}]")
        tbl.add_row("Right match rate", f"[{rate_style_r}]{right_pct}[/{rate_style_r}]")
        card_style = "red" if jr.cardinality == "M:N" else "green"
        tbl.add_row("Cardinality", f"[{card_style}]{jr.cardinality}[/{card_style}]")

        console.print()
        console.print(tbl)

        if jr.caveats:
            console.print("\n[bold yellow]Caveats[/bold yellow]")
            for cav in jr.caveats:
                console.print(f"  [yellow]⚠[/yellow]  {cav}")

        if output:
            Path(output).write_text(jr.to_json(), encoding="utf-8")
            console.print(f"\n[green]Join report JSON saved → {output}[/green]")

    # ------------------------------------------------------------------- clean
    @dataset_app.command("clean")
    def dataset_clean(
        file: str = typer.Argument(..., help="Path to the input dataset file."),
        output: str = typer.Option(..., "--output", "-o", help="Output CSV path."),
        no_dedup: bool = typer.Option(False, "--no-dedup", help="Skip deduplication."),
        fill_null: Optional[str] = typer.Option(
            None, "--fill-null", help="Replace null/empty cells with this string."
        ),
        no_strip: bool = typer.Option(False, "--no-strip", help="Skip whitespace stripping."),
        json_out: bool = typer.Option(False, "--json", help="Output JSON summary."),
    ) -> None:
        """Clean a dataset — dedup, null-fill, and whitespace normalisation."""
        from brain.datasets.cleaner import clean_dataset

        try:
            result = clean_dataset(
                file,
                output,
                dedup=not no_dedup,
                fill_null=fill_null,
                strip_whitespace=not no_strip,
            )
        except Exception as exc:
            console.print(f"[red]Error:[/red] {exc}")
            raise typer.Exit(1) from exc

        if json_out:
            typer.echo(result.to_json())
            return

        console.print(f"\n[bold green]Clean complete[/bold green]  →  {result.output_path}")
        console.print(f"  Rows before : {result.rows_before:,}")
        console.print(f"  Rows after  : {result.rows_after:,}")
        if result.duplicates_removed:
            console.print(f"  Duplicates removed : [yellow]{result.duplicates_removed}[/yellow]")
        if result.nulls_filled:
            console.print(f"  Nulls filled : {result.nulls_filled}")
        console.print(f"  Operations  : {', '.join(result.ops_applied) or 'none'}")
