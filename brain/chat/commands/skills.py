"""Slash command for skill routing control in the chat REPL."""

from __future__ import annotations

from typing import Any

from brain.chat.commands.base import CommandContext


class SkillsCommand:
    """Handle /skills on|off|debug|explain."""

    name = "skills"
    aliases = ("skill",)
    help_text = "Skill routing: /skills on|off|debug|explain"

    def __init__(self, ctx: CommandContext):
        self.ctx = ctx

    @property
    def completions(self) -> dict[str, Any] | None:
        return {"on": None, "off": None, "debug": None, "explain": None, "list": None}

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        console = ctx.console
        args = tokens[1:] if tokens and str(tokens[0]).startswith("/") else tokens
        if not args:
            status = "on" if state.skills_enabled else "off"
            debug = "on" if state.skills_debug else "off"
            console.print(f"Skills routing: [bold]{status}[/bold]  |  debug: [bold]{debug}[/bold]")
            return False

        sub = args[0].lower()

        if sub == "on":
            state.skills_enabled = True
            console.print("[green]Skill routing enabled.[/green]")
        elif sub == "off":
            state.skills_enabled = False
            console.print("[yellow]Skill routing disabled.[/yellow]")
        elif sub == "debug":
            state.skills_debug = not state.skills_debug
            status = "on" if state.skills_debug else "off"
            console.print(f"Skill debug output: [bold]{status}[/bold]")
        elif sub == "explain":
            explain = getattr(state, "last_skill_explain", None)
            if explain is None:
                console.print("[dim]No skill routing data yet (send a message first).[/dim]")
            else:
                selected = explain.get("selected", [])
                if selected:
                    console.print(f"[bold]Selected skills:[/bold] {', '.join(selected)}")
                else:
                    console.print("[dim]No skills were selected for the last turn.[/dim]")
                for d in explain.get("decisions", []):
                    sel_mark = "[green]SELECTED[/green]" if d["selected"] else "[dim]rejected[/dim]"
                    console.print(f"  {sel_mark}  {d['skill_name']}  score={d['score']:.3f}")
                    if d.get("matched_triggers"):
                        console.print(f"    triggers: {d['matched_triggers']}")
                    if d.get("matched_keywords"):
                        console.print(f"    keywords: {d['matched_keywords']}")
                    if d.get("penalties"):
                        console.print(f"    penalties: {d['penalties']}")
        elif sub == "list":
            try:
                repl = getattr(ctx, "_repl", None)
                if repl and hasattr(repl, "_skill_registry"):
                    names = repl._skill_registry.names()
                    if names:
                        console.print(f"[bold]Loaded skills:[/bold] {', '.join(names)}")
                    else:
                        console.print("[dim]No skills loaded.[/dim]")
                else:
                    console.print("[dim]Skill registry not available.[/dim]")
            except Exception:
                console.print("[dim]Could not list skills.[/dim]")
        else:
            console.print(f"[red]Unknown subcommand: {sub}[/red]")
            console.print("Usage: /skills on|off|debug|explain|list")

        return False
