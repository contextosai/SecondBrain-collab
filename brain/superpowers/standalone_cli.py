"""Standalone CLI entrypoint for Claude/Codex bridges.

This module intentionally avoids importing ``brain.cli`` so external bridge
subprocesses are launched from a minimal Python process.
"""

from __future__ import annotations

from pathlib import Path
from textwrap import dedent
from typing import Optional

import typer
from rich.console import Console
from rich.json import JSON

from brain.config import get_settings
from brain.context_packs.service import ContextPackService
from brain.retrieve import HybridRetriever
from brain.retrieve.profile import load_retrieval_profile
from brain.state import EventLog, VectorStore
from brain.superpowers.claude_bridge import ClaudeBridge
from brain.superpowers.codex_bridge import APPROVAL_MODES, CodexBridge

console = Console()
_CONTEXT_TOP_K = 8
_MAX_CONTEXT_CHARS = 12_000

app = typer.Typer(
    name="sb-superpowers",
    help=dedent(
        """\
        Standalone Claude/Codex bridge entrypoint.

        Used by ``scripts/sb`` for ``sb claude`` and ``sb codex`` so those
        commands can avoid the full root CLI import graph.
        """
    ),
)
claude_app = typer.Typer(help="Claude Code CLI bridge — run claude with SecondBrain vault context.")
codex_app = typer.Typer(help="Codex CLI bridge — run codex with SecondBrain vault context.")
app.add_typer(claude_app, name="claude")
app.add_typer(codex_app, name="codex")


def _get_retriever() -> HybridRetriever:
    settings = get_settings()
    repo_root = settings.shell_exec.cwd_root
    profile = load_retrieval_profile(
        Path(repo_root) / "brain" / "retrieve" / "profile.yaml",
        default_top_k=settings.retrieval.top_k,
        default_vector_weight=settings.retrieval.vector_weight,
    )
    return HybridRetriever(
        VectorStore(
            settings.paths.chroma_dir,
            model_name=settings.retrieval.embedding_model,
            fallback_model_names=settings.retrieval.embedding_fallback_models,
        ),
        settings.paths.vault,
        default_top_k=profile.top_k,
        default_vector_weight=profile.vector_weight,
    )


def _build_context(topic: str, top_k: int = _CONTEXT_TOP_K) -> str:
    settings = get_settings()
    pack = ContextPackService(
        db_path=settings.paths.db_path,
        state_dir=settings.paths.state_dir,
        vault_path=settings.paths.vault,
        retriever=_get_retriever(),
        event_log=EventLog(settings.paths.db_path),
    ).build(topic, top_k=top_k, persist=False, include_plan=False)

    if not pack.relevant_facts and not pack.durable_facts:
        return ""

    lines = ["# SecondBrain Knowledge Context"]
    for fact in pack.durable_facts[:top_k]:
        lines.append(f"\n## {fact.category}:{fact.memory_id}")
        lines.append(fact.text[:800])
    for fact in pack.evidence[: max(0, top_k - len(pack.durable_facts))]:
        lines.append(f"\n## {fact.anchor or fact.path}")
        lines.append(fact.text[:800])

    if pack.prior_decisions:
        lines.append("\n## Prior Decisions")
        for decision in pack.prior_decisions[:3]:
            if decision.rationale:
                lines.append(f"- {decision.title}: {decision.rationale}")
            else:
                lines.append(f"- {decision.title}")

    if pack.open_loops:
        lines.append("\n## Open Loops")
        for loop in pack.open_loops[:3]:
            lines.append(f"- {loop}")

    return "\n".join(lines)[:_MAX_CONTEXT_CHARS]


def _emit_result(result, tool_name: str, json_out: bool) -> None:
    if json_out:
        console.print(
            JSON.from_data(
                {
                    "ok": result.ok,
                    "stdout": result.stdout,
                    "stderr": result.stderr,
                    "returncode": result.returncode,
                    "context_chars": result.context_chars,
                }
            )
        )
        return

    if result.ok:
        console.print(result.stdout)
        return

    console.print(f"[red]{tool_name} exited with code {result.returncode}[/red]")
    if result.stderr:
        console.print(f"[dim]{result.stderr.strip()}[/dim]")
    if result.stdout:
        console.print(result.stdout)
    raise typer.Exit(result.returncode or 1)


@claude_app.command("run")
def claude_run(
    task: str = typer.Argument(..., help="Task or question for Claude Code"),
    context_topic: Optional[str] = typer.Option(None, "--context", "-c"),
    model: Optional[str] = typer.Option(None, "--model", "-m"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    add_dir: Optional[list[Path]] = typer.Option(None, "--add-dir"),
    permission_mode: Optional[str] = typer.Option(None, "--permission-mode"),
    top_k: int = typer.Option(_CONTEXT_TOP_K, "--top-k"),
    no_context: bool = typer.Option(False, "--no-context"),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    bridge = ClaudeBridge()
    if not bridge.available():
        console.print("[red]`claude` binary not found.[/red]")
        raise typer.Exit(1)

    context_preamble = ""
    if not no_context:
        topic = context_topic or task
        context_preamble = _build_context(topic, top_k=top_k)
        if context_preamble:
            console.print(f"[dim]Injected {len(context_preamble):,} chars of vault context.[/dim]")

    result = bridge.run(
        task,
        context_preamble=context_preamble,
        model=model,
        cwd=cwd,
        add_dirs=add_dir,
        permission_mode=permission_mode,
    )
    _emit_result(result, "claude", json_out)


@claude_app.command("review")
def claude_review(
    path: str = typer.Argument(..., help="File or directory to review"),
    context_topic: Optional[str] = typer.Option(None, "--context", "-c"),
    model: Optional[str] = typer.Option(None, "--model", "-m"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    add_dir: Optional[list[Path]] = typer.Option(None, "--add-dir"),
    permission_mode: Optional[str] = typer.Option(None, "--permission-mode"),
    no_context: bool = typer.Option(False, "--no-context"),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    bridge = ClaudeBridge()
    if not bridge.available():
        console.print("[red]`claude` binary not found.[/red]")
        raise typer.Exit(1)

    context_preamble = ""
    if not no_context:
        topic = context_topic or f"code review of {path}"
        context_preamble = _build_context(topic)
        if context_preamble:
            console.print(f"[dim]Injected {len(context_preamble):,} chars of vault context.[/dim]")

    result = bridge.review(
        path,
        context_preamble=context_preamble,
        model=model,
        cwd=cwd,
        add_dirs=add_dir,
        permission_mode=permission_mode,
    )
    _emit_result(result, "claude", json_out)


@claude_app.command("check")
def claude_check() -> None:
    bridge = ClaudeBridge()
    if bridge.available():
        import shutil

        console.print(f"[green]claude found:[/green] {shutil.which('claude')}")
        version = bridge.version()
        if version:
            console.print(f"  version: {version}")
        return
    console.print("[red]`claude` binary not found.[/red]")
    raise typer.Exit(1)


@codex_app.command("run")
def codex_run(
    task: str = typer.Argument(..., help="Task or question for Codex"),
    context_topic: Optional[str] = typer.Option(None, "--context", "-c"),
    approval_mode: str = typer.Option("suggest", "--approval-mode", "-a"),
    model: Optional[str] = typer.Option(None, "--model", "-m"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    add_dir: Optional[list[Path]] = typer.Option(None, "--add-dir"),
    top_k: int = typer.Option(_CONTEXT_TOP_K, "--top-k"),
    no_context: bool = typer.Option(False, "--no-context"),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    if approval_mode not in APPROVAL_MODES:
        console.print(
            f"[red]--approval-mode must be one of {APPROVAL_MODES}, got {approval_mode!r}[/red]"
        )
        raise typer.Exit(1)

    bridge = CodexBridge()
    if not bridge.available():
        console.print("[red]`codex` binary not found.[/red]")
        raise typer.Exit(1)

    context_preamble = ""
    if not no_context:
        topic = context_topic or task
        context_preamble = _build_context(topic, top_k=top_k)
        if context_preamble:
            console.print(f"[dim]Injected {len(context_preamble):,} chars of vault context.[/dim]")

    result = bridge.run(
        task,
        context_preamble=context_preamble,
        approval_mode=approval_mode,  # type: ignore[arg-type]
        model=model,
        cwd=cwd,
        add_dirs=add_dir,
    )
    _emit_result(result, "codex", json_out)


@codex_app.command("review")
def codex_review(
    path: str = typer.Argument(..., help="File or directory to review"),
    context_topic: Optional[str] = typer.Option(None, "--context", "-c"),
    approval_mode: str = typer.Option("suggest", "--approval-mode", "-a"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
    add_dir: Optional[list[Path]] = typer.Option(None, "--add-dir"),
    no_context: bool = typer.Option(False, "--no-context"),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    if approval_mode not in APPROVAL_MODES:
        console.print(
            f"[red]--approval-mode must be one of {APPROVAL_MODES}, got {approval_mode!r}[/red]"
        )
        raise typer.Exit(1)

    bridge = CodexBridge()
    if not bridge.available():
        console.print("[red]`codex` binary not found.[/red]")
        raise typer.Exit(1)

    context_preamble = ""
    if not no_context:
        topic = context_topic or f"code review of {path}"
        context_preamble = _build_context(topic)
        if context_preamble:
            console.print(f"[dim]Injected {len(context_preamble):,} chars of vault context.[/dim]")

    result = bridge.review(
        path,
        context_preamble=context_preamble,
        approval_mode=approval_mode,  # type: ignore[arg-type]
        cwd=cwd,
        add_dirs=add_dir,
    )
    _emit_result(result, "codex", json_out)


@codex_app.command("check")
def codex_check() -> None:
    bridge = CodexBridge()
    if bridge.available():
        import shutil

        console.print(f"[green]codex found:[/green] {shutil.which('codex')}")
        version = bridge.version()
        if version:
            console.print(f"  version: {version}")
        return
    console.print("[red]`codex` binary not found.[/red]")
    raise typer.Exit(1)


def main() -> int | None:
    return app()


if __name__ == "__main__":
    raise SystemExit(main())
