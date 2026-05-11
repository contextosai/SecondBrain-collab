"""Code analysis and generation commands."""

import json
from pathlib import Path
from typing import Optional

import typer
from rich.json import JSON

from brain.cli._factory import console


def register(code_app: typer.Typer) -> None:
    @code_app.command("analyze")
    def code_analyze(
        path: Path = typer.Argument(..., help="Path to source file to analyze"),
        json_out: bool = typer.Option(False, "--json", help="Output as JSON"),
    ):
        """Analyze code structure: functions, classes, imports, complexity."""
        from brain.code.analyzer import analyze_file

        if not path.exists():
            console.print(f"[red]File not found:[/red] {path}")
            raise typer.Exit(1)
        result = analyze_file(path)
        if json_out:
            console.print(JSON(json.dumps(result.to_dict(), indent=2)))
            return
        console.print(f"[bold]{result.path}[/bold] ({result.language}, {result.line_count} lines)")
        if result.imports:
            console.print(f"\n[cyan]Imports:[/cyan] {len(result.imports)}")
            for imp in result.imports:
                prefix = "from " if imp.is_from else "import "
                console.print(f"  {prefix}{imp.module} -> {', '.join(imp.names)}")
        if result.functions:
            console.print(f"\n[cyan]Functions:[/cyan] {len(result.functions)}")
            for fn in result.functions:
                async_prefix = "async " if fn.is_async else ""
                console.print(
                    f"  {async_prefix}{fn.name}({', '.join(fn.args)}) L{fn.lineno} complexity={fn.complexity}"  # noqa: E501
                )
        if result.classes:
            console.print(f"\n[cyan]Classes:[/cyan] {len(result.classes)}")
            for cls in result.classes:
                console.print(
                    f"  {cls.name}({', '.join(cls.bases)}) L{cls.lineno} methods={len(cls.methods)}"
                )
                for m in cls.methods:
                    console.print(f"    .{m.name}({', '.join(m.args)})")
        if result.errors:
            for err in result.errors:
                console.print(f"[red]{err}[/red]")

    @code_app.command("generate")
    def code_generate(
        prompt: str = typer.Argument(..., help="Code generation prompt"),
        output: Optional[Path] = typer.Option(None, "--output", "-o", help="Output file path"),
        agent_profile: str = typer.Option("coder", "--agent-profile", help="Agent profile to use"),
    ):
        """Generate code using the coder agent (supervised)."""
        console.print(f"[dim]Using agent profile: {agent_profile}[/dim]")
        console.print(f"[bold]Prompt:[/bold] {prompt}")
        if output:
            console.print(f"[bold]Output:[/bold] {output}")
        console.print(
            "[yellow]Use `sb chat --agent-profile coder` for interactive code generation with approval.[/yellow]"  # noqa: E501
        )

    @code_app.command("refactor")
    def code_refactor(
        path: Path = typer.Argument(..., help="Path to file to refactor"),
        instruction: str = typer.Argument(..., help="Refactoring instruction"),
        agent_profile: str = typer.Option("coder", "--agent-profile", help="Agent profile to use"),
    ):
        """Propose refactoring for a file (supervised)."""
        if not path.exists():
            console.print(f"[red]File not found:[/red] {path}")
            raise typer.Exit(1)
        console.print(f"[dim]Using agent profile: {agent_profile}[/dim]")
        console.print(f"[bold]File:[/bold] {path}")
        console.print(f"[bold]Instruction:[/bold] {instruction}")
        console.print(
            "[yellow]Use `sb chat --agent-profile coder` for interactive refactoring with approval.[/yellow]"  # noqa: E501
        )
