"""Interactive interview wizard for AgentBuilder.

WizardSession   — low-level Q/A helper (ask, multi-select, confirm)
AgentBuilderWizard — runs staged interview → returns (AgentManifest, PromptPackManifest, prompts)
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from brain.interactive_prompt import prompt_confirm, prompt_multiline, prompt_text

from .models import (
    A2AProtocol,
    AgentManifest,
    AgentRef,
    CapabilitiesSpec,
    EvalSpec,
    IOContract,
    MCPServerRef,
    MemorySpec,
    PromptFilesSpec,
    PromptPackManifest,
    PromptsSpec,
    RuntimeSpec,
    SubagentsSpec,
    ToolsSpec,
)

# ---------------------------------------------------------------------------
# Low-level wizard session
# ---------------------------------------------------------------------------


class WizardSession:
    """Wraps interactive prompting with help text, skip support, and summary."""

    def __init__(self, console: Console) -> None:
        self.console = console
        self.answers: dict[str, Any] = {}

    # ------------------------------------------------------------------

    def ask(
        self,
        key: str,
        prompt: str,
        *,
        help: str = "",
        example: str = "",
        default: Any = None,
        required: bool = False,
    ) -> Any:
        """Ask a single open-ended question. Returns the answer or default."""
        self.console.print()
        self.console.print(f"[bold cyan]{prompt}[/bold cyan]")
        if help:
            self.console.print(f"[dim]{help}[/dim]")
        if example:
            self.console.print(f"[dim]Example: {example}[/dim]")
        if default is not None:
            self.console.print(f"[dim]Press Enter for default: {default!r}[/dim]")
        self.console.print("[dim]Type 'skip' to leave blank.[/dim]")

        while True:
            raw = prompt_text(
                console=self.console,
                prompt=">",
                default=str(default) if default is not None else None,
                required=False,
                history_name="agent_builder_wizard",
            ).strip()
            if raw.lower() == "skip":
                self.answers[key] = default
                return default
            if raw == "" and required:
                self.console.print("[yellow]This field is required. Please enter a value.[/yellow]")
                continue
            if raw == "":
                self.answers[key] = None
                return None
            self.answers[key] = raw
            return raw

    def ask_list(
        self,
        key: str,
        prompt: str,
        *,
        help: str = "",
        example: str = "",
        required: bool = False,
    ) -> list[str]:
        """Ask for a comma-separated list. Returns list[str]."""
        raw = self.ask(
            key,
            prompt,
            help=help,
            example=example,
            default="",
            required=required,
        )
        if not raw:
            return []
        return [item.strip() for item in raw.split(",") if item.strip()]

    def ask_multiline(
        self,
        key: str,
        prompt: str,
        *,
        help: str = "",
        example: str = "",
    ) -> str:
        """Ask for multi-line text (blank line to finish). Returns str."""
        self.console.print()
        self.console.print(f"[bold cyan]{prompt}[/bold cyan]")
        if help:
            self.console.print(f"[dim]{help}[/dim]")
        if example:
            self.console.print(f"[dim]Example:\n{example}[/dim]")
        self.console.print(
            "[dim]Type 'skip' to skip. For multiline prompt_toolkit mode: "
            "Enter newline, Alt+Enter submit, Ctrl-X Ctrl-E editor.[/dim]"
        )

        result = prompt_multiline(
            console=self.console,
            prompt="Enter text",
            default="",
            required=False,
            history_name="agent_builder_wizard_multiline",
            skip_token="skip",
        )
        if result.strip().lower() == "skip":
            self.answers[key] = ""
            return ""
        self.answers[key] = result
        return result

    def confirm(self, prompt: str, *, default: bool = True) -> bool:
        """Yes/No confirmation."""
        return prompt_confirm(
            console=self.console,
            prompt=prompt,
            default=default,
            history_name="agent_builder_confirm",
        )

    def show_summary(self) -> None:
        """Print a summary of answers so far."""
        table = Table(title="Answers so far", show_lines=True)
        table.add_column("Field", style="cyan", no_wrap=True)
        table.add_column("Value", style="white")
        for key, value in self.answers.items():
            if value is None or value == "":
                continue
            if isinstance(value, list):
                display = ", ".join(str(v) for v in value)
            else:
                display = str(value)[:120]
            table.add_row(key, display)
        self.console.print(table)


# ---------------------------------------------------------------------------
# Agent Builder Wizard
# ---------------------------------------------------------------------------


@dataclass
class WizardResult:
    manifest: AgentManifest
    prompt_pack: PromptPackManifest
    prompt_contents: dict[str, str]  # filename → content


class AgentBuilderWizard:
    """Multi-stage interview that produces an AgentManifest + PromptPack."""

    def __init__(self, console: Console) -> None:
        self.console = console

    def run(self) -> WizardResult | None:
        """Run the full interview. Returns WizardResult or None if cancelled."""
        console = self.console
        session = WizardSession(console)

        console.print(
            Panel(
                "[bold cyan]Welcome to the AgentBuilder Wizard![/bold cyan]\n\n"
                "I'll guide you through creating a new agent for SecondBrain.\n"
                "Answer each question or type [bold]skip[/bold] to use the default.",
                title="[bold]Agent Builder[/bold]",
                border_style="cyan",
            )
        )

        # ------------------------------------------------------------------
        # Stage 1: Identity
        # ------------------------------------------------------------------
        console.print("\n[bold blue]— Stage 1: Identity —[/bold blue]")

        name = session.ask(
            "name",
            "What is the agent's name?",
            help="A short, descriptive name (PascalCase or Title Case preferred).",
            example="InventoryCheckAgent",
            required=True,
        )
        if not name:
            console.print("[red]Agent name is required. Cancelling.[/red]")
            return None

        description = session.ask(
            "description",
            "One-line description of what this agent does.",
            example="Checks stock levels and alerts when inventory is low.",
            required=True,
        )
        if not description:
            console.print("[red]Description is required. Cancelling.[/red]")
            return None

        author = session.ask(
            "author",
            "Author (your name or team, optional).",
        )
        version = (
            session.ask(
                "version",
                "Initial version (semver)?",
                default="0.1.0",
            )
            or "0.1.0"
        )

        tags_raw = session.ask_list(
            "tags",
            "Tags (comma-separated, optional).",
            help="Useful for filtering in /agent list.",
            example="inventory, ops, alerts",
        )

        # ------------------------------------------------------------------
        # Stage 2: Behaviour
        # ------------------------------------------------------------------
        console.print("\n[bold blue]— Stage 2: Behaviour —[/bold blue]")

        goal = session.ask(
            "goal",
            "Primary user goal — what outcome does this agent produce?",
            example="Given a product SKU, return current stock level and reorder suggestion.",
        )

        intents_raw = session.ask_list(
            "intents",
            "Supported intents (3–10 keywords, comma-separated).",
            help="These are used for routing and discovery.",
            example="check_stock, reorder_suggestion, inventory_alert",
            required=True,
        )

        # ------------------------------------------------------------------
        # Stage 3: I/O
        # ------------------------------------------------------------------
        console.print("\n[bold blue]— Stage 3: Inputs & Outputs —[/bold blue]")

        inputs_raw = session.ask(
            "inputs",
            "What input fields does the agent need? (format: name:description, comma-separated)",
            example="sku:product SKU code, warehouse_id:optional warehouse filter",
        )
        outputs_raw = session.ask(
            "outputs",
            "What output fields does the agent return? (format: name:description, comma-separated)",
            example="stock_level:current inventory count, reorder_flag:boolean",
        )

        # ------------------------------------------------------------------
        # Stage 4: Guardrails
        # ------------------------------------------------------------------
        console.print("\n[bold blue]— Stage 4: Guardrails —[/bold blue]")

        pii_policy = (
            session.ask(
                "pii_policy",
                "PII handling policy?",
                help="How should this agent handle personal data?",
                example="standard — log nothing identifiable",
                default="standard",
            )
            or "standard"
        )

        refusal_policy = session.ask(
            "refusal_policy",
            "Refusal policy? (what should the agent decline to do)",
            example="Refuse requests to modify inventory records directly.",
        )

        escalation = session.ask(
            "escalation",
            "Who/what to escalate to when agent can't handle a request?",
            example="human_support",
        )

        # ------------------------------------------------------------------
        # Stage 5: Tools / MCP
        # ------------------------------------------------------------------
        console.print("\n[bold blue]— Stage 5: Tools & MCP Servers —[/bold blue]")

        mcp_servers: list[MCPServerRef] = []
        if session.confirm("Does this agent need MCP server tools?", default=False):
            while True:
                server_name = session.ask(
                    "_mcp_server",
                    "MCP server name (or skip/blank to finish)?",
                    help="Must match a server configured in SecondBrain.",
                    example="inventory-mcp",
                )
                if not server_name:
                    break
                tools_raw = session.ask_list(
                    f"_mcp_{server_name}_tools",
                    f"Tools to allow from '{server_name}' (comma-separated, or leave blank for all)?",  # noqa: E501
                    example="get_stock, list_products",
                )
                mcp_servers.append(
                    MCPServerRef(
                        server_name=server_name,
                        tools=tools_raw,
                    )
                )
                if not session.confirm("Add another MCP server?", default=False):
                    break

        local_tools = session.ask_list(
            "local_tools",
            "Local tool names to allow (comma-separated, or skip)?",
            help="Tool names from the SecondBrain tool registry.",
            example="local_search, memory_store",
        )

        # ------------------------------------------------------------------
        # Stage 6: Sub-agents
        # ------------------------------------------------------------------
        console.print("\n[bold blue]— Stage 6: Sub-agents (A2A) —[/bold blue]")

        subagent_children: list[AgentRef] = []
        if session.confirm("Does this agent need helper sub-agents?", default=False):
            while True:
                child_id = session.ask(
                    "_child_agent_id",
                    "Sub-agent ID or slug (or blank to finish)?",
                    example="policy-checker-agent",
                )
                if not child_id:
                    break
                child_role = (
                    session.ask(
                        f"_child_{child_id}_role",
                        f"Role of '{child_id}'?",
                        example="Validates requests against company policy.",
                    )
                    or ""
                )
                child_when = (
                    session.ask(
                        f"_child_{child_id}_when",
                        f"When should '{child_id}' be called?",
                        example="Before placing any reorder to verify budget availability.",
                    )
                    or ""
                )
                subagent_children.append(
                    AgentRef(
                        agent_id=child_id,
                        role=child_role,
                        when_to_call=child_when,
                    )
                )
                if not session.confirm("Add another sub-agent?", default=False):
                    break

        # ------------------------------------------------------------------
        # Stage 7: Memory
        # ------------------------------------------------------------------
        console.print("\n[bold blue]— Stage 7: Memory —[/bold blue]")

        mem_needs_raw = session.ask_list(
            "memory_needs",
            "Memory needs (comma-separated from: short_term, episodic, long_term)?",
            example="short_term, episodic",
        )
        valid_needs = {"short_term", "episodic", "long_term"}
        mem_needs = [n for n in mem_needs_raw if n in valid_needs]

        mem_namespace = session.ask(
            "memory_namespace",
            "Memory namespace (leave blank for agent slug)?",
        )
        mem_retention = session.ask(
            "memory_retention_days",
            "Retention period in days (blank for unlimited)?",
        )
        retention_days: int | None = None
        if mem_retention:
            try:
                retention_days = int(mem_retention)
            except ValueError:
                pass

        # ------------------------------------------------------------------
        # Stage 8: Evaluation
        # ------------------------------------------------------------------
        console.print("\n[bold blue]— Stage 8: Evaluation —[/bold blue]")

        golden_raw = session.ask(
            "golden_tests",
            "Golden test descriptions (comma-separated, 3–5 brief cases)?",
            example="check stock for SKU-001 → returns 150 units, check nonexistent SKU → returns not found",  # noqa: E501
        )
        golden_tests = [t.strip() for t in (golden_raw or "").split(",") if t.strip()]

        smoke_raw = session.ask_list(
            "smoke_checks",
            "Quick smoke checks (comma-separated)?",
            example="agent responds to greeting, returns valid JSON",
        )

        # ------------------------------------------------------------------
        # Stage 9: Prompts
        # ------------------------------------------------------------------
        console.print("\n[bold blue]— Stage 9: Prompts —[/bold blue]")

        console.print(
            "[dim]The wizard will generate a default system prompt. "
            "You can customise it now or edit the files later.[/dim]"
        )

        custom_system = session.ask_multiline(
            "system_prompt_override",
            "Custom system prompt? (blank line to finish, or skip to auto-generate)",
            help="Leave blank to auto-generate from your answers above.",
        )

        custom_instructions = session.ask_multiline(
            "instructions_override",
            "Additional instructions? (blank to auto-generate)",
        )

        # ------------------------------------------------------------------
        # Summary + Confirm
        # ------------------------------------------------------------------
        console.print()
        session.show_summary()

        if not session.confirm("\nCreate this agent?", default=True):
            console.print("[dim]Agent creation cancelled.[/dim]")
            return None

        # ------------------------------------------------------------------
        # Build AgentManifest
        # ------------------------------------------------------------------
        manifest = _build_manifest(
            name=name,
            description=description or "",
            author=author,
            version=version,
            tags=tags_raw,
            intents=intents_raw,
            inputs_raw=inputs_raw,
            outputs_raw=outputs_raw,
            mcp_servers=mcp_servers,
            local_tools=local_tools,
            subagent_children=subagent_children,
            mem_needs=mem_needs,
            mem_namespace=mem_namespace or "",
            retention_days=retention_days,
            golden_tests=golden_tests,
            smoke_checks=smoke_raw,
        )

        # Build prompt texts
        prompt_contents = _build_prompt_contents(
            manifest=manifest,
            goal=goal or description or "",
            pii_policy=pii_policy,
            refusal_policy=refusal_policy or "",
            escalation=escalation or "",
            custom_system=custom_system,
            custom_instructions=custom_instructions,
        )

        prompt_pack = PromptPackManifest(
            pack_id=manifest.prompts.pack_id,
            agent_id=manifest.id,
            version=manifest.version,
            system_path="prompts/system.md",
            instructions_path="prompts/instructions.md",
            examples_path="prompts/examples.md" if "examples" in prompt_contents else None,
            tool_guides_path="prompts/tool_guides.md" if "tool_guides" in prompt_contents else None,
        )

        return WizardResult(
            manifest=manifest,
            prompt_pack=prompt_pack,
            prompt_contents=prompt_contents,
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _parse_kv_pairs(raw: str | None) -> dict[str, str]:
    """Parse 'name:description, name2:description2' into dict."""
    if not raw:
        return {}
    result: dict[str, str] = {}
    for item in raw.split(","):
        item = item.strip()
        if ":" in item:
            k, _, v = item.partition(":")
            result[k.strip()] = v.strip()
        elif item:
            result[item] = ""
    return result


def _build_manifest(
    *,
    name: str,
    description: str,
    author: str | None,
    version: str,
    tags: list[str],
    intents: list[str],
    inputs_raw: str | None,
    outputs_raw: str | None,
    mcp_servers: list[MCPServerRef],
    local_tools: list[str],
    subagent_children: list[AgentRef],
    mem_needs: list[str],
    mem_namespace: str,
    retention_days: int | None,
    golden_tests: list[str],
    smoke_checks: list[str],
) -> AgentManifest:
    memory_needs_typed = [n for n in mem_needs if n in {"short_term", "episodic", "long_term"}]

    return AgentManifest(
        name=name,
        description=description,
        author=author,
        version=version,
        capabilities=CapabilitiesSpec(
            intents=intents,
            tags=tags,
            io_contract=IOContract(
                inputs=_parse_kv_pairs(inputs_raw),
                outputs=_parse_kv_pairs(outputs_raw),
            ),
        ),
        runtime=RuntimeSpec(),
        tools=ToolsSpec(
            mcp_servers=mcp_servers,
            tool_allowlist=local_tools,
        ),
        subagents=SubagentsSpec(
            children=subagent_children,
            a2a_protocol=A2AProtocol(),
        ),
        memory=MemorySpec(
            needs=memory_needs_typed,  # type: ignore[arg-type]
            namespace=mem_namespace,
            retention_days=retention_days,
        ),
        eval=EvalSpec(
            golden_tests=golden_tests,
            smoke=smoke_checks,
        ),
        prompts=PromptsSpec(
            files=PromptFilesSpec(
                system="prompts/system.md",
                instructions="prompts/instructions.md",
            ),
        ),
    )


def _build_prompt_contents(
    *,
    manifest: AgentManifest,
    goal: str,
    pii_policy: str,
    refusal_policy: str,
    escalation: str,
    custom_system: str,
    custom_instructions: str,
) -> dict[str, str]:
    """Generate prompt file contents from wizard answers."""
    intents_list = (
        "\n".join(f"- {i}" for i in manifest.capabilities.intents) or "- (none specified)"
    )
    mcp_list = (
        "\n".join(
            f"- {s.server_name}: {', '.join(s.tools) or 'all tools'}"
            for s in manifest.tools.mcp_servers
        )
        or "- (none)"
    )
    local_list = "\n".join(f"- {t}" for t in manifest.tools.tool_allowlist) or "- (none)"
    subagents_list = (
        "\n".join(
            f"- {c.agent_id} ({c.role}): {c.when_to_call}" for c in manifest.subagents.children
        )
        or "- (none)"
    )

    system = custom_system or (
        f"# {manifest.name}\n\n"
        f"{manifest.description}\n\n"
        f"## Primary Goal\n{goal}\n\n"
        f"## Supported Intents\n{intents_list}\n\n"
        f"## MCP Servers\n{mcp_list}\n\n"
        f"## Local Tools\n{local_list}\n\n"
        f"## Sub-agents\n{subagents_list}\n\n"
        f"## Guardrails\n"
        f"- PII Policy: {pii_policy}\n"
        + (f"- Refusal: {refusal_policy}\n" if refusal_policy else "")
        + (f"- Escalation: {escalation}\n" if escalation else "")
    )

    instructions = custom_instructions or (
        f"# Instructions for {manifest.name}\n\n"
        f"1. Always identify the intent from the user's request.\n"
        f"2. Use available tools to fulfil the request.\n"
        f"3. Respond clearly and concisely.\n"
        f"4. If you cannot handle the request, escalate to: {escalation or 'the user'}.\n"
    )

    contents: dict[str, str] = {
        "prompts/system.md": system,
        "prompts/instructions.md": instructions,
    }

    if manifest.capabilities.io_contract.inputs or manifest.capabilities.io_contract.outputs:
        examples_lines = ["# Example Conversations\n"]
        for intent in manifest.capabilities.intents[:3]:
            examples_lines.append(
                f"## Intent: {intent}\n"
                f"**User:** I need to {intent.replace('_', ' ')}.\n"
                f"**Agent:** (process the request using available tools)\n"
            )
        contents["prompts/examples.md"] = "\n".join(examples_lines)

    if manifest.tools.mcp_servers:
        tool_guide_lines = [
            f"# Tool Guide for {manifest.name}\n",
            "## MCP Servers Available\n",
        ]
        for srv in manifest.tools.mcp_servers:
            tool_guide_lines.append(
                f"### {srv.server_name}\nAllowed tools: {', '.join(srv.tools) or 'all'}\n"
            )
        contents["prompts/tool_guides.md"] = "\n".join(tool_guide_lines)

    return contents
