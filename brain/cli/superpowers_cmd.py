"""CLI bridges to `claude` and `codex` external CLIs (``sb claude`` / ``sb codex``).

These commands give SecondBrain "super powers" by injecting relevant vault
context into every call made to Claude Code or OpenAI Codex.  The external
tool then has full awareness of your knowledge, decisions, and open loops
before it starts working on your task.

Examples::

    sb claude run "summarize all open loops"
    sb claude review brain/agent/agentic.py
    sb codex run "add tests for data_agent" --approval-mode auto-edit
    sb codex review brain/data_agent/ --context "data agent architecture"
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer
from rich.console import Console

from brain.background_sessions.models import BackgroundSessionStartRequest
from brain.background_sessions.runtime import start_background_session
from brain.serve.services import build_services
from brain.superpowers.context import build_superpowers_context

# Cap on vault context fed into external CLIs (chars, not tokens)
_CONTEXT_TOP_K = 8
console = Console()


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------
def _build_context(topic: str, top_k: int = _CONTEXT_TOP_K) -> str:
    """Compatibility wrapper retained for tests and older call sites."""
    return build_superpowers_context(topic, top_k=top_k)


def _parse_skill_list(raw: Optional[str]) -> list[str] | None:
    """Turn a comma-separated ``--skills`` value into a list (or None)."""
    if not raw:
        return None
    return [slug.strip() for slug in raw.split(",") if slug.strip()] or None


def _print_session_and_skill_info(result) -> None:
    """Surface skill-injection + session state as dim status lines."""
    if result.skill_injection is not None:
        si = result.skill_injection
        if si.injected:
            console.print(
                f"[dim]Injected skills: {', '.join(si.injected)} → {si.destination_root}[/dim]"
            )
        if si.missing:
            console.print(f"[yellow]Skills not found: {', '.join(si.missing)}[/yellow]")
    if result.session is not None:
        sess = result.session
        label = sess.session_id or "(pending)"
        console.print(
            f"[dim]Session[{sess.bridge}/{sess.name}]: id={label} workdir={sess.work_dir}[/dim]"
        )


def _emit_result(result, tool_name: str, json_out: bool) -> None:
    """Print a BridgeResult to the console or as JSON."""
    if json_out:
        typer.echo(
            __import__("json").dumps(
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
    else:
        console.print(f"[red]{tool_name} exited with code {result.returncode}[/red]")
        if result.stderr:
            console.print(f"[dim]{result.stderr.strip()}[/dim]")
        if result.stdout:
            console.print(result.stdout)
        raise typer.Exit(result.returncode or 1)


# ---------------------------------------------------------------------------
# sb claude
# ---------------------------------------------------------------------------


def register_claude(claude_app: typer.Typer) -> None:
    @claude_app.command("run")
    def claude_run(
        task: str = typer.Argument(..., help="Task or question for Claude Code"),
        context_topic: Optional[str] = typer.Option(
            None,
            "--context",
            "-c",
            help="Topic to fetch from vault for context (default: use task text)",
        ),
        model: Optional[str] = typer.Option(
            None, "--model", "-m", help="Model override passed to claude --model"
        ),
        cwd: Optional[Path] = typer.Option(
            None, "--cwd", help="Working directory for the Claude session"
        ),
        add_dir: Optional[list[Path]] = typer.Option(
            None,
            "--add-dir",
            help="Additional directories to expose to Claude (repeatable)",
        ),
        permission_mode: Optional[str] = typer.Option(
            None,
            "--permission-mode",
            help="Claude permission mode override passed to claude --permission-mode",
        ),
        top_k: int = typer.Option(
            _CONTEXT_TOP_K, "--top-k", help="Number of vault chunks to inject"
        ),
        no_context: bool = typer.Option(False, "--no-context", help="Skip vault context injection"),
        session_id: Optional[str] = typer.Option(
            None,
            "--session-id",
            help="Durable background session id (primarily for --detach runs)",
        ),
        detach: bool = typer.Option(
            False,
            "--detach",
            help="Create a durable background Claude session instead of running inline.",
        ),
        session: Optional[str] = typer.Option(
            None,
            "--session",
            "-s",
            help=(
                "Durable bridge session name. Reuses the prior session's workdir "
                "and resumes Claude's conversation across turns."
            ),
        ),
        skills: Optional[str] = typer.Option(
            None,
            "--skills",
            help="Comma-separated skill slugs to inject under .claude/skills/ for this run.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON result"),
    ) -> None:
        """Run Claude Code CLI with SecondBrain vault context injected.

        Fetches relevant knowledge from your vault and passes it to
        ``claude --print`` so Claude Code has full domain awareness before
        it answers or acts.

        \b
        Examples:
            sb claude run "summarize all open loops"
            sb claude run "refactor brain/agent/agentic.py" --context "agentic runtime"
            sb claude run "what decisions were made about the travel module?"
            sb claude run "review the analytics code" --cwd brain --add-dir tests
            sb claude run "write a smoke test for sb data-agent ask" --no-context
        """
        from brain.superpowers.claude_bridge import ClaudeBridge

        bridge = ClaudeBridge()
        if not bridge.available():
            console.print("[red]`claude` binary not found.[/red]")
            console.print("[dim]Install with:  npm install -g @anthropic-ai/claude-code[/dim]")
            raise typer.Exit(1)

        if detach:
            services = build_services(enforce_approvals=True)
            record = start_background_session(
                services=services,
                request=BackgroundSessionStartRequest(
                    session_id=session_id or BackgroundSessionStartRequest(goal=task).session_id,
                    engine="claude",
                    runner_kind="bridge",
                    goal=task,
                    title=task[:80],
                    cwd=str(cwd.resolve()) if cwd else None,
                    model=model,
                    top_k=top_k,
                    permission_mode=permission_mode,
                    context_topic=context_topic,
                    no_context=no_context,
                    detach=True,
                    metadata={"context_topic": context_topic, "no_context": no_context},
                ),
                schedule=True,
            )
            if json_out:
                from rich.json import JSON

                console.print(JSON.from_data({"session": record.model_dump(mode="json")}))
                return
            console.print(f"[green]Background session:[/green] {record.session_id}")
            console.print(f"[dim]engine=claude status={record.status}[/dim]")
            return

        context_preamble = ""
        if not no_context:
            topic = context_topic or task
            with console.status(f"[dim]Fetching vault context: {topic[:60]}…[/dim]"):
                context_preamble = _build_context(topic, top_k=top_k)
            if context_preamble:
                console.print(
                    f"[dim]Injected {len(context_preamble):,} chars of vault context.[/dim]"
                )

        skill_list = _parse_skill_list(skills)
        result = bridge.run(
            task,
            context_preamble=context_preamble,
            model=model,
            cwd=cwd,
            add_dirs=add_dir,
            permission_mode=permission_mode,
            session_name=session,
            skills=skill_list,
        )
        _print_session_and_skill_info(result)

        _emit_result(result, "claude", json_out)

    @claude_app.command("review")
    def claude_review(
        path: str = typer.Argument(..., help="File or directory to review"),
        context_topic: Optional[str] = typer.Option(
            None, "--context", "-c", help="Topic for vault context lookup"
        ),
        model: Optional[str] = typer.Option(None, "--model", "-m", help="Model override"),
        cwd: Optional[Path] = typer.Option(
            None, "--cwd", help="Working directory for resolving relative review paths"
        ),
        add_dir: Optional[list[Path]] = typer.Option(
            None,
            "--add-dir",
            help="Additional directories to expose to Claude (repeatable)",
        ),
        permission_mode: Optional[str] = typer.Option(
            None,
            "--permission-mode",
            help="Claude permission mode override passed to claude --permission-mode",
        ),
        no_context: bool = typer.Option(False, "--no-context", help="Skip vault context injection"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON result"),
    ) -> None:
        """Ask Claude Code to review a file/directory with SecondBrain domain knowledge.

        Pulls relevant vault context (architecture docs, decisions, conventions)
        and injects it so Claude Code understands your project before reviewing.

        \b
        Examples:
            sb claude review brain/agent/agentic.py
            sb claude review brain/ --context "agentic runtime architecture"
            sb claude review src/app.py --cwd /repo --add-dir docs
            sb claude review vault/decisions/platform.md --no-context
        """
        from brain.superpowers.claude_bridge import ClaudeBridge

        bridge = ClaudeBridge()
        if not bridge.available():
            console.print("[red]`claude` binary not found.[/red]")
            console.print("[dim]Install with:  npm install -g @anthropic-ai/claude-code[/dim]")
            raise typer.Exit(1)

        context_preamble = ""
        if not no_context:
            topic = context_topic or f"code review of {path}"
            with console.status("[dim]Fetching vault context…[/dim]"):
                context_preamble = _build_context(topic)
            if context_preamble:
                console.print(
                    f"[dim]Injected {len(context_preamble):,} chars of vault context.[/dim]"
                )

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
        """Check whether the `claude` binary is available and show its version."""
        from brain.superpowers.claude_bridge import ClaudeBridge

        bridge = ClaudeBridge()
        if bridge.available():
            import shutil

            binary_path = shutil.which("claude")
            console.print(f"[green]claude found:[/green] {binary_path}")
            ver = bridge.version()
            if ver:
                console.print(f"  version: {ver}")
        else:
            console.print("[red]claude not found[/red]")
            console.print("[dim]Install with:  npm install -g @anthropic-ai/claude-code[/dim]")
            raise typer.Exit(1)


# ---------------------------------------------------------------------------
# sb codex
# ---------------------------------------------------------------------------


def register_codex(codex_app: typer.Typer) -> None:
    @codex_app.command("run")
    def codex_run(
        task: str = typer.Argument(..., help="Task or question for Codex"),
        context_topic: Optional[str] = typer.Option(
            None,
            "--context",
            "-c",
            help="Topic to fetch from vault for context (default: use task text)",
        ),
        approval_mode: str = typer.Option(
            "suggest",
            "--approval-mode",
            "-a",
            help="suggest | auto-edit | full-auto",
        ),
        model: Optional[str] = typer.Option(
            None, "--model", "-m", help="Model override passed to codex --model"
        ),
        cwd: Optional[Path] = typer.Option(
            None, "--cwd", help="Working directory for the Codex session"
        ),
        add_dir: Optional[list[Path]] = typer.Option(
            None,
            "--add-dir",
            help="Additional directories to expose to Codex (repeatable)",
        ),
        top_k: int = typer.Option(
            _CONTEXT_TOP_K, "--top-k", help="Number of vault chunks to inject"
        ),
        no_context: bool = typer.Option(False, "--no-context", help="Skip vault context injection"),
        session_id: Optional[str] = typer.Option(
            None,
            "--session-id",
            help="Durable background session id (primarily for --detach runs)",
        ),
        detach: bool = typer.Option(
            False,
            "--detach",
            help="Create a durable background Codex session instead of running inline.",
        ),
        session: Optional[str] = typer.Option(
            None,
            "--session",
            "-s",
            help=(
                "Durable bridge session name. Reuses the workdir and pins "
                "CODEX_HOME so files/skills persist across turns."
            ),
        ),
        skills: Optional[str] = typer.Option(
            None,
            "--skills",
            help="Comma-separated skill slugs to inject under .codex/skills/ for this run.",
        ),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON result"),
    ) -> None:
        """Run Codex CLI with SecondBrain vault context injected.

        Fetches relevant knowledge from your vault and passes it to ``codex``
        so it has full domain awareness before it starts coding.

        \b
        Approval modes:
            suggest    — run in read-only sandbox (default, safe)
            auto-edit  — run in workspace-write sandbox
            full-auto  — use Codex full-auto mode

        \b
        Examples:
            sb codex run "explain the agentic runtime"
            sb codex run "add tests for brain/data_agent/" --approval-mode auto-edit
            sb codex run "review the planner" --cwd brain --add-dir tests
            sb codex run "refactor to use async/await" --context "data agent"
        """
        from brain.superpowers.codex_bridge import APPROVAL_MODES, CodexBridge

        if approval_mode not in APPROVAL_MODES:
            console.print(
                f"[red]--approval-mode must be one of {APPROVAL_MODES}, got {approval_mode!r}[/red]"
            )
            raise typer.Exit(1)

        bridge = CodexBridge()
        if not bridge.available():
            console.print("[red]`codex` binary not found.[/red]")
            console.print("[dim]Install with:  npm install -g @openai/codex[/dim]")
            raise typer.Exit(1)

        if detach:
            services = build_services(enforce_approvals=True)
            record = start_background_session(
                services=services,
                request=BackgroundSessionStartRequest(
                    session_id=session_id or BackgroundSessionStartRequest(goal=task).session_id,
                    engine="codex",
                    runner_kind="bridge",
                    goal=task,
                    title=task[:80],
                    cwd=str(cwd.resolve()) if cwd else None,
                    model=model,
                    top_k=top_k,
                    approval_mode=approval_mode,
                    context_topic=context_topic,
                    no_context=no_context,
                    detach=True,
                    metadata={"context_topic": context_topic, "no_context": no_context},
                ),
                schedule=True,
            )
            if json_out:
                from rich.json import JSON

                console.print(JSON.from_data({"session": record.model_dump(mode="json")}))
                return
            console.print(f"[green]Background session:[/green] {record.session_id}")
            console.print(f"[dim]engine=codex status={record.status}[/dim]")
            return

        context_preamble = ""
        if not no_context:
            topic = context_topic or task
            with console.status(f"[dim]Fetching vault context: {topic[:60]}…[/dim]"):
                context_preamble = _build_context(topic, top_k=top_k)
            if context_preamble:
                console.print(
                    f"[dim]Injected {len(context_preamble):,} chars of vault context.[/dim]"
                )

        skill_list = _parse_skill_list(skills)
        result = bridge.run(
            task,
            context_preamble=context_preamble,
            approval_mode=approval_mode,  # type: ignore[arg-type]
            model=model,
            cwd=cwd,
            add_dirs=add_dir,
            session_name=session,
            skills=skill_list,
        )
        _print_session_and_skill_info(result)

        _emit_result(result, "codex", json_out)

    @codex_app.command("review")
    def codex_review(
        path: str = typer.Argument(..., help="File or directory to review"),
        context_topic: Optional[str] = typer.Option(
            None, "--context", "-c", help="Topic for vault context lookup"
        ),
        approval_mode: str = typer.Option(
            "suggest",
            "--approval-mode",
            "-a",
            help="suggest | auto-edit | full-auto",
        ),
        cwd: Optional[Path] = typer.Option(
            None, "--cwd", help="Working directory for resolving relative review paths"
        ),
        add_dir: Optional[list[Path]] = typer.Option(
            None,
            "--add-dir",
            help="Additional directories to expose to Codex (repeatable)",
        ),
        no_context: bool = typer.Option(False, "--no-context", help="Skip vault context injection"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON result"),
    ) -> None:
        """Ask Codex to review a file/directory with SecondBrain domain knowledge.

        \b
        Examples:
            sb codex review brain/data_agent/__init__.py
            sb codex review src/app.py --cwd /repo --add-dir docs
            sb codex review brain/ --context "data agent architecture"
        """
        from brain.superpowers.codex_bridge import APPROVAL_MODES, CodexBridge

        if approval_mode not in APPROVAL_MODES:
            console.print(
                f"[red]--approval-mode must be one of {APPROVAL_MODES}, got {approval_mode!r}[/red]"
            )
            raise typer.Exit(1)

        bridge = CodexBridge()
        if not bridge.available():
            console.print("[red]`codex` binary not found.[/red]")
            console.print("[dim]Install with:  npm install -g @openai/codex[/dim]")
            raise typer.Exit(1)

        context_preamble = ""
        if not no_context:
            topic = context_topic or f"code review of {path}"
            with console.status("[dim]Fetching vault context…[/dim]"):
                context_preamble = _build_context(topic)
            if context_preamble:
                console.print(
                    f"[dim]Injected {len(context_preamble):,} chars of vault context.[/dim]"
                )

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
        """Check whether the `codex` binary is available and show its version."""
        from brain.superpowers.codex_bridge import CodexBridge

        bridge = CodexBridge()
        if bridge.available():
            import shutil

            binary_path = shutil.which("codex")
            console.print(f"[green]codex found:[/green] {binary_path}")
            ver = bridge.version()
            if ver:
                console.print(f"  version: {ver}")
        else:
            console.print("[red]codex not found[/red]")
            console.print("[dim]Install with:  npm install -g @openai/codex[/dim]")
            raise typer.Exit(1)

    _register_codex_plugin(codex_app)


# ---------------------------------------------------------------------------
# sb codex plugin-style subcommands (adversarial-review, rescue, bg, status, result)
# ---------------------------------------------------------------------------


def _register_codex_plugin(codex_app: typer.Typer) -> None:
    """Wire the plugin-style commands surfaced as Claude Code slash commands.

    These mirror the codex-plugin-cc surface so Claude Code can delegate to
    Codex via ``/codex:review``, ``/codex:adversarial-review``,
    ``/codex:rescue``, ``/codex:bg``, ``/codex:status``, ``/codex:result``.
    """

    @codex_app.command("adversarial-review")
    def codex_adversarial_review(
        target: str = typer.Argument(
            ...,
            help="File, directory, or architectural topic to challenge.",
        ),
        context_topic: Optional[str] = typer.Option(
            None, "--context", "-c", help="Vault topic to inject as context"
        ),
        cwd: Optional[Path] = typer.Option(
            None, "--cwd", help="Working directory for the Codex session"
        ),
        add_dir: Optional[list[Path]] = typer.Option(
            None, "--add-dir", help="Extra directories to expose to Codex (repeatable)"
        ),
        model: Optional[str] = typer.Option(None, "--model", "-m"),
        no_context: bool = typer.Option(False, "--no-context", help="Skip vault context injection"),
        top_k: int = typer.Option(_CONTEXT_TOP_K, "--top-k"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON result"),
    ) -> None:
        """Run an adversarial design review with Codex.

        Codex is instructed to look for hidden coupling, missing invariants,
        race conditions, scalability bottlenecks, and trust-boundary holes.

        \b
        Examples:
            sb codex adversarial-review brain/agent/agentic.py
            sb codex adversarial-review "our retry strategy"
        """
        from brain.superpowers.codex_bridge import CodexBridge
        from brain.superpowers.codex_plugin import build_adversarial_task

        bridge = CodexBridge()
        if not bridge.available():
            console.print("[red]`codex` binary not found.[/red]")
            console.print("[dim]Install with:  npm install -g @openai/codex[/dim]")
            raise typer.Exit(1)

        preamble = ""
        if not no_context:
            topic = context_topic or f"adversarial review of {target}"
            with console.status("[dim]Fetching vault context…[/dim]"):
                preamble = _build_context(topic, top_k=top_k)
            if preamble:
                console.print(f"[dim]Injected {len(preamble):,} chars of vault context.[/dim]")

        result = bridge.run(
            build_adversarial_task(target),
            context_preamble=preamble,
            approval_mode="suggest",  # read-only — adversarial reviews never edit
            model=model,
            cwd=cwd,
            add_dirs=add_dir,
        )
        _emit_result(result, "codex", json_out)

    @codex_app.command("rescue")
    def codex_rescue(
        path: str = typer.Argument(..., help="Path of the broken code to rescue"),
        bug: str = typer.Option(
            ...,
            "--bug",
            "-b",
            help="Description of what is broken (be specific).",
        ),
        repro: Optional[str] = typer.Option(
            None,
            "--repro",
            "-r",
            help="Optional reproduction command Codex should run first.",
        ),
        approval_mode: str = typer.Option(
            "auto-edit",
            "--approval-mode",
            "-a",
            help="suggest | auto-edit | full-auto (default: auto-edit so Codex can write)",
        ),
        context_topic: Optional[str] = typer.Option(
            None, "--context", "-c", help="Vault topic to inject"
        ),
        cwd: Optional[Path] = typer.Option(None, "--cwd"),
        add_dir: Optional[list[Path]] = typer.Option(None, "--add-dir"),
        model: Optional[str] = typer.Option(None, "--model", "-m"),
        no_context: bool = typer.Option(False, "--no-context"),
        top_k: int = typer.Option(_CONTEXT_TOP_K, "--top-k"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Hand off a failing fix to Codex (default sandbox: workspace-write).

        \b
        Examples:
            sb codex rescue brain/data_agent/__init__.py --bug "intent classifier returns SQL for clearly SYNTHESIS questions" --repro "pytest tests/test_data_agent.py::test_intent_synthesis"
        """
        from brain.superpowers.codex_bridge import APPROVAL_MODES, CodexBridge
        from brain.superpowers.codex_plugin import build_rescue_task

        if approval_mode not in APPROVAL_MODES:
            console.print(
                f"[red]--approval-mode must be one of {APPROVAL_MODES}, got {approval_mode!r}[/red]"
            )
            raise typer.Exit(1)

        bridge = CodexBridge()
        if not bridge.available():
            console.print("[red]`codex` binary not found.[/red]")
            console.print("[dim]Install with:  npm install -g @openai/codex[/dim]")
            raise typer.Exit(1)

        preamble = ""
        if not no_context:
            topic = context_topic or f"rescue: {bug[:120]}"
            with console.status("[dim]Fetching vault context…[/dim]"):
                preamble = _build_context(topic, top_k=top_k)
            if preamble:
                console.print(f"[dim]Injected {len(preamble):,} chars of vault context.[/dim]")

        result = bridge.run(
            build_rescue_task(path, bug, repro=repro),
            context_preamble=preamble,
            approval_mode=approval_mode,  # type: ignore[arg-type]
            model=model,
            cwd=cwd,
            add_dirs=add_dir,
        )
        _emit_result(result, "codex", json_out)

    @codex_app.command("bg")
    def codex_bg(
        task: str = typer.Argument(..., help="Task to delegate to Codex in the background"),
        context_topic: Optional[str] = typer.Option(None, "--context", "-c"),
        approval_mode: str = typer.Option("suggest", "--approval-mode", "-a"),
        model: Optional[str] = typer.Option(None, "--model", "-m"),
        cwd: Optional[Path] = typer.Option(None, "--cwd"),
        top_k: int = typer.Option(_CONTEXT_TOP_K, "--top-k"),
        no_context: bool = typer.Option(False, "--no-context"),
        session_id: Optional[str] = typer.Option(
            None, "--session-id", help="Pin a specific background session id"
        ),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Spawn a durable background Codex run and return its session id.

        Equivalent to ``sb codex run --detach`` but discoverable under the same
        prefix as ``status`` and ``result``.
        """
        from brain.superpowers.codex_bridge import APPROVAL_MODES, CodexBridge

        if approval_mode not in APPROVAL_MODES:
            console.print(
                f"[red]--approval-mode must be one of {APPROVAL_MODES}, got {approval_mode!r}[/red]"
            )
            raise typer.Exit(1)
        if not CodexBridge().available():
            console.print("[red]`codex` binary not found.[/red]")
            raise typer.Exit(1)

        services = build_services(enforce_approvals=True)
        request = BackgroundSessionStartRequest(
            session_id=session_id or BackgroundSessionStartRequest(goal=task).session_id,
            engine="codex",
            runner_kind="bridge",
            goal=task,
            title=task[:80],
            cwd=str(cwd.resolve()) if cwd else None,
            model=model,
            top_k=top_k,
            approval_mode=approval_mode,
            context_topic=context_topic,
            no_context=no_context,
            detach=True,
            metadata={"context_topic": context_topic, "no_context": no_context},
        )
        record = start_background_session(services=services, request=request, schedule=True)
        if json_out:
            from rich.json import JSON

            console.print(JSON.from_data({"session": record.model_dump(mode="json")}))
            return
        console.print(f"[green]Background Codex session:[/green] {record.session_id}")
        console.print(f"[dim]status={record.status}  use `sb codex status` to follow[/dim]")

    @codex_app.command("status")
    def codex_status(
        session_id: Optional[str] = typer.Argument(
            None,
            help="Specific session id. Omit to list recent codex bg sessions.",
        ),
        limit: int = typer.Option(20, "--limit", "-n"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """List recent background Codex sessions, or show details for one."""
        from brain.background_sessions.store import BackgroundSessionStore
        from brain.cli._factory import _ensure_initialized

        settings = _ensure_initialized()
        store = BackgroundSessionStore(settings.paths.db_path)

        if session_id:
            record = store.get(session_id)
            if record is None or record.engine != "codex":
                console.print(f"[red]No codex session with id:[/red] {session_id}")
                raise typer.Exit(1)
            if json_out:
                typer.echo(__import__("json").dumps(record.model_dump(mode="json"), indent=2))
                return
            console.print(f"[bold]{record.session_id}[/bold]  [dim]({record.status})[/dim]")
            console.print(f"  goal: {record.goal}")
            console.print(f"  model: {record.model or '—'}")
            console.print(f"  approval_mode: {record.approval_mode or '—'}")
            console.print(f"  started: {record.started_at or '—'}")
            console.print(f"  ended:   {record.ended_at or '—'}")
            if record.last_error:
                console.print(f"  [red]error:[/red] {record.last_error}")
            return

        records = [r for r in store.list(limit=max(1, int(limit) * 4)) if r.engine == "codex"]
        records = records[: max(1, int(limit))]
        if json_out:
            typer.echo(
                __import__("json").dumps([r.model_dump(mode="json") for r in records], indent=2)
            )
            return
        if not records:
            console.print(
                "[dim]No background codex sessions yet — start one with `sb codex bg`.[/dim]"
            )
            return
        from rich.table import Table

        table = Table(show_header=True, header_style="bold")
        table.add_column("session_id", style="cyan")
        table.add_column("status")
        table.add_column("title")
        table.add_column("updated")
        for r in records:
            table.add_row(r.session_id, r.status, (r.title or r.goal)[:60], r.updated_at)
        console.print(table)

    @codex_app.command("result")
    def codex_result(
        session_id: str = typer.Argument(..., help="Background session id"),
        json_out: bool = typer.Option(False, "--json"),
    ) -> None:
        """Print the final output for a completed background Codex session."""
        from brain.background_sessions.store import BackgroundSessionStore
        from brain.cli._factory import _ensure_initialized

        settings = _ensure_initialized()
        store = BackgroundSessionStore(settings.paths.db_path)
        record = store.get(session_id)
        if record is None or record.engine != "codex":
            console.print(f"[red]No codex session with id:[/red] {session_id}")
            raise typer.Exit(1)

        if json_out:
            typer.echo(__import__("json").dumps(record.model_dump(mode="json"), indent=2))
            return

        console.print(f"[bold]{record.session_id}[/bold]  [dim]({record.status})[/dim]")
        if record.last_error:
            console.print(f"[red]Error:[/red] {record.last_error}")
        if record.last_output:
            console.print("\n[bold]Output[/bold]")
            console.print(record.last_output)
        elif record.status not in {"completed", "failed", "cancelled"}:
            console.print(
                f"[yellow]Session is {record.status}; no final output yet.[/yellow] "
                "Tail with: sb sessions attach " + record.session_id
            )


# ---------------------------------------------------------------------------
# sb superpowers sessions  (durable-session management)
# ---------------------------------------------------------------------------


def register_superpowers(superpowers_app: typer.Typer) -> None:
    sessions_app = typer.Typer(
        help="Manage durable Claude/Codex bridge sessions.",
        no_args_is_help=True,
    )

    @sessions_app.command("list")
    def sessions_list(
        bridge: Optional[str] = typer.Option(
            None, "--bridge", "-b", help="Filter to one bridge: claude | codex"
        ),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON"),
    ) -> None:
        """List persisted bridge sessions."""
        from brain.superpowers.sessions import SessionStore

        store = SessionStore()
        records = store.list(bridge=bridge)
        if json_out:
            typer.echo(
                __import__("json").dumps(
                    [
                        {
                            "bridge": r.bridge,
                            "name": r.name,
                            "session_id": r.session_id,
                            "work_dir": r.work_dir,
                            "created_at": r.created_at,
                            "last_used_at": r.last_used_at,
                            "metadata": r.metadata,
                        }
                        for r in records
                    ]
                )
            )
            return
        if not records:
            console.print("[dim]No sessions recorded yet.[/dim]")
            return
        from rich.table import Table

        table = Table(show_header=True, header_style="bold")
        table.add_column("bridge")
        table.add_column("name")
        table.add_column("session_id")
        table.add_column("workdir")
        table.add_column("last used")
        import datetime as _dt

        for r in records:
            ts = (
                _dt.datetime.fromtimestamp(r.last_used_at).strftime("%Y-%m-%d %H:%M")
                if r.last_used_at
                else "—"
            )
            table.add_row(
                r.bridge,
                r.name,
                r.session_id or "(pending)",
                r.work_dir or "—",
                ts,
            )
        console.print(table)

    @sessions_app.command("show")
    def sessions_show(
        bridge: str = typer.Argument(..., help="Bridge name: claude | codex"),
        name: str = typer.Argument(..., help="Session name"),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON"),
    ) -> None:
        """Show details for a single bridge session."""
        from brain.superpowers.sessions import SessionStore

        record = SessionStore().get(bridge, name)
        if record is None:
            console.print(f"[yellow]No session for {bridge}/{name}[/yellow]")
            raise typer.Exit(1)
        payload = {
            "bridge": record.bridge,
            "name": record.name,
            "session_id": record.session_id,
            "work_dir": record.work_dir,
            "created_at": record.created_at,
            "last_used_at": record.last_used_at,
            "metadata": record.metadata,
        }
        if json_out:
            typer.echo(__import__("json").dumps(payload))
            return
        for key, value in payload.items():
            console.print(f"[bold]{key}[/bold]: {value}")

    @sessions_app.command("reset")
    def sessions_reset(
        bridge: str = typer.Argument(..., help="Bridge name: claude | codex"),
        name: str = typer.Argument(..., help="Session name"),
    ) -> None:
        """Forget a bridge session (the next run will start a fresh conversation)."""
        from brain.superpowers.sessions import SessionStore

        removed = SessionStore().delete(bridge, name)
        if removed:
            console.print(f"[green]Removed session {bridge}/{name}[/green]")
        else:
            console.print(f"[dim]No session for {bridge}/{name}[/dim]")

    @sessions_app.command("clear")
    def sessions_clear(
        bridge: Optional[str] = typer.Option(
            None, "--bridge", "-b", help="Clear only sessions for this bridge"
        ),
        yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation prompt"),
    ) -> None:
        """Remove all stored sessions (use with care)."""
        from brain.superpowers.sessions import SessionStore

        scope = f"for bridge '{bridge}'" if bridge else "(all bridges)"
        if not yes:
            if not typer.confirm(f"Clear all sessions {scope}?"):
                raise typer.Exit(1)
        n = SessionStore().clear(bridge=bridge)
        console.print(f"[green]Cleared {n} session(s) {scope}[/green]")

    superpowers_app.add_typer(sessions_app, name="sessions")
