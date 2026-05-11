"""Canonical catalog for local-first platform tools.

This is the single source of truth for tool metadata that is adapted into:
- kernel ToolRegistry entries
- chat AgentToolRegistry function schemas
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from brain.contracts import FunctionToolSpec
from brain.kernel.contracts import SafetyClass
from brain.kernel.tools.local_platform import (
    LocalPlatformToolService,
    kernel_apple_calendar_events,
    kernel_apple_calendar_get,
    kernel_apple_calendar_next,
    kernel_apple_day_summary,
    kernel_apple_event_attendees,
    kernel_apple_health,
    kernel_apple_mail_get,
    kernel_apple_mail_search,
    kernel_apple_mailboxes,
    kernel_apple_next_meeting_unread_mail,
    kernel_apple_recent_attendee_mail,
    kernel_apple_reminder_get,
    kernel_apple_reminders,
    kernel_calendar_read,
    kernel_context_pack_build,
    kernel_decision_emit,
    kernel_email_digest,
    kernel_eval_run,
    kernel_git_file_history,
    kernel_git_line_blame,
    kernel_git_recent_changes,
    kernel_github_pr_review,
    kernel_memory_search,
    kernel_music_recommend,
    kernel_notion_sync,
    kernel_obsidian_canvas_read,
    kernel_run_query,
    kernel_shell_exec,
    kernel_slack_message_search,
    kernel_task_create,
    kernel_task_update,
    kernel_vault_write,
    kernel_web_fetch,
)

PlatformToolFn = Callable[[LocalPlatformToolService, dict[str, Any]], dict[str, Any]]


@dataclass(frozen=True)
class KernelToolAlias:
    tool_id: str
    name: str
    bind: PlatformToolFn
    parameters: dict[str, Any] | None = None


@dataclass(frozen=True)
class PlatformToolDefinition:
    name: str
    kernel_tool_id: str
    display_name: str
    description: str
    parameters: dict[str, Any]
    safety_class: SafetyClass
    bind: PlatformToolFn
    idempotent: bool = True
    confirm_write: bool = False
    search_aliases: tuple[str, ...] = field(default_factory=tuple)
    aliases: tuple[KernelToolAlias, ...] = field(default_factory=tuple)

    def to_function_spec(self, service: LocalPlatformToolService) -> FunctionToolSpec:
        risk_tags = []
        if self.safety_class in {SafetyClass.LOCAL_WRITE, SafetyClass.DESTRUCTIVE}:
            risk_tags.append("write")
        if self.safety_class == SafetyClass.NETWORK:
            risk_tags.append("network")
        if self.name == "shell_exec":
            risk_tags.append("shell")
        return FunctionToolSpec(
            name=self.name,
            description=self.description,
            parameters=self.parameters,
            fn=lambda arguments, definition=self, bound_service=service: definition.bind(
                bound_service, arguments
            ),
            safety_class=self.safety_class,
            idempotent=self.idempotent,
            kernel_tool_id=self.kernel_tool_id,
            metadata={
                "tool_family": "platform",
                "risk_tags": risk_tags,
                "display_name": self.display_name,
                "kernel_tool_id": self.kernel_tool_id,
                "search_aliases": list(self.search_aliases),
            },
        )


def _bind_kwargs(
    fn: Callable[..., dict[str, Any]],
) -> PlatformToolFn:
    return lambda service, arguments: fn(service, **arguments)


def _git_blame_context(
    service: LocalPlatformToolService, arguments: dict[str, Any]
) -> dict[str, Any]:
    mode = str(arguments.get("mode", "file_history")).strip().lower()
    payload = {key: value for key, value in arguments.items() if key != "mode"}
    if mode == "file_history":
        return kernel_git_file_history(service, **payload)
    if mode == "recent_changes":
        return kernel_git_recent_changes(service, **payload)
    if mode == "line_blame":
        return kernel_git_line_blame(service, **payload)
    raise ValueError(f"Unknown git_blame_context mode: {mode}")


PLATFORM_TOOL_DEFINITIONS: tuple[PlatformToolDefinition, ...] = (
    PlatformToolDefinition(
        name="vault_write",
        kernel_tool_id="vault.write",
        display_name="Vault Write",
        description="Safely create or update markdown files inside the vault with dry-run and conflict controls.",  # noqa: E501
        parameters={
            "type": "object",
            "properties": {
                "operation": {
                    "type": "string",
                    "enum": [
                        "create_markdown",
                        "append_markdown",
                        "replace_section",
                        "write_markdown",
                    ],
                },
                "path": {"type": "string"},
                "body": {"type": "string"},
                "title": {"type": "string"},
                "frontmatter": {"type": "object"},
                "section_heading": {"type": "string"},
                "overwrite": {"type": "boolean"},
                "dry_run": {"type": "boolean"},
                "conflict_mode": {
                    "type": "string",
                    "enum": ["fail", "append", "overwrite", "merge_simple"],
                },
                "allow_outside_vault": {"type": "boolean"},
            },
            "required": ["operation", "path"],
        },
        safety_class=SafetyClass.LOCAL_WRITE,
        bind=_bind_kwargs(kernel_vault_write),
        idempotent=False,
        confirm_write=True,
    ),
    PlatformToolDefinition(
        name="apple_health",
        kernel_tool_id="apple.health",
        display_name="Apple Health",
        description="Check local Apple Mail/Calendar availability, permissions, and sync readiness on macOS.",  # noqa: E501
        parameters={"type": "object", "properties": {}},
        safety_class=SafetyClass.READ_ONLY,
        bind=_bind_kwargs(kernel_apple_health),
    ),
    PlatformToolDefinition(
        name="apple_mailboxes",
        kernel_tool_id="apple.mailboxes",
        display_name="Apple Mailboxes",
        description="List locally available Apple Mail mailboxes and account names.",
        parameters={
            "type": "object",
            "properties": {
                "account": {"type": "string"},
            },
        },
        safety_class=SafetyClass.READ_ONLY,
        bind=_bind_kwargs(kernel_apple_mailboxes),
    ),
    PlatformToolDefinition(
        name="apple_mail_search",
        kernel_tool_id="apple.mail_search",
        display_name="Apple Mail Search",
        description="Search locally synced Apple Mail messages from macOS Mail data surfaces.",
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "account": {"type": "string"},
                "mailbox": {"type": "string"},
                "unread_only": {"type": "boolean"},
                "flagged_only": {"type": "boolean"},
                "sender": {"type": "string"},
                "subject": {"type": "string"},
                "date_from": {"type": "string"},
                "date_to": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
            },
            "required": ["query"],
        },
        safety_class=SafetyClass.READ_ONLY,
        bind=_bind_kwargs(kernel_apple_mail_search),
    ),
    PlatformToolDefinition(
        name="apple_mail_get",
        kernel_tool_id="apple.mail_get",
        display_name="Apple Mail Get",
        description="Fetch one locally synced Apple Mail message by message id or stable reference.",  # noqa: E501
        parameters={
            "type": "object",
            "properties": {
                "identifier": {"type": "string"},
            },
            "required": ["identifier"],
        },
        safety_class=SafetyClass.READ_ONLY,
        bind=_bind_kwargs(kernel_apple_mail_get),
    ),
    PlatformToolDefinition(
        name="apple_calendar_events",
        kernel_tool_id="apple.calendar_events",
        display_name="Apple Calendar Events",
        description=(
            "List upcoming local Apple Calendar events from the macOS data plane. "
            "Use for prompts like 'what is on my calendar today?', "
            "'show my schedule', or 'what meetings do I have today?'."
        ),
        parameters={
            "type": "object",
            "properties": {
                "start": {"type": "string"},
                "end": {"type": "string"},
                "calendar_names": {"type": "array", "items": {"type": "string"}},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
            },
        },
        safety_class=SafetyClass.READ_ONLY,
        bind=_bind_kwargs(kernel_apple_calendar_events),
        search_aliases=("apple_calendar_list", "apple_calendar_upcoming", "calendar_today"),
    ),
    PlatformToolDefinition(
        name="apple_calendar_get",
        kernel_tool_id="apple.calendar_get",
        display_name="Apple Calendar Get",
        description="Fetch one local Apple Calendar event by event id or stable reference.",
        parameters={
            "type": "object",
            "properties": {
                "identifier": {"type": "string"},
            },
            "required": ["identifier"],
        },
        safety_class=SafetyClass.READ_ONLY,
        bind=_bind_kwargs(kernel_apple_calendar_get),
    ),
    PlatformToolDefinition(
        name="apple_calendar_next",
        kernel_tool_id="apple.calendar_next",
        display_name="Apple Calendar Next",
        description="Return the next upcoming Apple Calendar event from the local macOS data plane. Use for questions like 'what is next on my calendar?' or 'what is my next meeting?'",  # noqa: E501
        parameters={"type": "object", "properties": {}},
        safety_class=SafetyClass.READ_ONLY,
        bind=_bind_kwargs(kernel_apple_calendar_next),
        search_aliases=("next_calendar_event", "next_meeting", "calendar_next"),
    ),
    PlatformToolDefinition(
        name="apple_event_attendees",
        kernel_tool_id="apple.event_attendees",
        display_name="Apple Event Attendees",
        description="Return attendee email addresses for a local Apple Calendar event.",
        parameters={
            "type": "object",
            "properties": {
                "identifier": {"type": "string"},
            },
            "required": ["identifier"],
        },
        safety_class=SafetyClass.READ_ONLY,
        bind=_bind_kwargs(kernel_apple_event_attendees),
    ),
    PlatformToolDefinition(
        name="apple_reminders",
        kernel_tool_id="apple.reminders",
        display_name="Apple Reminders",
        description=(
            "List local Apple Reminders items from the shared Apple data plane. "
            "Use for prompts like 'what should I finish today?', 'what tasks are due?', "
            "or 'show my reminders'."
        ),
        parameters={
            "type": "object",
            "properties": {
                "list_names": {"type": "array", "items": {"type": "string"}},
                "include_completed": {"type": "boolean"},
                "due_before": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
            },
        },
        safety_class=SafetyClass.READ_ONLY,
        bind=_bind_kwargs(kernel_apple_reminders),
        search_aliases=(
            "apple_reminder_list",
            "apple_reminders_list",
            "reminder_list",
            "reminders_list",
            "tasks_today",
        ),
    ),
    PlatformToolDefinition(
        name="apple_reminder_get",
        kernel_tool_id="apple.reminder_get",
        display_name="Apple Reminder Get",
        description="Fetch one local Apple Reminder by reminder id or stable reference.",
        parameters={
            "type": "object",
            "properties": {
                "identifier": {"type": "string"},
            },
            "required": ["identifier"],
        },
        safety_class=SafetyClass.READ_ONLY,
        bind=_bind_kwargs(kernel_apple_reminder_get),
    ),
    PlatformToolDefinition(
        name="apple_next_meeting_unread_mail",
        kernel_tool_id="apple.next_meeting_unread_mail",
        display_name="Apple Next Meeting Unread Mail",
        description="Find the next meeting and correlate unread attendee mail from the locally synced Apple Mail/Calendar surfaces. Use when the user asks for next steps that may depend on attendee email context.",  # noqa: E501
        parameters={
            "type": "object",
            "properties": {
                "lookback_days": {"type": "integer", "minimum": 1, "maximum": 365},
            },
        },
        safety_class=SafetyClass.READ_ONLY,
        bind=_bind_kwargs(kernel_apple_next_meeting_unread_mail),
    ),
    PlatformToolDefinition(
        name="apple_day_summary",
        kernel_tool_id="apple.day_summary",
        display_name="Apple Day Summary",
        description=(
            "Summarize the next day of local calendar context plus actionable attendee mail. "
            "Best for prompts like 'look at my calendar and share the next steps', "
            "'what should I plan to finish today?', or 'help me plan today from my schedule'."
        ),
        parameters={"type": "object", "properties": {}},
        safety_class=SafetyClass.READ_ONLY,
        bind=_bind_kwargs(kernel_apple_day_summary),
        search_aliases=("today_plan", "day_plan", "today_summary", "calendar_plan_today"),
    ),
    PlatformToolDefinition(
        name="apple_recent_attendee_mail",
        kernel_tool_id="apple.recent_attendee_mail",
        display_name="Apple Recent Attendee Mail",
        description="Find recent unread mail from attendees on recent and upcoming local calendar events.",  # noqa: E501
        parameters={
            "type": "object",
            "properties": {
                "lookback_days": {"type": "integer", "minimum": 1, "maximum": 365},
            },
        },
        safety_class=SafetyClass.READ_ONLY,
        bind=_bind_kwargs(kernel_apple_recent_attendee_mail),
    ),
    PlatformToolDefinition(
        name="calendar_read",
        kernel_tool_id="calendar.read",
        display_name="Calendar Read",
        description="Read upcoming events from configured local ICS calendars.",
        parameters={
            "type": "object",
            "properties": {
                "start_at": {"type": "string"},
                "end_at": {"type": "string"},
                "keyword": {"type": "string"},
                "participant": {"type": "string"},
                "location": {"type": "string"},
                "paths": {"type": "array", "items": {"type": "string"}},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
                "next_event_briefing": {"type": "boolean"},
            },
        },
        safety_class=SafetyClass.READ_ONLY,
        bind=_bind_kwargs(kernel_calendar_read),
    ),
    PlatformToolDefinition(
        name="git_blame_context",
        kernel_tool_id="git.blame_context",
        display_name="Git Blame Context",
        description="Summarize file history, recent changes, or line blame for a tracked file.",
        parameters={
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": ["file_history", "recent_changes", "line_blame"],
                },
                "path": {"type": "string"},
                "start_line": {"type": "integer", "minimum": 1},
                "end_line": {"type": "integer", "minimum": 1},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50},
            },
            "required": ["mode", "path"],
        },
        safety_class=SafetyClass.READ_ONLY,
        bind=_git_blame_context,
        aliases=(
            KernelToolAlias(
                tool_id="git.file_history",
                name="Git File History",
                bind=lambda service, arguments: kernel_git_file_history(service, **arguments),
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "limit": {"type": "integer", "minimum": 1, "maximum": 50},
                    },
                    "required": ["path"],
                },
            ),
            KernelToolAlias(
                tool_id="git.recent_changes",
                name="Git Recent Changes",
                bind=lambda service, arguments: kernel_git_recent_changes(service, **arguments),
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "limit": {"type": "integer", "minimum": 1, "maximum": 50},
                    },
                    "required": ["path"],
                },
            ),
            KernelToolAlias(
                tool_id="git.line_blame",
                name="Git Line Blame",
                bind=lambda service, arguments: kernel_git_line_blame(service, **arguments),
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "start_line": {"type": "integer", "minimum": 1},
                        "end_line": {"type": "integer", "minimum": 1},
                    },
                    "required": ["path"],
                },
            ),
        ),
    ),
    PlatformToolDefinition(
        name="shell_exec",
        kernel_tool_id="shell.exec",
        display_name="Shell Exec",
        description="Run a supervised local shell command under config allowlist/denylist controls.",  # noqa: E501
        parameters={
            "type": "object",
            "properties": {
                "argv": {"type": "array", "items": {"type": "string"}},
                "command": {"type": "string"},
                "cwd": {"type": "string"},
                "timeout_s": {"type": "integer", "minimum": 1, "maximum": 600},
                "dry_run": {"type": "boolean"},
                "no_network": {"type": "boolean"},
                "max_file_writes": {"type": "integer", "minimum": 0, "maximum": 5000},
            },
        },
        safety_class=SafetyClass.DESTRUCTIVE,
        bind=_bind_kwargs(kernel_shell_exec),
        idempotent=False,
        confirm_write=True,
    ),
    PlatformToolDefinition(
        name="web_fetch",
        kernel_tool_id="web.fetch",
        display_name="Web Fetch",
        description="Fetch a URL and extract readable text with metadata and chunks.",
        parameters={
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "timeout_s": {"type": "integer", "minimum": 1, "maximum": 120},
                "as_markdown": {"type": "boolean"},
                "max_chars": {"type": "integer", "minimum": 200, "maximum": 500000},
            },
            "required": ["url"],
        },
        safety_class=SafetyClass.NETWORK,
        bind=_bind_kwargs(kernel_web_fetch),
    ),
    PlatformToolDefinition(
        name="github_pr_review",
        kernel_tool_id="github.pr_review",
        display_name="GitHub PR Review",
        description="Review a local git branch diff and return summary, changed files, and likely test gaps.",  # noqa: E501
        parameters={
            "type": "object",
            "properties": {
                "repo_path": {"type": "string"},
                "base_ref": {"type": "string"},
                "head_ref": {"type": "string"},
                "path": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
            },
        },
        safety_class=SafetyClass.READ_ONLY,
        bind=_bind_kwargs(kernel_github_pr_review),
    ),
    PlatformToolDefinition(
        name="slack_message_search",
        kernel_tool_id="slack.message_search",
        display_name="Slack Message Search",
        description="Search local Slack export data for relevant uncaptured context.",
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "paths": {"type": "array", "items": {"type": "string"}},
                "channel": {"type": "string"},
                "sender": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
            },
            "required": ["query"],
        },
        safety_class=SafetyClass.READ_ONLY,
        bind=_bind_kwargs(kernel_slack_message_search),
    ),
    PlatformToolDefinition(
        name="email_digest",
        kernel_tool_id="email.digest",
        display_name="Email Digest",
        description="Digest local .mbox mailboxes into message summaries, tasks, and candidate decisions.",  # noqa: E501
        parameters={
            "type": "object",
            "properties": {
                "paths": {"type": "array", "items": {"type": "string"}},
                "query": {"type": "string"},
                "sender": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
            },
        },
        safety_class=SafetyClass.READ_ONLY,
        bind=_bind_kwargs(kernel_email_digest),
    ),
    PlatformToolDefinition(
        name="obsidian_canvas_read",
        kernel_tool_id="obsidian.canvas_read",
        display_name="Obsidian Canvas Read",
        description="Parse Obsidian canvas JSON into normalized nodes, edges, linked files, and text snippets.",  # noqa: E501
        parameters={
            "type": "object",
            "properties": {
                "paths": {"type": "array", "items": {"type": "string"}},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
        },
        safety_class=SafetyClass.READ_ONLY,
        bind=_bind_kwargs(kernel_obsidian_canvas_read),
    ),
    PlatformToolDefinition(
        name="notion_sync",
        kernel_tool_id="notion.sync",
        display_name="Notion Sync",
        description="One-way selected-page sync from vault markdown into Notion with mapping metadata and dry-run support.",  # noqa: E501
        parameters={
            "type": "object",
            "properties": {
                "paths": {"type": "array", "items": {"type": "string"}},
                "profile": {"type": "string", "default": "notion"},
                "target_parent_id": {"type": "string"},
                "dry_run": {"type": "boolean"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            "required": ["paths"],
        },
        safety_class=SafetyClass.NETWORK,
        bind=_bind_kwargs(kernel_notion_sync),
        idempotent=False,
        confirm_write=True,
    ),
    PlatformToolDefinition(
        name="task_create",
        kernel_tool_id="tasks.create",
        display_name="Task Create",
        description="Create a lightweight agent-managed task.",
        parameters={
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "description": {"type": "string"},
                "status": {
                    "type": "string",
                    "enum": ["open", "in_progress", "blocked", "done", "cancelled"],
                },
                "priority": {"type": "string", "enum": ["low", "medium", "high", "critical"]},
                "labels": {"type": "array", "items": {"type": "string"}},
                "due_at": {"type": "string"},
                "parent_id": {"type": "string"},
                "blockers": {"type": "array", "items": {"type": "string"}},
                "source": {"type": "string"},
                "owner": {"type": "string"},
                "owner_person_id": {"type": "string"},
                "metadata": {"type": "object"},
            },
            "required": ["title"],
        },
        safety_class=SafetyClass.LOCAL_WRITE,
        bind=_bind_kwargs(kernel_task_create),
        idempotent=False,
        confirm_write=True,
    ),
    PlatformToolDefinition(
        name="task_update",
        kernel_tool_id="tasks.update",
        display_name="Task Update",
        description="Update a lightweight agent-managed task.",
        parameters={
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "title": {"type": "string"},
                "description": {"type": "string"},
                "status": {
                    "type": "string",
                    "enum": ["open", "in_progress", "blocked", "done", "cancelled"],
                },
                "priority": {"type": "string", "enum": ["low", "medium", "high", "critical"]},
                "labels": {"type": "array", "items": {"type": "string"}},
                "due_at": {"type": "string"},
                "parent_id": {"type": "string"},
                "blockers": {"type": "array", "items": {"type": "string"}},
                "source": {"type": "string"},
                "owner": {"type": "string"},
                "owner_person_id": {"type": "string"},
                "metadata": {"type": "object"},
            },
            "required": ["task_id"],
        },
        safety_class=SafetyClass.LOCAL_WRITE,
        bind=_bind_kwargs(kernel_task_update),
        idempotent=False,
        confirm_write=True,
    ),
    PlatformToolDefinition(
        name="memory_search_semantic",
        kernel_tool_id="memory.search_semantic",
        display_name="Memory Search Semantic",
        description="Run semantic recall over long-term memory and return scored hits.",
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "top_k": {"type": "integer", "minimum": 1, "maximum": 50},
                "category": {"type": "string"},
                "status": {"type": "string"},
            },
            "required": ["query"],
        },
        safety_class=SafetyClass.READ_ONLY,
        bind=_bind_kwargs(kernel_memory_search),
    ),
    PlatformToolDefinition(
        name="music_recommend",
        kernel_tool_id="music.recommend",
        display_name="Music Recommend",
        description="Recommend a track based on the user's synced music profile and recent listening history.",  # noqa: E501
        parameters={
            "type": "object",
            "properties": {
                "mood": {"type": "string"},
                "provider": {"type": "string", "default": "spotify"},
            },
        },
        safety_class=SafetyClass.READ_ONLY,
        bind=_bind_kwargs(kernel_music_recommend),
    ),
    PlatformToolDefinition(
        name="decision_emit",
        kernel_tool_id="decision.emit",
        display_name="Decision Emit",
        description="Persist a structured runtime decision record and optionally mirror it to the vault.",  # noqa: E501
        parameters={
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "summary": {"type": "string"},
                "rationale": {"type": "string"},
                "alternatives_considered": {"type": "array", "items": {"type": "string"}},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                "evidence_refs": {"type": "array", "items": {"type": "string"}},
                "owner": {"type": "string"},
                "tags": {"type": "array", "items": {"type": "string"}},
                "related_tasks": {"type": "array", "items": {"type": "string"}},
                "outcome_status": {
                    "type": "string",
                    "enum": ["DECIDED", "DEFERRED", "REJECTED", "ESCALATED"],
                },
                "decision_key": {"type": "string"},
                "mirror_to_vault": {"type": "boolean"},
                "vault_path": {"type": "string"},
                "run_id": {"type": "string"},
            },
            "required": ["title", "summary"],
        },
        safety_class=SafetyClass.LOCAL_WRITE,
        bind=_bind_kwargs(kernel_decision_emit),
        idempotent=False,
        aliases=(
            KernelToolAlias(
                tool_id="decisions.emit",
                name="Decision Emit",
                bind=lambda service, arguments: kernel_decision_emit(service, **arguments),
            ),
        ),
    ),
    PlatformToolDefinition(
        name="context_pack_build",
        kernel_tool_id="context_pack.build",
        display_name="Context Pack Build",
        description="Build a compact structured context pack with facts, memory, decisions, and tasks.",  # noqa: E501
        parameters={
            "type": "object",
            "properties": {
                "subject": {"type": "string"},
                "sources": {"type": "array", "items": {"type": "string"}},
                "time_window_days": {"type": "integer", "minimum": 1, "maximum": 3650},
                "budget_tokens": {"type": "integer", "minimum": 100, "maximum": 10000},
                "pack_type": {"type": "string"},
                "top_k": {"type": "integer", "minimum": 1, "maximum": 50},
            },
            "required": ["subject"],
        },
        safety_class=SafetyClass.READ_ONLY,
        bind=_bind_kwargs(kernel_context_pack_build),
    ),
    PlatformToolDefinition(
        name="eval_run",
        kernel_tool_id="eval.run",
        display_name="Eval Run",
        description="Run the local eval harness and return pass/fail metrics.",
        parameters={
            "type": "object",
            "properties": {
                "suite": {"type": "string"},
            },
        },
        safety_class=SafetyClass.READ_ONLY,
        bind=_bind_kwargs(kernel_eval_run),
    ),
    PlatformToolDefinition(
        name="run_query",
        kernel_tool_id="query.run",
        display_name="Run Query",
        description="Run a read-only DuckDB query over CSV/Parquet/SQLite sources.",
        parameters={
            "type": "object",
            "properties": {
                "sql": {"type": "string"},
                "sources": {"type": "object"},
                "row_limit": {"type": "integer", "minimum": 1, "maximum": 1000},
                "preview": {"type": "boolean"},
            },
            "required": ["sql"],
        },
        safety_class=SafetyClass.READ_ONLY,
        bind=_bind_kwargs(kernel_run_query),
    ),
)


def platform_write_tool_names() -> set[str]:
    return {definition.name for definition in PLATFORM_TOOL_DEFINITIONS if definition.confirm_write}


__all__ = [
    "KernelToolAlias",
    "PLATFORM_TOOL_DEFINITIONS",
    "PlatformToolDefinition",
    "platform_write_tool_names",
]
