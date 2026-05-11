"""The /agent slash command — build, list, info, run.

Subcommands:
  /agent build          — launch AgentBuilderWizard
  /agent list           — list registered agents with optional capability filters
  /agent info <name>    — show full manifest
  /agent run <name>     — dispatch agent via A2A
  /agent prompts <name> — show prompt pack contents
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from rich.json import JSON
from rich.table import Table

from brain.a2a import A2APart, A2AProtocolMessage, A2ASendMessageRequest

from .base import CommandContext, confirm_mutating_command

# ---------------------------------------------------------------------------
# Natural-language intent detection (used by REPL)
# ---------------------------------------------------------------------------

_BUILD_PATTERNS = (
    "build an agent",
    "create an agent",
    "make an agent",
    "new agent",
    "agent for ",
    "build me an agent",
    "create me an agent",
)


def is_agent_build_intent(text: str) -> bool:
    """Return True if *text* looks like a natural-language agent-build request."""
    lower = text.lower()
    return any(p in lower for p in _BUILD_PATTERNS)


# ---------------------------------------------------------------------------
# Command
# ---------------------------------------------------------------------------


class AgentCommand:
    """Slash command for AgentBuilder operations.

    Accessible as:
      /agent-builder <build|list|info|run|prompts>
      /agent build|list|info|run|prompts  (delegated from AgentProfileCommand)
    """

    name = "agent-builder"
    aliases: tuple[str, ...] = ()
    help_text = (
        "/agent build|list|info|run|prompts ...\n"
        "  build [--auto -d <desc> [--name <name>] [--demo] [--dry-run] [--force]]\n"
        "                    — wizard (default) or LLM auto-mode (--auto)\n"
        "  list [--tag TAG] [--intent INTENT] [--domain DOMAIN] [--pattern PATTERN] "
        "[--modality MODALITY] [--safety-profile PROFILE]\n"
        "  info <name>       — show manifest\n"
        "  run <name> [--message <text>] [--payload-json <json>] [--context-id <id>] "
        "[--task-id <task_id>] [--reference-task-id <task_id>] [--history-length <n>] [--wait]\n"
        "  prompts <name>    — show prompt pack\n"
    )

    def __init__(self, ctx: CommandContext) -> None:
        self._ctx = ctx

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "build": {
                "--auto": None,
                "--description": None,
                "-d": None,
                "--name": None,
                "-n": None,
                "--demo": None,
                "--dry-run": None,
                "--force": None,
            },
            "list": {
                "--tag": None,
                "--intent": None,
                "--domain": None,
                "--pattern": None,
                "--modality": None,
                "--safety-profile": None,
                "--all": None,
            },
            "info": None,
            "run": {
                "--message": None,
                "--payload-json": None,
                "--context-id": None,
                "--task-id": None,
                "--reference-task-id": None,
                "--history-length": None,
                "--wait": None,
            },
            "prompts": None,
        }

    def handle(
        self,
        tokens: list[str],
        state: Any,
        ctx: CommandContext,
    ) -> bool:
        if len(tokens) < 2:
            ctx.console.print(self.help_text)
            return False

        sub = tokens[1].lower()
        dispatch = {
            "build": self._build,
            "list": self._list,
            "info": self._info,
            "run": self._run,
            "prompts": self._prompts,
        }
        handler = dispatch.get(sub)
        if handler is None:
            ctx.console.print(f"[red]Unknown /agent subcommand:[/red] {sub}\n{self.help_text}")
            return False

        handler(tokens[2:], state, ctx)
        return False

    # ------------------------------------------------------------------
    # /agent build
    # ------------------------------------------------------------------

    def _build(self, args: list[str], state: Any, ctx: CommandContext) -> None:
        auto = "--auto" in args
        force = "--force" in args
        dry_run = "--dry-run" in args
        demo = "--demo" in args

        # Parse --description / -d
        description: str | None = None
        for flag in ("--description", "-d"):
            if flag in args:
                idx = args.index(flag)
                if idx + 1 < len(args):
                    description = args[idx + 1]
                    break

        # Parse --name / -n
        name_hint: str | None = None
        for flag in ("--name", "-n"):
            if flag in args:
                idx = args.index(flag)
                if idx + 1 < len(args):
                    name_hint = args[idx + 1]
                    break

        if not auto:
            # Default: interactive wizard (unchanged behaviour)
            if not confirm_mutating_command(
                state, ctx, command_name="/agent build", force_yes=False
            ):
                return
            from brain.agent_builder.agent import AgentBuilderAgent
            from brain.config import get_settings

            settings = get_settings()
            agent = AgentBuilderAgent.from_settings(
                settings,
                ctx.console,
                event_log=ctx.event_log,
            )
            agent.build(force=force)
            return

        # --auto path
        if not description:
            ctx.console.print(
                "[red]--description / -d is required with --auto.[/red]\n"
                'Example: /agent build --auto -d "A recipe recommender agent"'
            )
            return

        from brain.agent_builder.auto_builder import AutoAgentBuilder, AutoBuildError
        from brain.config import get_settings

        settings = get_settings()

        ctx.console.print("[dim]Auto-building agent from description…[/dim]")
        try:
            auto_builder = AutoAgentBuilder()
            auto_result = auto_builder.expand(description, name=name_hint)
        except AutoBuildError as exc:
            ctx.console.print(f"[red]AutoBuild failed:[/red] {exc}")
            ctx.console.print(f"[dim]LLM output (first 2000 chars):[/dim]\n{exc.raw_output[:2000]}")
            return

        manifest = auto_result.manifest

        if dry_run:
            ctx.console.print(f"[bold cyan]Auto-build plan:[/bold cyan] {manifest.name}")
            ctx.console.print(f"[dim]Description:[/dim] {manifest.description}")
            ctx.console.print(f"[dim]Intents:[/dim]     {', '.join(manifest.capabilities.intents)}")
            ctx.console.print(f"[dim]Tags:[/dim]        {', '.join(manifest.capabilities.tags)}")
            ctx.console.print("[dim](dry-run: no files written)[/dim]")
            return

        if not confirm_mutating_command(
            state, ctx, command_name="/agent build --auto", force_yes=False
        ):
            return

        from brain.agent_builder.agent import AgentBuilderAgent

        agent_builder = AgentBuilderAgent.from_settings(
            settings,
            ctx.console,
            event_log=ctx.event_log,
        )
        built_manifest = agent_builder.build_from_auto(auto_result, force=force)

        if demo:
            from brain.agent_builder.demo_runner import AgentDemoRunner

            runner = AgentDemoRunner(
                db_path=settings.paths.db_path,
                event_log=ctx.event_log,
            )
            demo_result = runner.run_demo(
                built_manifest, prompt_contents=auto_result.prompt_contents
            )
            ctx.console.print(f"\n[bold cyan]Demo:[/bold cyan] {demo_result.agent_name}")
            if demo_result.message_id:
                ctx.console.print(f"[dim]Message ID:[/dim] {demo_result.message_id}")
            if demo_result.error:
                ctx.console.print(f"[yellow]Demo error:[/yellow] {demo_result.error}")
            if demo_result.demo_response:
                ctx.console.print(
                    f"\n[bold]Simulated response:[/bold]\n{demo_result.demo_response}"
                )

    # ------------------------------------------------------------------
    # /agent list
    # ------------------------------------------------------------------

    def _list(self, args: list[str], state: Any, ctx: CommandContext) -> None:
        from brain.agent_builder.registry import AgentRegistry
        from brain.config import get_settings

        settings = get_settings()
        registry = AgentRegistry.from_settings(settings)

        tag_filter: list[str] = []
        intent_filter: list[str] = []
        domain_filter: list[str] = []
        pattern_filter: list[str] = []
        modality_filter: list[str] = []
        safety_profile_filter: list[str] = []
        show_all = "--all" in args

        i = 0
        while i < len(args):
            if args[i] == "--tag" and i + 1 < len(args):
                tag_filter.append(args[i + 1])
                i += 2
                continue
            if args[i] == "--intent" and i + 1 < len(args):
                intent_filter.append(args[i + 1])
                i += 2
                continue
            if args[i] == "--domain" and i + 1 < len(args):
                domain_filter.append(args[i + 1])
                i += 2
                continue
            if args[i] == "--pattern" and i + 1 < len(args):
                pattern_filter.append(args[i + 1])
                i += 2
                continue
            if args[i] == "--modality" and i + 1 < len(args):
                modality_filter.append(args[i + 1])
                i += 2
                continue
            if args[i] == "--safety-profile" and i + 1 < len(args):
                safety_profile_filter.append(args[i + 1])
                i += 2
                continue
            i += 1

        status = None if show_all else "active"
        agents = registry.list_agents(
            tags=tag_filter or None,
            intents=intent_filter or None,
            domains=domain_filter or None,
            patterns=pattern_filter or None,
            modalities=modality_filter or None,
            safety_profiles=safety_profile_filter or None,
            status=status,
        )

        if not agents:
            ctx.console.print("[dim]No agents registered. Use /agent build to create one.[/dim]")
            return

        table = Table(title=f"Registered Agents ({len(agents)})", show_lines=True)
        table.add_column("Name", style="cyan", no_wrap=True)
        table.add_column("Slug", style="dim")
        table.add_column("Version", style="white")
        table.add_column("Intents", style="yellow")
        table.add_column("Tags", style="magenta")
        table.add_column("MCP", style="green")
        table.add_column("Description", style="white")

        for m in agents:
            table.add_row(
                m.name,
                m.slug,
                m.version,
                ", ".join(m.capabilities.intents[:4])
                + (" …" if len(m.capabilities.intents) > 4 else ""),
                ", ".join(m.capabilities.tags[:3]) + (" …" if len(m.capabilities.tags) > 3 else ""),
                ", ".join(s.server_name for s in m.tools.mcp_servers) or "—",
                m.description[:60] + ("…" if len(m.description) > 60 else ""),
            )

        ctx.console.print(table)

    # ------------------------------------------------------------------
    # /agent info <name>
    # ------------------------------------------------------------------

    def _info(self, args: list[str], state: Any, ctx: CommandContext) -> None:
        if not args:
            ctx.console.print("[red]Usage:[/red] /agent info <name-or-id>")
            return

        from brain.agent_builder.registry import AgentRegistry
        from brain.config import get_settings

        settings = get_settings()
        registry = AgentRegistry.from_settings(settings)
        name = args[0]
        manifest = registry.get_agent(name)
        if manifest is None:
            ctx.console.print(f"[red]Agent not found:[/red] {name}")
            return

        ctx.console.print(JSON(manifest.model_dump_json(indent=2)))

        # Also show prompt pack summary
        pack = registry.get_prompt_pack_for_agent(manifest.id)
        if pack:
            ctx.console.print(f"\n[dim]Prompt pack:[/dim] {pack.pack_id} (v{pack.version})")

    # ------------------------------------------------------------------
    # /agent run <name> [--payload-json <json>]
    # ------------------------------------------------------------------

    def _run(self, args: list[str], state: Any, ctx: CommandContext) -> None:
        if not args:
            ctx.console.print(
                "[red]Usage:[/red] /agent run <name-or-id> [--message <text>] "
                "[--payload-json <json>] [--context-id <id>] "
                "[--task-id <task_id>] [--reference-task-id <task_id>] [--history-length <n>] [--wait]"  # noqa: E501
            )
            return

        name = args[0]
        extra = args[1:]
        payload_json = "{}"
        wait_for_completion = "--wait" in extra
        message_text: str | None = None
        context_id: str | None = None
        task_id: str | None = None
        history_length: int | None = None
        reference_task_ids: list[str] = []
        i = 0
        while i < len(extra):
            if extra[i] == "--message" and i + 1 < len(extra):
                message_text = extra[i + 1]
                i += 2
            elif extra[i] == "--payload-json" and i + 1 < len(extra):
                payload_json = extra[i + 1]
                i += 2
            elif extra[i] == "--context-id" and i + 1 < len(extra):
                context_id = extra[i + 1]
                i += 2
            elif extra[i] == "--task-id" and i + 1 < len(extra):
                task_id = extra[i + 1]
                i += 2
            elif extra[i] == "--reference-task-id" and i + 1 < len(extra):
                reference_task_ids.append(extra[i + 1])
                i += 2
            elif extra[i] == "--history-length" and i + 1 < len(extra):
                try:
                    history_length = int(extra[i + 1])
                except ValueError:
                    ctx.console.print("[red]Invalid --history-length:[/red] must be an integer")
                    return
                i += 2
            elif extra[i] == "--wait":
                i += 1
            else:
                ctx.console.print(f"[red]Unknown flag for /agent run:[/red] {extra[i]}")
                return

        try:
            payload = json.loads(payload_json)
            if not isinstance(payload, dict):
                raise ValueError("payload must be a JSON object")
        except (json.JSONDecodeError, ValueError) as exc:
            ctx.console.print(f"[red]Invalid --payload-json:[/red] {exc}")
            return

        if not confirm_mutating_command(state, ctx, command_name="/agent run", force_yes=False):
            return

        from brain.agent_builder.runtime import AgentRuntime
        from brain.config import get_settings

        settings = get_settings()
        runtime = AgentRuntime.from_settings(
            settings,
            from_agent_id=state.session_id or "repl",
            event_log=ctx.event_log,
        )

        resolved_context_id = context_id or (None if task_id else state.session_id or None)
        parts: list[A2APart] = []
        if message_text and message_text.strip():
            parts.append(A2APart(text=message_text.strip(), mediaType="text/plain"))
        if payload:
            parts.append(A2APart(data=payload, mediaType="application/json"))
        if not parts:
            parts.append(A2APart(text=name, mediaType="text/plain"))

        request = A2ASendMessageRequest(
            message=A2AProtocolMessage(
                contextId=resolved_context_id,
                taskId=task_id,
                role="ROLE_USER",
                parts=parts,
                referenceTaskIds=reference_task_ids,
                metadata={
                    "source": "sb_chat_repl",
                    "chat_session_id": state.session_id,
                    "agent_target": name,
                },
            ),
            configuration={
                "historyLength": history_length,
                "blocking": wait_for_completion,
                "acceptedOutputModes": ["text/plain", "application/json"],
            },
            metadata={
                "source": "sb_chat_repl",
                "chat_session_id": state.session_id,
            },
        )
        result = runtime.send_message(name, request)
        if result.status == "error":
            ctx.console.print(f"[red]Error:[/red] {result.error}")
            return

        lines = [
            f"[green]Dispatched:[/green] {result.message_id}",
            f"[dim]Trace:[/dim]     {result.trace_id}",
            f"[dim]To:[/dim]        {result.to_agent_id}",
            f"[dim]Status:[/dim]    {result.status}",
        ]
        if result.task is not None:
            lines.extend(
                [
                    f"[dim]Task:[/dim]      {result.task.id}",
                    f"[dim]Context:[/dim]   {result.task.context_id or '(none)'}",
                ]
            )
        if result.execution is not None:
            lines.extend(
                [
                    f"[dim]Exec:[/dim]      {result.execution.status}",
                    f"[dim]Task:[/dim]      {result.execution.task_id}",
                ]
            )
            if result.execution.result:
                lines.append("")
                lines.append(json.dumps(result.execution.result, indent=2))
        elif result.task is not None:
            lines.append("")
            lines.append(
                "[dim]Use /a2a get-task <task_id> or /a2a subscribe <task_id> to follow progress.[/dim]"  # noqa: E501
            )
        ctx.console.print("\n".join(lines))

    # ------------------------------------------------------------------
    # /agent prompts <name>
    # ------------------------------------------------------------------

    def _prompts(self, args: list[str], state: Any, ctx: CommandContext) -> None:
        if not args:
            ctx.console.print("[red]Usage:[/red] /agent prompts <name-or-id>")
            return

        from rich.markdown import Markdown

        from brain.agent_builder.prompt_pack import load_prompt_pack
        from brain.agent_builder.registry import AgentRegistry
        from brain.config import get_settings

        settings = get_settings()
        registry = AgentRegistry.from_settings(settings)
        agents_dir = Path(settings.paths.state_dir) / "agents"

        name = args[0]
        manifest = registry.get_agent(name)
        if manifest is None:
            ctx.console.print(f"[red]Agent not found:[/red] {name}")
            return

        pack_manifest = registry.get_prompt_pack_for_agent(manifest.id)
        if pack_manifest is None:
            ctx.console.print(f"[yellow]No prompt pack found for agent {name}.[/yellow]")
            return

        pack = load_prompt_pack(pack_manifest, agents_dir)

        ctx.console.print(f"\n[bold cyan]Prompt Pack:[/bold cyan] {pack.pack_id} (v{pack.version})")
        for label, content in [
            ("system.md", pack.system),
            ("instructions.md", pack.instructions),
            ("examples.md", pack.examples),
            ("tool_guides.md", pack.tool_guides),
        ]:
            if content:
                ctx.console.print(f"\n[bold]── {label} ──[/bold]")
                ctx.console.print(Markdown(content))
