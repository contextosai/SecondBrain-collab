"""Slash command registry: register, dispatch, auto-generate help & completions."""

from __future__ import annotations

from typing import Any

from rich.table import Table

from .base import SlashCommand

# Map command names to (group, description, example | "").
_COMMAND_META: dict[str, tuple[str, str, str]] = {
    # Knowledge
    "ingest": ("Knowledge", "Ingest files into the knowledge store", "/ingest vault/01_inbox"),
    "reindex": ("Knowledge", "Clear index and re-ingest from scratch", "/reindex --yes"),
    "pack": ("Knowledge", "Show last context pack", ""),
    "antahkarana": (
        "Knowledge",
        "Toggle/show Antahkarana runtime-responsibility pre-processing",
        "/antahkarana status",
    ),
    "sources": ("Knowledge", "List indexed sources", ""),
    "open-loops": ("Knowledge", "Show unresolved open loops", ""),
    "memory": ("Knowledge", "Manage governed memory records", "/memory list --status active"),
    # Agents & work
    "agents": ("Agents", "List available agent profiles", ""),
    "agent": ("Agents", "Switch agent profile", "/agent researcher"),
    "team": ("Agents", "Delegate a task to agent team", "/team summarise last week"),
    "work": ("Agents", "Start a work goal", "/work refactor auth module"),
    "workforce": (
        "Agents",
        "Run and continue local AI workforce teams",
        "/workforce continue wfrc_123 --yes",
    ),
    "tasks": ("Agents", "Task planning and execution", '/tasks plan "migrate DB"'),
    "meeting-flow": (
        "Agents",
        "Guided meeting-to-decisions workflow",
        "/meeting-flow notes/team-sync.md --yes",
    ),
    # Infrastructure
    "a2a": ("Infra", "Agent-to-agent bus operations", "/a2a status"),
    "mcp": ("Infra", "MCP server operations", "/mcp list"),
    "decisions": ("Infra", "Decision catalog operations", "/decisions stats"),
    "traces": (
        "Infra",
        "Inspect decision traces, institutional audits, and governed approvals",
        "/traces institutional-summary --session-id current_session --governed",
    ),
    "tools": ("Infra", "List registered tools", ""),
    # Config
    "mode": ("Config", "Set permission/approval mode", "/mode safe"),
    "plan": ("Config", "Switch chat into read-only planning mode", "/plan"),
    "apply": ("Config", "Apply the latest saved chat plan", "/apply"),
    "web": ("Config", "Toggle web search", "/web on"),
    "topk": ("Config", "Set retrieval top-k", "/topk 10"),
    "think": ("Config", "Set thinking budget", "/think high"),
    "provider": ("Config", "Set LLM provider", "/provider openai gpt-4o"),
    "providers": ("Config", "Show provider capability matrix", "/providers openai"),
    "models": ("Config", "List available models", ""),
    "model": ("Config", "Switch model", "/model gpt-4o"),
    "permissions": ("Config", "Show current permissions", ""),
    "vim": ("Config", "Toggle vi input mode", "/vim on"),
    "theme": ("Config", "Switch colour theme", "/theme monokai"),
    "settings": ("Config", "Show all active session config", ""),
    "directory": ("Config", "Manage extra workspace directories", "/directory add ~/myproject"),
    # Session
    "status": ("Session", "Show session status", ""),
    "health": ("Session", "Show enforced chat health policy and recovery state", "/health risks"),
    "instructions": ("Session", "Show active AGENTS instruction layers", "/instructions"),
    "session": ("Session", "List/switch active chat sessions", "/session #2"),
    "context": ("Session", "Show context window usage", ""),
    "history": ("Session", "Show conversation history", "/history 20"),
    "compact": ("Session", "Compact context window", ""),
    "diff": ("Session", "Show uncommitted vault changes", ""),
    "review": ("Session", "Run formatter/lint/tests risk review", "/review"),
    "save": ("Session", "Save session", ""),
    "copy": ("Session", "Copy last response to clipboard", ""),
    "undo": ("Session", "Undo last file write", ""),
    "init": ("Session", "Generate CLAUDE.md for current project", "/init --force"),
    "brief": ("Session", "Generate a briefing", ""),
    "prototype": ("Session", "Prototype from a URL or path", "/prototype https://example.com"),
    "build-adk": (
        "Agents",
        "Generate ADK builder blueprint/scaffold",
        '/build-adk "Design agent builder" --dry-run',
    ),
    "release-flow": (
        "Agents",
        "Plan/run release workflow and gate check",
        '/release-flow "ship registry updates" --run --approve-plan --yes',
    ),
    "incident-flow": (
        "Agents",
        "Triage incident notes into an execution plan",
        '/incident-flow "Action: @oncall roll back"',
    ),
    "failed-run-fix": (
        "Agents",
        "Preview/apply resume strategy for failed runs",
        "/failed-run-fix tg_123 --apply --yes",
    ),
    "delegate-flow": (
        "Agents",
        "Plan delegation via A2A metadata and optional run",
        '/delegate-flow "investigate issue" --to-agent researcher',
    ),
    "registry": ("Infra", "Manage registry snapshots", "/registry list --scope task_templates"),
    "registry-rollout": (
        "Infra",
        "Apply/promote registry rollout from file",
        "/registry-rollout task_templates --file payload.yaml --promote --yes",
    ),
    "weekly-ops-flow": (
        "Infra",
        "Weekly operational health summary workflow",
        "/weekly-ops-flow --trace-limit 50",
    ),
    "integrations": ("Infra", "List integration registry entries", "/integrations --status active"),
    "integration-sync": (
        "Infra",
        "Run a single integration sync",
        "/integration-sync inbox_default --dry-run",
    ),
    "integration-test": (
        "Infra",
        "Run integration preflight checks (single or bulk)",
        "/integration-test --all --skip-sync",
    ),
    "integration-sync-all": (
        "Infra",
        "Run sync across active integrations",
        "/integration-sync-all --due-only --dry-run",
    ),
    "automations": (
        "Infra",
        "Automation lifecycle umbrella command",
        "/automations list --status active",
    ),
    "automation-runs": (
        "Infra",
        "Show recent runs for one integration",
        "/automation-runs inbox_default --limit 10",
    ),
    "automation-failures": (
        "Infra",
        "Show failed automation runs",
        "/automation-failures --since 2026-02-12T00:00:00Z",
    ),
    "automation-pause": (
        "Infra",
        "Pause one or many automations",
        "/automation-pause --all --dry-run",
    ),
    "automation-resume": (
        "Infra",
        "Resume one or many automations",
        "/automation-resume --all --status paused --dry-run",
    ),
    "automation-remove": (
        "Infra",
        "Remove one automation registration",
        "/automation-remove inbox_default --delete-runs --yes",
    ),
    "automation-cleanup": (
        "Infra",
        "Cleanup automation run history",
        "/automation-cleanup --older-than-days 30 --dry-run",
    ),
    "automation-doctor": (
        "Infra",
        "Diagnose automation health and suggest actions",
        "/automation-doctor --max-failing 0",
    ),
    "automation-fix": (
        "Infra",
        "Preview/apply doctor-style remediation actions",
        "/automation-fix --only failing --apply",
    ),
    "automation-fixes": (
        "Infra",
        "Show automation fix run history",
        "/automation-fixes --limit 20",
    ),
    "automation-status": (
        "Infra",
        "Show integration automation health",
        "/automation-status --max-stale-24h 0",
    ),
    "workflow-automations": (
        "Infra",
        "Manage workflow-native recurring automations",
        '/workflow-automations create "Morning Review" --prompt "Review open loops" --schedule "interval:3600"',  # noqa: E501
    ),
    "travel": (
        "Agents",
        "Cognitive travel planning and booking",
        "/travel plan Goa --origin DEL --budget 50000",
    ),
    "brain": ("Agents", "Super-intelligence demo and controls", "/brain demo"),
    "rename": ("Session", "Rename the current thread for easier resuming", "/rename my research"),
    "help": ("Session", "Show this help", ""),
    "exit": ("Session", "Exit the chat", ""),
}


class CommandRegistry:
    """Central registry of all slash commands."""

    def __init__(self) -> None:
        self._commands: dict[str, SlashCommand] = {}  # name -> command
        self._aliases: dict[str, str] = {}  # alias -> canonical name

    def register(self, command: SlashCommand) -> None:
        name = command.name
        self._commands[name] = command
        for alias in getattr(command, "aliases", ()):
            self._aliases[alias] = name
        # Let HelpCommand know about the registry so it can build help text
        if hasattr(command, "_registry"):
            command._registry = self

    def get(self, name: str) -> SlashCommand | None:
        if name in self._commands:
            return self._commands[name]
        canonical = self._aliases.get(name)
        if canonical:
            return self._commands.get(canonical)
        return None

    def canonical_name(self, name: str) -> str | None:
        if name in self._commands:
            return name
        return self._aliases.get(name)

    def command_names(self) -> list[str]:
        return sorted(self._commands.keys())

    def describe(self, name: str) -> dict[str, Any] | None:
        canonical = self.canonical_name(name)
        if canonical is None:
            return None
        command = self._commands.get(canonical)
        if command is None:
            return None
        meta = _COMMAND_META.get(canonical)
        group = meta[0] if meta else "Other"
        description = meta[1] if meta else ""
        example = meta[2] if meta else ""
        aliases = [alias for alias, mapped in self._aliases.items() if mapped == canonical]
        return {
            "name": canonical,
            "aliases": sorted(aliases),
            "group": group,
            "description": description,
            "example": example,
            "usage": command.help_text,
        }

    def build_help_table(self) -> Table:
        """Build a Rich table of commands grouped by workflow stage."""
        # Bucket commands by group
        groups: dict[str, list[tuple[str, str, str]]] = {}
        ungrouped: list[tuple[str, str, str]] = []
        for cmd in self._commands.values():
            meta = _COMMAND_META.get(cmd.name)
            usage = cmd.help_text
            if len(usage) > 42:
                usage = f"/{cmd.name} ..."
            if meta:
                group, desc, example = meta
                groups.setdefault(group, []).append((usage, desc, example))
            else:
                ungrouped.append((usage, "", ""))

        table = Table(
            title="Available Commands",
            show_header=False,
            pad_edge=True,
            box=None,
            expand=False,
        )
        table.add_column("Command", style="cyan", min_width=38)
        table.add_column("Description", style="dim", min_width=28)
        table.add_column("Example", style="green italic")

        # Quick Start section — most commonly used commands
        quick_start = [
            ("/ingest <path>", "Index files into knowledge store", "/ingest vault/"),
            ("/pack", "Show last context pack", ""),
            ("/web on|off|auto", "Toggle web search mode", "/web on"),
            ("/compact", "Summarize context to free space", ""),
            ("/help", "Show this help", ""),
        ]
        table.add_row("[bold green]Quick Start[/bold green]", "", "")
        for usage, desc, example in quick_start:
            table.add_row(f"  {usage}", desc, example)

        # Reordered groups: Getting Started -> Knowledge -> Query/Agents -> Config -> Session
        group_order = ["Knowledge", "Agents", "Config", "Session", "Infra"]
        for group in group_order:
            items = groups.pop(group, [])
            if not items:
                continue
            table.add_row("", "", "")
            table.add_row(f"[bold yellow]{group}[/bold yellow]", "", "")
            for usage, desc, example in items:
                table.add_row(f"  {usage}", desc, example)

        # Any remaining groups
        for group, items in groups.items():
            table.add_row("", "", "")
            table.add_row(f"[bold yellow]{group}[/bold yellow]", "", "")
            for usage, desc, example in items:
                table.add_row(f"  {usage}", desc, example)

        if ungrouped:
            table.add_row("", "", "")
            table.add_row("[bold yellow]Other[/bold yellow]", "", "")
            for usage, desc, example in ungrouped:
                table.add_row(f"  {usage}", desc or "", example)

        return table

    def build_basic_help_table(self) -> Table:
        """Build a short help table for the most common chat workflows."""
        table = Table(title="Chat Basics", show_header=False, box=None, expand=False)
        table.add_column("Topic", style="cyan", min_width=18)
        table.add_column("What to do", style="white", min_width=44)

        table.add_row(
            "Ask or search", "Type your request in plain language. Use /ingest <path> to add files."
        )
        table.add_row("Session controls", "Use /status, /history 20, /session list, and /save.")
        table.add_row("Safety and config", "Use /mode safe, /web on|off|auto, and /permissions.")
        table.add_row(
            "More commands",
            "Use /help all for the full command list, or /help <command> for details.",
        )
        return table

    def build_help_text(self) -> str:
        """Auto-generate a one-line help summary from registered commands."""
        parts: list[str] = []
        for cmd in self._commands.values():
            parts.append(cmd.help_text)
        return ", ".join(parts)

    def build_completions(self) -> dict[str, Any]:
        """Build a nested dict suitable for prompt_toolkit NestedCompleter."""
        completions: dict[str, Any] = {}
        for cmd in self._commands.values():
            key = f"/{cmd.name}"
            completions[key] = cmd.completions
            for alias in getattr(cmd, "aliases", ()):
                completions[f"/{alias}"] = cmd.completions
        return completions
