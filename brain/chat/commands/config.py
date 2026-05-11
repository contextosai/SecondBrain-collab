"""Configuration slash commands: web, mode, topk, think, provider, models, model, agent/profile."""

from __future__ import annotations

import difflib
import os
from typing import Any

from rich.table import Table

from brain.agent.thinking import ThinkLevel
from brain.chat.provider_capabilities import (
    capability_summary,
    print_state_provider_warnings,
    provider_capability,
    provider_capability_rows,
    provider_detail_panel,
)
from brain.policies import PermissionMode, approval_mode_for_permission, parse_mode_token
from brain.providers.provider_registry import get_provider_spec
from brain.providers.setup_hints import provider_preflight_messages

from .base import CommandContext


class WebCommand:
    name = "web"
    aliases: tuple[str, ...] = ()
    help_text = "/web on|off|auto"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {"on": None, "off": None, "auto": None}

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        if len(tokens) != 2 or tokens[1] not in {"on", "off", "auto"}:
            ctx.console.print("[red]Usage:[/red] /web on|off|auto")
            return False
        state.web_mode = tokens[1]
        ctx.event_log.update_chat_session_web_mode(state.session_id, state.web_mode)
        _refresh_system_prompt(state, ctx)
        ctx.console.print(f"[green]Web mode set to {state.web_mode}[/green]")
        print_state_provider_warnings(ctx.console, state, ctx.harness)
        return False


class ModeCommand:
    name = "mode"
    aliases: tuple[str, ...] = ()
    help_text = "/mode <ask|plan|auto_edit|bypass|read_only|safe|full>"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {
            "ask": None,
            "plan": None,
            "auto_edit": None,
            "bypass": None,
            "read_only": None,
            "safe": None,
            "full": None,
        }

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        if len(tokens) != 2:
            ctx.console.print(
                "[red]Usage:[/red] /mode <ask|plan|auto_edit|bypass|read_only|safe|full>"
            )
            return False
        try:
            new_mode = parse_mode_token(tokens[1])
        except ValueError:
            ctx.console.print(
                "[red]Usage:[/red] /mode <ask|plan|auto_edit|bypass|read_only|safe|full>"
            )
            return False
        state.permission_mode = new_mode
        ctx.tools.set_permission_mode(new_mode)
        _refresh_system_prompt(state, ctx)
        approval_mode = approval_mode_for_permission(new_mode)
        suffix = " (bypass enabled)" if new_mode == PermissionMode.BYPASS else ""
        ctx.console.print(
            f"[green]Permission mode set to {new_mode.value}[/green] "
            f"[dim](approval={approval_mode.value}{suffix})[/dim]"
        )
        return False


class TopkCommand:
    name = "topk"
    aliases: tuple[str, ...] = ()
    help_text = "/topk <n>"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        if len(tokens) != 2:
            ctx.console.print("[red]Usage:[/red] /topk <1-50>")
            return False
        try:
            value = int(tokens[1])
        except ValueError:
            ctx.console.print("[red]topk must be an integer.[/red]")
            return False
        if value < 1 or value > 50:
            ctx.console.print("[red]topk must be between 1 and 50.[/red]")
            return False
        state.top_k = value
        ctx.console.print(f"[green]Top-k set to {state.top_k}[/green]")
        return False


class ThinkCommand:
    name = "think"
    aliases: tuple[str, ...] = ()
    help_text = "/think <off|low|medium|high>"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {"off": None, "low": None, "medium": None, "high": None}

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        if len(tokens) != 2:
            ctx.console.print("[red]Usage:[/red] /think <off|low|medium|high>")
            return False
        level = tokens[1].lower().strip()
        if level not in {"off", "low", "medium", "high"}:
            ctx.console.print("[red]Usage:[/red] /think <off|low|medium|high>")
            return False
        ctx.harness._thinking.config.level = ThinkLevel.from_string(level)
        current = ctx.harness._thinking.config.level.value
        # Auto-toggle thinking trace display when think level changes
        from brain.agent.callbacks import TerminalCallbacks

        cb = ctx.harness.callbacks
        if isinstance(cb, TerminalCallbacks):
            cb.show_thinking = level != "off"
            cb.show_reflection = level in {"medium", "high"}
        ctx.console.print(f"[green]Think level set to {current}[/green]")
        print_state_provider_warnings(ctx.console, state, ctx.harness)
        return False


class VerboseCommand:
    """Toggle display verbosity for steps, thinking, and reflection."""

    name = "verbose"
    aliases: tuple[str, ...] = ("v",)
    help_text = "/verbose [off|normal|full] — toggle step/thinking display"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {"off": None, "normal": None, "full": None}

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        from brain.agent.callbacks import CompositeCallbacks, TerminalCallbacks

        cb = ctx.harness.callbacks
        # Unwrap CompositeCallbacks to find TerminalCallbacks
        if isinstance(cb, CompositeCallbacks):
            for inner in cb._callbacks:
                if isinstance(inner, TerminalCallbacks):
                    cb = inner
                    break
        if not isinstance(cb, TerminalCallbacks):
            ctx.console.print(
                "[yellow]Verbose mode not available (no terminal callbacks).[/yellow]"
            )
            return False

        if len(tokens) < 2:
            # Cycle: normal -> full -> off -> normal
            cycle = {
                TerminalCallbacks.VERBOSE_NORMAL: TerminalCallbacks.VERBOSE_FULL,
                TerminalCallbacks.VERBOSE_FULL: TerminalCallbacks.VERBOSE_OFF,
                TerminalCallbacks.VERBOSE_OFF: TerminalCallbacks.VERBOSE_NORMAL,
            }
            new_mode = cycle.get(cb.verbose_mode, TerminalCallbacks.VERBOSE_NORMAL)
        else:
            new_mode = tokens[1].lower().strip()

        if new_mode not in {
            TerminalCallbacks.VERBOSE_OFF,
            TerminalCallbacks.VERBOSE_NORMAL,
            TerminalCallbacks.VERBOSE_FULL,
        }:
            ctx.console.print("[red]Usage:[/red] /verbose [off|normal|full]")
            return False

        cb.set_verbose(new_mode)
        labels = {
            TerminalCallbacks.VERBOSE_OFF: "off (spinner only)",
            TerminalCallbacks.VERBOSE_NORMAL: "normal (tool calls)",
            TerminalCallbacks.VERBOSE_FULL: "full (tools + thinking + reflection)",
        }
        ctx.console.print(f"[green]Verbose:[/green] {labels[new_mode]}")
        return False


class ProviderCommand:
    name = "provider"
    aliases: tuple[str, ...] = ()
    help_text = "/provider [name] [model]"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        from brain.providers.router import _KNOWN_PROVIDERS

        return {name: None for name in sorted(_KNOWN_PROVIDERS)}

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        if len(tokens) == 1:
            ctx.console.print(provider_detail_panel(provider_capability(state.provider_name)))
            print_state_provider_warnings(ctx.console, state, ctx.harness)
            rows = provider_capability_rows(chat_only=True)
            available = ", ".join(str(row.get("name") or row.get("provider")) for row in rows)
            ctx.console.print(
                f"[bold]Current provider:[/bold] {state.provider_name} ({state.model})\n"
                "[bold]Usage:[/bold] /provider <name> [model]\n"
                f"[bold]Available:[/bold] {available}\n"
                "[dim]Use /providers for the full capability matrix.[/dim]"
            )
            return False
        target_provider = tokens[1].strip().lower()
        target_model = " ".join(tokens[2:]).strip() if len(tokens) > 2 else None
        _switch_provider(state, ctx, target_provider, target_model)
        return False


class ModelsCommand:
    name = "models"
    aliases: tuple[str, ...] = ()
    help_text = "/models [provider]"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        from brain.providers.router import _KNOWN_PROVIDERS

        return {name: None for name in sorted(_KNOWN_PROVIDERS)}

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        import brain.chat.repl as _repl_mod

        list_provider_models = _repl_mod.list_provider_models

        target_provider = state.provider_name
        if len(tokens) > 2:
            ctx.console.print("[red]Usage:[/red] /models [provider]")
            return False
        if len(tokens) == 2:
            target_provider = tokens[1].strip().lower()
        catalog = list_provider_models(
            target_provider,
            current_model=state.model if target_provider == state.provider_name else None,
            timeout_s=12,
        )
        current = state.model if target_provider == state.provider_name else None
        _render_model_catalog(
            ctx,
            catalog.provider,
            catalog.models,
            catalog.error,
            current,
            source=catalog.source,
        )
        return False


class ModelCommand:
    name = "model"
    aliases: tuple[str, ...] = ()
    help_text = "/model [--force] <name>"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {"--force": None}

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        import brain.chat.repl as _repl_mod

        list_provider_models = _repl_mod.list_provider_models

        if len(tokens) == 1:
            ctx.console.print(
                f"[bold]Current model:[/bold] {state.model}\n"
                "Usage: /model [--force] <model-name>\n"
                "Use /models to discover provider models."
            )
            return False
        force_set = False
        model_args = tokens[1:]
        if model_args and model_args[0] == "--force":
            force_set = True
            model_args = model_args[1:]

        model_name = " ".join(model_args).strip()
        if not model_name:
            ctx.console.print("[red]Usage:[/red] /model [--force] <model-name>")
            return False

        spec = get_provider_spec(state.provider_name)
        should_validate = bool(spec and spec.supports_model_discovery)
        if should_validate and not force_set:
            catalog = list_provider_models(
                state.provider_name,
                current_model=state.model,
                timeout_s=12,
            )
            if catalog.error:
                ctx.console.print(
                    f"[yellow]Model discovery warning:[/yellow] {catalog.error}\n"
                    "Proceeding without strict validation. Use /models to retry."
                )
            elif catalog.models and model_name not in set(catalog.models):
                suggestions = difflib.get_close_matches(model_name, catalog.models, n=3, cutoff=0.6)
                ctx.console.print(
                    f"[red]Model '{model_name}' is not in discovered {state.provider_name} models.[/red]"  # noqa: E501
                )
                if suggestions:
                    ctx.console.print(f"[dim]Did you mean:[/dim] {', '.join(suggestions)}")
                ctx.console.print(
                    "Use /models to list available models or /model --force <name> to override."
                )
                return False

        if force_set:
            ctx.console.print("[yellow]Forcing model override without catalog validation.[/yellow]")

        updated = _set_runtime_model(ctx, model_name)
        if not updated:
            ctx.console.print("[red]Unable to switch model for current provider runtime.[/red]")
            return False
        state.model = model_name
        # Propagate active model to tool registry
        if hasattr(ctx.tools, "active_model"):
            ctx.tools.active_model = model_name
        ctx.session_store.upsert_metadata(
            session_id=state.session_id,
            provider=state.provider_name,
            model=state.model,
            web_mode=state.web_mode,
        )
        ctx.console.print(f"[green]Model set to {state.model}[/green]")
        print_state_provider_warnings(ctx.console, state, ctx.harness)
        return False


class AgentProfileCommand:
    name = "agent"
    aliases: tuple[str, ...] = ("profile",)
    help_text = "/agent <profile|build|list|info|run|prompts>"

    # AgentBuilder subcommands are intercepted and delegated
    _BUILDER_SUBCOMMANDS = frozenset({"build", "list", "info", "run", "prompts"})

    def __init__(self, ctx: CommandContext) -> None:
        self._ctx = ctx

    @property
    def completions(self) -> dict[str, Any] | None:
        profile_nodes = {name: None for name in sorted(self._ctx.settings.agents.profiles.keys())}
        builder_nodes: dict[str, Any] = {
            "build": None,
            "list": {"--tag": None, "--intent": None, "--all": None},
            "info": None,
            "run": {"--payload-json": None},
            "prompts": None,
        }
        return {**profile_nodes, **builder_nodes}

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        cmd = tokens[0].lower()
        if cmd in {"/agent", "agent"} and len(tokens) >= 2 and tokens[1].lower() == "profile":
            profile_parts = tokens[2:]
        else:
            profile_parts = tokens[1:]

        # Delegate AgentBuilder subcommands
        if profile_parts and profile_parts[0].lower() in self._BUILDER_SUBCOMMANDS:
            from .agent_builder import AgentCommand

            builder = AgentCommand(ctx)
            return builder.handle(tokens, state, ctx)

        if not profile_parts:
            available = ", ".join(sorted(ctx.settings.agents.profiles.keys()))
            ctx.console.print(
                f"[bold]Current profile:[/bold] {state.agent_profile}\n"
                f"[bold]Available:[/bold] {available}"
            )
            ctx.console.print("Usage: /agent <profile>  (alias: /profile <profile>)")
            return False

        profile_name = " ".join(profile_parts).strip()
        profile = ctx.settings.agents.profiles.get(profile_name)
        if profile is None:
            available = ", ".join(sorted(ctx.settings.agents.profiles.keys()))
            ctx.console.print(f"[red]Unknown profile:[/red] {profile_name}")
            ctx.console.print(f"Available: {available}")
            return False

        try:
            _switch_agent_profile(profile_name, state, ctx)
        except Exception as exc:
            ctx.console.print(f"[red]Failed to switch profile:[/red] {exc}")
            return False

        current = ctx.harness._thinking.config.level.value
        ctx.console.print(
            f"[green]Agent profile set to {profile_name}[/green]\n"
            f"[dim]web={state.web_mode}, top_k={state.top_k}, think={current}, "
            f"steps={ctx.harness.max_steps}, timeout={ctx.harness.timeout_s}s[/dim]"
        )
        print_state_provider_warnings(ctx.console, state, ctx.harness)
        return False


# ---------------------------------------------------------------------------
# Shared helpers (used by config commands and repl.py)
# ---------------------------------------------------------------------------


def _refresh_system_prompt(state: Any, ctx: CommandContext) -> None:
    from brain.agent.prompts import PromptBuilder

    prompt_builder = PromptBuilder(
        settings=ctx.settings,
        tools_registry=ctx.tools,
        db_path=ctx.settings.paths.db_path,
    )
    ctx.harness._system_prompt = prompt_builder.build(
        profile_name=state.agent_profile,
        web_mode=state.web_mode,
        permission_mode=state.permission_mode,
    )


def _get_provider_model(provider: Any) -> str | None:
    """Read model name from a provider, handling both .model and .model_id attributes."""
    wrapped = getattr(provider, "_provider", None)
    if wrapped is not None:
        nested_model = _get_provider_model(wrapped)
        if nested_model:
            return nested_model
    return getattr(provider, "model", None) or getattr(provider, "model_id", None)


def _set_provider_model(provider: Any, model_name: str) -> bool:
    """Write model name to a provider, handling both .model and .model_id attributes."""
    wrapped = getattr(provider, "_provider", None)
    if wrapped is not None and _set_provider_model(wrapped, model_name):
        return True
    if hasattr(provider, "model"):
        setattr(provider, "model", model_name)
        return True
    if hasattr(provider, "model_id"):
        setattr(provider, "model_id", model_name)
        return True
    return False


def _set_runtime_model(ctx: CommandContext, model_name: str) -> bool:
    provider = ctx.harness.provider
    if hasattr(provider, "providers"):
        changed = any(_set_provider_model(child, model_name) for child in provider.providers)
        return changed
    return _set_provider_model(provider, model_name)


def _configured_provider_model(provider_name: str) -> str | None:
    spec = get_provider_spec(provider_name)
    if spec is None:
        return None
    if spec.model_env:
        value = str(os.environ.get(spec.model_env, "")).strip()
        if value:
            return value
    default_model = str(spec.default_model or "").strip()
    return default_model or None


def _switch_provider(
    state: Any, ctx: CommandContext, provider_name: str, model_name: str | None
) -> None:
    import brain.chat.repl as _repl_mod

    make_provider = _repl_mod.make_provider
    preflight_messages = provider_preflight_messages(provider_name)
    if preflight_messages:
        ctx.console.print(f"[red]{preflight_messages[0]}[/red]")
        for line in preflight_messages[1:]:
            ctx.console.print(line)
        return

    try:
        new_provider = make_provider(provider_name, model_name or None)
    except Exception as exc:
        ctx.console.print(f"[red]Failed to switch provider:[/red] {exc}")
        return

    current = ctx.harness.provider
    if hasattr(current, "providers"):
        ctx.console.print(
            "[dim]Failover chain replaced with single provider for this session.[/dim]"
        )

    ctx.harness.provider = new_provider
    state.provider_name = provider_name
    resolved_model = (
        _get_provider_model(new_provider)
        or model_name
        or _configured_provider_model(provider_name)
        or ""
    )
    state.model = str(resolved_model)
    # Propagate active provider to tool registry so tools use the right LLM
    if hasattr(ctx.tools, "active_provider_name"):
        ctx.tools.active_provider_name = provider_name
        ctx.tools.active_model = state.model
    ctx.session_store.upsert_metadata(
        session_id=state.session_id,
        provider=state.provider_name,
        model=state.model,
        web_mode=state.web_mode,
    )
    suffix = f" ({state.model})" if state.model else ""
    ctx.console.print(f"[green]Provider switched to {state.provider_name}{suffix}[/green]")
    ctx.console.print(provider_detail_panel(provider_capability(state.provider_name)))
    print_state_provider_warnings(ctx.console, state, ctx.harness)


def _switch_agent_profile(profile_name: str, state: Any, ctx: CommandContext) -> None:
    from brain.agent.tools import AgentToolRegistry

    profile = ctx.settings.agents.profiles[profile_name]

    rebuilt_tools = AgentToolRegistry(
        settings=ctx.settings,
        retriever=ctx.tools.retriever,
        event_log=ctx.tools.event_log,
        vector_store=ctx.tools.vector_store,
        file_hash_store=ctx.tools.file_hash_store,
        web_search_client=ctx.tools.web_search_client,
        subagent_registry=ctx.tools._subagent_registry,
        harness_factory=ctx.tools._harness_factory,
        permission_mode=state.permission_mode,
        enabled_tool_sets=profile.tool_sets,
        skill_roots=list(getattr(ctx.tools, "_skill_roots", [])),
    )

    ctx.tools = rebuilt_tools
    ctx.harness.tools = rebuilt_tools
    state.enabled_tool_sets = rebuilt_tools.enabled_tool_sets

    state.agent_profile = profile_name
    state.top_k = profile.top_k
    state.web_mode = profile.web_mode
    ctx.harness.max_steps = profile.max_steps
    ctx.harness.timeout_s = profile.timeout_s
    ctx.harness._thinking.config.level = ThinkLevel.from_string(profile.think_level)

    ctx.event_log.update_chat_session_web_mode(state.session_id, state.web_mode)
    ctx.session_store.upsert_metadata(
        session_id=state.session_id,
        provider=state.provider_name,
        model=state.model,
        web_mode=state.web_mode,
    )
    _refresh_system_prompt(state, ctx)


def _render_model_catalog(
    ctx: CommandContext,
    provider: str,
    models: list[str],
    error: str | None,
    current_model: str | None,
    *,
    source: str = "unknown",
) -> None:
    ctx.console.print(f"[bold]Provider:[/bold] {provider}")
    ctx.console.print(f"[bold]Source:[/bold] {source}")
    row = provider_capability(provider)
    ctx.console.print(
        f"[bold]Capabilities:[/bold] {row.get('family', 'unknown')} · {row.get('default_model') or '-'}"  # noqa: E501
    )
    if error:
        ctx.console.print(f"[yellow]Model discovery warning:[/yellow] {error}")
    if not models:
        ctx.console.print("[dim]No models discovered.[/dim]")
        return
    table = Table(title=f"Available Models ({provider})")
    table.add_column("Model", style="cyan")
    table.add_column("Current", style="green")
    for model_name in models:
        marker = "yes" if current_model and model_name == current_model else ""
        table.add_row(model_name, marker)
    ctx.console.print(table)


# ---------------------------------------------------------------------------
# New Gemini-CLI-inspired commands
# ---------------------------------------------------------------------------


class VimCommand:
    """/vim — toggle vi input mode in the prompt."""

    name = "vim"
    aliases: tuple[str, ...] = ()
    help_text = "/vim [on|off]"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {"on": None, "off": None}

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        try:
            from prompt_toolkit.enums import EditingMode
        except ImportError:
            ctx.console.print("[yellow]prompt_toolkit not available.[/yellow]")
            return False

        # Determine desired state
        if len(tokens) >= 2:
            arg = tokens[1].lower()
            if arg == "on":
                new_mode = True
            elif arg == "off":
                new_mode = False
            else:
                ctx.console.print("[red]Usage:[/red] /vim [on|off]")
                return False
        else:
            # Toggle
            current = getattr(state, "vim_mode", False)
            new_mode = not current

        state.vim_mode = new_mode

        # Apply to the live PromptSession if accessible via repl
        repl = getattr(ctx, "repl", None)
        pt_session = getattr(repl, "_pt_session", None) if repl else None
        if pt_session is not None:
            pt_session.editing_mode = EditingMode.VI if new_mode else EditingMode.EMACS

        label = "on" if new_mode else "off"
        ctx.console.print(f"[green]Vim mode {label}[/green]")
        return False


# Rich theme presets -------------------------------------------------------

_THEMES: dict[str, dict[str, str]] = {
    "default": {},
    "dark": {
        "repr.str": "bold bright_green",
        "markdown.h1": "bold bright_cyan",
        "markdown.h2": "bold cyan",
        "rule.line": "bright_black",
        "prompt": "bold bright_green",
    },
    "monokai": {
        "repr.str": "bold #e6db74",
        "markdown.h1": "bold #f92672",
        "markdown.h2": "#66d9ef",
        "rule.line": "#75715e",
        "prompt": "bold #a6e22e",
    },
    "solarized": {
        "repr.str": "bold #859900",
        "markdown.h1": "bold #268bd2",
        "markdown.h2": "#2aa198",
        "rule.line": "#586e75",
        "prompt": "bold #2aa198",
    },
}


class ThemeCommand:
    """/theme — switch visual colour theme at runtime."""

    name = "theme"
    aliases: tuple[str, ...] = ()
    help_text = "/theme [default|dark|monokai|solarized]"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {k: None for k in _THEMES}

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        if len(tokens) == 1:
            names = ", ".join(_THEMES)
            ctx.console.print(f"Available themes: {names}\nUsage: /theme <name>")
            return False

        name = tokens[1].lower()
        if name not in _THEMES:
            ctx.console.print(f"[red]Unknown theme:[/red] {name}. Available: {', '.join(_THEMES)}")
            return False

        try:
            from rich.theme import Theme

            theme_styles = _THEMES[name]
            theme = Theme(theme_styles) if theme_styles else Theme({})
            ctx.console.push_theme(theme)
        except Exception as exc:
            ctx.console.print(f"[yellow]Theme apply warning:[/yellow] {exc}")
            return False

        ctx.console.print(f"[green]Theme set to {name}[/green]")
        # Persist in session state for reference
        if hasattr(state, "theme"):
            state.theme = name
        return False


class SettingsCommand:
    """/settings — show all active session configuration in one panel."""

    name = "settings"
    aliases: tuple[str, ...] = ()
    help_text = "/settings"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return None

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        from rich.panel import Panel
        from rich.table import Table

        think_level = ctx.harness._thinking.config.level.value
        max_steps = getattr(ctx.harness, "max_steps", "?")
        timeout_s = getattr(ctx.harness, "timeout_s", "?")
        auto_compact = getattr(ctx, "auto_compact", False)
        workspace_dirs = getattr(state, "workspace_dirs", [])
        vim_mode = getattr(state, "vim_mode", False)
        theme = getattr(state, "theme", "default")
        provider_row = provider_capability(state.provider_name)

        table = Table(show_header=False, box=None, padding=(0, 2))
        table.add_column("Setting", style="cyan", min_width=22)
        table.add_column("Value", style="white")

        table.add_row("Session", state.session_id)
        table.add_row("Provider", state.provider_name)
        table.add_row("Model", state.model)
        table.add_row("Provider family", str(provider_row.get("family", "unknown")))
        table.add_row("Capability summary", capability_summary(provider_row))
        table.add_row("Permission mode", state.permission_mode.value)
        table.add_row("Web search", state.web_mode)
        table.add_row("Top-k retrieval", str(state.top_k))
        table.add_row("Think level", think_level)
        table.add_row("Agent profile", state.agent_profile)
        table.add_row("Max steps", str(max_steps))
        table.add_row("Timeout (s)", str(timeout_s))
        table.add_row("Auto-compact", "on" if auto_compact else "off")
        table.add_row("Antahkarana", "on" if state.antahkarana_enabled else "off")
        table.add_row("Vim mode", "on" if vim_mode else "off")
        table.add_row("Theme", theme)
        if workspace_dirs:
            table.add_row("Workspace dirs", "\n".join(str(d) for d in workspace_dirs))

        ctx.console.print(Panel(table, title="Session Settings", border_style="cyan"))
        ctx.console.print(
            "[dim]Change settings: /mode /web /topk /think /provider /model /vim /theme /directory[/dim]"  # noqa: E501
        )
        return False


class DirectoryCommand:
    """/directory — manage additional workspace directories for context."""

    name = "directory"
    aliases: tuple[str, ...] = ("dir",)
    help_text = "/directory [add <path>|remove <path>|list|clear]"

    def __init__(self, ctx: CommandContext) -> None:
        pass

    @property
    def completions(self) -> dict[str, Any] | None:
        return {"add": None, "remove": None, "list": None, "clear": None}

    def handle(self, tokens: list[str], state: Any, ctx: CommandContext) -> bool:
        from pathlib import Path

        # Ensure workspace_dirs exists on state
        if not hasattr(state, "workspace_dirs"):
            state.workspace_dirs = []

        if len(tokens) == 1 or tokens[1].lower() == "list":
            if not state.workspace_dirs:
                ctx.console.print("[dim]No extra workspace directories configured.[/dim]")
                ctx.console.print("[dim]Use /directory add <path> to add one.[/dim]")
            else:
                ctx.console.print("[bold]Workspace directories:[/bold]")
                for i, d in enumerate(state.workspace_dirs, 1):
                    ctx.console.print(f"  {i}. {d}")
            return False

        sub = tokens[1].lower()

        if sub == "clear":
            state.workspace_dirs.clear()
            ctx.console.print("[green]Workspace directories cleared.[/green]")
            return False

        if sub == "add":
            if len(tokens) < 3:
                ctx.console.print("[red]Usage:[/red] /directory add <path>")
                return False
            raw = " ".join(tokens[2:])
            p = Path(raw).expanduser().resolve()
            if not p.exists():
                ctx.console.print(f"[red]Path does not exist:[/red] {p}")
                return False
            if not p.is_dir():
                ctx.console.print(f"[red]Not a directory:[/red] {p}")
                return False
            str_p = str(p)
            if str_p in state.workspace_dirs:
                ctx.console.print(f"[yellow]Already in workspace:[/yellow] {p}")
                return False
            state.workspace_dirs.append(str_p)
            ctx.console.print(f"[green]Added workspace directory:[/green] {p}")
            ctx.console.print("[dim]Use /ingest to index this directory for retrieval.[/dim]")
            return False

        if sub == "remove":
            if len(tokens) < 3:
                ctx.console.print("[red]Usage:[/red] /directory remove <path>")
                return False
            raw = " ".join(tokens[2:])
            p = Path(raw).expanduser().resolve()
            str_p = str(p)
            if str_p in state.workspace_dirs:
                state.workspace_dirs.remove(str_p)
                ctx.console.print(f"[green]Removed:[/green] {p}")
            else:
                ctx.console.print(f"[yellow]Not in workspace:[/yellow] {p}")
            return False

        ctx.console.print("[red]Usage:[/red] /directory [add <path>|remove <path>|list|clear]")
        return False
