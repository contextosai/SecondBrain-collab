"""Chat and prompt commands."""

import copy
import os
import time
import uuid
import warnings
from pathlib import Path
from typing import Any, Callable, Literal, Optional

import typer
from rich.console import Console
from rich.panel import Panel

from brain.agent import AgentHarness, AgentToolRegistry, LaneManager, SubAgentRegistry
from brain.agent.governance import build_governance_gate
from brain.agent.prompts import PromptBuilder, resolve_system_prompt_template
from brain.agent.subagent_store import SubAgentStore
from brain.chat import ChatRepl
from brain.chat.health_policy import ChatHealthPolicy
from brain.chat.io import TextChatIO
from brain.chat.modes import (
    CONVERSATION_MODE_VALUES,
    MACHINE_OUTPUT_FORMATS,
    ConversationMode,
    mode_instruction_context,
    resolve_chat_mode,
    resolve_codex_cli_aliases,
)
from brain.chat.plan_context import build_plan_grounding_context
from brain.cli._factory import (
    _ensure_initialized,
    console,
    get_autonomous_research_learner,
    get_event_log,
    get_file_hash_store,
    get_retriever,
    get_runtime_decision_store,
    get_vector_store,
)
from brain.memory import (
    MemoryExtractor,
    MemoryPolicy,
    MemoryRetriever,
    MemorySemanticIndex,
    MemoryStore,
)
from brain.policies import PermissionMode, resolve_execution_mode
from brain.prompts import PromptStore
from brain.prompts.hashing import stable_render_hash
from brain.providers import make_provider, make_provider_chain
from brain.providers.huggingface import DEFAULT_HF_MODEL as _DEFAULT_HF_MODEL
from brain.providers.ollama import DEFAULT_OLLAMA_MODEL as _DEFAULT_OLLAMA_MODEL
from brain.providers.provider_registry import provider_specs
from brain.providers.setup_hints import provider_preflight_messages, provider_setup_hint
from brain.runtime import DelegationBudget, ToolCallBudget
from brain.skills import resolve_skill_roots
from brain.voice.io import VoiceIO
from brain.voice.runtime import persist_voice_runtime_config, resolve_voice_runtime_config
from brain.web import ADKSearchClient

warnings.filterwarnings(
    "ignore",
    message=r"\[EXPERIMENTAL\] feature FeatureName\.PLUGGABLE_AUTH is enabled\.",
    category=UserWarning,
    module=r"google\.adk\.features\._feature_decorator",
)

# Maps provider name → (env-var-key, built-in default model).
_PROVIDER_ENV_DEFAULTS: dict[str, tuple[str, str]] = {
    name: (spec.model_env or "", spec.default_model or "")
    for name, spec in provider_specs().items()
}
_PROVIDER_ENV_DEFAULTS["huggingface"] = ("SB_HF_MODEL", _DEFAULT_HF_MODEL)
_PROVIDER_ENV_DEFAULTS["hf"] = ("SB_HF_MODEL", _DEFAULT_HF_MODEL)
_PROVIDER_ENV_DEFAULTS["ollama"] = ("SB_OLLAMA_MODEL", _DEFAULT_OLLAMA_MODEL)


class _LazyVectorStoreProxy:
    def __init__(self, retriever_proxy: "_LazyRetrieverProxy") -> None:
        self._retriever_proxy = retriever_proxy

    def _resolve(self) -> Any:
        return self._retriever_proxy._resolve().vector_store

    def __getattr__(self, name: str) -> Any:
        return getattr(self._resolve(), name)


class _LazyRetrieverProxy:
    def __init__(self, factory: Callable[[], Any]) -> None:
        self._factory = factory
        self._instance: Any | None = None
        self.vector_store = _LazyVectorStoreProxy(self)

    def _resolve(self) -> Any:
        if self._instance is None:
            self._instance = self._factory()
        return self._instance

    def __getattr__(self, name: str) -> Any:
        return getattr(self._resolve(), name)


def _initial_model_override(
    *, requested_provider: str | None, resolved_provider: str, settings
) -> str | None:
    default_provider = settings.chat.default_provider or "openai"
    if requested_provider is None or resolved_provider == default_provider:
        return settings.chat.default_model
    return None


def _provider_preflight(provider: str, model: str, console: "Console") -> None:  # type: ignore[name-defined]
    """Run pre-REPL sanity checks for the chosen provider.

    Raises ``typer.Exit(1)`` on failure so the user gets a clear error
    before the REPL starts rather than a cryptic traceback mid-session.
    """
    preflight_messages = provider_preflight_messages(provider)
    if preflight_messages:
        console.print(f"[red]{preflight_messages[0]}[/red]")
        for line in preflight_messages[1:]:
            if line.startswith(".venv/bin/"):
                console.print(f"[cyan]{line}[/cyan]")
            else:
                console.print(line)
        raise typer.Exit(1)

    if provider in ("huggingface", "hf"):
        console.print(f"[dim]HuggingFace model: {model}[/dim]")
        console.print(
            "[dim]Note: model will be downloaded from HuggingFace Hub on first use.[/dim]"
        )
    elif provider == "ollama":
        console.print(f"[dim]Ollama model: {model}[/dim]")


def register(app: typer.Typer) -> None:
    @app.command()
    def chat(
        session: Optional[str] = typer.Option(
            None, "--session", help="Existing session id to continue"
        ),
        project_id: Optional[str] = typer.Option(
            None,
            "--project",
            help="Project workspace id whose instructions and knowledge should scope this chat",
        ),
        resume: bool = typer.Option(
            False,
            "--resume",
            help="Resume the most recently active chat session",
        ),
        resume_index: Optional[int] = typer.Option(
            None,
            "--resume-index",
            min=1,
            help="Resume the Nth most recently active chat session (1 = latest)",
        ),
        agent_profile: Optional[str] = typer.Option(
            None,
            "--agent-profile",
            help="Agent profile to use (see `sb agents list`)",
        ),
        provider: Optional[str] = typer.Option(
            None,
            "--provider",
            help="LLM provider name (default from config; use `sb models --provider <name>` to inspect availability)",  # noqa: E501
        ),
        model: Optional[str] = typer.Option(
            None, "--model", help="Provider model name (default from config)"
        ),
        web: Optional[Literal["on", "off", "auto"]] = typer.Option(
            None,
            "--web",
            help="Web mode override (defaults from agent profile)",
        ),
        tool_set: Optional[list[str]] = typer.Option(
            None,
            "--tool-set",
            help="Enable only selected modular tool sets (repeatable)",
        ),
        skill_root: Optional[list[Path]] = typer.Option(
            None,
            "--skill-root",
            help="Skill root directory for dynamic runtime tools (repeatable, defaults to ./skills)",  # noqa: E501
        ),
        include_codex_home_skills: bool = typer.Option(
            False,
            "--include-codex-home-skills/--no-include-codex-home-skills",
            help="Also load dynamic skill tools from $CODEX_HOME/skills",
        ),
        topk: Optional[int] = typer.Option(None, "--topk", help="Retrieval top-k override"),
        show_citations: bool = typer.Option(
            True, "--show-citations/--hide-citations", help="Show citations in output"
        ),
        save_transcript: bool = typer.Option(
            False, "--save-transcript", help="Save transcript at exit"
        ),
        permission_mode: Optional[str] = typer.Option(
            None,
            "--permission-mode",
            help="Permission mode for chat tools: ask|plan|auto_edit|bypass",
        ),
        sandbox: Optional[str] = typer.Option(
            None,
            "--sandbox",
            "-s",
            help="Codex-compatible sandbox alias: read-only|workspace-write|danger-full-access",
        ),
        chat_mode: Optional[str] = typer.Option(
            None,
            "--chat-mode",
            help=f"Conversation mode: {'|'.join(CONVERSATION_MODE_VALUES)}",
        ),
        approval_mode: Optional[str] = typer.Option(
            None,
            "--approval-mode",
            help="Approval mode alias for chat tools: read_only|safe|full",
        ),
        ask_for_approval: Optional[str] = typer.Option(
            None,
            "--ask-for-approval",
            "-a",
            help="Codex-compatible approval alias: untrusted|on-request|on-failure|never",
        ),
        think_level: Optional[str] = typer.Option(
            None,
            "--think-level",
            help="Thinking intensity override: off, low, medium, high",
        ),
        max_steps: Optional[int] = typer.Option(
            None, "--max-steps", help="Max tool-calling steps override"
        ),
        timeout_s: Optional[int] = typer.Option(
            None, "--timeout-s", help="Turn timeout seconds override"
        ),
        reflect_every: int = typer.Option(
            0,
            "--reflect-every",
            help="Reflect every N turns (0 = never)",
        ),
        stream: Optional[bool] = typer.Option(
            None,
            "--stream/--no-stream",
            help="Enable streaming responses (defaults to config)",
        ),
        voice_mode: Optional[Literal["push-to-talk", "vad", "hot-mic", "wake-word"]] = typer.Option(
            None,
            "--voice-mode",
            help="Voice input mode: push-to-talk|vad|hot-mic|wake-word",
        ),
        vad: Optional[Literal["webrtcvad", "energy"]] = typer.Option(
            None,
            "--vad",
            help="VAD engine: webrtcvad|energy",
        ),
        vad_silence_stop_ms: Optional[int] = typer.Option(
            None,
            "--vad-silence-stop-ms",
            min=200,
            max=4000,
            help="Milliseconds of trailing silence before ending voice capture.",
        ),
        stream_speak: Optional[bool] = typer.Option(
            None,
            "--stream-speak/--no-stream-speak",
            help="Speak assistant output incrementally while tokens stream.",
        ),
        barge_in: Optional[bool] = typer.Option(
            None,
            "--barge-in/--no-barge-in",
            help="Interrupt TTS immediately when speech is detected.",
        ),
        wake_word: Optional[str] = typer.Option(
            None,
            "--wake-word",
            help="Wake phrase used only with --voice-mode wake-word.",
        ),
        voice_config_save: Optional[bool] = typer.Option(
            None,
            "--voice-config-save/--voice-config-no-save",
            help="Persist effective voice settings into config file.",
        ),
        stt_provider: Optional[str] = typer.Option(
            None, "--stt-provider", help="STT provider override."
        ),
        stt_model: Optional[str] = typer.Option(None, "--stt-model", help="STT model override."),
        stt_lang: Optional[str] = typer.Option(None, "--stt-lang", help="STT language override."),
        tts_provider: Optional[str] = typer.Option(
            None, "--tts-provider", help="TTS provider override."
        ),
        tts_voice_id: Optional[str] = typer.Option(
            None, "--tts-voice-id", help="TTS voice id override."
        ),
        tts_rate: Optional[int] = typer.Option(
            None,
            "--tts-rate",
            min=60,
            max=450,
            help="TTS speaking rate override.",
        ),
        failover: bool = typer.Option(
            False,
            "--failover/--no-failover",
            help="Enable provider failover chain",
        ),
        subagents: bool = typer.Option(
            False,
            "--subagents/--no-subagents",
            help="Enable sub-agent spawning tools",
        ),
        export_path: Optional[Path] = typer.Option(
            None,
            "--export",
            help="Export a persisted chat session to JSONL and exit",
        ),
        import_path: Optional[Path] = typer.Option(
            None,
            "--import",
            help="Import a JSONL chat session into SQLite and exit",
        ),
        antahkarana: bool = typer.Option(
            True,
            "--antahkarana/--no-antahkarana",
            help="Run each chat turn through the Antahkarana cognitive loop before the LLM turn (enabled by default).",  # noqa: E501
        ),
        health_policy_mode: Literal["approval", "pause", "observe"] = typer.Option(
            "approval",
            "--health-policy",
            "--quota-policy",
            help="Operator health policy action when risk thresholds are crossed: approval|pause|observe",  # noqa: E501
        ),
        health_min_score: Optional[int] = typer.Option(
            35,
            "--health-min-score",
            min=0,
            max=100,
            help="Minimum health score before the chat health policy escalates.",
        ),
        health_max_runtime_minutes: Optional[int] = typer.Option(
            120,
            "--health-max-runtime-minutes",
            min=1,
            help="Maximum interactive session runtime before health escalation.",
        ),
        health_max_total_tokens: Optional[int] = typer.Option(
            100_000,
            "--health-max-total-tokens",
            "--quota-max-session-tokens",
            min=1,
            help="Maximum cumulative session tokens before health escalation.",
        ),
        health_max_cost_usd: Optional[float] = typer.Option(
            5.0,
            "--health-max-cost-usd",
            "--quota-max-cost-usd",
            min=0.0,
            help="Maximum estimated session cost before health escalation.",
        ),
        health_max_context_pct: Optional[float] = typer.Option(
            95.0,
            "--health-max-context-pct",
            "--quota-max-context-pct",
            min=0.0,
            max=100.0,
            help="Maximum context-window usage percentage before health escalation.",
        ),
        health_max_failed_tools: Optional[int] = typer.Option(
            3,
            "--health-max-failed-tools",
            min=1,
            help="Maximum failed tool calls before health escalation.",
        ),
        health_max_loop_warnings: Optional[int] = typer.Option(
            3,
            "--health-max-loop-warnings",
            min=1,
            help="Maximum repeated-loop warnings before health escalation.",
        ),
        health_max_repeated_plans: Optional[int] = typer.Option(
            3,
            "--health-max-repeated-plans",
            min=1,
            help="Maximum repeated plan/progress events before health escalation.",
        ),
        health_max_tool_latency_ms: Optional[int] = typer.Option(
            60_000,
            "--health-max-tool-latency-ms",
            min=1,
            help="Maximum recent tool latency before health escalation.",
        ),
        health_max_turns_without_evidence: Optional[int] = typer.Option(
            8,
            "--health-max-turns-without-evidence",
            min=1,
            help="Maximum recent turns without tool/retrieval evidence before health escalation.",
        ),
        # ---- Non-interactive / print mode (mirrors `claude --print`) --------
        print_mode: bool = typer.Option(
            False,
            "-p",
            "--print",
            help="Run a single prompt non-interactively and exit (supply prompt as argument).",
        ),
        output_format: str = typer.Option(
            "text",
            "--output-format",
            help="Output format for --print: text | json | stream-json | codex-json",
        ),
        output_last_message: Optional[Path] = typer.Option(
            None,
            "--output-last-message",
            "-o",
            help="Write the final assistant message from --print to a file.",
        ),
        prompt_arg: Optional[str] = typer.Argument(
            None,
            help="Prompt to run in --print mode (or provide via stdin)",
        ),
        # ---- Effort level (maps to think-level + max-steps presets) ---------
        effort: Optional[str] = typer.Option(
            None,
            "--effort",
            help="Effort preset: low | medium | high | max (overridden by --think-level/--max-steps)",  # noqa: E501
        ),
        # ---- Spending cap ----------------------------------------------------
        max_budget_usd: Optional[float] = typer.Option(
            None,
            "--max-budget-usd",
            help="Maximum USD to spend on API calls (warns when exceeded in --print mode)",
        ),
        # ---- Interactive resume picker --------------------------------------
        resume_pick: bool = typer.Option(
            False,
            "--resume-pick",
            help="Show an interactive picker to choose which session to resume",
        ),
    ):
        """Start interactive chat REPL with local retrieval and optional web search."""
        settings = _ensure_initialized()
        project_workspace_text = ""
        project_payload: dict[str, Any] | None = None
        if project_id:
            from brain.projects.workspace import compile_project_workspace_context

            try:
                compiled_project = compile_project_workspace_context(settings, project_id)
            except KeyError:
                console.print(f"[red]Project not found:[/red] {project_id}")
                raise typer.Exit(1)
            project_workspace_text = compiled_project.text
            project_payload = compiled_project.payload

        # Resolve provider/model from config defaults when not specified on CLI.
        requested_provider = provider
        if provider is None:
            provider = settings.chat.default_provider or "openai"
        if model is None:
            model = _initial_model_override(
                requested_provider=requested_provider,
                resolved_provider=provider,
                settings=settings,
            )

        profile_name = agent_profile or settings.agents.default_profile
        profile = settings.agents.profiles.get(profile_name)
        if profile is None:
            available = ", ".join(sorted(settings.agents.profiles.keys()))
            console.print(f"[red]Unknown agent profile:[/red] {profile_name}")
            console.print(f"Available profiles: {available or '(none)'}")
            raise typer.Exit(1)

        effective_topk = topk if topk is not None else profile.top_k
        effective_web_mode = web if web is not None else profile.web_mode

        # --effort applies first; explicit --think-level / --max-steps override it
        if effort is not None:
            from brain.chat.print_mode import resolve_effort

            try:
                _effort_tl, _effort_ms = resolve_effort(effort, None, None, profile.max_steps)
            except ValueError as exc:
                console.print(f"[red]{exc}[/red]")
                raise typer.Exit(1)
            effective_think_level = think_level or _effort_tl
            effective_max_steps = max_steps if max_steps is not None else _effort_ms
        else:
            effective_think_level = (
                think_level or profile.think_level or settings.reasoning.think_level
            )
            effective_max_steps = max_steps if max_steps is not None else profile.max_steps
        effective_timeout_s = timeout_s if timeout_s is not None else profile.timeout_s
        effective_reflect_every = (
            reflect_every if reflect_every > 0 else settings.reasoning.reflect_every
        )
        effective_tool_sets = tool_set or profile.tool_sets
        effective_skill_roots = resolve_skill_roots(
            skill_root,
            include_codex_home=include_codex_home_skills,
        )
        unknown_tool_sets = sorted(
            set(effective_tool_sets) - set(AgentToolRegistry.AVAILABLE_TOOL_SETS)
        )
        if unknown_tool_sets:
            available = ", ".join(sorted(AgentToolRegistry.AVAILABLE_TOOL_SETS))
            console.print(
                f"[red]Unknown tool set(s):[/red] {', '.join(unknown_tool_sets)}. "
                f"Available: {available}"
            )
            raise typer.Exit(1)
        output_format_normalized = output_format.lower()
        if print_mode and output_format_normalized not in ("text", *MACHINE_OUTPUT_FORMATS):
            console.print(
                "[red]Invalid --output-format.[/red] Use text, json, stream-json, or codex-json."
            )
            raise typer.Exit(1)
        machine_output = print_mode and output_format_normalized in MACHINE_OUTPUT_FORMATS
        try:
            permission_mode, approval_mode = resolve_codex_cli_aliases(
                sandbox=sandbox,
                ask_for_approval=ask_for_approval,
                permission_mode=permission_mode,
                approval_mode=approval_mode,
            )
            resolved_chat_mode = resolve_chat_mode(
                conversation_mode=chat_mode,
                apply_plan_id=None,
                requested_permission_mode=permission_mode,
                requested_approval_mode=approval_mode,
                default_permission_mode=settings.policies.permission_mode,
            )
            resolved_mode = resolved_chat_mode.execution_mode
            effective_permission_mode = resolved_mode.permission_mode
        except ValueError as exc:
            console.print(
                f"[red]Invalid chat or execution mode:[/red] {exc}. "
                "Use --permission-mode ask|plan|auto_edit|bypass "
                "or --approval-mode read_only|safe|full."
            )
            raise typer.Exit(1)
        try:
            voice_runtime = resolve_voice_runtime_config(
                settings,
                voice_mode=voice_mode,
                vad_mode=vad,
                vad_silence_stop_ms=vad_silence_stop_ms,
                stream_speak=stream_speak,
                barge_in=barge_in,
                wake_word=wake_word,
                voice_config_save=voice_config_save,
                stt_provider=stt_provider,
                stt_model=stt_model,
                stt_lang=stt_lang,
                tts_provider=tts_provider,
                tts_voice_id=tts_voice_id,
                tts_rate=tts_rate,
            )
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

        # Voice is only activated when the user explicitly passes a voice flag
        # in the current invocation.  A previously saved config with
        # voice.enabled=True must NOT silently activate voice on plain `sb chat`.
        voice_requested = any(
            (
                voice_mode is not None,
                vad is not None,
                vad_silence_stop_ms is not None,
                stream_speak is not None,
                barge_in is not None,
                wake_word is not None,
                stt_provider is not None,
                stt_model is not None,
                stt_lang is not None,
                tts_provider is not None,
                tts_voice_id is not None,
                tts_rate is not None,
                voice_config_save is not None,
            )
        )
        use_voice = voice_runtime.enabled and voice_requested

        if not machine_output:
            console.print(f"[dim]Agent profile: {profile_name}[/dim]")
            console.print(f"[dim]Tool sets: {', '.join(effective_tool_sets)}[/dim]")
            console.print(
                f"[dim]Skill roots: {', '.join(str(root) for root in effective_skill_roots)}[/dim]"
            )
            console.print(
                f"[dim]Approval mode: {resolved_mode.approval_mode.value} "
                f"(permission={effective_permission_mode.value})[/dim]"
            )
            console.print(f"[dim]Chat mode: {resolved_chat_mode.conversation_mode.value}[/dim]")
        chat_health_policy = ChatHealthPolicy(
            enabled=health_policy_mode != "observe",
            action="pause" if health_policy_mode == "pause" else "approval",
            min_score=health_min_score,
            max_runtime_minutes=health_max_runtime_minutes,
            max_total_tokens=health_max_total_tokens,
            max_cost_usd=health_max_cost_usd,
            max_context_usage_pct=health_max_context_pct,
            max_failed_tool_calls=health_max_failed_tools,
            max_loop_warnings=health_max_loop_warnings,
            max_repeated_plan_events=health_max_repeated_plans,
            max_tool_latency_ms=health_max_tool_latency_ms,
            max_turns_without_evidence=health_max_turns_without_evidence,
        )
        health_label = (
            "observe"
            if not chat_health_policy.enabled
            else f"{chat_health_policy.action} thresholds"
        )
        if not machine_output:
            console.print(f"[dim]Health policy: {health_label}[/dim]")
        if use_voice:
            console.print(
                "[dim]Voice enabled: "
                f"mode={voice_runtime.mode}, vad={voice_runtime.vad_mode}, "
                f"stream_speak={voice_runtime.streaming_speak_enabled}, "
                f"barge_in={voice_runtime.barge_in_enabled}[/dim]"
            )
        if antahkarana and not machine_output:
            console.print("[dim]Antahkarana mode: enabled[/dim]")
        if project_payload is not None and not machine_output:
            project = project_payload["project"]
            console.print(
                f"[dim]Project workspace: {project['name']} ({project['project_id']})[/dim]"
            )
        if resume and resume_index is not None:
            console.print("[red]Error:[/red] --resume cannot be used with --resume-index.")
            raise typer.Exit(1)
        resume_rank = 1 if resume else resume_index
        if resume_rank is not None and session:
            console.print(
                "[red]Error:[/red] --resume/--resume-index cannot be used with --session."
            )
            raise typer.Exit(1)
        if export_path and import_path:
            console.print("[red]Error:[/red] --export and --import cannot be used together.")
            raise typer.Exit(1)
        if resume_rank is not None and (export_path or import_path):
            console.print(
                "[red]Error:[/red] --resume/--resume-index cannot be used with --export/--import."
            )
            raise typer.Exit(1)

        from brain.chat.session_store import SessionStore

        event_log = get_event_log()
        session_store = SessionStore(event_log)

        # Interactive resume picker
        if resume_pick and not session:
            from brain.chat.resume_picker import pick_session

            picked = pick_session(session_store, console)
            if picked:
                session = picked
                console.print(f"[dim]Resuming session: {session}[/dim]")
            else:
                console.print("[dim]No session selected; starting a new session.[/dim]")

        if resume_rank is not None and not session:
            recent = session_store.list_sessions(limit=max(1, int(resume_rank)))
            if recent:
                if resume_rank > len(recent):
                    console.print(
                        "[red]Error:[/red] "
                        f"Requested --resume-index {resume_rank}, but only {len(recent)} session(s) are available."  # noqa: E501
                    )
                    raise typer.Exit(1)
                session = recent[resume_rank - 1].session_id
                if resume_rank == 1:
                    console.print(f"[dim]Resuming latest session: {session}[/dim]")
                else:
                    console.print(f"[dim]Resuming session #{resume_rank}: {session}[/dim]")
                preview = session_store.get_last_message_preview(session, max_chars=140)
                if preview is not None and preview[1]:
                    console.print(f"[dim]Latest in {session} ({preview[0]}): {preview[1]}[/dim]")
                event_log.log_action(
                    action_type="chat_resume_latest" if resume_rank == 1 else "chat_resume_ranked",
                    description=(
                        f"Resumed latest chat session ({session})"
                        if resume_rank == 1
                        else f"Resumed ranked chat session #{resume_rank} ({session})"
                    ),
                    input_data={"cwd": str(Path.cwd()), "resume_index": resume_rank},
                    output_data={"session_id": session, "resume_index": resume_rank},
                )
            else:
                if resume_rank == 1:
                    console.print(
                        "[dim]No previous sessions found for --resume; starting a new session.[/dim]"  # noqa: E501
                    )
                else:
                    console.print(
                        f"[red]Error:[/red] No previous sessions found for --resume-index {resume_rank}."  # noqa: E501
                    )
                    raise typer.Exit(1)

        if export_path or import_path:
            if export_path:
                if not session:
                    console.print("[red]Error:[/red] --export requires --session <id>.")
                    raise typer.Exit(1)
                out = session_store.export_jsonl(session, export_path)
                console.print(f"[green]Exported session {session} to:[/green] {out}")
                raise typer.Exit(0)
            imported_session_id = session_store.import_jsonl(
                import_path, session_id_override=session
            )
            console.print(f"[green]Imported session:[/green] {imported_session_id}")
            raise typer.Exit(0)

        if project_id and not session and not print_mode:
            session = f"chat_{uuid.uuid4().hex[:12]}"

        if voice_runtime.save_to_config and voice_requested:
            try:
                persist_voice_runtime_config(settings, voice_runtime)
            except Exception as exc:
                console.print(f"[yellow]Could not persist voice config:[/yellow] {exc}")

        # Always stream when voice is enabled so text is visible via TerminalCallbacks.
        # TTS then receives the full text in render_assistant_final regardless of chunk mode.
        effective_stream = bool(
            (settings.chat.streaming_enabled if stream is None else stream) or use_voice
        )

        if model is not None:
            default_model = model
        else:
            env_key, fallback = _PROVIDER_ENV_DEFAULTS.get(provider, ("", ""))
            default_model = (os.environ.get(env_key) if env_key else None) or fallback

        retriever = _LazyRetrieverProxy(get_retriever)
        vector_store = retriever.vector_store
        file_hash_store = get_file_hash_store()
        memory_retriever: MemoryRetriever | None = None
        memory_extractor: MemoryExtractor | None = None
        if settings.memory.enabled:
            semantic_index = MemorySemanticIndex(
                settings.paths.chroma_dir / "memory",
                model_name=settings.retrieval.embedding_model,
                fallback_model_names=list(settings.retrieval.embedding_fallback_models),
            )
            memory_store = MemoryStore(
                settings.paths.db_path,
                event_log=event_log,
                semantic_index=semantic_index,
            )
            memory_retriever = MemoryRetriever(
                memory_store,
                policy=MemoryPolicy(settings.memory),
                semantic_index=semantic_index,
                token_budget=settings.memory.token_budget,
                topk_semantic=settings.memory.retrieval.topk_semantic,
                topk_fts=settings.memory.retrieval.topk_fts,
            )
            memory_extractor = MemoryExtractor(
                memory_store,
                llm_extraction=settings.memory.llm_extraction,
            )
        autonomous_research_learner = get_autonomous_research_learner(
            retriever=retriever,
            event_log=event_log,
        )

        search_model = os.environ.get("SB_GEMINI_SEARCH_MODEL", "gemini-2.0-flash")
        web_search_client = ADKSearchClient(model=search_model, state_dir=settings.paths.state_dir)
        web_available, web_reason = web_search_client.is_available()
        web_mode = effective_web_mode
        if effective_web_mode == "auto" and not web_available:
            web_mode = "off"
            if not machine_output:
                console.print(f"[dim]web search unavailable in auto mode: {web_reason}[/dim]")
        if effective_web_mode == "on" and not web_available:
            console.print(f"[red]web search unavailable:[/red] {web_reason}")
            setup_hint = provider_setup_hint("gemini")
            if setup_hint:
                console.print(
                    f"Set it in `.env` or Keychain via `{setup_hint}` and install "
                    "`google-adk google-genai` to enable --web on."
                )
            else:
                console.print("Configure Gemini/web-search dependencies to enable --web on.")
            raise typer.Exit(1)

        # Create LLM provider (with optional failover chain)
        if failover:
            provider_names = settings.resilience.providers
            if provider not in provider_names:
                provider_names = [provider] + provider_names
            llm = make_provider_chain(
                provider_names=provider_names,
                model=default_model,
                cooldown_seconds=settings.resilience.cooldown_seconds,
            )
            if not machine_output:
                console.print(f"[dim]Failover enabled: {llm.name}[/dim]")
        else:
            llm = make_provider(provider_name=provider, model=default_model)

        # Provider preflight checks so failures happen before entering REPL.
        if not failover:
            _provider_preflight(provider, default_model, console)

        # Set up sub-agent registry if enabled
        subagent_registry = None
        harness_factory = None
        if subagents:
            lane_manager = LaneManager()
            subagent_store = SubAgentStore(settings.paths.db_path)

            def _persist_subagent_event(snapshot: dict[str, Any]) -> None:
                parent_session_id = str(snapshot.get("parent_session_id") or "").strip()
                if not parent_session_id:
                    return
                session_store.append_event(
                    parent_session_id,
                    "subagent_event",
                    snapshot,
                )

            subagent_registry = SubAgentRegistry(
                lane_manager=lane_manager,
                max_concurrent=5,
                store=subagent_store,
                event_callback=_persist_subagent_event,
            )

            # Create harness factory for sub-agents
            def make_subagent_harness(config):
                sub_permission_mode = (
                    effective_permission_mode
                    if config.allow_external_side_effects
                    else PermissionMode.PLAN
                )
                subagent_tools = AgentToolRegistry(
                    settings=settings,
                    retriever=retriever,
                    event_log=event_log,
                    vector_store=vector_store,
                    file_hash_store=file_hash_store,
                    web_search_client=web_search_client,
                    permission_mode=sub_permission_mode,
                    enabled_tool_sets=effective_tool_sets,
                    skill_roots=effective_skill_roots,
                    include_codex_home_skills=include_codex_home_skills,
                )
                sub_prompt_builder = PromptBuilder(
                    settings=settings,
                    tools_registry=subagent_tools,
                    db_path=settings.paths.db_path,
                    working_dir=Path.cwd(),
                    project_workspace=project_workspace_text,
                    project_id=project_id,
                )
                sub_system_prompt = sub_prompt_builder.build(
                    profile_name=config.agent_type,
                    web_mode=config.web_mode,
                    permission_mode=sub_permission_mode,
                )
                sub_memory_extractor = memory_extractor
                sub_autonomous_research_learner = autonomous_research_learner
                if config.memory_write_scope in {"none", "proposal_only"}:
                    sub_memory_extractor = None
                    sub_autonomous_research_learner = None
                sub_run_context_metadata = {
                    "budget_scope": dict(config.context.get("budget_scope", {})),
                    "run_deadline_monotonic": time.monotonic() + max(1, config.max_wall_time_sec),
                    "delegation_budget": DelegationBudget(max_tool_calls=config.max_tool_calls),
                    "tool_budget": ToolCallBudget(max_tool_calls=config.max_tool_calls),
                    "memory_write_scope": config.memory_write_scope,
                }
                return AgentHarness(
                    provider=llm,
                    tools=subagent_tools,
                    event_log=event_log,
                    memory_retriever=memory_retriever,
                    memory_extractor=sub_memory_extractor,
                    autonomous_research_learner=sub_autonomous_research_learner,
                    decision_store=get_runtime_decision_store(),
                    max_steps=config.max_steps,
                    timeout_s=config.timeout_s,
                    think_level=config.think_level,
                    system_prompt=sub_system_prompt,
                    prompt_render_hash=stable_render_hash({"text": sub_system_prompt}),
                    redact_logs=settings.policies.redact_logs,
                    run_context_metadata=sub_run_context_metadata,
                    context_windows=dict(settings.models.context_windows),
                    trace_state_dir=settings.paths.state_dir,
                    trace_surface="chat_subagent",
                    trace_runner_kind="agentic",
                )

            harness_factory = make_subagent_harness
            if not machine_output:
                console.print("[dim]Sub-agent spawning enabled[/dim]")

        tools = AgentToolRegistry(
            settings=settings,
            retriever=retriever,
            event_log=event_log,
            vector_store=vector_store,
            file_hash_store=file_hash_store,
            web_search_client=web_search_client,
            subagent_registry=subagent_registry,
            harness_factory=harness_factory,
            permission_mode=effective_permission_mode,
            enabled_tool_sets=effective_tool_sets,
            skill_roots=effective_skill_roots,
            include_codex_home_skills=include_codex_home_skills,
        )

        if tools.loaded_skills and not machine_output:
            console.print(f"[dim]Loaded skills: {', '.join(tools.loaded_skills)}[/dim]")
            console.print(f"[dim]Loaded skill tools: {', '.join(tools.loaded_skill_tools)}[/dim]")

        prompt_store = PromptStore.from_settings(settings)
        prompt_builder = PromptBuilder(
            settings=settings,
            tools_registry=tools,
            db_path=settings.paths.db_path,
            prompt_store=prompt_store,
            working_dir=Path.cwd(),
            project_workspace=project_workspace_text,
            project_id=project_id,
        )
        system_prompt = prompt_builder.build(
            profile_name=profile_name,
            web_mode=web_mode,
            permission_mode=effective_permission_mode,
            voice_mode=use_voice,
        )
        _active_prompt = resolve_system_prompt_template(profile_name, prompt_store=prompt_store)
        if prompt_builder.layered_instructions.has_content:
            event_log.log_action(
                action_type="chat_instruction_layers",
                description=f"Loaded AGENTS instruction layers for chat session ({session or 'new'})",  # noqa: E501
                input_data={
                    "cwd": str(prompt_builder.layered_instructions.cwd),
                    "repo_root": (
                        str(prompt_builder.layered_instructions.repo_root)
                        if prompt_builder.layered_instructions.repo_root
                        else None
                    ),
                },
                output_data={
                    "layer_count": len(prompt_builder.layered_instructions.layers),
                    "sources": list(prompt_builder.layered_instructions.source_paths),
                },
            )

        harness = AgentHarness(
            provider=llm,
            tools=tools,
            event_log=event_log,
            memory_retriever=memory_retriever,
            memory_extractor=memory_extractor,
            autonomous_research_learner=autonomous_research_learner,
            decision_store=get_runtime_decision_store(),
            max_steps=effective_max_steps,
            timeout_s=effective_timeout_s,
            think_level=effective_think_level,
            reflect_every=effective_reflect_every,
            system_prompt=system_prompt,
            stream=effective_stream,
            prompt_id=_active_prompt.prompt_id,
            prompt_version=_active_prompt.version,
            prompt_tags=_active_prompt.tags,
            prompt_engine=_active_prompt.engine,
            prompt_render_hash=stable_render_hash({"text": system_prompt}),
            redact_logs=settings.policies.redact_logs,
            context_windows=dict(settings.models.context_windows),
            trace_state_dir=settings.paths.state_dir if print_mode else None,
            trace_surface="chat_print",
            trace_runner_kind="chat",
            governance=build_governance_gate(
                settings,
                agent_name="chat_agent",
                prompt_version=_active_prompt.version,
                provider=provider,
                model=model,
                tools=tools,
                db_path=settings.paths.state_dir,
            ),
        )
        # When the user explicitly sets --max-steps (or --effort resolves it),
        # mark the harness so adaptive scaling is skipped.
        if max_steps is not None or effort is not None:
            harness._explicit_max_steps = True
        chat_io = (
            VoiceIO(
                console=console,
                event_log=event_log,
                runtime=voice_runtime,
                llm_provider_name=provider,
                llm_model=model,
            )
            if use_voice
            else TextChatIO(console)
        )
        # ---- Non-interactive print mode ------------------------------------
        if print_mode:
            # Resolve prompt: CLI arg → stdin → error
            prompt_text = prompt_arg
            if not prompt_text:
                import sys as _sys

                if not _sys.stdin.isatty():
                    prompt_text = _sys.stdin.read().strip()
            if not prompt_text:
                console.print(
                    "[red]--print requires a prompt argument or piped stdin.[/red]\n"
                    "  Usage: sb chat --print 'your question'\n"
                    "         echo 'question' | sb chat --print"
                )
                raise typer.Exit(1)

            from brain.chat.antahkarana import build_chat_antahkarana_context
            from brain.chat.print_mode import PrintModeRunner

            print_session_id = session or f"print_{uuid.uuid4().hex[:12]}"
            if project_id:
                from brain.projects.store import ProjectStore

                ProjectStore(settings.paths.db_path).link_session(
                    project_id,
                    print_session_id,
                    title=prompt_text[:80],
                    role="print",
                    metadata={"linked_via": "cli_chat"},
                )
            antahkarana_context: str | None = None
            if antahkarana:
                try:
                    ak_provider = copy.deepcopy(llm)
                except Exception:
                    ak_provider = llm
                try:
                    _summary, antahkarana_context = build_chat_antahkarana_context(
                        settings,
                        user_input=prompt_text,
                        session_id=print_session_id,
                        provider=ak_provider,
                        decision_store=get_runtime_decision_store(),
                        event_log=event_log,
                        callsite="chat.print.antahkarana",
                    )
                except Exception:
                    antahkarana_context = None
            project_turn_context: str | None = None
            if project_id:
                from brain.projects.workspace import compile_project_workspace_context

                try:
                    project_turn_context = compile_project_workspace_context(
                        settings,
                        project_id,
                        query=prompt_text,
                        retriever=retriever,
                    ).text
                except KeyError:
                    console.print(f"[red]Project not found:[/red] {project_id}")
                    raise typer.Exit(1)
                except Exception:
                    project_turn_context = None
            mode_context = mode_instruction_context(
                conversation_mode=resolved_chat_mode.conversation_mode,
                apply_plan=None,
            )
            plan_grounding_context = (
                build_plan_grounding_context(goal=prompt_text, cwd=Path.cwd())
                if resolved_chat_mode.conversation_mode == ConversationMode.PLAN
                else None
            )
            combined_print_context = (
                "\n\n".join(
                    part
                    for part in (
                        mode_context,
                        plan_grounding_context,
                        project_turn_context,
                        antahkarana_context,
                    )
                    if part
                )
                or None
            )

            runner = PrintModeRunner(
                harness,
                session_id=print_session_id,
                model=default_model,
                provider_name=provider,
                tools_list=list(tools.available_tool_schemas(web_mode=web_mode)),
                output_format=output_format,
                max_budget_usd=max_budget_usd,
                conversation_mode=resolved_chat_mode.conversation_mode.value,
            )
            result = runner.run(
                prompt_text,
                top_k=effective_topk,
                web_mode=web_mode,
                skill_context=combined_print_context,
            )
            if output_last_message is not None:
                output_last_message.parent.mkdir(parents=True, exist_ok=True)
                output_last_message.write_text(result.text, encoding="utf-8")
            raise typer.Exit(1 if result.is_error else 0)

        repl = ChatRepl(
            settings=settings,
            event_log=event_log,
            harness=harness,
            tools=tools,
            console=console,
            io=chat_io,
            antahkarana_enabled=antahkarana,
            health_policy=chat_health_policy,
        )
        if project_id and session:
            from brain.projects.store import ProjectStore

            ProjectStore(settings.paths.db_path).link_session(
                project_id,
                session,
                title="interactive chat",
                role="chat",
                metadata={"linked_via": "cli_chat"},
            )
        repl.run(
            provider_name=provider,
            model=default_model,
            web_mode=web_mode,
            permission_mode=effective_permission_mode,
            top_k=effective_topk,
            show_citations=show_citations,
            agent_profile=profile_name,
            project_id=project_id,
            enabled_tool_sets=tuple(tools.enabled_tool_sets),
            instruction_sources=tuple(prompt_builder.layered_instructions.source_paths),
            conversation_mode=resolved_chat_mode.conversation_mode.value,
            session_id=session,
            save_transcript=save_transcript,
            antahkarana_enabled=antahkarana,
        )

    @app.command("chat-doctor")
    def chat_doctor(
        scope: Optional[str] = typer.Argument(
            None,
            help="Scope: summary (default) | turns | retries | tools | stalls",
        ),
        limit: int = typer.Option(20, "--limit", help="Row limit for list outputs"),
    ) -> None:
        """Report `sb chat` reliability diagnostics from the turn journal.

        Reads the durable ``chat_turn_journal`` table populated by
        :class:`brain.chat.transport.ChatTransport`.  No live session
        required — reports stats from prior interactive runs.
        """
        from rich.table import Table as _Table

        from brain.chat.turn_journal import TurnJournal

        _ensure_initialized()
        event_log = get_event_log()
        journal = TurnJournal(event_log)

        scope_val = (scope or "summary").lower()

        if scope_val == "summary":
            summary = journal.query_summary()
            if not summary:
                console.print("[dim]No chat turn journal data yet.[/dim]")
                return
            t = _Table(title="sb chat — session health", show_header=False)
            t.add_column("Metric", style="cyan")
            t.add_column("Value")
            for k, label in [
                ("total_turns", "Total turns"),
                ("degraded_turns", "Degraded (fallback)"),
                ("aborted_turns", "Aborted"),
                ("stall_turns", "Stall warnings"),
                ("avg_latency_ms", "Avg latency (ms)"),
                ("total_input_tokens", "Input tokens"),
                ("total_output_tokens", "Output tokens"),
            ]:
                v = summary.get(k, 0)
                if isinstance(v, int):
                    v = f"{v:,}"
                t.add_row(label, str(v))
            console.print(t)
            console.print("[dim]Scopes: summary | turns | retries | tools | stalls[/dim]")
            return

        if scope_val == "turns":
            rows = journal.query_recent(limit=limit)
            if not rows:
                console.print("[dim]No turn journal data yet.[/dim]")
                return
            t = _Table(title=f"Recent turns (newest first, limit {limit})")
            t.add_column("turn_id", style="dim")
            t.add_column("provider", style="cyan")
            t.add_column("model", style="cyan")
            t.add_column("latency", justify="right")
            t.add_column("tokens", justify="right")
            t.add_column("result")
            for r in rows:
                reason = r.get("terminal_reason") or ""
                if r.get("abort_reason"):
                    reason = "[red]abort[/red]"
                elif r.get("degraded"):
                    reason = "[yellow]fallback[/yellow]"
                t.add_row(
                    (r.get("turn_id") or "")[:8],
                    r.get("provider", "") or "",
                    (r.get("model_actual") or r.get("model_requested") or ""),
                    f"{r.get('latency_ms', 0):,}ms",
                    f"{r.get('input_tokens', 0):,}/{r.get('output_tokens', 0):,}",
                    reason,
                )
            console.print(t)
            return

        if scope_val == "retries":
            rows = journal.query_degraded(limit=limit)
            if not rows:
                console.print("[dim]No fallback/degradation events in journal.[/dim]")
                return
            t = _Table(title="Fallback / degraded turns")
            t.add_column("turn_id", style="dim")
            t.add_column("primary", style="cyan")
            t.add_column("actual", style="yellow")
            t.add_column("reason")
            for r in rows:
                t.add_row(
                    (r.get("turn_id") or "")[:8],
                    r.get("provider", "") or "",
                    r.get("model_actual") or "",
                    (r.get("fallback_reason") or "")[:60],
                )
            console.print(t)
            return

        if scope_val == "stalls":
            rows = journal.query_stalls(limit=limit)
            if not rows:
                console.print("[dim]No stall warnings in journal.[/dim]")
                return
            t = _Table(title="Turns with transport warnings")
            t.add_column("turn_id", style="dim")
            t.add_column("provider", style="cyan")
            t.add_column("latency", justify="right")
            t.add_column("warnings", style="yellow")
            for r in rows:
                warns = r.get("transport_warnings_json") or []
                warn_str = "; ".join(str(w.get("type", "?")) for w in warns[:4])
                t.add_row(
                    (r.get("turn_id") or "")[:8],
                    r.get("provider", "") or "",
                    f"{r.get('latency_ms', 0):,}ms",
                    warn_str,
                )
            console.print(t)
            return

        if scope_val == "tools":
            stats = journal.query_tool_stats()
            if not stats:
                console.print("[dim]No tool call data in journal yet.[/dim]")
                return
            t = _Table(title="Tool call statistics")
            t.add_column("Tool", style="cyan")
            t.add_column("Calls", justify="right")
            t.add_column("Failures", justify="right", style="red")
            t.add_column("Avg latency", justify="right")
            for name, s in sorted(stats.items(), key=lambda x: -x[1]["calls"]):
                t.add_row(
                    name,
                    str(s["calls"]),
                    str(s["failures"]),
                    f"{s['avg_latency_ms']:,}ms",
                )
            console.print(t)
            return

        console.print(
            f"[red]Unknown scope:[/red] {scope_val}. "
            "Use: summary | turns | retries | tools | stalls"
        )

    @app.command("prompt")
    def prompt_preview(
        agent_profile: Optional[str] = typer.Option(
            None,
            "--agent-profile",
            help="Agent profile to use",
        ),
        project_id: Optional[str] = typer.Option(
            None,
            "--project",
            help="Project workspace id whose instructions and knowledge should be included",
        ),
        web: Literal["on", "off", "auto"] = typer.Option(
            "auto",
            "--web",
            help="Web mode",
        ),
        permission_mode: Optional[str] = typer.Option(
            None,
            "--permission-mode",
            help="Permission mode: ask|plan|auto_edit|bypass",
        ),
        approval_mode: Optional[str] = typer.Option(
            None,
            "--approval-mode",
            help="Approval mode alias: read_only|safe|full",
        ),
        skill_root: Optional[list[Path]] = typer.Option(
            None,
            "--skill-root",
            help="Skill root directory for dynamic runtime tools (repeatable)",
        ),
        include_codex_home_skills: bool = typer.Option(
            False,
            "--include-codex-home-skills/--no-include-codex-home-skills",
            help="Also load dynamic skill tools from $CODEX_HOME/skills",
        ),
    ):
        """Preview the generated system prompt for debugging."""
        settings = _ensure_initialized()
        project_workspace_text = ""
        if project_id:
            from brain.projects.workspace import compile_project_workspace_context

            try:
                project_workspace_text = compile_project_workspace_context(
                    settings, project_id
                ).text
            except KeyError:
                console.print(f"[red]Project not found:[/red] {project_id}")
                raise typer.Exit(1)
        profile_name = agent_profile or settings.agents.default_profile
        profile = settings.agents.profiles.get(profile_name)
        if profile is None:
            available = ", ".join(sorted(settings.agents.profiles.keys()))
            console.print(f"[red]Unknown agent profile:[/red] {profile_name}")
            console.print(f"Available profiles: {available or '(none)'}")
            raise typer.Exit(1)

        try:
            effective_pm = resolve_execution_mode(
                requested_permission_mode=permission_mode,
                requested_approval_mode=approval_mode,
                default_permission_mode=settings.policies.permission_mode,
            ).permission_mode
        except ValueError as exc:
            console.print(f"[red]Invalid execution mode:[/red] {exc}")
            raise typer.Exit(1)

        event_log = get_event_log()
        retriever = get_retriever()
        vector_store = get_vector_store()
        file_hash_store = get_file_hash_store()

        search_model = os.environ.get("SB_GEMINI_SEARCH_MODEL", "gemini-2.0-flash")
        web_search_client = ADKSearchClient(model=search_model, state_dir=settings.paths.state_dir)

        tools = AgentToolRegistry(
            settings=settings,
            retriever=retriever,
            event_log=event_log,
            vector_store=vector_store,
            file_hash_store=file_hash_store,
            web_search_client=web_search_client,
            permission_mode=effective_pm,
            skill_roots=resolve_skill_roots(
                skill_root,
                include_codex_home=include_codex_home_skills,
            ),
            include_codex_home_skills=include_codex_home_skills,
        )

        prompt_builder = PromptBuilder(
            settings=settings,
            tools_registry=tools,
            db_path=settings.paths.db_path,
            working_dir=Path.cwd(),
            project_workspace=project_workspace_text,
            project_id=project_id,
        )
        system_prompt = prompt_builder.build(
            profile_name=profile_name,
            web_mode=web,
            permission_mode=effective_pm,
        )
        base_template = resolve_system_prompt_template(
            profile_name=profile_name,
            prompt_store=PromptStore.from_settings(settings),
        )

        console.print(Panel(system_prompt, title=f"System prompt ({profile_name})", expand=False))
        console.print(
            "[dim]Base prompt: "
            f"{base_template.prompt_id} "
            f"(v{base_template.version}, {base_template.source})[/dim]"
        )
        layers = prompt_builder.layered_instructions
        if layers.has_content:
            console.print(
                "[dim]Instruction layers: "
                f"{len(layers.layers)} file(s) from {layers.repo_root or layers.cwd}[/dim]"
            )
            for src in layers.source_paths:
                console.print(f"[dim]  - {src}[/dim]")
        console.print(f"[dim]{len(system_prompt)} chars[/dim]")
