"""Simple slash commands that don't require complex flag parsing."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from rich.markup import escape as rich_escape
from rich.table import Table

from brain.chat.provider_capabilities import capability_summary, provider_capability
from brain.dev import format_review_report, run_review
from brain.interactive_prompt import prompt_confirm
from brain.policies import PermissionMode, approval_mode_for_permission

from .base import CommandContext


class HelpCommand:
    name = "help"
    aliases: tuple[str, ...] = ("h", "?")
    help_text = "/help [command|all]"
    # Set by the registry after construction
    _registry: Any = None

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        _ = state
        if self._registry is None:
            ctx.console.print(self.help_text)
            return False

        if len(tokens) == 1:
            ctx.console.print(self._registry.build_basic_help_table())
            ctx.console.print(
                "[dim]Tip: /help all for the full list, or /help <command> for details.[/dim]"
            )
            return False

        target = tokens[1].lstrip("/").lower()
        if target == "all":
            ctx.console.print(self._registry.build_help_table())
            ctx.console.print("[dim]Tip: /help <command> for detailed usage.[/dim]")
            return False
        info = self._registry.describe(target)
        if info is None:
            ctx.console.print(f"[red]Unknown command:[/red] /{target}")
            return False
        aliases = (
            ", ".join(f"/{alias}" for alias in info["aliases"]) if info["aliases"] else "(none)"
        )
        lines = [
            f"[bold]Command:[/bold] /{info['name']}",
            f"[bold]Group:[/bold] {info['group']}",
            f"[bold]Usage:[/bold] {info['usage']}",
            f"[bold]Aliases:[/bold] {aliases}",
        ]
        if info["description"]:
            lines.append(f"[bold]Description:[/bold] {info['description']}")
        if info["example"]:
            lines.append(f"[bold]Example:[/bold] {info['example']}")
        ctx.console.print("\n".join(lines))
        return False


class PackCommand:
    name = "pack"
    aliases: tuple[str, ...] = ()
    help_text = "/pack"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        if state.last_context_pack is None:
            ctx.console.print("[dim]No context pack yet. Ask a question first.[/dim]")
        else:
            ctx.print_json(state.last_context_pack)
        return False


class OpenLoopsCommand:
    name = "open-loops"
    aliases: tuple[str, ...] = ()
    help_text = "/open-loops"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        result = ctx.tools.run("open_loops", {})
        items = result.get("items", [])
        if not items:
            ctx.console.print("[dim]No open loops found.[/dim]")
        for item in items:
            ctx.console.print(f"- {item['path']}:{item['line']} {item['text']}")
        return False


class AgentsCommand:
    name = "agents"
    aliases: tuple[str, ...] = ()
    help_text = "/agents"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        result = ctx.tools.run("list_agent_profiles", {})
        profiles = result.get("profiles", {})
        if not profiles:
            ctx.console.print("[dim]No agent profiles configured.[/dim]")
            return False
        default_profile = result.get("default_profile", "default")
        for name, profile in sorted(profiles.items()):
            label = f"{name} (default)" if name == default_profile else name
            ctx.console.print(
                f"- {label}: think={profile['think_level']}, web={profile['web_mode']}, "
                f"top_k={profile['top_k']}, steps={profile['max_steps']}, "
                f"timeout={profile['timeout_s']}s, lane={profile['lane']}, "
                f"tool_sets={','.join(profile.get('tool_sets', []))}"
            )
        return False


class TeamCommand:
    name = "team"
    aliases: tuple[str, ...] = ()
    help_text = "/team <task>"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        task = " ".join(tokens[1:]).strip()
        if not task:
            ctx.console.print("[red]Usage:[/red] /team <task>")
            return False
        if "run_agent_team" not in ctx.tools.tools:
            ctx.console.print(
                "[yellow]/team requires sub-agent tools.[/yellow] "
                "Restart with [cyan]sb chat --subagents[/cyan]."
            )
            return False
        result = ctx.tools.run("run_agent_team", {"task": task})
        if "error" in result:
            ctx.console.print(f"[red]{result['error']}[/red]")
            return False
        status = result.get("status", "unknown")
        ctx.console.print(f"[green]Team status:[/green] {status}")
        for role, details in result.get("team", {}).items():
            role_status = details.get("status", "unknown")
            error = details.get("error")
            if error:
                ctx.console.print(f"[yellow]{role}[/yellow]: {role_status} - {error}")
        merged = result.get("merged_summary")
        if merged:
            ctx.console.print(merged)
        return False


def load_sbignore(root: "Path | None" = None) -> list[str]:
    """Read .sbignore patterns from cwd (or root).

    Returns a list of fnmatch patterns.  Empty list if no file found.
    """
    import fnmatch as _fnmatch  # noqa: F401 — used by callers
    from pathlib import Path as _Path

    base = _Path(root) if root else _Path.cwd()
    candidate = base / ".sbignore"
    if not candidate.exists():
        candidate = base / ".sb" / "ignore"
    if not candidate.exists():
        return []
    try:
        lines = candidate.read_text(encoding="utf-8").splitlines()
        return [line.strip() for line in lines if line.strip() and not line.startswith("#")]
    except OSError:
        return []


def is_sbignored(path: "Path", patterns: list[str]) -> bool:
    """Return True if *path* matches any .sbignore pattern."""
    import fnmatch
    from pathlib import Path as _Path

    p = _Path(path)
    name = p.name
    for pat in patterns:
        if fnmatch.fnmatch(name, pat):
            return True
        if fnmatch.fnmatch(str(p), pat):
            return True
    return False


class IngestCommand:
    name = "ingest"
    aliases: tuple[str, ...] = ()
    help_text = "/ingest <path>"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        parts = tokens
        if len(parts) < 2:
            ctx.console.print("[red]Usage:[/red] /ingest <path>")
            return False
        ingest_path = " ".join(parts[1:])
        if state.permission_mode == PermissionMode.PLAN:
            ctx.console.print("[yellow]Plan mode blocks write actions like /ingest.[/yellow]")
            return False

        # Respect .sbignore exclusions
        from pathlib import Path as _Path

        target = _Path(ingest_path).expanduser()
        ignore_patterns = load_sbignore()
        if ignore_patterns and is_sbignored(target, ignore_patterns):
            ctx.console.print(
                f"[yellow]Skipped:[/yellow] {ingest_path} (matched .sbignore pattern)"
            )
            return False

        confirm_write = state.permission_mode in {PermissionMode.AUTO_EDIT, PermissionMode.BYPASS}
        if state.permission_mode == PermissionMode.ASK:
            confirm_write = prompt_confirm(
                console=ctx.console,
                prompt="Allow write tool ingest_path for this command?",
                default=False,
                history_name="chat_confirm",
            )
            if not confirm_write:
                ctx.console.print("[dim]Ingest cancelled.[/dim]")
                return False

        result = ctx.tools.run("ingest_path", {"path": ingest_path}, confirm_write=confirm_write)
        ctx.print_json(result)
        return False


class ToolsCommand:
    name = "tools"
    aliases: tuple[str, ...] = ()
    help_text = "/tools"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        rows = ctx.tools.describe_tools(state.web_mode)
        table = Table(title="Available Tools")
        table.add_column("Tool", style="cyan")
        table.add_column("Kind", style="magenta")
        table.add_column("Capability", style="blue")
        table.add_column("Status", style="green")
        table.add_column("Note", style="white")
        for row in rows:
            capability = row.get("capability") or {}
            table.add_row(
                row["name"],
                row["kind"],
                str(capability.get("capability_class") or ""),
                row["status"],
                row["note"],
            )
        ctx.console.print(table)
        return False


class StatusCommand:
    name = "status"
    aliases: tuple[str, ...] = ()
    help_text = "/status"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        from brain.context.compaction import estimate_messages_tokens, get_effective_budget

        history_count = len(state.history or [])
        token_est = estimate_messages_tokens(state.history or [])
        max_tokens = get_effective_budget(
            str(getattr(state, "model", "") or "") or None,
            ctx.settings.models.context_windows,
        )
        pct_used = int(100 * token_est / max_tokens) if max_tokens > 0 else 0
        compact_info = "enabled" if ctx.auto_compact else "disabled"
        think_level = ctx.harness._thinking.config.level.value
        approval_mode = approval_mode_for_permission(state.permission_mode)
        provider_row = provider_capability(state.provider_name)
        ctx.console.print(
            f"[bold]Session:[/bold] {state.session_id}\n"
            f"[bold]Provider:[/bold] {state.provider_name} ({state.model})\n"
            f"[bold]Capabilities:[/bold] {capability_summary(provider_row)}\n"
            f"[bold]Profile:[/bold] {state.agent_profile}\n"
            f"[bold]Chat mode:[/bold] {getattr(state, 'conversation_mode', 'ask')}\n"
            f"[bold]Web mode:[/bold] {state.web_mode}\n"
            f"[bold]Antahkarana runtime:[/bold] {'on' if state.antahkarana_enabled else 'off'}\n"
            f"[bold]Permission mode:[/bold] {state.permission_mode.value}\n"
            f"[bold]Approval mode:[/bold] {approval_mode.value}\n"
            f"[bold]Think level:[/bold] {think_level}\n"
            f"[bold]Top-k:[/bold] {state.top_k}\n"
            f"[bold]Tool sets:[/bold] {', '.join(state.enabled_tool_sets)}\n"
            f"[bold]Turn limits:[/bold] steps={ctx.harness.max_steps}, timeout={ctx.harness.timeout_s}s\n"  # noqa: E501
            f"[bold]Messages:[/bold] {history_count}\n"
            f"[bold]Token budget:[/bold] ~{token_est}/{max_tokens} ({pct_used}% used)\n"
            f"[bold]Auto-compact:[/bold] {compact_info}"
        )
        health_monitor = getattr(ctx, "health_monitor", None)
        if health_monitor is not None:
            try:
                snapshot = health_monitor.snapshot(state, getattr(ctx, "transport", None))
                ctx.console.print(
                    f"[bold]Health:[/bold] {snapshot.get('status')} "
                    f"| score={snapshot.get('score')}/100 "
                    f"| {snapshot.get('summary')}"
                )
            except Exception:
                pass
        if state.last_antahkarana:
            ctx.console.print(
                f"[bold]Last Antahkarana trace:[/bold] {state.last_antahkarana.get('trace_id', '-')}\n"  # noqa: E501
                f"[bold]Last audit confidence:[/bold] {state.last_antahkarana.get('confidence', 0.0):.2f}"  # noqa: E501
            )

        # Show last-turn metrics from TurnResult observability fields
        last_result = getattr(state, "last_turn_result", None)
        if last_result is not None:
            elapsed = getattr(last_result, "elapsed_ms", 0)
            n_turns = getattr(last_result, "num_turns", 0)
            treason = getattr(last_result, "terminal_reason", "end_turn")
            cache_r = getattr(last_result, "cache_read_tokens", 0)
            cache_c = getattr(last_result, "cache_creation_tokens", 0)
            cache_pct = (
                int(100 * cache_r / (cache_r + last_result.input_tokens))
                if (cache_r + last_result.input_tokens) > 0
                else 0
            )
            ctx.console.print(
                f"[bold]Last turn:[/bold] {elapsed}ms | {n_turns} LLM call(s) | {treason}\n"
                f"[bold]Cache hit:[/bold] {cache_pct}% ({cache_r:,} read / {cache_c:,} created)"
            )
        return False


class AntahkaranaCommand:
    name = "antahkarana"
    aliases: tuple[str, ...] = ("ak",)
    help_text = "/antahkarana [on|off|status|trace]"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {"on": None, "off": None, "status": None, "trace": None}

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        action = tokens[1].lower() if len(tokens) > 1 else "status"
        if action == "on":
            state.antahkarana_enabled = True
            if ctx.repl is not None:
                ctx.repl._ensure_antahkarana_loop()
            ctx.console.print("[green]Antahkarana mode enabled for this session.[/green]")
            return False
        if action == "off":
            state.antahkarana_enabled = False
            ctx.console.print("[dim]Antahkarana mode disabled for this session.[/dim]")
            return False
        if action in {"status", "trace"}:
            latest = state.last_antahkarana
            if action == "status":
                ctx.console.print(
                    f"[bold]Antahkarana runtime:[/bold] {'on' if state.antahkarana_enabled else 'off'}"
                )
                if latest:
                    ctx.console.print(
                        f"[bold]Trace:[/bold] {latest.get('trace_id', '-')}\n"
                        f"[bold]Confidence:[/bold] {latest.get('confidence', 0.0):.2f}\n"
                        f"[bold]Decision:[/bold] {latest.get('decision') or '-'}\n"
                        f"[bold]Next action:[/bold] {latest.get('best_next_action') or '-'}"
                    )
                else:
                    ctx.console.print(
                        "[dim]No Antahkarana runtime turn has run yet in this session.[/dim]"
                    )
                return False
            if not latest:
                ctx.console.print(
                    "[dim]No Antahkarana runtime trace yet. Ask a question first.[/dim]"
                )
                return False
            ctx.print_json(latest)
            return False

        ctx.console.print("[red]Usage:[/red] /antahkarana [on|off|status|trace]")
        return False


class InstructionsCommand:
    name = "instructions"
    aliases: tuple[str, ...] = ()
    help_text = "/instructions [--full]"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {"--full": None}

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        full = len(tokens) > 1 and tokens[1] == "--full"
        if len(tokens) > 2 or (len(tokens) == 2 and not full):
            ctx.console.print("[red]Usage:[/red] /instructions [--full]")
            return False

        sources = tuple(state.instruction_sources or ())
        if not sources:
            ctx.console.print("[dim]No AGENTS instruction layers loaded for this session.[/dim]")
            return False

        ctx.event_log.log_action(
            action_type="chat_instruction_layers_show",
            description=f"Displayed instruction layers for {state.session_id}",
            input_data={
                "session_id": state.session_id,
                "cwd": str(Path.cwd()),
                "full": full,
            },
            output_data={
                "layer_count": len(sources),
                "sources": list(sources),
            },
            status="completed",
        )

        table = Table(title=f"Instruction Layers ({len(sources)})")
        table.add_column("#", style="yellow", justify="right")
        table.add_column("Path", style="cyan")
        for idx, source in enumerate(sources, start=1):
            table.add_row(str(idx), source)
        ctx.console.print(table)

        if full:
            for source in sources:
                path = Path(source)
                try:
                    content = path.read_text(encoding="utf-8").strip()
                except OSError as exc:
                    ctx.console.print(f"[yellow]Could not read {source}: {exc}[/yellow]")
                    continue
                if not content:
                    ctx.console.print(f"[dim]{source} is empty.[/dim]")
                    continue
                ctx.console.print(f"[bold]{source}[/bold]")
                ctx.console.print(content, markup=False)

        return False


class SourcesCommand:
    name = "sources"
    aliases: tuple[str, ...] = ()
    help_text = "/sources"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        local = state.last_local_citations or []
        web = state.last_web_citations or []
        if not local and not web:
            ctx.console.print("[dim]No citations yet. Ask a question first.[/dim]")
            return False
        if local:
            ctx.console.print("[bold]Local citations:[/bold]")
            for anchor in local:
                ctx.console.print(f"- {anchor}")
        if web:
            ctx.console.print("[bold]Web citations:[/bold]")
            for src in web:
                title = src.get("title", "source")
                url = src.get("url", "")
                ctx.console.print(f"- {title}: {url}")
        return False


class DiffCommand:
    name = "diff"
    aliases: tuple[str, ...] = ()
    help_text = "/diff"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        import brain.chat.repl as _repl_mod

        subprocess = _repl_mod.subprocess

        try:
            result = subprocess.run(
                ["git", "-C", str(Path.cwd()), "diff"],
                capture_output=True,
                text=True,
                timeout=15,
            )
        except subprocess.TimeoutExpired:
            ctx.console.print("[red]git diff timed out.[/red]")
            return False
        if result.returncode != 0:
            err = (result.stderr or "git diff failed").strip()
            ctx.console.print(f"[red]{rich_escape(err)}[/red]")
            return False
        output = result.stdout.rstrip()
        if not output:
            ctx.console.print("[dim]No local changes.[/dim]")
            return False
        ctx.console.print(output, markup=False)
        return False


class ReviewCommand:
    name = "review"
    aliases: tuple[str, ...] = ()
    help_text = "/review [--json] [--timeout-s N]"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {"--json": None, "--timeout-s": None}

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        json_out = False
        timeout_s = 240
        args = tokens[1:]
        idx = 0
        while idx < len(args):
            token = args[idx]
            if token == "--json":
                json_out = True
                idx += 1
                continue
            if token == "--timeout-s":
                if idx + 1 >= len(args):
                    ctx.console.print("[red]Usage:[/red] /review [--json] [--timeout-s N]")
                    return False
                try:
                    timeout_s = int(args[idx + 1])
                except ValueError:
                    ctx.console.print("[red]--timeout-s must be an integer.[/red]")
                    return False
                if timeout_s < 1:
                    ctx.console.print("[red]--timeout-s must be >= 1.[/red]")
                    return False
                idx += 2
                continue
            ctx.console.print("[red]Usage:[/red] /review [--json] [--timeout-s N]")
            return False

        report = run_review(cwd=Path.cwd(), timeout_s=timeout_s)
        ctx.event_log.log_action(
            action_type="chat_review",
            description=f"Chat review workflow ({state.session_id})",
            input_data={
                "session_id": state.session_id,
                "cwd": str(Path.cwd()),
                "timeout_s": timeout_s,
            },
            output_data={
                "ok": report.ok,
                "step_count": len(report.steps),
                "finding_count": len(report.findings),
                "findings": [
                    {
                        "priority": finding.priority,
                        "step_id": finding.step_id,
                        "title": finding.title,
                    }
                    for finding in report.findings
                ],
            },
            status="completed" if report.ok else "failed",
        )
        if json_out:
            ctx.print_json(report.to_dict())
            return False
        ctx.console.print(format_review_report(report), markup=False)
        if report.ok:
            ctx.console.print("[green]Review passed.[/green]")
        else:
            ctx.console.print("[yellow]Review reported risks.[/yellow]")
        return False


class CompactCommand:
    name = "compact"
    aliases: tuple[str, ...] = ()
    help_text = "/compact"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        from brain.context.compaction import estimate_messages_tokens

        history_for_compact = (
            state.history[:-1]
            if state.history and len(state.history) > 1
            else (state.history or [])
        )
        if not history_for_compact:
            ctx.console.print("[dim]Nothing to compact — history is empty.[/dim]")
            return False
        before_tokens = estimate_messages_tokens(history_for_compact)
        result = ctx.compactor.compact(history_for_compact)
        if result.was_compacted:
            if state.history and len(state.history) > 1:
                state.history = result.messages + [state.history[-1]]
            else:
                state.history = result.messages
            ctx.console.print(
                f"[green]Compacted:[/green] {result.original_count} -> {result.compacted_count} messages, "  # noqa: E501
                f"~{result.tokens_saved} tokens saved "
                f"(~{before_tokens} -> ~{estimate_messages_tokens(state.history)})"
            )
        else:
            ctx.console.print(
                f"[dim]No compaction needed (~{before_tokens} tokens, within budget).[/dim]"
            )
        return False


class ContextCommand:
    name = "context"
    aliases: tuple[str, ...] = ()
    help_text = "/context"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {"--full": None}

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        from rich.panel import Panel

        from brain.context.compaction import (
            estimate_message_tokens,
            estimate_messages_tokens,
            get_effective_budget,
        )

        full_mode = len(tokens) > 1 and tokens[1] == "--full"
        history = state.history or []
        token_est = estimate_messages_tokens(history)
        max_tokens = get_effective_budget(
            str(getattr(state, "model", "") or "") or None,
            ctx.settings.models.context_windows,
        )

        ctx.console.print(
            f"[bold]Context dump[/bold]  messages={len(history)}  tokens≈{token_est}/{max_tokens}"
        )

        sys_prompt = getattr(ctx.harness, "_system_prompt", None)
        if sys_prompt:
            preview = (
                sys_prompt
                if full_mode
                else (sys_prompt[:300] + "…" if len(sys_prompt) > 300 else sys_prompt)
            )
            ctx.console.print(Panel(preview, title="system prompt", border_style="dim"))

        if not history:
            ctx.console.print("[dim]History is empty.[/dim]")
        else:
            table = Table(title="Conversation History")
            table.add_column("#", style="dim", width=4)
            table.add_column("Role", style="cyan", width=10)
            table.add_column("Tokens", style="magenta", justify="right", width=7)
            table.add_column("Content", style="white", overflow="fold")
            for i, msg in enumerate(history):
                role = msg.get("role", "?")
                content = msg.get("content", "")
                if not isinstance(content, str):
                    content = json.dumps(content)
                msg_tokens = estimate_message_tokens(msg)
                preview = (
                    content
                    if full_mode
                    else (content[:200] + "…" if len(content) > 200 else content)
                )
                preview = preview.replace("\n", " ↵ ")
                table.add_row(str(i), role, str(msg_tokens), rich_escape(preview))
            ctx.console.print(table)

        if state.last_context_pack:
            pack_keys = list(state.last_context_pack.keys())
            ctx.console.print(f"[bold]Last context pack keys:[/bold] {', '.join(pack_keys)}")
            if full_mode:
                ctx.print_json(state.last_context_pack)
        return False


class SessionCommand:
    name = "session"
    aliases: tuple[str, ...] = ()
    help_text = "/session [list [N]|latest|#N|<id>|branch [title]|share [--md]]"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {"list": None, "latest": None, "#1": None, "branch": None, "share": {"--md": None}}

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        if len(tokens) >= 2 and tokens[1].lower() == "branch":
            return self._branch(tokens[2:], state, ctx)
        if len(tokens) >= 2 and tokens[1].lower() == "share":
            return self._share(tokens[2:], state, ctx)
        if len(tokens) == 1 or tokens[1].lower() == "list":
            limit = 8
            if len(tokens) >= 3:
                try:
                    limit = max(1, min(50, int(tokens[2])))
                except ValueError:
                    ctx.console.print("[red]Usage:[/red] /session [list [N]|latest|#N|<id>]")
                    return False
            overviews = ctx.session_store.list_session_overviews(limit=limit, max_chars=100)
            if not overviews:
                ctx.console.print("[dim]No sessions found.[/dim]")
                return False
            table = Table(title=f"Recent Sessions (top {len(overviews)})")
            table.add_column("#", style="yellow", justify="right")
            table.add_column("Session", style="cyan")
            table.add_column("Title", style="white")
            table.add_column("Messages", style="yellow")
            table.add_column("Updated", style="dim")
            table.add_column("Latest", style="white")
            for idx, overview in enumerate(overviews, start=1):
                meta = overview.metadata
                marker = " *" if meta.session_id == state.session_id else ""
                title = meta.title or "-"
                updated = meta.updated_at or meta.created_at
                latest = overview.last_message_preview
                if overview.last_role:
                    latest = f"{overview.last_role}: {latest}" if latest else overview.last_role
                table.add_row(
                    str(idx),
                    f"{meta.session_id}{marker}",
                    title,
                    str(meta.message_count),
                    updated,
                    latest,
                )
            ctx.console.print(table)
            ctx.console.print(
                "[dim]Use /session <id> or /session #<n> to switch. "
                "Current session is marked with *. Use /rename <title> to label this thread.[/dim]"
            )
            return False

        target = tokens[1].strip()
        if not target:
            ctx.console.print("[red]Usage:[/red] /session [list [N]|latest|#N|<id>]")
            return False
        if target.lower() == "latest":
            recent = ctx.session_store.list_sessions(limit=10)
            candidates = [item for item in recent if item.session_id != state.session_id]
            if not candidates:
                ctx.console.print("[dim]No alternate recent session available.[/dim]")
                return False
            target = candidates[0].session_id
        elif not ctx.session_store.exists(target):
            rank_token = target[1:] if target.startswith("#") else target
            if rank_token.isdigit():
                rank = int(rank_token)
                overviews = ctx.session_store.list_session_overviews(limit=50, max_chars=100)
                if rank < 1 or rank > len(overviews):
                    ctx.console.print(
                        f"[red]Session index out of range:[/red] {rank} "
                        f"(available: 1..{len(overviews)})"
                    )
                    return False
                target = overviews[rank - 1].metadata.session_id

        if target == state.session_id:
            ctx.console.print(f"[dim]Already on session {target}.[/dim]")
            return False
        if not ctx.session_store.exists(target):
            ctx.console.print(f"[red]Session not found:[/red] {target}")
            return False

        previous = state.session_id
        loaded = ctx.session_store.load(target)
        state.session_id = target
        state.history = loaded.to_history()
        if loaded.metadata.web_mode in {"on", "off", "auto"}:
            state.web_mode = loaded.metadata.web_mode
        state.last_context_pack = None
        state.last_local_citations = None
        state.last_web_citations = None

        ctx.event_log.log_action(
            action_type="chat_session_switch",
            description=f"Switched chat session from {previous} to {target}",
            input_data={"from_session": previous, "to_session": target},
            output_data={
                "message_count": len(state.history or []),
                "web_mode": state.web_mode,
            },
            status="completed",
        )
        ctx.console.print(
            f"[green]Switched to session:[/green] {target} "
            f"([dim]{len(state.history or [])} prior messages, web={state.web_mode}[/dim])"
        )
        return False

    def _branch(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        """Fork the current session from its last checkpoint into a new session."""
        title = " ".join(args).strip() or None
        try:
            result = ctx.session_store.branch_from_resume_point(
                state.session_id,
                title=title,
            )
        except Exception as exc:
            ctx.console.print(f"[red]Branch failed:[/red] {exc}")
            return False

        branch_id = result["session_id"]
        summary = result.get("summary_text", "")
        ctx.console.print(
            f"[green]Branch created:[/green] {branch_id}\n"
            f"[dim]Forked from {state.session_id}. Summary: {summary[:120]}[/dim]\n"
            f"[dim]Switch with: /session {branch_id}[/dim]"
        )
        return False

    def _share(self, args: list[str], state: Any, ctx: CommandContext) -> bool:
        """Export the current session as shareable markdown."""
        import datetime as _dt

        md_mode = "--md" in args
        history = state.history or []
        if not history:
            ctx.console.print("[yellow]Nothing to share — session history is empty.[/yellow]")
            return False

        lines = [
            f"# Chat Session: {state.session_id}",
            f"**Provider:** {state.provider_name}  **Model:** {state.model}",
            f"**Exported:** {_dt.datetime.now().strftime('%Y-%m-%d %H:%M')}",
            "",
        ]
        for msg in history:
            role = msg.get("role", "?")
            content = msg.get("content", "")
            if isinstance(content, list):
                text_parts = [
                    b.get("text", "")
                    for b in content
                    if isinstance(b, dict) and b.get("type") == "text"
                ]
                content = "\n".join(text_parts)
            role_label = "**You**" if role == "user" else "**Assistant**"
            lines.append(f"{role_label}\n\n{content}\n\n---\n")

        md = "\n".join(lines)

        if md_mode:
            ctx.console.print(md, markup=False)
        else:
            # Save to vault inbox
            from brain.chat.repl import ChatRepl

            path = ChatRepl._save_transcript_static(state, ctx.settings)
            ctx.console.print(f"[green]Session exported:[/green] {path}")
            ctx.console.print("[dim]Use /session share --md to print to stdout instead.[/dim]")

        return False


class HistoryCommand:
    name = "history"
    aliases: tuple[str, ...] = ()
    help_text = "/history [N]"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        limit = 10
        if len(tokens) > 1:
            try:
                limit = int(tokens[1])
            except ValueError:
                ctx.console.print("[red]Usage:[/red] /history [N]")
                return False
        sessions = ctx.event_log.list_chat_sessions(limit=limit)
        if not sessions:
            ctx.console.print("[dim]No previous sessions found.[/dim]")
            return False
        table = Table(title=f"Recent Sessions (last {limit})")
        table.add_column("Session ID", style="cyan")
        table.add_column("Provider", style="magenta")
        table.add_column("Model", style="white")
        table.add_column("Messages", style="green")
        table.add_column("Updated", style="dim")
        for s in sessions:
            table.add_row(
                s.get("session_id", ""),
                s.get("provider", ""),
                s.get("model", ""),
                str(s.get("message_count", 0)),
                str(s.get("updated_at", s.get("created_at", ""))),
            )
        ctx.console.print(table)
        return False


class SaveCommand:
    name = "save"
    aliases: tuple[str, ...] = ()
    help_text = "/save"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        # Delegate to the repl's save method
        from brain.chat.repl import ChatRepl

        path = ChatRepl._save_transcript_static(state, ctx.settings)
        ctx.console.print(f"[green]Transcript saved:[/green] {path}")
        return False


class CopyCommand:
    """/copy — copy the last assistant response to the system clipboard."""

    name = "copy"
    aliases: tuple[str, ...] = ("cp",)
    help_text = "/copy"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        last = getattr(state, "last_turn_result", None)
        text: str | None = None

        if last is not None:
            text = getattr(last, "text", None) or getattr(last, "content", None)

        if not text:
            # Fallback: last assistant message from history
            history = state.history or []
            for msg in reversed(history):
                if msg.get("role") == "assistant":
                    content = msg.get("content", "")
                    if isinstance(content, str):
                        text = content
                    elif isinstance(content, list):
                        parts = [
                            b.get("text", "")
                            for b in content
                            if isinstance(b, dict) and b.get("type") == "text"
                        ]
                        text = "\n".join(parts)
                    break

        if not text:
            ctx.console.print("[yellow]No assistant response to copy.[/yellow]")
            return False

        import subprocess as _sp

        written = False
        for cmd in [
            ["pbcopy"],
            ["xclip", "-selection", "clipboard"],
            ["xsel", "--clipboard", "--input"],
        ]:
            try:
                proc = _sp.run(cmd, input=text.encode("utf-8"), timeout=5)
                if proc.returncode == 0:
                    written = True
                    break
            except (FileNotFoundError, _sp.TimeoutExpired):
                continue

        if written:
            preview = text[:60].replace("\n", " ")
            ctx.console.print(f"[green]Copied to clipboard[/green] ({len(text)} chars): {preview}…")
        else:
            ctx.console.print("[yellow]Clipboard tool not found (pbcopy/xclip/xsel).[/yellow]")
            ctx.console.print(text)
        return False


class UndoCommand:
    name = "undo"
    aliases: tuple[str, ...] = ()
    help_text = "/undo"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        checkpoints = getattr(state, "_checkpoints", None)
        if checkpoints is None:
            ctx.console.print("[dim]No checkpoint store. File checkpoints are not active.[/dim]")
            return False
        batch = checkpoints.undo()
        if batch is None:
            ctx.console.print("[dim]Nothing to undo.[/dim]")
            return False
        files = ", ".join(str(cp.path) for cp in batch.files)
        ctx.console.print(f"[green]Undone:[/green] {batch.description or 'last write'} ({files})")
        return False


class CostCommand:
    name = "cost"
    aliases: tuple[str, ...] = ()
    help_text = "/cost"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        cost_tracker = getattr(state, "cost_tracker", None)
        if cost_tracker is None:
            ctx.console.print("[dim]Cost tracking is not active for this session.[/dim]")
            return False
        ctx.console.print(cost_tracker.format_summary())

        # Richer breakdown using last-turn TurnResult data
        last = getattr(state, "last_turn_result", None)
        if last is not None:
            in_tok = getattr(last, "input_tokens", 0)
            out_tok = getattr(last, "output_tokens", 0)
            cr = getattr(last, "cache_read_tokens", 0)
            cc = getattr(last, "cache_creation_tokens", 0)
            elapsed = getattr(last, "elapsed_ms", 0)
            n_calls = getattr(last, "num_turns", 0)
            iters = getattr(last, "iterations", [])
            total_in = in_tok + cr
            cache_pct = int(100 * cr / total_in) if total_in > 0 else 0
            ctx.console.print(
                f"\n[bold]Last turn breakdown:[/bold]\n"
                f"  Input:            {in_tok:>8,} tokens\n"
                f"  Output:           {out_tok:>8,} tokens\n"
                f"  Cache read:       {cr:>8,} tokens ({cache_pct}%)\n"
                f"  Cache creation:   {cc:>8,} tokens\n"
                f"  LLM calls:        {n_calls:>8}\n"
                f"  Elapsed:          {elapsed:>7,} ms"
            )
            if len(iters) > 1:
                ctx.console.print("  Per-call breakdown:")
                for i, it in enumerate(iters, 1):
                    ctx.console.print(
                        f"    [{i}] in={it.get('input_tokens', 0):,} "
                        f"out={it.get('output_tokens', 0):,} "
                        f"cache_r={it.get('cache_read_input_tokens', 0):,}"
                    )
        return False


class ExitCommand:
    name = "exit"
    aliases: tuple[str, ...] = ()
    help_text = "/exit"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        return True


class PermissionsCommand:
    name = "permissions"
    aliases: tuple[str, ...] = ()
    help_text = "/permissions"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        approval_mode = approval_mode_for_permission(state.permission_mode)
        ctx.console.print(
            f"[bold]Permission mode:[/bold] {state.permission_mode.value}\n"
            f"[bold]Approval mode:[/bold] {approval_mode.value}\n"
            "Write tool behavior:\n"
            "- ask: prompt before write tools\n"
            "- plan: block write tools\n"
            "- auto_edit: allow local write tools\n"
            "- bypass: allow all registered tools"
        )
        return False


class NameCommand:
    name = "rename"
    aliases: tuple[str, ...] = ("name", "title")
    help_text = "/rename <title>"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        if len(tokens) < 2:
            ctx.console.print("[yellow]Usage:[/yellow] /rename <title>")
            return False
        title = " ".join(tokens[1:])
        try:
            ctx.session_store.upsert_metadata(
                session_id=state.session_id,
                provider=state.provider_name,
                model=state.model,
                web_mode=state.web_mode,
                title=title,
            )
            ctx.console.print(f"[green]Thread renamed:[/green] {title}")
        except Exception as exc:
            ctx.console.print(f"[red]Failed to rename thread:[/red] {exc}")
        return False


class PasteCommand:
    """Show or recall stored paste blocks."""

    name = "paste"
    aliases: tuple[str, ...] = ("pastes",)
    help_text = "/paste [N] — list pastes or show paste #N"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        repl = ctx.repl
        if repl is None:
            ctx.console.print("[red]Paste tracking unavailable.[/red]")
            return False

        tracker = repl._paste_tracker

        if len(tokens) < 2:
            # List all pastes
            if not tracker.pastes:
                ctx.console.print("[dim]No pastes stored in this session.[/dim]")
                return False
            for block in tracker.pastes:
                ctx.console.print(
                    f"  [cyan]#{block.number}[/cyan]  {block.line_count} lines  [dim]{rich_escape(block.preview)}[/dim]"  # noqa: E501
                )
            return False

        # Show specific paste
        try:
            num = int(tokens[1])
        except ValueError:
            ctx.console.print("[yellow]Usage:[/yellow] /paste [N]")
            return False

        block = tracker.get(num)
        if block is None:
            ctx.console.print(f"[yellow]No paste #{num}.[/yellow]")
            return False

        ctx.console.print(f"[cyan]Paste #{block.number}[/cyan] ({block.line_count} lines):")
        ctx.console.print(rich_escape(block.text))
        return False
