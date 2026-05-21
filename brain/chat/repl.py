"""Interactive chat REPL implementation for `sb chat`."""

from __future__ import annotations

import concurrent.futures
import copy
import difflib
import json
import os
import re
import select as _select_mod
import shlex
import subprocess
import sys
import threading
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

try:
    from prompt_toolkit import PromptSession
    from prompt_toolkit.application import run_in_terminal
    from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
    from prompt_toolkit.completion import Completion, NestedCompleter, merge_completers
    from prompt_toolkit.enums import EditingMode
    from prompt_toolkit.history import FileHistory
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.keys import Keys
    from prompt_toolkit.shortcuts import CompleteStyle
    from prompt_toolkit.validation import ValidationError, Validator

    _HAS_PROMPT_TOOLKIT = True
except ImportError:  # pragma: no cover
    _HAS_PROMPT_TOOLKIT = False

from brain.a2a import A2ABus, ADKA2ATransport
from brain.adapters.mcp import MCPHost
from brain.agent.callbacks import CompositeCallbacks, NullCallbacks, TerminalCallbacks
from brain.agent.harness import AgentHarness
from brain.agent.tools import AgentToolRegistry
from brain.agent_builder.runtime import AgentRuntime
from brain.agent_runtime.policy import PermissionPolicy
from brain.chat.antahkarana import (
    build_chat_antahkarana_context,
    infer_antahkarana_priority,
    render_antahkarana_context,
    summarize_antahkarana_result,
)
from brain.chat.checkpoints import CheckpointStore
from brain.chat.commands import CommandContext, build_default_registry
from brain.chat.commands.base import tokenize_slash
from brain.chat.health_policy import ChatHealthMonitor, ChatHealthPolicy, default_chat_health_policy
from brain.chat.io import ChatIO, PasteTracker, TextChatIO
from brain.chat.modes import (
    ConversationMode,
    build_plan_artifact,
    latest_plan_artifact,
    mode_instruction_context,
    parse_conversation_mode,
    resolve_chat_mode,
)
from brain.chat.plan_context import build_plan_grounding_context
from brain.chat.provider_capabilities import (
    capability_summary,
    print_state_provider_warnings,
    provider_capability,
)
from brain.chat.session_store import (
    SessionStore,
    load_from_jsonl,
    save_to_jsonl,
)
from brain.chat.toolbar import context_label as _toolbar_context_label
from brain.config import Settings
from brain.context.compaction import (
    CompactionConfig,
    ContextCompactor,
    estimate_messages_tokens,
)
from brain.errors import (
    AllProvidersFailedError,
    ProviderUnavailableError,
    RateLimitError,
    TokenBudgetExceededError,
)
from brain.orchestrator.approvals import ApprovalStore
from brain.policies import PermissionMode, approval_mode_for_permission
from brain.providers import list_provider_models, make_provider
from brain.providers.setup_hints import provider_setup_hint
from brain.readiness_guidance import offline_index_guidance, promoted_knowledge_guidance
from brain.skills.registry import SkillRegistry
from brain.skills.router import SkillRouter
from brain.skills.runtime import format_skill_context, load_selected
from brain.state import EventLog
from brain.travel.turn_report import ViewSpec
from brain.web.adk_search import WebSearchUnavailableError

# ---------------------------------------------------------------------------
# Module-level re-exports.
#
# Tests patch these names via ``brain.chat.repl.X``.  Command modules import
# them from here (``import brain.chat.repl as _repl_mod``) so patches keep
# working.  DO NOT remove these aliases.
# ---------------------------------------------------------------------------
subprocess = subprocess  # noqa: F841 — re-export for test patches
A2ABus = A2ABus  # noqa: F841
MCPHost = MCPHost  # noqa: F841
ADKA2ATransport = ADKA2ATransport  # noqa: F841
AgentRuntime = AgentRuntime  # noqa: F841
list_provider_models = list_provider_models  # noqa: F841
make_provider = make_provider  # noqa: F841


class TurnCancelledError(Exception):
    """Raised when the user presses ESC to interrupt a turn."""


@dataclass
class ChatSessionState:
    session_id: str
    web_mode: str
    top_k: int
    show_citations: bool
    save_transcript: bool
    last_user_message: str | None = None
    last_context_pack: dict[str, Any] | None = None
    history: list[dict[str, str]] | None = None
    provider_name: str = ""
    model: str = ""
    permission_mode: PermissionMode = PermissionMode.ASK
    conversation_mode: str = ConversationMode.ASK.value
    pending_apply_plan_id: str | None = None
    last_plan_artifact: dict[str, Any] | None = None
    last_local_citations: list[str] | None = None
    last_web_citations: list[dict[str, Any]] | None = None
    agent_profile: str = "default"
    project_id: str | None = None
    enabled_tool_sets: tuple[str, ...] = ()
    instruction_sources: tuple[str, ...] = ()
    _context_warning_shown: bool = False
    cost_tracker: Any = None  # SessionCostTracker instance
    context_pct: int | None = None  # for toolbar display
    travel_view_spec: ViewSpec | None = None  # None = use preset "user" per call
    skills_enabled: bool = True
    skills_debug: bool = False
    last_skill_explain: dict[str, Any] | None = None
    antahkarana_enabled: bool = True
    last_antahkarana: dict[str, Any] | None = None
    # File attachments — populated by /file command or drag-drop auto-detection
    pending_file_context: list[str] = field(default_factory=list)
    pending_file_question: str | None = None

    # Shell output injection — populated by !!cmd escape; prepended to next LLM turn
    pending_shell_inject: str | None = None

    # Live tool activity label — updated by _on_tool_activity for toolbar
    live_tool_label: str = ""

    # Last TurnResult — used by /status and CostCommand to show turn-level metrics
    last_turn_result: Any = None
    health_label: str = "ok:100"

    # Gemini-CLI-inspired UX state
    vim_mode: bool = False
    theme: str = "default"
    workspace_dirs: list[str] = field(default_factory=list)

    def save_to_jsonl(self, path: Path) -> None:
        """Save session history to JSONL format."""
        metadata = {
            "session_id": self.session_id,
            "created_at": datetime.now().isoformat(),
            "updated_at": datetime.now().isoformat(),
            "provider": self.provider_name,
            "model": self.model,
            "web_mode": self.web_mode,
        }
        save_to_jsonl(
            messages=self.history or [],
            path=path,
            metadata=metadata,
        )

    @classmethod
    def load_from_jsonl(
        cls,
        path: Path,
        top_k: int = 5,
        show_citations: bool = True,
        save_transcript: bool = False,
    ) -> "ChatSessionState":
        """Load session from JSONL format."""
        metadata, messages = load_from_jsonl(path)
        return cls(
            session_id=metadata.get("session_id", f"chat_{uuid.uuid4().hex[:12]}"),
            web_mode=metadata.get("web_mode", "auto"),
            top_k=top_k,
            show_citations=show_citations,
            save_transcript=save_transcript,
            history=messages,
            provider_name=metadata.get("provider", ""),
            model=metadata.get("model", ""),
        )


class _VaultPathCompleter:
    """Lazy completer that suggests vault file paths for /ingest."""

    def __init__(self, vault_path: Path):
        self._vault_path = vault_path

    def get_completions(self, document, complete_event):
        if not _HAS_PROMPT_TOOLKIT:
            return
        text = document.text_before_cursor
        if not text.lstrip().startswith("/ingest"):
            return
        # Extract the partial path after /ingest
        parts = text.split(maxsplit=1)
        partial = parts[1] if len(parts) > 1 else ""
        try:
            base = self._vault_path
            if not base.exists():
                return
            for child in sorted(base.rglob("*"))[:50]:
                rel = str(child.relative_to(base))
                if rel.startswith("."):
                    continue
                if partial and not rel.startswith(partial):
                    continue
                yield Completion(rel, start_position=-len(partial))
        except Exception:
            return

    async def get_completions_async(self, document, complete_event):
        """Support prompt_toolkit async completion contract."""
        for completion in self.get_completions(document, complete_event):
            yield completion


def _prevalidate_slash_input(text: str, registry) -> str | None:
    stripped = text.strip()
    if not stripped.startswith("/"):
        return None
    if stripped == "/":
        return None
    try:
        tokens = shlex.split(stripped)
    except ValueError as exc:
        return f"Command syntax error: {exc}"
    if not tokens:
        return None
    cmd_name = tokens[0].lstrip("/").lower()
    if not cmd_name:
        return None

    known = registry.command_names()
    command = registry.get(cmd_name)
    if command is None:
        if any(name.startswith(cmd_name) for name in known):
            return None
        suggestions = difflib.get_close_matches(cmd_name, known, n=1, cutoff=0.45)
        if suggestions:
            return f"Unknown command /{cmd_name}. Did you mean /{suggestions[0]}?"
        return f"Unknown command /{cmd_name}."

    args = tokens[1:]
    if cmd_name == "web" and args:
        valid = ("on", "off", "auto")
        value = args[0].lower()
        if value not in valid and not any(v.startswith(value) for v in valid):
            return "Expected /web on|off|auto."
    elif cmd_name == "mode" and args:
        valid = ("ask", "plan", "auto_edit", "bypass", "read_only", "safe", "full")
        value = args[0].lower()
        if value not in valid and not any(v.startswith(value) for v in valid):
            return "Expected /mode ask|plan|auto_edit|bypass|read_only|safe|full."
    elif cmd_name == "think" and args:
        valid = ("off", "low", "medium", "high")
        value = args[0].lower()
        if value not in valid and not any(v.startswith(value) for v in valid):
            return "Expected /think off|low|medium|high."
    elif cmd_name == "topk" and args:
        value = args[0]
        if not value.isdigit():
            return "/topk expects an integer from 1 to 50."
        parsed = int(value)
        if parsed < 1 or parsed > 50:
            return "/topk must be between 1 and 50."

    # Keep argument count feedback lightweight to avoid over-eager warnings.
    _ = command
    return None


if _HAS_PROMPT_TOOLKIT:

    class _SlashInputValidator(Validator):
        def __init__(self, registry):
            self._registry = registry

        def validate(self, document) -> None:
            message = _prevalidate_slash_input(document.text, self._registry)
            if message:
                raise ValidationError(message=message, cursor_position=len(document.text))


class _JournalingToolCallback(NullCallbacks):
    """Feeds per-tool-call events into the :class:`ChatTransport` journal.

    Lives on the harness callback chain. Tracks the set of ``tool_call_id``s
    seen in the current turn; detects duplicates and orphaned completions.
    Invariant checks:

    * **Duplicate tool_call_id** — logged as a transport warning.
    * **Tool completed after turn ended** — impossible in current architecture
      (harness waits for waves), but the trace records latency regardless so
      operators can audit lateness.

    The transport is the source of the current ``turn_id`` (updated per turn
    by :meth:`ChatTransport.run_turn`).
    """

    def __init__(self, transport: Any) -> None:
        self._transport = transport
        # Per-tool-start timestamps for latency accounting. Keyed on the
        # tool name+args hash because on_tool_call/on_tool_result don't
        # carry the provider-assigned tool_call_id.
        self._starts: dict[str, tuple[float, str]] = {}
        # Set of tool_call_ids seen in the current turn (invariant check).
        self._seen_ids: set[str] = set()
        self._pending_by_name: dict[str, deque[str]] = defaultdict(deque)

    # Called indirectly by ChatTransport.run_turn before a new turn.
    def reset_turn(self) -> None:
        self._starts.clear()
        self._seen_ids.clear()
        self._pending_by_name.clear()

    def _start_key(self, name: str, arguments: dict[str, Any]) -> str:
        return f"{name}:{id(arguments)}"

    def on_tool_call(self, name: str, arguments: dict[str, Any]) -> None:
        import time as _t

        call_id = str(arguments.get("_tool_call_id") or arguments.get("id") or "").strip()
        if not call_id:
            call_id = f"{name}:{uuid.uuid4().hex[:12]}"
        self._starts[self._start_key(name, arguments)] = (_t.monotonic(), call_id)
        # Record "requested" status so even tools that never report back
        # are visible in the journal tool_summary_json.
        turn_id = getattr(self._transport, "_current_turn_id", "") or ""
        if turn_id:
            if call_id in self._seen_ids:
                self._transport.journal.record_transport_warning(
                    turn_id=turn_id,
                    warning_type="duplicate_tool_call_id",
                    detail=f"tool_call_id {call_id!r} seen twice in turn",
                    elapsed_ms=0,
                )
            else:
                self._seen_ids.add(call_id)
            self._pending_by_name[name].append(call_id)
            self._transport.journal.record_tool_event(
                turn_id=turn_id,
                tool_name=name,
                tool_call_id=call_id,
                status="requested",
                latency_ms=0,
            )
            self._transport._emit_observation(
                surface="chat_repl",
                event_type="tool.called",
                session_id="",
                turn_id=turn_id,
                provider=getattr(self._transport, "_current_provider", ""),
                model=getattr(self._transport, "_current_model", ""),
                payload={
                    "tool_name": name,
                    "tool_call_id": call_id,
                    "arguments": dict(arguments),
                },
            )

    def on_tool_result(self, name: str, result: dict[str, Any]) -> None:
        import time as _t

        # Latency: closest matching start key that hasn't been consumed yet.
        lat_ms = 0
        call_id = ""
        # Best-effort: pop the newest start entry for this tool name.
        matches = [k for k in self._starts if k.startswith(f"{name}:")]
        if matches:
            key = matches[-1]
            started, call_id = self._starts.pop(key, (0.0, ""))
            if started > 0:
                lat_ms = int((_t.monotonic() - started) * 1000)
        if not call_id:
            call_id = str(result.get("tool_call_id") or "").strip()
        if not call_id:
            pending = self._pending_by_name.get(name)
            if pending:
                call_id = pending.popleft()
        if not call_id:
            call_id = f"{name}:{uuid.uuid4().hex[:12]}"

        status = "failed" if (isinstance(result, dict) and "error" in result) else "completed"
        turn_id = getattr(self._transport, "_current_turn_id", "") or ""
        if turn_id:
            self._transport.journal.record_tool_event(
                turn_id=turn_id,
                tool_name=name,
                tool_call_id=call_id,
                status=status,
                latency_ms=lat_ms,
            )
            self._transport._emit_observation(
                surface="chat_repl",
                event_type="tool.failed" if status == "failed" else "tool.completed",
                status="error" if status == "failed" else "ok",
                session_id="",
                turn_id=turn_id,
                provider=getattr(self._transport, "_current_provider", ""),
                model=getattr(self._transport, "_current_model", ""),
                payload={
                    "tool_name": name,
                    "tool_call_id": call_id,
                    "result": dict(result),
                },
                metrics={"latency_ms": lat_ms},
            )


class _LiveToolCallback(NullCallbacks):
    """Lightweight callback that writes live tool activity into ChatSessionState.

    Inherits from ``NullCallbacks`` so it automatically stays in sync with the
    callback protocol — only the hooks that need custom behaviour are overridden.
    """

    def __init__(self, state_ref: "list[ChatSessionState | None]") -> None:
        self._state_ref = state_ref

    def _state(self) -> "ChatSessionState | None":
        return self._state_ref[0]

    def on_turn_start(self, session_id: str, turn_number: int) -> None:
        s = self._state()
        if s is not None:
            s.live_tool_label = ""

    def on_tool_call(self, name: str, arguments: dict[str, Any]) -> None:
        s = self._state()
        if s is not None:
            first_arg = next(iter(arguments.values()), None) if arguments else None
            hint = f":{str(first_arg)[:20]}" if first_arg is not None else ""
            s.live_tool_label = f"{name}{hint}"

    def on_tool_result(self, name: str, result: dict[str, Any]) -> None:
        s = self._state()
        if s is not None:
            s.live_tool_label = ""

    def on_response(self, text: str) -> None:
        s = self._state()
        if s is not None:
            s.live_tool_label = ""

    def on_turn_end(self, session_id: str) -> None:
        s = self._state()
        if s is not None:
            s.live_tool_label = ""

    def on_tool_batch(self, names: list[str], parallel: bool) -> None:
        s = self._state()
        if s is not None and names:
            label = "+".join(names[:3])
            if len(names) > 3:
                label += f"+{len(names) - 3}"
            s.live_tool_label = label


class _HealthPolicyCallback(NullCallbacks):
    """Feeds live runtime warnings into the chat health monitor."""

    def __init__(
        self,
        monitor: ChatHealthMonitor,
        state_ref: "list[ChatSessionState | None]",
        *,
        cancel_fn: Any,
    ) -> None:
        self._monitor = monitor
        self._state_ref = state_ref
        self._cancel_fn = cancel_fn

    def _update_label(self) -> None:
        state = self._state_ref[0]
        if state is not None:
            state.health_label = self._monitor.status_label()

    def on_loop_warning(self, payload: dict[str, Any]) -> None:
        self._monitor.record_loop_warning(payload)
        self._update_label()
        if (
            str(payload.get("status") or "").lower() == "blocked"
            and self._monitor.should_cancel_after_loop_warning()
        ):
            try:
                self._cancel_fn()
            except Exception:
                pass

    def on_context_warning(self, warning: Any) -> None:
        self._monitor.record_context_warning(warning)
        self._update_label()


class ChatRepl:
    """Text REPL for interactive chat sessions."""

    def __init__(
        self,
        settings: Settings,
        event_log: EventLog,
        harness: AgentHarness,
        tools: AgentToolRegistry,
        console: Console,
        io: ChatIO | None = None,
        use_callbacks: bool = True,
        antahkarana_enabled: bool = True,
        health_policy: ChatHealthPolicy | dict[str, Any] | None = None,
    ):
        self.settings = settings
        self.event_log = event_log
        self.harness = harness
        self.tools = tools
        self.console = console
        self.io = io or TextChatIO(console)
        self.session_store = SessionStore(event_log)
        self._antahkarana_enabled = antahkarana_enabled
        self._antahkarana_loop: Any | None = None
        self._health_monitor = ChatHealthMonitor(
            policy=health_policy or default_chat_health_policy(),
            session_store=self.session_store,
            approval_policy=PermissionPolicy(settings.paths.db_path, approval_mode="safe"),
            context_max_tokens=settings.context.max_tokens,
        )

        # Paste tracker for large-text collapse (Claude Code style)
        self._paste_tracker = PasteTracker()

        # Checkpoint store for /undo support
        self._checkpoint_store = CheckpointStore()
        if hasattr(harness, "_checkpoint_store") and harness._checkpoint_store is None:
            harness._checkpoint_store = self._checkpoint_store

        # Cost tracker
        from brain.chat.cost_tracker import SessionCostTracker

        self._cost_tracker = SessionCostTracker()
        if hasattr(harness, "_cost_tracker") and harness._cost_tracker is None:
            harness._cost_tracker = self._cost_tracker

        # Context warning tracker
        from brain.context.compaction import ContextWarningTracker

        self._context_warning_tracker = ContextWarningTracker()
        if (
            hasattr(harness, "_context_warning_tracker")
            and harness._context_warning_tracker is None
        ):
            harness._context_warning_tracker = self._context_warning_tracker

        # Set up context compactor. The active model is only known once a
        # session starts, so ``run`` updates this to the model-aware budget.
        self.compactor = ContextCompactor(
            config=CompactionConfig(
                max_tokens=settings.context.max_tokens,
                preserve_recent=settings.context.preserve_recent,
                summarize_batch_size=settings.context.summarize_batch_size,
            ),
            summarizer=harness.provider if settings.context.auto_compact else None,
            model_context_window=None,
        )
        self.auto_compact = settings.context.auto_compact
        # Keep harness context warnings and auto-compaction aligned with REPL compactor + model window.  # noqa: E501
        harness._context_windows = dict(settings.models.context_windows)
        if settings.context.auto_compact and hasattr(harness, "_compactor"):
            harness._compactor = self.compactor

        # Skills subsystem
        self._skill_registry = SkillRegistry()
        self._skill_router = SkillRouter(
            score_threshold=settings.skills.score_threshold,
            max_selected=settings.skills.max_selected,
        )
        if settings.skills.enabled:
            try:
                from brain.skills.discovery import resolve_skill_roots

                roots = resolve_skill_roots(
                    list(settings.skills.roots),
                    include_codex_home=settings.skills.include_codex_home,
                )
                self._skill_registry.refresh(roots)
            except Exception:
                pass

        # Build command registry
        self._cmd_ctx = CommandContext(
            console=console,
            event_log=event_log,
            settings=settings,
            tools=tools,
            harness=harness,
            session_store=self.session_store,
            compactor=self.compactor,
            auto_compact=self.auto_compact,
        )
        self._cmd_ctx.repl = self
        self._registry = build_default_registry(self._cmd_ctx)

        # Mutable reference to the active ChatSessionState so _LiveToolCallback
        # can update live_tool_label without holding a back-reference to ChatRepl.
        self._live_state_ref: list[ChatSessionState | None] = [None]
        self._live_tool_cb = _LiveToolCallback(self._live_state_ref)

        callback_chain = []
        if use_callbacks:
            callback_chain.append(
                TerminalCallbacks(
                    console=console,
                    show_tool_calls=True,
                    show_thinking=False,
                    show_reflection=False,
                    settings=settings,
                    approval_store=ApprovalStore(settings.paths.db_path),
                    cancel_fn=lambda: harness.cancel("user_interrupt"),
                )
            )
        io_callbacks = self.io.build_callbacks()
        if io_callbacks is not None:
            callback_chain.append(io_callbacks)
        # Always append the live-tool callback so the toolbar is updated.
        callback_chain.append(self._live_tool_cb)
        self._health_cb = _HealthPolicyCallback(
            self._health_monitor,
            self._live_state_ref,
            cancel_fn=lambda: harness.cancel("health_policy"),
        )
        callback_chain.append(self._health_cb)
        # Plan-mode callback — added at run() time once PermissionMode is known
        self._plan_mode_cb: Any = None

        # Chat transport: reliability wrapper around harness.run_turn.
        # Owns fallback-visible notices, per-turn journal, content-idle
        # watchdog, and phase tracking.  The journal callback added below
        # feeds per-tool events into chat_turn_journal for /diag queries.
        from brain.chat.transport import ChatTransport, TransportConfig

        self._transport = ChatTransport(
            harness=harness,
            event_log=event_log,
            console=console,
            config=TransportConfig(),
            trace_state_dir=settings.paths.state_dir,
        )
        self._cmd_ctx.transport = self._transport
        self._cmd_ctx.health_monitor = self._health_monitor

        # Journaling callback: forwards each tool_call/tool_result into the
        # transport's turn journal with invariant detection (duplicate
        # tool_call_ids, orphaned completions).  See _JournalingToolCallback.
        self._journal_cb = _JournalingToolCallback(self._transport)
        callback_chain.append(self._journal_cb)

        if callback_chain:
            self.harness.callbacks = (
                callback_chain[0]
                if len(callback_chain) == 1
                else CompositeCallbacks(callback_chain)
            )

    def run(
        self,
        provider_name: str,
        model: str,
        web_mode: str,
        permission_mode: PermissionMode,
        top_k: int,
        show_citations: bool,
        agent_profile: str,
        enabled_tool_sets: tuple[str, ...],
        project_id: str | None = None,
        instruction_sources: tuple[str, ...] = (),
        conversation_mode: str = ConversationMode.ASK.value,
        session_id: str | None = None,
        save_transcript: bool = False,
        antahkarana_enabled: bool = True,
    ) -> None:
        sid = session_id or f"chat_{uuid.uuid4().hex[:12]}"
        existing_history: list[dict[str, str]] = []
        session_preexisting = self.session_store.exists(sid)
        if session_preexisting:
            session = self.session_store.load(sid)
            existing_history = session.to_history()
            self.event_log.log_chat_session(
                session_id=sid,
                provider=provider_name,
                model=model,
                web_mode=web_mode,
                title=session.metadata.title,
            )
        else:
            self.session_store.create(
                session_id=sid,
                provider=provider_name,
                model=model,
                web_mode=web_mode,
            )

        state = ChatSessionState(
            session_id=sid,
            web_mode=web_mode,
            top_k=top_k,
            show_citations=show_citations,
            save_transcript=save_transcript,
            history=existing_history,
            provider_name=provider_name,
            model=model,
            permission_mode=permission_mode,
            conversation_mode=parse_conversation_mode(conversation_mode).value,
            agent_profile=agent_profile,
            project_id=project_id,
            enabled_tool_sets=enabled_tool_sets,
            instruction_sources=instruction_sources,
            antahkarana_enabled=antahkarana_enabled or self._antahkarana_enabled,
            cost_tracker=self._cost_tracker,
        )
        if hasattr(self.tools, "active_provider_name"):
            self.tools.active_provider_name = provider_name
            self.tools.active_model = model
        effective_context_budget = self._effective_context_budget(state)
        self.compactor.model_context_window = effective_context_budget
        self._health_monitor.context_max_tokens = effective_context_budget
        self._health_monitor.start_session(sid)
        state.health_label = self._health_monitor.status_label()
        # Point the live-tool callback at the new session state.
        self._live_state_ref[0] = state
        self.tools.set_permission_mode(permission_mode)

        # Activate plan-mode callback when PermissionMode.PLAN is requested.
        # Inject it into (or replace) the harness callback chain so every tool
        # call in this session goes through the approval prompt.
        if permission_mode == PermissionMode.PLAN:
            from brain.agent.plan_mode import PlanModeCallbacks

            self._plan_mode_cb = PlanModeCallbacks(console=self.console)
            existing = self.harness.callbacks
            if isinstance(existing, CompositeCallbacks):
                existing.add(self._plan_mode_cb)
            else:
                self.harness.callbacks = CompositeCallbacks([existing, self._plan_mode_cb])
        else:
            self._plan_mode_cb = None
        header_parts = [
            f"Session: {state.session_id}",
            f"Profile: {state.agent_profile}",
            f"Provider: {provider_name} ({model})",
            f"Capabilities: {capability_summary(provider_capability(provider_name))}",
            f"Chat mode: {state.conversation_mode}",
            f"Permission: {state.permission_mode.value}",
            f"Web: {state.web_mode}",
        ]
        if state.antahkarana_enabled:
            header_parts.append("Antahkarana runtime: on")
        if state.project_id:
            header_parts.append(f"Project: {state.project_id}")
        header_parts.append(f"Health: {self._health_monitor.status_label()}")
        if existing_history:
            header_parts.append(f"Resumed with {len(existing_history)} prior messages")
        self.console.print(
            Panel(
                "\n".join(header_parts)
                + "\nType /help for basics, or /help all for the full command list.",
                title="sb chat",
                border_style="cyan",
            )
        )
        print_state_provider_warnings(self.console, state, self.harness)

        try:
            from brain.runtime.readiness import collect_cli_readiness

            readiness = collect_cli_readiness()
        except Exception:
            readiness = None
        if readiness is not None:
            if not readiness.promoted_knowledge_ready:
                self.console.print(f"[dim]{promoted_knowledge_guidance()}[/dim]")
            elif not readiness.context_index_ready:
                self.console.print(f"[dim]{offline_index_guidance()}[/dim]")

        # Show a single resume hint instead of a session dump.
        try:
            recent = self.session_store.list_session_overviews(limit=3, max_chars=80)
            recent = [s for s in recent if s.metadata.session_id != sid][:3]
            if recent:
                if session_preexisting:
                    next_session = recent[0].metadata.session_id
                    self.console.print(
                        "[dim]Other recent chats available. Use /session latest or /session list "
                        f"to switch (next: {next_session}).[/dim]"
                    )
                else:
                    latest = recent[0].metadata.session_id
                    self.console.print(
                        f"[dim]Recent chats available. Use /session latest, /session list, or restart with sb chat --resume (latest: {latest}).[/dim]"  # noqa: E501
                    )
        except Exception:
            pass

        # Set up prompt_toolkit session for rich REPL UX.
        pt_session = None
        self._pt_session: Any = None
        if _HAS_PROMPT_TOOLKIT and sys.stdin.isatty() and self.io.supports_prompt_session:
            pt_session = self._create_prompt_session(state)
            self._pt_session = pt_session
            self.console.print(
                "[dim]Prompt shortcuts: Ctrl-S save, Ctrl-T tools, Ctrl-Space complete, "
                "Ctrl-L clear, Alt+Enter newline, Ctrl-X Ctrl-E editor[/dim]"
            )

        _in_turn = False

        try:
            while True:
                try:
                    raw_user_input = self.io.read_user_input("you> ", pt_session=pt_session)
                except KeyboardInterrupt:
                    if _in_turn:
                        # Signal the harness to stop after the current wave
                        # so we get whatever partial response is available.
                        self.harness.cancel("user_interrupt")
                        _in_turn = False
                        self.console.print("\n[dim]Interrupting… returning partial result.[/dim]")
                        continue
                    self.console.print("\n[dim]Exiting chat...[/dim]")
                    break
                except EOFError:
                    self.console.print("\n[dim]Exiting chat...[/dim]")
                    break

                user_input = self._materialize_user_input(
                    raw_user_input,
                    prompt_session_active=pt_session is not None,
                )
                if not user_input.strip():
                    continue

                normalized_user_input = user_input.lstrip()

                if normalized_user_input.lower() == "exit":
                    user_input = "/exit"
                    normalized_user_input = user_input

                if normalized_user_input.startswith("/"):
                    if self._handle_slash_command(normalized_user_input, state):
                        break
                    continue

                # Shell escape: !cmd (display) or !!cmd (inject output into context)
                if normalized_user_input.startswith("!"):
                    self._handle_shell_escape(normalized_user_input, state)
                    continue

                if not self._health_allows_turn(state, stage="pre_turn"):
                    continue

                # Drag-drop auto-detection: single file path pasted into terminal
                user_input = self._maybe_enrich_file_drop(user_input, state)

                # Natural-language routing: detect "build an agent" phrases
                if self._nl_route(user_input, state):
                    continue

                # Prepend any pending shell output injected via !!cmd
                if state.pending_shell_inject:
                    user_input = f"{state.pending_shell_inject}\n\n---\n{user_input}"
                    state.pending_shell_inject = None

                # Prepend any pending file context from /file command or drag-drop
                if state.pending_file_context:
                    file_ctx = "\n\n".join(state.pending_file_context)
                    user_input = (
                        f"{file_ctx}\n\n---\n{user_input}" if user_input.strip() else file_ctx
                    )
                    state.pending_file_context.clear()
                    state.pending_file_question = None

                state.last_user_message = user_input
                if state.history is not None:
                    state.history.append({"role": "user", "content": user_input})

                # Auto-compact history if over token budget
                history_for_turn = state.history[:-1] if state.history else []
                if self.auto_compact and history_for_turn:
                    token_estimate = estimate_messages_tokens(history_for_turn)
                    if token_estimate > self._effective_context_budget(state):
                        result = self.compactor.compact(history_for_turn)
                        if result.was_compacted:
                            history_for_turn = result.messages
                            self.console.print(
                                f"[dim]Context compacted: {result.original_count} → {result.compacted_count} messages "  # noqa: E501
                                f"({result.tokens_saved} tokens saved)[/dim]"
                            )

                # Show spinner during pre-turn preparation
                self.harness.callbacks.on_turn_start(
                    state.session_id, getattr(self.harness, "_turn_count", 0)
                )

                # Run skill routing and antahkarana in parallel
                def _do_skill_routing() -> str | None:
                    if not (state.skills_enabled and self.settings.skills.enabled):
                        return None
                    try:
                        all_manifests = self._skill_registry.all_manifests()
                        if not all_manifests:
                            return None
                        decisions = self._skill_router.route(user_input, all_manifests)
                        selected_names = [d.skill_name for d in decisions if d.selected]
                        state.last_skill_explain = {
                            "decisions": [d.model_dump() for d in decisions],
                            "selected": selected_names,
                        }
                        if selected_names:
                            loaded = load_selected(all_manifests, selected_names)
                            return format_skill_context(loaded)
                    except Exception:
                        pass
                    return None

                with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                    skill_future = pool.submit(_do_skill_routing)
                    ak_future = pool.submit(self._build_antahkarana_context, user_input, state)
                    project_future = pool.submit(self._build_project_context, user_input, state)
                    skill_context_text = skill_future.result()
                    antahkarana_context_text = ak_future.result()
                    project_context_text = project_future.result()

                if skill_context_text and state.skills_debug:
                    self.console.print(
                        f"[dim]Skills selected: {', '.join(state.last_skill_explain.get('selected', []))}[/dim]"  # noqa: E501
                    )

                context_parts = [
                    part
                    for part in (
                        self._conversation_mode_context(state),
                        project_context_text,
                        antahkarana_context_text,
                        skill_context_text,
                    )
                    if part
                ]
                combined_context = "\n\n".join(context_parts) if context_parts else None

                _in_turn = True
                try:
                    turn = self._run_turn_interruptible(
                        state=state,
                        history_for_turn=history_for_turn,
                        user_input=user_input,
                        combined_context=combined_context,
                    )
                except WebSearchUnavailableError as exc:
                    if state.web_mode == "on":
                        self.console.print(f"[red]{exc}[/red]")
                        setup_hint = provider_setup_hint("gemini")
                        if setup_hint:
                            self.console.print(
                                "Set it in `.env` or Keychain via "
                                f"`{setup_hint}` and install `google-adk google-genai`."
                            )
                        else:
                            self.console.print(
                                "Configure Gemini/web-search dependencies before retrying."
                            )
                        continue
                    self.console.print(
                        "[yellow]web search unavailable; continuing local-only.[/yellow]"
                    )
                    self.console.print(f"[dim]{exc}[/dim]")
                    continue
                except RateLimitError as exc:
                    delay = exc.retry_after or 5
                    self.console.print(f"[yellow]Rate limited. Retrying in {delay}s...[/yellow]")
                    import time as _time

                    _time.sleep(delay)
                    continue
                except ProviderUnavailableError as exc:
                    failed_provider = str(
                        getattr(exc, "provider", "") or state.provider_name
                    ).strip()
                    suffix = f" ({failed_provider})" if failed_provider else ""
                    self.console.print(f"[yellow]Provider unavailable{suffix}.[/yellow]")
                    detail = str(getattr(exc, "message", "") or "").strip()
                    if detail and detail.lower() != "provider unavailable":
                        self.console.print(f"[dim]{detail}[/dim]")
                    setup_hint = provider_setup_hint(failed_provider or state.provider_name)
                    if setup_hint:
                        self.console.print(
                            f"[dim]Check credentials with `{setup_hint}`, switch via /provider <name>, or run sb doctor.[/dim]"  # noqa: E501
                        )
                    else:
                        self.console.print(
                            "[dim]Try: /provider <name> to switch, or check sb doctor[/dim]"
                        )
                    continue
                except AllProvidersFailedError as exc:
                    self.console.print("[red]All providers failed.[/red]")
                    for name, err in getattr(exc, "failures", []):
                        self.console.print(f"  [dim]{name}: {err}[/dim]")
                    self.console.print("[dim]Run sb doctor to check API keys.[/dim]")
                    continue
                except TurnCancelledError:
                    _in_turn = False
                    # Remove the user message we just appended — no response was
                    # generated, so leaving it would create an orphaned user turn.
                    if state.history and state.history[-1].get("role") == "user":
                        state.history.pop()
                    self.console.print("[dim]Interrupted.[/dim]")
                    continue
                except TokenBudgetExceededError:
                    self.console.print("[yellow]Context too long. Running /compact...[/yellow]")
                    if state.history:
                        result = self.compactor.compact(state.history)
                        if result.was_compacted:
                            state.history = list(result.messages)
                            self.console.print(
                                f"[dim]Compacted: {result.original_count} -> {result.compacted_count} messages[/dim]"  # noqa: E501
                            )
                    continue
                except Exception as exc:
                    err_text = str(exc).lower()
                    if "context_length_exceeded" in err_text or "context window" in err_text:
                        self.console.print(
                            "[yellow]Model context limit exceeded. Running /compact...[/yellow]"
                        )
                        if state.history:
                            result = self.compactor.compact(state.history)
                            if result.was_compacted:
                                state.history = list(result.messages)
                                self.console.print(
                                    f"[dim]Compacted: {result.original_count} -> {result.compacted_count} messages[/dim]"  # noqa: E501
                                )
                            else:
                                self.console.print(
                                    "[dim]Nothing to compact. Start a fresh session with --session new-id.[/dim]"  # noqa: E501
                                )
                        continue
                    self.console.print(f"[red]Error:[/red] {exc}")
                    self.console.print("[dim]Try /status or /exit and restart.[/dim]")
                    continue

                _in_turn = False
                state.last_turn_result = turn  # for /status and cost display
                state.last_context_pack = turn.context_pack_json
                state.last_local_citations = turn.local_citations
                state.last_web_citations = turn.web_citations
                if state.history is not None:
                    state.history.append({"role": "assistant", "content": turn.text})
                self.io.render_assistant_final(
                    turn.text, streamed=getattr(self.harness, "_last_streamed", False)
                )
                self._record_plan_or_apply_event(state, turn)

                # Plan-mode denial summary — show which tools were blocked
                if getattr(turn, "permission_denials", None):
                    denied_str = ", ".join(turn.permission_denials)
                    self.console.print(
                        f"[yellow]plan mode: {len(turn.permission_denials)} tool(s) denied: {denied_str}[/yellow]"  # noqa: E501
                    )

                # Token usage display — include cache hit rate and timing
                if hasattr(turn, "input_tokens") and turn.input_tokens:
                    cache_r = getattr(turn, "cache_read_tokens", 0)
                    elapsed = getattr(turn, "elapsed_ms", 0)
                    n_llm = getattr(turn, "num_turns", 0)
                    total_in = turn.input_tokens + cache_r
                    cache_pct = int(100 * cache_r / total_in) if total_in > 0 else 0
                    parts = [f"~{turn.input_tokens:,} in / ~{turn.output_tokens:,} out"]
                    if cache_pct >= 10:
                        parts.append(f"cache {cache_pct}%↑")
                    if n_llm > 1:
                        parts.append(f"{n_llm} calls")
                    if elapsed > 500:
                        parts.append(f"{elapsed / 1000:.1f}s")
                    reason = getattr(turn, "terminal_reason", "")
                    if reason and reason not in ("end_turn", ""):
                        parts.append(reason)
                    self.console.print(f"[dim]tokens: {' | '.join(parts)}[/dim]")

                # Context budget warning (one-time)
                if not state._context_warning_shown and state.history:
                    try:
                        tok = estimate_messages_tokens(state.history)
                        if tok > self._effective_context_budget(state) * 0.85:
                            self.console.print(
                                "[dim]Context 85% full. Use /compact to summarize.[/dim]"
                            )
                            state._context_warning_shown = True
                    except Exception:
                        pass
                # Kernel budget warning
                if hasattr(turn, "budget_snapshot") and turn.budget_snapshot:
                    snap = turn.budget_snapshot
                    remaining = snap.get("remaining_tool_calls")
                    max_calls = snap.get("max_tool_calls")
                    if remaining is not None and max_calls and remaining < max_calls * 0.2:
                        self.console.print(
                            f"[dim]Kernel budget: {remaining}/{max_calls} tool calls remaining[/dim]"  # noqa: E501
                        )
                for rendered_path in turn.rendered_content_paths:
                    self.console.print(
                        f"[yellow]Search suggestions saved to {rendered_path}[/yellow]"
                    )
                self._health_allows_turn(state, stage="post_turn", quiet=False)
        finally:
            self.io.close()

        if state.save_transcript:
            path = self._save_transcript(state)
            self.console.print(f"[green]Transcript saved:[/green] {path}")

    # ------------------------------------------------------------------
    # Shell escape:  !cmd  and  !!cmd
    # ------------------------------------------------------------------
    # Interruptible turn runner
    # ------------------------------------------------------------------

    def _run_turn_interruptible(
        self,
        *,
        state: "ChatSessionState",
        history_for_turn: list,
        user_input: str,
        combined_context: str | None,
    ):
        """Run harness.run_turn() in a background thread.

        The main thread owns /dev/tty and polls for ESC (\\x1b).  When ESC is
        pressed, harness.cancel() is called immediately — the spinner switches
        to "Interrupting…" — and we wait for the background thread to finish
        (the current in-flight LLM call completes, then the harness stops).

        Falls back to a plain synchronous call if /dev/tty is unavailable
        (e.g. piped input, test environments).
        """
        # ---- decide whether ESC polling is available --------------------
        _can_poll = False
        try:
            import termios as _termios  # noqa: F401

            _can_poll = os.path.exists("/dev/tty") and sys.stdin.isatty()
        except ImportError:
            pass

        # Prefer the reliability transport (journaling, fallback visibility,
        # phase tracking, content-idle watchdog).  Fall back to a direct
        # harness call only if transport isn't wired (e.g. under a test
        # that monkeypatches the harness directly).
        _turn_runner = (
            self._transport.run_turn
            if getattr(self, "_transport", None) is not None
            else self.harness.run_turn
        )

        if not _can_poll:
            # Non-interactive / test path — plain synchronous call.
            return _turn_runner(
                session_id=state.session_id,
                history=history_for_turn,
                user_message=user_input,
                top_k=state.top_k,
                web_mode=state.web_mode,
                show_citations=state.show_citations,
                runtime_provider=state.provider_name,
                runtime_model=state.model,
                skill_context=combined_context,
            )

        # ---- interactive path: run_turn in a thread, ESC on main --------
        _result: list = [None]
        _exc: list = [None]

        def _worker() -> None:
            try:
                _result[0] = _turn_runner(
                    session_id=state.session_id,
                    history=history_for_turn,
                    user_message=user_input,
                    top_k=state.top_k,
                    web_mode=state.web_mode,
                    show_citations=state.show_citations,
                    runtime_provider=state.provider_name,
                    runtime_model=state.model,
                    skill_context=combined_context,
                )
            except Exception as _e:
                _exc[0] = _e

        _thread = threading.Thread(target=_worker, daemon=True)
        _thread.start()

        # Poll /dev/tty for ESC from the main thread.
        _esc_detected = False
        try:
            import termios
            import tty as _tty

            _tty_fd = os.open("/dev/tty", os.O_RDONLY)
            _tty_old = termios.tcgetattr(_tty_fd)
            _tty.setcbreak(_tty_fd, termios.TCSANOW)
            try:
                while _thread.is_alive():
                    _ready, _, _ = _select_mod.select([_tty_fd], [], [], 0.05)
                    if _ready:
                        _ch = os.read(_tty_fd, 1)
                        if _ch == b"\x1b":
                            _esc_detected = True
                            # Visual feedback: find TerminalCallbacks through composite chain
                            _cb = getattr(self.harness, "callbacks", None)
                            if _cb is not None:
                                _tcb = (
                                    _cb
                                    if isinstance(_cb, TerminalCallbacks)
                                    else next(
                                        (
                                            c
                                            for c in getattr(_cb, "_callbacks", [])
                                            if isinstance(c, TerminalCallbacks)
                                        ),
                                        None,
                                    )
                                )
                                if _tcb is not None:
                                    try:
                                        _tcb._update_spinner("Interrupting…")
                                    except Exception:
                                        pass
                            self.harness.cancel("user_interrupt")
                            break
            finally:
                termios.tcsetattr(_tty_fd, termios.TCSADRAIN, _tty_old)
                os.close(_tty_fd)
        except Exception:
            pass

        if _esc_detected:
            # Give the worker a short window to finish cleanly (e.g. it was
            # already between tool calls and sees the cancel flag immediately).
            # If it hasn't stopped in ~2 s, abandon it and return to the REPL.
            _thread.join(timeout=2.0)
            raise TurnCancelledError()

        _thread.join()

        if _exc[0] is not None:
            raise _exc[0]
        return _result[0]

    # ------------------------------------------------------------------

    def set_conversation_mode(
        self,
        state: ChatSessionState,
        mode: str,
        *,
        apply_plan_id: str | None = None,
    ) -> None:
        resolved = resolve_chat_mode(
            conversation_mode=mode,
            apply_plan_id=apply_plan_id,
            requested_permission_mode=None,
            requested_approval_mode=None,
            default_permission_mode=self.settings.policies.permission_mode,
        )
        state.conversation_mode = resolved.conversation_mode.value
        state.pending_apply_plan_id = resolved.apply_plan_id
        state.permission_mode = resolved.permission_mode
        self.tools.set_permission_mode(resolved.permission_mode)
        from brain.chat.commands.config import _refresh_system_prompt

        _refresh_system_prompt(state, self._cmd_ctx)
        self.session_store.append_event(
            state.session_id,
            "session_state",
            {
                "status": "mode_updated",
                "session_id": state.session_id,
                "conversation_mode": state.conversation_mode,
                "apply_plan_id": state.pending_apply_plan_id,
                "permission_mode": state.permission_mode.value,
                "approval_mode": approval_mode_for_permission(state.permission_mode).value,
            },
        )

    def apply_plan_from_command(
        self,
        state: ChatSessionState,
        plan_id: str | None = None,
    ) -> None:
        plan = latest_plan_artifact(
            session_store=self.session_store,
            session_id=state.session_id,
            plan_id=plan_id,
        )
        if plan is None:
            target = f" {plan_id}" if plan_id else ""
            self.console.print(f"[yellow]No plan artifact found{target}.[/yellow]")
            return
        self.set_conversation_mode(
            state,
            ConversationMode.EXECUTE.value,
            apply_plan_id=str(plan.get("plan_id") or ""),
        )
        prompt = (
            f"Apply plan {plan.get('plan_id')}: "
            f"{plan.get('goal') or plan.get('summary') or 'execute the selected plan'}"
        )
        state.last_user_message = prompt
        state.history = state.history or []
        state.history.append({"role": "user", "content": prompt})
        history_for_turn = state.history[:-1]
        self.session_store.append_event(
            state.session_id,
            "plan_applied",
            {
                "plan_id": plan.get("plan_id"),
                "session_id": state.session_id,
                "source": "slash_command",
            },
        )
        try:
            turn = self._run_turn_interruptible(
                state=state,
                history_for_turn=history_for_turn,
                user_input=prompt,
                combined_context=mode_instruction_context(
                    conversation_mode=ConversationMode.EXECUTE,
                    apply_plan=plan,
                ),
            )
        except Exception as exc:
            if state.history and state.history[-1].get("role") == "user":
                state.history.pop()
            self.console.print(f"[red]Apply failed:[/red] {exc}")
            return
        state.pending_apply_plan_id = None
        state.last_turn_result = turn
        state.last_context_pack = turn.context_pack_json
        state.last_local_citations = turn.local_citations
        state.last_web_citations = turn.web_citations
        state.history.append({"role": "assistant", "content": turn.text})
        self.io.render_assistant_final(
            turn.text, streamed=getattr(self.harness, "_last_streamed", False)
        )

    def _conversation_mode_context(self, state: ChatSessionState) -> str | None:
        plan: dict[str, Any] | None = None
        if state.pending_apply_plan_id:
            plan = latest_plan_artifact(
                session_store=self.session_store,
                session_id=state.session_id,
                plan_id=state.pending_apply_plan_id,
            )
            if plan is None:
                self.console.print(
                    f"[yellow]Plan not found: {state.pending_apply_plan_id}. Continuing without apply context.[/yellow]"  # noqa: E501
                )
                state.pending_apply_plan_id = None
        mode_context = mode_instruction_context(
            conversation_mode=state.conversation_mode,
            apply_plan=plan,
        )
        if state.conversation_mode != ConversationMode.PLAN.value:
            return mode_context
        plan_grounding_context = build_plan_grounding_context(
            goal=state.last_user_message or "",
            cwd=Path.cwd(),
        )
        return "\n\n".join(part for part in (mode_context, plan_grounding_context) if part) or None

    def _record_plan_or_apply_event(self, state: ChatSessionState, turn: Any) -> None:
        if state.conversation_mode == ConversationMode.PLAN.value:
            artifact = build_plan_artifact(
                session_id=state.session_id,
                turn_id=str(getattr(turn, "turn_id", "") or ""),
                goal=state.last_user_message or "",
                assistant_text=str(getattr(turn, "text", "") or ""),
            )
            payload = artifact.to_event_payload()
            state.last_plan_artifact = payload
            self.session_store.append_event(state.session_id, "plan_artifact", payload)
            self.console.print(f"[dim]Plan saved: {artifact.plan_id}. Run /apply to execute.[/dim]")
        elif state.pending_apply_plan_id:
            self.session_store.append_event(
                state.session_id,
                "plan_applied",
                {
                    "plan_id": state.pending_apply_plan_id,
                    "session_id": state.session_id,
                    "source": "chat_turn",
                },
            )
            state.pending_apply_plan_id = None

    def _run_user_command_prompt(self, prompt: str, state: ChatSessionState) -> None:
        """Run an expanded user-defined-command prompt through the full LLM pipeline.

        Called by UserDefinedCommand so that custom TOML commands go through
        retrieval, tool-calling, antahkarana, and history just like typed input.
        """
        if not prompt.strip():
            return
        state.history = state.history or []
        state.history.append({"role": "user", "content": prompt})
        state.last_user_message = prompt
        try:
            turn = self._run_turn_interruptible(prompt, state)
            state.last_turn_result = turn
            state.last_context_pack = turn.context_pack_json
            state.last_local_citations = turn.local_citations
            state.last_web_citations = turn.web_citations
            state.history.append({"role": "assistant", "content": turn.text})
            self.io.render_assistant_final(
                turn.text, streamed=getattr(self.harness, "_last_streamed", False)
            )
        except Exception as exc:
            # Remove the orphaned user message on failure
            if state.history and state.history[-1].get("role") == "user":
                state.history.pop()
            self.console.print(f"[red]User command error:[/red] {exc}")

    # ------------------------------------------------------------------

    def _handle_shell_escape(self, user_input: str, state: ChatSessionState) -> bool:
        """Handle ``!cmd`` and ``!!cmd`` shell escapes.

        ``!cmd``  — run the shell command, print stdout/stderr to the console,
                    do NOT inject into the LLM context (pure side-effect).
        ``!!cmd`` — run the shell command AND queue the output for injection
                    as a context prefix in the next LLM turn.

        Returns True if the input was consumed (REPL should skip the LLM turn).
        """
        stripped = user_input.strip()
        if not stripped.startswith("!"):
            return False

        inject = stripped.startswith("!!")
        cmd = stripped[2:].strip() if inject else stripped[1:].strip()

        if not cmd:
            # bare `!` or `!!` — show pending inject if any
            if state.pending_shell_inject:
                self.console.print(
                    Panel(
                        state.pending_shell_inject,
                        title="Queued shell output (will be injected into next turn)",
                        border_style="yellow",
                    )
                )
            else:
                self.console.print(
                    "[dim]Usage: !<cmd>  or  !!<cmd> (inject output into context)[/dim]"
                )
            return True

        import subprocess as _sp

        self.console.print(f"[dim]$ {cmd}[/dim]")
        try:
            proc = _sp.run(
                cmd,
                shell=True,  # noqa: S602 — intentional shell escape
                capture_output=True,
                text=True,
                timeout=30,
            )
            output_parts = []
            if proc.stdout:
                self.console.print(proc.stdout, end="")
                output_parts.append(proc.stdout)
            if proc.stderr:
                self.console.print(f"[dim red]{proc.stderr}[/dim red]", end="")
                output_parts.append(proc.stderr)
            if proc.returncode != 0:
                self.console.print(f"[dim]Exit code {proc.returncode}[/dim]")

            if inject:
                combined = "".join(output_parts).strip()
                header = f"Shell output of `{cmd}`:\n```\n{combined}\n```"
                state.pending_shell_inject = header
                self.console.print(
                    "[dim]Shell output queued — it will be prepended to your next message.[/dim]"
                )
        except _sp.TimeoutExpired:
            self.console.print("[red]Command timed out after 30s.[/red]")
        except Exception as exc:
            self.console.print(f"[red]Shell error: {exc}[/red]")

        return True

    # ------------------------------------------------------------------
    # Natural-language routing
    # ------------------------------------------------------------------

    def _maybe_enrich_file_drop(self, user_input: str, state: ChatSessionState) -> str:
        """Detect a drag-drop file path and auto-attach its context.

        When a user drags a file into the terminal, the absolute path is pasted.
        We detect single-line inputs that are valid file paths, process the file,
        and enrich the message with the file's content/profile.

        Returns the (potentially enriched) user_input string.
        """
        from brain.chat.file_handler import build_enriched_message, detect_file_drop, process_file

        stripped = user_input.strip()
        # Only attempt detection for short, single-line inputs without spaces or with
        # shell-escaped spaces (typical of terminal drag-drop output)
        if "\n" in stripped or len(stripped) > 500:
            return user_input

        path = detect_file_drop(stripped)
        if path is None:
            return user_input

        self.console.print(f"[dim]Detected file: {path.name} — attaching as context…[/dim]")
        try:
            attachment = process_file(path)
            if attachment.error:
                self.console.print(f"[yellow]⚠  {attachment.summary_line}[/yellow]")
            else:
                self.console.print(f"[green]✓  {attachment.summary_line}[/green]")
            # Replace the bare path with enriched context + prompt hint
            return build_enriched_message("What can you tell me about this file?", attachment)
        except Exception as exc:
            self.console.print(f"[yellow]File auto-attach failed: {exc}[/yellow]")
            return user_input

    def _nl_route(self, text: str, state: ChatSessionState) -> bool:
        """Check for natural-language triggers and route them to slash commands.

        Returns True if the message was handled (REPL should skip LLM turn).
        """
        from brain.chat.commands.agent_builder import is_agent_build_intent
        from brain.workflows import WorkflowRegistry, WorkflowRunner

        if is_agent_build_intent(text):
            self.console.print(
                "[dim]Detected agent-build request — launching /agent build wizard...[/dim]"
            )
            self._handle_slash_command("/agent build", state)
            return True

        workflow_match = re.match(
            r"^\s*use\s+workflow\s+([a-zA-Z0-9_.-]+)(.*)$", text, re.IGNORECASE
        )
        if workflow_match:
            workflow_id = workflow_match.group(1).strip()
            remainder = workflow_match.group(2).strip()
            payload_inputs = self._parse_workflow_inputs(remainder)
            registry = WorkflowRegistry(settings=self.settings, db_path=self.settings.paths.db_path)
            row = registry.get_workflow(workflow_id)
            if row is None:
                self.console.print(f"[red]Unknown or disabled workflow:[/red] {workflow_id}")
                return True
            runner = WorkflowRunner(
                settings=self.settings,
                event_log=self.event_log,
                tools=self.tools,
                db_path=self.settings.paths.db_path,
            )
            summary = runner.run(
                workflow=row.spec,
                inputs=payload_inputs,
                session_id=state.session_id,
                trace_id=f"{state.session_id}:repl:workflow:{workflow_id}",
            )
            status = str(summary.get("status"))
            style = "green" if status == "completed" else "red"
            self.console.print(f"[{style}]Workflow {workflow_id}: {status}[/{style}]")
            if summary.get("error"):
                self.console.print(f"[red]Error:[/red] {summary['error']}")
            for artifact in summary.get("artifacts") or []:
                self.console.print(f"[yellow]Artifact:[/yellow] {artifact}")
            return True
        return False

    def _ensure_antahkarana_loop(self) -> Any | None:
        if self._antahkarana_loop is not None:
            return self._antahkarana_loop
        try:
            from brain.antahkarana.builder import build_stack
            from brain.antahkarana.loop import CognitiveLoop

            stack = build_stack(self.settings.paths.antahkarana_db_path)
            self._antahkarana_loop = CognitiveLoop(stack)
        except Exception:
            self._antahkarana_loop = None
        return self._antahkarana_loop

    def _build_antahkarana_context(self, user_input: str, state: ChatSessionState) -> str | None:
        if not state.antahkarana_enabled:
            return None
        self._ensure_antahkarana_loop()
        if self._antahkarana_loop is None:
            state.last_antahkarana = {
                "enabled": False,
                "error": "antahkarana_unavailable",
            }
            return None

        summary, context = build_chat_antahkarana_context(
            self.settings,
            user_input=user_input,
            session_id=state.session_id,
            provider=self._antahkarana_provider(),
            decision_store=getattr(self.harness, "decision_store", None),
            event_log=self.event_log,
            callsite="chat.repl.antahkarana",
        )
        state.last_antahkarana = summary
        return context

    def _build_project_context(self, user_input: str, state: ChatSessionState) -> str | None:
        if not state.project_id:
            return None
        try:
            from brain.projects.workspace import compile_project_workspace_context

            compiled = compile_project_workspace_context(
                self.settings,
                state.project_id,
                query=user_input,
                retriever=getattr(getattr(self.harness, "tools", None), "retriever", None),
            )
            return compiled.text
        except Exception:
            return None

    def _antahkarana_provider(self) -> Any | None:
        provider = getattr(self.harness, "provider", None)
        if provider is None:
            return None
        try:
            return copy.deepcopy(provider)
        except Exception:
            return provider

    @staticmethod
    def _infer_antahkarana_priority(text: str) -> float:
        return infer_antahkarana_priority(text)

    @staticmethod
    def _summarize_antahkarana_result(result: Any) -> dict[str, Any]:
        return summarize_antahkarana_result(result)

    @staticmethod
    def _render_antahkarana_context(summary: dict[str, Any]) -> str:
        return render_antahkarana_context(summary)

    @staticmethod
    def _parse_workflow_inputs(raw: str) -> dict[str, Any]:
        if not raw:
            return {}
        out: dict[str, Any] = {}
        try:
            tokens = shlex.split(raw)
        except ValueError:
            return out
        for token in tokens:
            if "=" not in token:
                continue
            key, value = token.split("=", 1)
            key = key.strip()
            if not key:
                continue
            parsed: Any = value
            try:
                parsed = json.loads(value)
            except json.JSONDecodeError:
                parsed = value
            out[key] = parsed
        return out

    # Slash command dispatch
    # ------------------------------------------------------------------

    def _handle_slash_command(self, text: str, state: ChatSessionState) -> bool:
        """Dispatch a slash command to the registry.  Returns True to exit."""
        tokens = tokenize_slash(text, self.console)
        if not tokens:
            return False

        cmd_name = tokens[0].lstrip("/").lower()
        command = self._registry.get(cmd_name)
        if command is None:
            suggestions = difflib.get_close_matches(
                cmd_name,
                self._registry.command_names(),
                n=3,
                cutoff=0.45,
            )
            if suggestions:
                suggestion_text = ", ".join(f"/{name}" for name in suggestions)
                self.console.print(
                    f"[red]Unknown command:[/red] /{cmd_name}. Did you mean: {suggestion_text} ?"
                )
            else:
                self.console.print(f"[red]Unknown command:[/red] /{cmd_name}. Try /help")
            return False

        return command.handle(tokens, state, self._cmd_ctx)

    def _materialize_user_input(self, raw_user_input: str, *, prompt_session_active: bool) -> str:
        """Expand any in-buffer paste placeholders without trimming user text."""
        if not prompt_session_active:
            return raw_user_input
        return self._paste_tracker.expand_placeholders(raw_user_input)

    # ------------------------------------------------------------------
    # Prompt toolkit session
    # ------------------------------------------------------------------

    def _create_prompt_session(self, state: ChatSessionState):
        history_path = Path.home() / ".config" / "secondbrain" / "chat_history"
        history_path.parent.mkdir(parents=True, exist_ok=True)

        key_bindings = KeyBindings()

        @key_bindings.add("c-s")
        def _save_binding(event) -> None:
            _ = event

            def _save() -> None:
                path = self._save_transcript(state)
                self.console.print(f"[green]Transcript saved:[/green] {path}")

            run_in_terminal(_save)

        @key_bindings.add("c-t")
        def _tools_binding(event) -> None:
            _ = event

            def _show_tools() -> None:
                # Use command-context tools to reflect runtime profile switches.
                rows = self._cmd_ctx.tools.describe_tools(state.web_mode)
                table = Table(title="Available Tools")
                table.add_column("Tool", style="cyan")
                table.add_column("Kind", style="magenta")
                table.add_column("Status", style="green")
                table.add_column("Note", style="white")
                for row in rows:
                    table.add_row(row["name"], row["kind"], row["status"], row["note"])
                self.console.print(table)

            run_in_terminal(_show_tools)

        @key_bindings.add("c-space")
        def _complete_binding(event) -> None:
            event.app.current_buffer.start_completion(select_first=False)

        @key_bindings.add("c-l")
        def _clear_binding(event) -> None:
            event.app.renderer.clear()

        @key_bindings.add("enter")
        def _submit_binding(event) -> None:
            event.current_buffer.validate_and_handle()

        @key_bindings.add("escape", "enter")
        def _newline_binding(event) -> None:
            event.current_buffer.insert_text("\n")

        @key_bindings.add(Keys.BracketedPaste, eager=True)
        def _paste_binding(event) -> None:
            data = event.data.replace("\r\n", "\n").replace("\r", "\n")
            event.current_buffer.insert_text(self._paste_tracker.collapse_for_buffer(data))

        slash_completer = NestedCompleter.from_nested_dict(self._registry.build_completions())
        vault_completer = _VaultPathCompleter(self.settings.paths.vault)
        combined_completer = merge_completers([slash_completer, vault_completer])

        return PromptSession(
            history=FileHistory(str(history_path)),
            auto_suggest=AutoSuggestFromHistory(),
            completer=combined_completer,
            complete_while_typing=True,
            complete_style=CompleteStyle.MULTI_COLUMN,
            editing_mode=EditingMode.EMACS,
            enable_history_search=True,
            multiline=True,
            prompt_continuation=lambda width, line_number, is_soft_wrap: "... ",
            key_bindings=key_bindings,
            bottom_toolbar=lambda: self._prompt_toolbar(state),
            enable_open_in_editor=True,
            validator=_SlashInputValidator(self._registry),
            validate_while_typing=True,
        )

    def _prompt_toolbar(self, state: ChatSessionState) -> str:
        think_level = self.harness._thinking.config.level.value
        ctx_label = _toolbar_context_label(
            state,
            max_tokens=self._effective_context_budget(state),
            estimate_messages_tokens_fn=estimate_messages_tokens,
        )
        # Cost label
        cost_label = ""
        if state.cost_tracker is not None:
            cost_label = f"| {state.cost_tracker.format_oneline()} "
        # Live tool activity (set by _on_tool_activity; cleared at turn end)
        tool_label = ""
        if state.live_tool_label:
            tool_label = f"| ⚙ {state.live_tool_label} "
        health_label = f"| health:{state.health_label} "
        # Shell inject indicator
        shell_label = "| !!pending " if state.pending_shell_inject else ""
        # Turn count
        turn_count = getattr(self.harness._thinking, "turn_count", 0)
        turns_label = f"| t{turn_count} " if turn_count else ""
        return (
            f" {state.provider_name}:{state.model} "
            f"| {state.permission_mode.value} "
            f"{cost_label}"
            f"| {ctx_label} "
            f"{health_label}"
            f"| think:{think_level} "
            f"{turns_label}"
            f"{tool_label}"
            f"{shell_label}"
            f"| /help "
        )

    def _effective_context_budget(self, state: ChatSessionState | None = None) -> int:
        from brain.context.compaction import get_effective_budget

        model = ""
        if state is not None:
            model = str(getattr(state, "model", "") or "")
        if not model:
            model = str(getattr(self.tools, "active_model", "") or "")
        budget = get_effective_budget(model or None, self.settings.models.context_windows)
        return max(1, int(budget or self.settings.context.max_tokens))

    # ------------------------------------------------------------------
    # Health policy gate
    # ------------------------------------------------------------------

    def _health_allows_turn(
        self,
        state: ChatSessionState,
        *,
        stage: str,
        quiet: bool = False,
    ) -> bool:
        allowed, evaluation = self._health_monitor.enforce_if_needed(
            state,
            self._transport,
            stage=stage,
        )
        state.health_label = self._health_monitor.status_label()
        if allowed:
            return True
        if quiet:
            return False
        first = evaluation.breaches[0] if evaluation.breaches else {}
        request_id = self._health_monitor.request_id
        action_line = (
            f"Approval required: {request_id}. Run /health approve or approve it in the UI."
            if self._health_monitor.status == "awaiting_approval"
            else "Paused. Run /health resume to continue once, or /health observe to disable enforcement."  # noqa: E501
        )
        self.console.print(
            Panel(
                "\n".join(
                    [
                        str(first.get("detail") or "Health policy threshold crossed."),
                        f"Score: {evaluation.score}/100",
                        action_line,
                    ]
                ),
                title="Chat Health Policy",
                border_style="yellow",
            )
        )
        return False

    # ------------------------------------------------------------------
    # Transcript saving
    # ------------------------------------------------------------------

    def _save_transcript(self, state: ChatSessionState) -> Path:
        return ChatRepl._save_transcript_static(state, self.settings)

    @staticmethod
    def _save_transcript_static(state: ChatSessionState, settings: Settings) -> Path:
        meetings_dir = settings.paths.vault / "04_meetings"
        inbox_dir = settings.paths.vault / "00_inbox"
        out_dir = meetings_dir if meetings_dir.exists() else inbox_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = out_dir / f"chat_{state.session_id}_{ts}.md"

        lines = [
            "---",
            f"session_id: {state.session_id}",
            f"web_mode: {state.web_mode}",
            f"saved_at: {datetime.now().isoformat()}",
            "---",
            "",
            "# Chat Transcript",
            "",
        ]
        history = state.history or []
        for msg in history:
            role = msg["role"]
            content = msg["content"].strip()
            lines.append(f"## {role.title()}")
            lines.append("")
            lines.append(content)
            lines.append("")

        out_path.write_text("\n".join(lines), encoding="utf-8")
        return out_path
