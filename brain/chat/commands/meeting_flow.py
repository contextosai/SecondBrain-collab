"""Guided meeting-to-decisions workflow slash command."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from rich.table import Table

from brain.a2a import A2ABus
from brain.decisions import DecisionCatalog, RuntimeDecisionStore
from brain.decisions.meeting import MeetingNotesExtractor
from brain.decisions.meeting_workflow import (
    MeetingWorkflowRequest,
    is_valid_meeting_date,
    run_meeting_workflow,
)
from brain.interactive_prompt import ValidationFn, prompt_confirm, prompt_text

from .base import CommandContext, confirm_mutating_command
from .parsing import FlagSpec, parse_flags


class MeetingFlowCommand:
    name = "meeting-flow"
    aliases: tuple[str, ...] = ("meeting",)
    help_text = (
        "/meeting-flow [review] <transcript_path> [--meeting-title <title>] [--meeting-date YYYY-MM-DD] "  # noqa: E501
        "[--project <label>] [--project-id <id>] [--engine auto|local|adk] "
        "[--adk-model <model>] [--no-ping-owners] [--a2a-pings] [--yes] [--guided]"
    )

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        flags = {
            "--meeting-title": None,
            "--meeting-date": None,
            "--project": None,
            "--project-id": None,
            "--engine": None,
            "--adk-model": None,
            "--no-ping-owners": None,
            "--a2a-pings": None,
            "--yes": None,
            "--guided": None,
        }
        return {
            "review": dict(flags),
            **flags,
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        try:
            flags, positional = parse_flags(
                tokens[1:],
                specs=[
                    FlagSpec("--meeting-title", takes_value=True, default=None),
                    FlagSpec("--meeting-date", takes_value=True, default=None),
                    FlagSpec("--project", takes_value=True, default=None),
                    FlagSpec("--project-id", takes_value=True, default=None),
                    FlagSpec("--engine", takes_value=True, default="auto"),
                    FlagSpec("--adk-model", takes_value=True, default="gemini-2.5-flash"),
                ],
                boolean_flags={"--no-ping-owners", "--a2a-pings", "--yes", "--guided"},
            )
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            ctx.console.print(f"[red]Usage:[/red] {self.help_text}")
            return False

        mode = "run"
        if positional and positional[0].lower() == "review":
            mode = "review"
            positional = positional[1:]

        transcript_path = positional[0] if positional else ""
        if len(positional) > 1:
            ctx.console.print(
                "[red]Only one transcript path is allowed (or `review <path>`).[/red]"
            )
            ctx.console.print(f"[red]Usage:[/red] {self.help_text}")
            return False

        guided = bool(flags["--guided"])
        if guided or not transcript_path:
            ctx.console.print("[bold]Meeting Flow (guided)[/bold]")
            transcript_path = self._prompt_text(
                ctx=ctx,
                label="Transcript path",
                default=transcript_path or None,
                required=True,
            )
            flags["--meeting-title"] = self._prompt_text(
                ctx=ctx,
                label="Meeting title",
                default=flags["--meeting-title"],
                required=False,
            )
            flags["--meeting-date"] = self._prompt_text(
                ctx=ctx,
                label="Meeting date (YYYY-MM-DD)",
                default=flags["--meeting-date"],
                required=False,
                validator=lambda v: (
                    None
                    if (not v or is_valid_meeting_date(v))
                    else "Use YYYY-MM-DD (example: 2026-02-20)."
                ),
            )
            flags["--project"] = self._prompt_text(
                ctx=ctx,
                label="Project label",
                default=flags["--project"],
                required=False,
            )
            flags["--project-id"] = self._prompt_text(
                ctx=ctx,
                label="Project ID",
                default=flags["--project-id"],
                required=False,
            )
            flags["--engine"] = (
                self._prompt_text(
                    ctx=ctx,
                    label="Engine (auto|local|adk)",
                    default=flags["--engine"],
                    required=False,
                    validator=lambda v: (
                        None
                        if (not v or v.lower() in {"auto", "local", "adk"})
                        else "Use auto, local, or adk."
                    ),
                )
                or "auto"
            )
            flags["--adk-model"] = (
                self._prompt_text(
                    ctx=ctx,
                    label="ADK model",
                    default=flags["--adk-model"],
                    required=False,
                )
                or "gemini-2.5-flash"
            )
            ping_owners = self._prompt_bool(
                ctx=ctx,
                label="Generate owner ping draft",
                default=not bool(flags["--no-ping-owners"]),
            )
            flags["--no-ping-owners"] = not ping_owners
            flags["--a2a-pings"] = self._prompt_bool(
                ctx=ctx,
                label="Publish pings to local A2A queue",
                default=bool(flags["--a2a-pings"]),
            )

        if not transcript_path:
            ctx.console.print("[red]Transcript path is required.[/red]")
            ctx.console.print(f"[red]Usage:[/red] {self.help_text}")
            return False

        meeting_date = flags["--meeting-date"]
        if meeting_date and not is_valid_meeting_date(meeting_date):
            ctx.console.print("[red]Invalid --meeting-date.[/red] Use YYYY-MM-DD.")
            return False
        engine = str(flags["--engine"] or "auto").strip().lower()
        if engine not in {"auto", "local", "adk"}:
            ctx.console.print("[red]Invalid --engine.[/red] Use auto, local, or adk.")
            return False

        if not confirm_mutating_command(
            state,
            ctx,
            command_name="/meeting-flow",
            force_yes=bool(flags["--yes"]),
        ):
            return False

        request = MeetingWorkflowRequest(
            transcript_file=Path(transcript_path).expanduser(),
            project=flags["--project"],
            project_id=flags["--project-id"],
            meeting_title=flags["--meeting-title"],
            meeting_date=meeting_date,
            prompts_dir=ctx.settings.paths.prompts_dir,
            engine=engine,
            adk_model=str(flags["--adk-model"] or "gemini-2.5-flash"),
            ping_owners=not bool(flags["--no-ping-owners"]),
            publish_a2a_pings=bool(flags["--a2a-pings"]),
        )

        if mode == "review":
            preview_ok = self._render_review_preview(ctx=ctx, request=request)
            if not preview_ok:
                return False
            proceed = self._prompt_bool(
                ctx=ctx,
                label="Proceed with workflow writes (catalog/tasks/pings)",
                default=False,
            )
            if not proceed:
                ctx.console.print("[dim]Review complete. No write steps executed.[/dim]")
                return False

        catalog = DecisionCatalog(ctx.settings.paths.db_path)
        runtime_store = RuntimeDecisionStore(ctx.settings.paths.db_path)
        bus = (
            A2ABus(db_path=ctx.settings.paths.db_path, event_log=ctx.event_log)
            if request.publish_a2a_pings
            else None
        )

        try:
            result = run_meeting_workflow(
                request=request,
                vault_path=ctx.settings.paths.vault,
                db_path=ctx.settings.paths.db_path,
                event_log=ctx.event_log,
                decision_catalog=catalog,
                runtime_store=runtime_store,
                a2a_bus=bus,
            )
        except FileNotFoundError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        except ValueError as exc:
            ctx.console.print(f"[red]{exc}[/red]")
            return False
        except Exception as exc:
            ctx.console.print(f"[red]Meeting workflow failed:[/red] {exc}")
            return False

        steps_table = Table(title="Meeting Workflow Steps")
        steps_table.add_column("Step", style="cyan")
        steps_table.add_column("Status", style="white")
        steps_table.add_column("Detail", style="dim")
        for step in result.step_results:
            status = step.status
            style = "green" if status == "completed" else "yellow"
            steps_table.add_row(step.label, f"[{style}]{status}[/{style}]", step.detail)
        ctx.console.print(steps_table)

        ctx.console.print(
            f"[green]Extracted:[/green] {result.decisions_count} decisions, "
            f"{result.actions_count} actions, {result.questions_count} open questions"
        )
        ctx.console.print(f"[cyan]Decision artifact:[/cyan] {result.decision_artifact}")
        ctx.console.print(f"[cyan]Follow-ups artifact:[/cyan] {result.followups_artifact}")
        if result.ping_artifact:
            ctx.console.print(f"[cyan]Owner pings artifact:[/cyan] {result.ping_artifact}")
        if result.a2a_ping_count:
            ctx.console.print(f"[cyan]A2A pings published:[/cyan] {result.a2a_ping_count}")
        return False

    @staticmethod
    def _render_review_preview(*, ctx: CommandContext, request: MeetingWorkflowRequest) -> bool:
        transcript_file = request.transcript_file
        if not transcript_file.exists():
            ctx.console.print(f"[red]Transcript not found:[/red] {transcript_file}")
            return False

        source = transcript_file.read_text(encoding="utf-8")
        extracted = MeetingNotesExtractor().extract(source)

        summary = Table(title="Meeting Review Preview")
        summary.add_column("Field", style="cyan")
        summary.add_column("Value", style="white")
        summary.add_row("Transcript", str(transcript_file))
        summary.add_row("Decisions", str(len(extracted.decisions)))
        summary.add_row("Actions", str(len(extracted.actions)))
        summary.add_row("Open questions", str(len(extracted.questions)))
        summary.add_row("Ping owners", "yes" if request.ping_owners else "no")
        summary.add_row("A2A pings", "yes" if request.publish_a2a_pings else "no")
        ctx.console.print(summary)

        details = Table(title="Preview Details")
        details.add_column("Type", style="magenta")
        details.add_column("Item", style="white")

        for decision in extracted.decisions[:3]:
            details.add_row("decision", decision.text)
        for action in extracted.actions[:5]:
            owner = f" (owner={action.owner})" if action.owner else ""
            due = f" (due={action.due_date})" if action.due_date else ""
            details.add_row("action", f"{action.text}{owner}{due}")
        for question in extracted.questions[:3]:
            details.add_row("question", question.text)

        if not details.rows:
            details.add_row("info", "No structured items found")
        ctx.console.print(details)
        return True

    @staticmethod
    def _prompt_text(
        *,
        ctx: CommandContext,
        label: str,
        default: str | None,
        required: bool,
        validator: ValidationFn | None = None,
    ) -> str | None:
        value = prompt_text(
            console=ctx.console,
            prompt=label,
            default=default,
            required=required,
            validator=validator,
            history_name="meeting_flow",
        ).strip()
        if value:
            return value
        if required:
            return ""
        return None

    @staticmethod
    def _prompt_bool(*, ctx: CommandContext, label: str, default: bool) -> bool:
        return prompt_confirm(
            console=ctx.console,
            prompt=label,
            default=default,
            history_name="meeting_flow_confirm",
        )
