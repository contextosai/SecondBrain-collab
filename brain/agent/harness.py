"""Agent harness — thin façade over production-grade collaborators.

Parallel READ_ONLY tool calls may execute in a capped thread pool
(``parallel_tool_max_workers``, default 8). Callbacks may run on worker threads;
see :class:`brain.agent.callbacks.AgentCallbacks`.

The bounded tool-calling loop is implemented by delegating to:
  - TurnPreparer       — message assembly, per-turn render hash
  - TurnBudget         — explicit resource envelope (steps / tool calls / reflections)
  - TurnRuntimeState   — all per-turn mutable state; late-write gate
  - ToolScheduler      — safe wave partitioning (LOCAL_WRITE always sequential)
  - ReplayControl      — idempotency-aware dedup
  - BoundedToolExecutor — deadline-aware tool execution
  - ReflectionEngine   — budget-aware LLM reflection step
  - TurnFinalizer      — citations, memory, decision records, judge scheduling

AgentHarness itself holds no mutable per-turn state after __init__.
"""

from __future__ import annotations

import concurrent.futures
import json
import logging
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from brain.agent.thinking import (
    ThinkingConfig,
    ThinkingManager,
    ThinkLevel,
)
from brain.agent.tools import AgentToolRegistry
from brain.agent_harness.turn_traces import record_agent_harness_turn_trace
from brain.decisions.store import RuntimeDecisionStore
from brain.obs.tracing import get_tracer as _get_tracer
from brain.prompts import PromptStore
from brain.providers import LLMProvider
from brain.providers.base import ProviderResult, ToolCall
from brain.runtime.quota import UsageBreakdown
from brain.state import EventLog

# Module-level OTEL tracer
_TRACER = _get_tracer("secondbrain.agent")
logger = logging.getLogger(__name__)
_PROMPT_STORE = PromptStore(allow_overrides=False)


def _set_llm_span_input(otel_span: Any, *, model_name: str) -> None:
    """Set OpenInference LLM span input attributes. Best-effort — never raises."""
    try:
        from openinference.semconv.trace import OpenInferenceSpanKindValues, SpanAttributes

        otel_span.set_attribute(
            SpanAttributes.OPENINFERENCE_SPAN_KIND,
            OpenInferenceSpanKindValues.LLM.value,
        )
        if model_name:
            otel_span.set_attribute(SpanAttributes.LLM_MODEL_NAME, model_name)
    except Exception:
        pass


def _set_llm_span_output(otel_span: Any, *, result: ProviderResult) -> None:
    """Set OpenInference LLM span output attributes. Best-effort — never raises."""
    try:
        from openinference.semconv.trace import SpanAttributes

        otel_span.set_attribute(SpanAttributes.LLM_TOKEN_COUNT_PROMPT, result.input_tokens)
        otel_span.set_attribute(SpanAttributes.LLM_TOKEN_COUNT_COMPLETION, result.output_tokens)
        if result.text:
            otel_span.set_attribute(SpanAttributes.OUTPUT_VALUE, result.text[:2000])
    except Exception:
        pass


if TYPE_CHECKING:
    from brain.agent.governance import GovernanceGate
    from brain.intelligence import AutonomousResearchLearner
    from brain.memory import MemoryExtractor, MemoryRetriever

# Production-grade collaborators
from brain.agent.artifact_store import ArtifactStore, get_global_artifact_store  # noqa: E402
from brain.agent.callbacks import AgentCallbacks, NullCallbacks  # noqa: E402
from brain.agent.loop_guard import AgentLoopGuard  # noqa: E402
from brain.agent.reflection_engine import ReflectionEngine  # noqa: E402
from brain.agent.replay_control import ReplayControl  # noqa: E402
from brain.agent.tool_executor_v2 import BoundedToolExecutor  # noqa: E402
from brain.agent.tool_outcomes import (  # noqa: E402
    ToolDenied,
    ToolExecutionResult,
    ToolOutcome,
    outcome_blocks_tool,
    outcome_is_error,
    outcome_to_model_content,
    outcome_type_label,
)
from brain.agent.tool_scheduler import ToolScheduler  # noqa: E402
from brain.agent.tool_selector import SemanticToolSelector  # noqa: E402
from brain.agent.tool_validator import MAX_REPAIR_ATTEMPTS, ToolArgValidator  # noqa: E402
from brain.agent.turn_budget import TurnBudget  # noqa: E402
from brain.agent.turn_finalizer import TurnFinalizer  # noqa: E402
from brain.agent.turn_preparer import TurnPreparer  # noqa: E402
from brain.agent.turn_state import TurnRuntimeState  # noqa: E402
from brain.chat.checkpoints import CheckpointStore  # noqa: E402
from brain.chat.cost_tracker import SessionCostTracker  # noqa: E402
from brain.context.compaction import (  # noqa: E402
    DEFAULT_CONTEXT_WARNING_BUDGET,
    ContextCompactor,
    ContextWarningTracker,
    get_effective_budget,
)

SYSTEM_PROMPT: str = _PROMPT_STORE.resolve("agent.profile.default").text or ""

# Public constants (used by agent_runtime and tests)
TOOL_MESSAGE_MAX_CHARS = 12_000
TOOL_CALL_TIMEOUT_S = 45
# After this many tool-calling iterations without the model answering, force a
# final synthesis — stops a weaker model from over-searching (10+ local_search
# calls) and ballooning tokens. Only applies when max_steps wasn't set explicitly
# (planner / deep profiles keep their full budget).
CHAT_TOOL_CONVERGENCE_CAP = 6
# Rolling tool-result window. The N most recent tool results stay full so the
# model reasons on fresh data; older ones are trimmed to a short stub so the
# growing history isn't re-sent verbatim every iteration. Bounds the cumulative
# input-token cost of a search-heavy turn.
TOOL_RESULT_RECENT_FULL = 3
TOOL_RESULT_STALE_MAX_CHARS = 600
# Cap parallel READ_ONLY tool execution to avoid spawning unbounded threads per wave.
DEFAULT_PARALLEL_TOOL_MAX_WORKERS = 8
LOW_CONTEXT_SYSTEM_PROMPT = (
    "You are SecondBrain. Reply naturally and briefly to short greetings or thanks. "
    "Do not call tools, claim persistent changes, or reference hidden context."
)
# Directive for the forced final-synthesis pass when the tool loop did not
# converge on its own. The model must answer from what it has already gathered.
FINAL_SYNTHESIS_HINT = (
    "You have gathered enough context. Do NOT call any more tools. "
    "Answer the user's question now, directly and concisely, using the information "
    "already retrieved above. If the evidence is thin, say what you found and what "
    "is still uncertain — but give your best concrete answer."
)


# ---------------------------------------------------------------------------
# Public result type
# ---------------------------------------------------------------------------


@dataclass
class TurnResult:
    text: str
    local_citations: list[str] = field(default_factory=list)
    web_citations: list[dict[str, str]] = field(default_factory=list)
    rendered_content_paths: list[str] = field(default_factory=list)
    context_pack_json: dict[str, Any] | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    cost_usd: float = 0.0
    usage_available: bool = True

    # ---- Observability fields (mirroring Claude Code's result event) ----
    # Why the turn ended: "end_turn" | "max_steps" | "timeout" | "cancelled" | "loop_guard"
    terminal_reason: str = "end_turn"
    # Total wall-clock time in milliseconds
    elapsed_ms: int = 0
    # Number of LLM round-trips (each tool-wave → LLM call counts as one)
    num_turns: int = 0
    # Per-LLM-call token breakdown — one dict per generate() call
    iterations: list[dict[str, Any]] = field(default_factory=list)
    # Tool calls denied by the user (plan mode) or a pre-hook callback
    permission_denials: list[str] = field(default_factory=list)

    # ---- Transport / reliability observability (read by ChatTransport) --
    # True if any LLM round-trip in this turn came back degraded (fallback).
    degraded: bool = False
    # Human-readable reason the most recent degradation fired.
    degradation_reason: str = ""
    # Name of the provider that actually produced the final response.
    responding_provider: str = ""
    # Per-provider failure records captured by ProviderChain during this turn.
    provider_failures: list[dict[str, str]] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


@dataclass
class _MemoryContextBundle:
    formatted_text: str = ""
    preferences: list[str] = field(default_factory=list)


_LOW_CONTEXT_CHAT_TURNS: frozenset[str] = frozenset(
    {
        "hi",
        "hi there",
        "hello",
        "hello there",
        "hey",
        "hey there",
        "yo",
        "sup",
        "thanks",
        "thank you",
        "thx",
        "ty",
        "good morning",
        "good afternoon",
        "good evening",
    }
)

_LOW_CONTEXT_BLOCKING_TERMS: frozenset[str] = frozenset(
    {
        "add",
        "analyze",
        "api",
        "build",
        "calendar",
        "can",
        "code",
        "commit",
        "config",
        "continue",
        "could",
        "create",
        "delete",
        "do",
        "doc",
        "edit",
        "email",
        "explain",
        "file",
        "find",
        "fix",
        "how",
        "issue",
        "list",
        "meeting",
        "memory",
        "model",
        "open",
        "please",
        "pr",
        "proceed",
        "project",
        "push",
        "recall",
        "remember",
        "remove",
        "repo",
        "review",
        "run",
        "search",
        "should",
        "show",
        "summarize",
        "task",
        "test",
        "todo",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "would",
        "write",
    }
)


def _is_low_context_chat_turn(user_message: str) -> bool:
    """Return True for short social turns that do not need retrieval or tools."""
    raw = str(user_message or "").strip()
    if not raw or len(raw) > 48:
        return False
    if any(marker in raw for marker in ("?", "\n", "`", "/", "\\")):
        return False

    normalized = re.sub(r"[^\w\s']", " ", raw.lower())
    normalized = re.sub(r"\s+", " ", normalized).strip()
    if not normalized:
        return False

    terms = set(normalized.split())
    if terms & _LOW_CONTEXT_BLOCKING_TERMS:
        return False

    return normalized in _LOW_CONTEXT_CHAT_TURNS


# ---------------------------------------------------------------------------
# AgentHarness
# ---------------------------------------------------------------------------


class AgentHarness:
    """Bounded chat turn executor.

    Stateless after construction: all per-turn mutable data lives in a
    ``TurnRuntimeState`` object created at the start of each ``run_turn`` call.
    """

    def __init__(
        self,
        provider: LLMProvider,
        tools: AgentToolRegistry,
        event_log: EventLog,
        memory_retriever: "MemoryRetriever | None" = None,
        memory_extractor: "MemoryExtractor | None" = None,
        autonomous_research_learner: "AutonomousResearchLearner | None" = None,
        decision_store: RuntimeDecisionStore | None = None,
        max_steps: int = 6,
        timeout_s: int = 60,
        think_level: ThinkLevel | str = ThinkLevel.OFF,
        reflect_every: int = 0,
        callbacks: AgentCallbacks | None = None,
        system_prompt: str | None = None,
        stream: bool = False,
        prompt_id: str | None = None,
        prompt_version: str | None = None,
        prompt_tags: frozenset[str] | None = None,
        prompt_engine: str | None = None,
        prompt_render_hash: str | None = None,
        prompt_variables: tuple[str, ...] | None = None,
        redact_logs: bool = False,
        checkpoint_store: CheckpointStore | None = None,
        cost_tracker: SessionCostTracker | None = None,
        parallel_enabled: bool = True,
        context_warning_tracker: ContextWarningTracker | None = None,
        run_context_metadata: dict[str, Any] | None = None,
        enable_tool_validation: bool = True,
        enable_semantic_selection: bool = False,
        max_tools_per_turn: int = 25,
        auto_compact: bool = True,
        context_token_budget: int | None = None,
        context_windows: dict[str, int] | None = None,
        parallel_tool_max_workers: int = DEFAULT_PARALLEL_TOOL_MAX_WORKERS,
        serialize_parallel_pre_tool_callbacks: bool = False,
        loop_guard_max_repeats: int = 3,
        tool_selection_score_fn: Callable[[str, list[dict[str, Any]]], dict[str, float]]
        | None = None,
        skip_context_for_low_signal_turns: bool = True,
        trace_state_dir: Path | str | None = None,
        trace_surface: str = "agent_harness",
        trace_runner_kind: str = "agentic",
        governance: "GovernanceGate | None" = None,
    ):
        self.provider = provider
        self.tools = tools
        self.event_log = event_log
        self._governance = governance
        # Privacy (#14): when governance enforces, it owns the redaction decision —
        # PII is redacted from logs regardless of the legacy config flag.
        self._redact_logs = redact_logs or (governance.redact_logs if governance else False)
        self._prompt_id = prompt_id or ""
        self._prompt_version = prompt_version or ""
        self._prompt_tags: frozenset[str] = prompt_tags if prompt_tags is not None else frozenset()
        self._prompt_engine = prompt_engine or "minimal"
        self._prompt_render_hash = prompt_render_hash or ""
        self._prompt_variables = tuple(prompt_variables or ())
        self._run_context_metadata = dict(run_context_metadata or {})
        if governance is not None:
            # Every tool's RunContext carries the release fingerprint + governing
            # agent so the executor and event log can pin "what shipped" (#35).
            self._run_context_metadata.setdefault(
                "release_fingerprint", governance.release_fingerprint()
            )
            self._run_context_metadata.setdefault("governing_agent", governance.agent_name)
        self.memory_retriever = memory_retriever
        self.memory_extractor = memory_extractor
        if self.memory_extractor is not None:
            bind_provider = getattr(self.memory_extractor, "set_llm_provider", None)
            if callable(bind_provider):
                bind_provider(self.provider)
        self.autonomous_research_learner = autonomous_research_learner
        self.decision_store = decision_store
        self.max_steps = max_steps
        self._explicit_max_steps = False
        self.timeout_s = timeout_s
        self.callbacks = callbacks or NullCallbacks()
        self._system_prompt = system_prompt
        self._stream = stream
        self._last_streamed: bool = False

        # Cancel/interrupt support: any thread may call cancel() to request
        # graceful early exit from the current turn's tool loop.
        self._cancel_event = threading.Event()
        self._cancel_reason: str = ""

        if isinstance(think_level, str):
            think_level = ThinkLevel.from_string(think_level)
        self._thinking = ThinkingManager(
            ThinkingConfig(level=think_level, reflect_every=reflect_every)
        )
        self._checkpoint_store = checkpoint_store
        self._cost_tracker = cost_tracker
        self._parallel_enabled = parallel_enabled
        self._context_warning_tracker = context_warning_tracker
        self._context_token_budget = context_token_budget
        self._context_windows = dict(context_windows) if context_windows else None
        self._context_budget: int = DEFAULT_CONTEXT_WARNING_BUDGET
        self._parallel_tool_max_workers = max(1, int(parallel_tool_max_workers))
        # Governance writes per-tool decisions to shared stateful stores (approval
        # audit, kill-switch file, Antahkarana sqlite); serialize the pre-tool phase
        # when it is enabled so parallel waves cannot race those writers.
        self._serialize_parallel_pre_tool_callbacks = (
            serialize_parallel_pre_tool_callbacks or governance is not None
        )
        self._pre_tool_serial_lock = threading.Lock()
        self._loop_guard_max_repeats = max(2, int(loop_guard_max_repeats))
        self._skip_context_for_low_signal_turns = bool(skip_context_for_low_signal_turns)
        self._trace_state_dir = trace_state_dir
        self._trace_surface = str(trace_surface or "agent_harness")
        self._trace_runner_kind = str(trace_runner_kind or "agentic")

        self._tool_validator = ToolArgValidator(tools) if enable_tool_validation else None
        self._tool_selector = (
            SemanticToolSelector(
                max_tools=max_tools_per_turn,
                score_fn=tool_selection_score_fn,
            )
            if enable_semantic_selection
            else None
        )
        self._auto_compact = auto_compact
        self._compactor = ContextCompactor() if auto_compact else None
        # Opt-in reversible pre-pass (SB_COMPRESS_TOOL_OUTPUT). When set, large
        # tool outputs are content-compressed in place — reversibly, with
        # <<restore:HASH>> markers — before the lossy summarize path runs, often
        # clearing the budget without dropping any turns. Default off → None, so
        # the live compaction behavior is byte-identical unless opted in.
        from brain.agent.tool_payloads import build_reversible_tool_output_compactor

        self._reversible_compactor = build_reversible_tool_output_compactor()

        # ---- Collaborators -----------------------------------------------
        self._artifact_store: ArtifactStore = get_global_artifact_store()
        self._scheduler = ToolScheduler()

        self._turn_preparer = TurnPreparer(
            provider=self.provider,
            system_prompt=self._system_prompt,
            prompt_id=self._prompt_id,
            prompt_version=self._prompt_version,
            prompt_tags=self._prompt_tags,
            prompt_engine=self._prompt_engine,
            prompt_variables=self._prompt_variables,
            run_context_metadata=self._run_context_metadata,
            event_log=self.event_log,
        )

        self._bounded_executor = BoundedToolExecutor(
            tools_registry=self.tools,
            callbacks=self.callbacks,
            event_log=self.event_log,
            checkpoint_store=self._checkpoint_store,
            artifact_store=self._artifact_store,
            thinking_manager=self._thinking,
            run_context_metadata=self._run_context_metadata,
        )

        self._reflection_engine = ReflectionEngine(
            provider=self.provider,
            thinking_manager=self._thinking,
            callbacks=self.callbacks,
        )

        self._finalizer = TurnFinalizer(
            event_log=self.event_log,
            callbacks=self.callbacks,
            decision_store=self.decision_store,
            memory_extractor=self.memory_extractor,
            autonomous_research_learner=self.autonomous_research_learner,
            provider=self.provider,
            prompt_id=self._prompt_id,
            prompt_version=self._prompt_version,
            prompt_tags=self._prompt_tags,
            redact_logs=self._redact_logs,
            governance=self._governance,
        )

    # ------------------------------------------------------------------ #
    # Cancel / interrupt API
    # ------------------------------------------------------------------ #

    def cancel(self, reason: str = "user_interrupt") -> None:
        """Request graceful cancellation of the current in-flight turn.

        The tool loop checks the cancel event after each wave and breaks early,
        returning whatever partial response has been accumulated so far.  Safe
        to call from any thread (e.g. a REPL KeyboardInterrupt handler).
        """
        self._cancel_reason = reason
        self._cancel_event.set()

    def reset_cancel(self) -> None:
        """Clear the cancel flag so the next turn can run normally."""
        self._cancel_event.clear()
        self._cancel_reason = ""

    # ------------------------------------------------------------------ #
    # Adaptive step budget
    # ------------------------------------------------------------------ #

    @staticmethod
    def _compute_adaptive_max_steps(user_message: str, base_max: int) -> int:
        """Return a turn step budget tuned to the apparent complexity of the query.

        Heuristics (fast, no LLM call):
          - Counting question words / "how many / list all / compare …" → more steps
          - Very short queries (< 12 tokens) → fewer steps
          - Queries referencing multiple files / paths → extra steps
          - Questions with "and then / also / additionally" → extra steps
        Caps at 3 × base_max to prevent runaway execution.
        """
        import re

        text = user_message.strip().lower()
        words = text.split()
        n = len(words)

        steps = base_max

        # Only reduce for very short trivial queries AND only when base_max is
        # large enough that a reduction makes sense (avoids breaking tests that
        # set a small explicit max_steps).
        if n <= 3 and base_max >= 6:
            steps = max(3, base_max - 2)

        # Multi-part or deeply analytical queries need more
        multi_conjunctions = len(
            re.findall(r"\b(and then|also|additionally|furthermore|next)\b", text)
        )
        if multi_conjunctions >= 2:
            steps += 2

        # Enumeration / list / compare keywords imply multiple tool calls
        analytical_kw = re.findall(
            r"\b(list|enumerate|compare|summarize|all|every|each|overview|breakdown|"
            r"analyse|analyze|explain|describe)\b",
            text,
        )
        if len(analytical_kw) >= 2:
            steps += 2
        elif len(analytical_kw) == 1:
            steps += 1

        # Multiple file/path references suggest multi-file work
        path_refs = len(re.findall(r"[./\\]", user_message))
        if path_refs >= 4:
            steps += 2
        elif path_refs >= 2:
            steps += 1

        # Question chains ("X? Also Y? And Z?")
        question_count = user_message.count("?")
        if question_count >= 3:
            steps += 2
        elif question_count >= 2:
            steps += 1

        return min(steps, base_max * 3)

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    def _governance_refuse_turn(self, session_id: str, message: str, decision: Any) -> "TurnResult":
        """Short-circuit a turn the input gate refused, with an auditable record.

        No LLM call, no tool dispatch — the refusal text is the turn's whole output.
        """
        run_id = getattr(self, "_current_run_id", "")
        self.event_log.log_event(
            event_type="governance.input_block",
            actor="governance",
            session_id=session_id,
            trace_id=run_id or None,
            inputs={"intent_id": getattr(decision, "intent_id", "")},
            outputs={
                "reason": getattr(decision, "reason", ""),
                "policy_decision_id": getattr(decision, "policy_decision_id", ""),
            },
            metadata={"intent_id": getattr(decision, "intent_id", ""), "run_id": run_id},
            status="blocked",
        )
        try:
            self.event_log.log_chat_message(
                session_id, "assistant", message, redact=self._redact_logs
            )
        except Exception:  # silent-ok: refusal is returned even if logging fails
            pass
        self.callbacks.on_response(message)
        self.callbacks.on_turn_end(session_id)
        return TurnResult(text=message, terminal_reason="governance_block")

    def run_turn(
        self,
        session_id: str,
        history: list[dict[str, str]],
        user_message: str,
        top_k: int,
        web_mode: str,
        show_citations: bool,
        runtime_provider: str = "",
        runtime_model: str = "",
        skill_context: str | None = None,
        final_response_schema: dict[str, Any] | None = None,
        final_schema_name: str = "structured_response",
    ) -> TurnResult:
        trace_turn_id = uuid.uuid4().hex if self._trace_state_dir is not None else ""
        # ---- Turn start ------------------------------------------------
        self.reset_cancel()  # clear any stale cancel from a previous turn
        self._thinking.on_turn_start()
        self.callbacks.on_turn_start(session_id, self._thinking.turn_count)
        self.event_log.log_chat_message(session_id, "user", user_message, redact=self._redact_logs)

        # ---- Correlation ids: stable run_id (#31) + intent_id (#3) for this turn ----
        self._current_run_id = trace_turn_id or uuid.uuid4().hex
        self._current_intent_id = "chat.general"

        # ---- Governance input gate (charter / intent / kill switch / Viveka) ----
        if self._governance is not None:
            gate = self._governance.check_turn_input(session_id, user_message)
            self._current_intent_id = gate.intent_id
            if not gate.allowed:
                return self._governance_refuse_turn(
                    session_id, gate.disclosure or "That request is not permitted.", gate
                )
        # Make the correlation ids visible to every tool's RunContext + tool-call
        # event row (the executor reads self._run_context_metadata per call).
        self._run_context_metadata["intent_id"] = self._current_intent_id
        self._run_context_metadata["run_id"] = self._current_run_id

        # ---- Durable turn lifecycle (#25): a `turn.start` marker keyed by run_id.
        # The turn's steps (tool_calls) and its `business.outcome` completion event
        # also carry run_id, so an interrupted turn is detectable (start, no
        # complete) and reconstructable/resumable-by-id via event-log replay (#36).
        try:
            self.event_log.log_event(
                event_type="turn.start",
                actor="agent",
                session_id=session_id,
                trace_id=self._current_run_id,
                metadata={"intent_id": self._current_intent_id, "run_id": self._current_run_id},
                status="in_progress",
            )
        except Exception:
            pass

        # ---- Parallel memory + context load ----------------------------
        low_context_turn = (
            self._skip_context_for_low_signal_turns
            and final_response_schema is None
            and _is_low_context_chat_turn(user_message)
        )
        if low_context_turn:
            memory_context = _MemoryContextBundle()
            context_result = {"context_pack": {}}
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                memory_future = pool.submit(
                    self._load_memory_context,
                    user_message=user_message,
                    session_id=session_id,
                )
                context_future = pool.submit(
                    self.tools.run,
                    "get_context_pack",
                    {
                        "query_or_intent": user_message,
                        "top_k": top_k,
                        "memory_preferences": [],
                    },
                )
                memory_context = memory_future.result()
                context_result = context_future.result()

        if memory_context.preferences:
            cp = context_result.get("context_pack", {})
            existing = cp.get("preferences", [])
            cp["preferences"] = list(dict.fromkeys(existing + memory_context.preferences))

        # ---- Context-source eligibility gate (#5) ----------------------
        # Constrain retrieved facts to sources the run is cleared to see at its
        # sensitivity ceiling, instead of surfacing from any index.
        if self._governance is not None:
            cp = context_result.get("context_pack", {})
            facts = cp.get("relevant_facts")
            if isinstance(facts, list) and facts:
                kept, dropped = self._governance.filter_eligible_facts(facts)
                if dropped:
                    cp["relevant_facts"] = kept

        # ---- TurnBudget + TurnRuntimeState -----------------------------
        # Adaptive step budget: scale max_steps to apparent query complexity,
        # but only when the caller didn't explicitly set max_steps.
        if self._explicit_max_steps:
            adaptive_steps = self.max_steps
        else:
            adaptive_steps = self._compute_adaptive_max_steps(user_message, self.max_steps)
        budget = TurnBudget.create(timeout_s=self.timeout_s, max_steps=adaptive_steps)
        state = TurnRuntimeState(session_id=session_id, budget=budget)

        # ---- Prepare messages ------------------------------------------
        base_prompt = self._system_prompt or SYSTEM_PROMPT
        if low_context_turn:
            system_prompt_override = LOW_CONTEXT_SYSTEM_PROMPT
            effective_history: list[dict[str, str]] = []
            effective_skill_context = None
        else:
            system_prompt_override = self._thinking.get_thinking_prompt(base_prompt)
            effective_history = history
            effective_skill_context = skill_context
        context_pack = context_result.get("context_pack", {})
        prep = self._turn_preparer.prepare(
            session_id=session_id,
            history=effective_history,
            user_message=user_message,
            context_pack=context_pack,
            memory_context_text=memory_context.formatted_text,
            runtime_provider=runtime_provider,
            runtime_model=runtime_model,
            skill_context=effective_skill_context,
            system_prompt_override=system_prompt_override,
        )
        state.prompt_render_hash = prep.prompt_render_hash
        self._prompt_render_hash = prep.prompt_render_hash  # for OTEL span attributes

        # Align context warning thresholds with model window (same math as ``get_effective_budget``).  # noqa: E501
        if self._context_token_budget is not None:
            self._context_budget = self._context_token_budget
        else:
            self._context_budget = get_effective_budget(
                prep.resolved_model or None,
                self._context_windows,
            )

        # ---- Tool-call loop --------------------------------------------
        messages: list[dict[str, Any]] = list(prep.messages)
        start = time.perf_counter()
        self._execute_turn_loop_v2(
            state=state,
            messages=messages,
            web_mode=web_mode,
            resolved_model=prep.resolved_model,
            user_message=user_message,
            final_response_schema=final_response_schema,
            final_schema_name=final_schema_name,
            allow_tools=not low_context_turn,
        )
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        state.close_writes()

        # Determine terminal reason if not already set by the loop
        if not state.terminal_reason or state.terminal_reason == "end_turn":
            if state.timed_out:
                state.terminal_reason = "timeout"
            elif self._cancel_event.is_set():
                state.terminal_reason = "cancelled"
            elif not state.final_text:
                state.terminal_reason = "max_steps"
            else:
                state.terminal_reason = "end_turn"

        # ---- Finalize --------------------------------------------------
        result = self._finalizer.finalize(
            session_id=session_id,
            user_message=user_message,
            final_text=state.final_text,
            context_pack=prep.context_pack,
            context_hash=prep.context_hash,
            prompt_messages=messages,
            prompt_render_hash=state.prompt_render_hash,
            tool_results=state.tool_results,
            input_tokens=state.input_tokens,
            output_tokens=state.output_tokens,
            elapsed_ms=elapsed_ms,
            show_citations=show_citations,
            local_citations=sorted(state.citations.local),
            web_citations=state.citations.web,
            rendered_content_paths=state.citations.rendered_paths,
            cache_read_tokens=state.cache_read_tokens,
            cache_creation_tokens=state.cache_creation_tokens,
            cost_usd=state.cost_usd,
            usage_available=state.usage_available,
            provider=state.responding_provider or runtime_provider,
            model=prep.resolved_model or runtime_model,
            turn_number=self._thinking.turn_count,
            terminal_reason=state.terminal_reason,
            iterations=state.iterations,
            num_turns=state.num_turns,
            permission_denials=list(state.permission_denials),
            degraded=state.degraded,
            degradation_reason=state.degradation_reason,
            responding_provider=state.responding_provider,
            provider_failures=list(state.provider_failures),
            intent_id=getattr(self, "_current_intent_id", "chat.general"),
            run_id=getattr(self, "_current_run_id", ""),
        )
        if trace_turn_id:
            self._record_agent_harness_trace(
                session_id=session_id,
                turn_id=trace_turn_id,
                user_message=user_message,
                provider=state.responding_provider or runtime_provider,
                model=prep.resolved_model or runtime_model,
                result=result,
                state=state,
                context_pack=prep.context_pack,
                budget_snapshot={**budget.snapshot(), "timeout_s": self.timeout_s},
            )
        return result

    def run_turn_structured(
        self,
        session_id: str,
        history: list[dict[str, str]],
        user_message: str,
        top_k: int,
        web_mode: str,
        show_citations: bool,
        response_schema: dict[str, Any],
        *,
        schema_name: str = "structured_response",
        runtime_provider: str = "",
        runtime_model: str = "",
        skill_context: str | None = None,
    ) -> TurnResult:
        """Like :meth:`run_turn`, but when the model finishes without tool calls, enforce *response_schema* via :class:`StructuredOutputEngine`."""  # noqa: E501
        return self.run_turn(
            session_id=session_id,
            history=history,
            user_message=user_message,
            top_k=top_k,
            web_mode=web_mode,
            show_citations=show_citations,
            runtime_provider=runtime_provider,
            runtime_model=runtime_model,
            skill_context=skill_context,
            final_response_schema=response_schema,
            final_schema_name=schema_name,
        )

    def _record_agent_harness_trace(
        self,
        *,
        session_id: str,
        turn_id: str,
        user_message: str,
        provider: str,
        model: str,
        result: TurnResult,
        state: TurnRuntimeState,
        context_pack: dict[str, Any],
        budget_snapshot: dict[str, Any],
    ) -> None:
        if self._trace_state_dir is None:
            return
        record_agent_harness_turn_trace(
            state_dir=self._trace_state_dir,
            session_id=session_id,
            turn_id=turn_id,
            message=user_message,
            provider=provider,
            model_name=model,
            result=result,
            tool_results=list(state.tool_results),
            permission_denials=list(state.permission_denials),
            budget_snapshot=budget_snapshot,
            context_pack=dict(context_pack or {}),
            context_window=self._context_budget,
            surface=self._trace_surface,
            runner_kind=self._trace_runner_kind,
            metadata=dict(self._run_context_metadata),
        )

    # ------------------------------------------------------------------ #
    # Tool-call loop
    # ------------------------------------------------------------------ #

    def _execute_turn_loop_v2(
        self,
        *,
        state: TurnRuntimeState,
        messages: list[dict[str, Any]],
        web_mode: str,
        resolved_model: str,
        user_message: str,
        final_response_schema: dict[str, Any] | None = None,
        final_schema_name: str = "structured_response",
        allow_tools: bool = True,
    ) -> None:
        """Bounded tool-calling loop. Mutates *messages* and *state* in place."""
        budget = state.budget

        def _current_tool_schemas() -> list[dict[str, Any]]:
            if not allow_tools:
                return []
            all_tool_schemas = self.tools.available_tool_schemas(web_mode=web_mode)
            if (
                self._tool_selector is not None
                and len(all_tool_schemas) > self._tool_selector.max_tools
            ):
                sel = self._tool_selector.select(
                    query=user_message,
                    tool_schemas=all_tool_schemas,
                    web_mode=web_mode,
                )
                selected_tool_schemas = sel.selected
                self.callbacks.on_tool_selected(
                    total_tools=len(all_tool_schemas),
                    selected_tools=len(selected_tool_schemas),
                    query=user_message[:100],
                )
                return selected_tool_schemas
            return all_tool_schemas

        replay_control = ReplayControl()
        loop_guard = AgentLoopGuard(max_repeats=self._loop_guard_max_repeats)
        _iteration_count = 0

        while budget.claim_step():
            if budget.is_expired():
                state.final_text = "Timed out while reasoning through tools. Please retry."
                state.timed_out = True
                state.terminal_reason = "timeout"
                break

            # Trim stale tool-result history before re-sending it: keep the most
            # recent results full (the model reasons on fresh data), shrink older
            # ones to a stub. Bounds the cumulative input-token cost of a
            # search-heavy turn — the older results' anchors are already captured
            # in state.citations for the final answer.
            self._compact_stale_tool_results(messages)

            tool_schemas = _current_tool_schemas()
            result = self._generate_with_span(
                messages=messages,
                tool_schemas=tool_schemas,
                model_name=resolved_model,
                timeout_s=max(10, int(budget.remaining_s())),
            )
            _iteration_count += 1
            usage = UsageBreakdown.from_provider_result(
                result,
                provider=getattr(result, "responding_provider", "")
                or getattr(self.provider, "name", ""),
                model=resolved_model,
                session_id=state.session_id,
                source="agent_harness",
            )

            # Record per-iteration token counts for TurnResult.iterations
            state.iterations.append(
                {
                    **usage.to_payload(),
                    "type": "message",
                }
            )

            # Capture degradation / provider-fallback signal from ProviderChain.
            # A turn is "degraded" if any round-trip fell back to a secondary
            # provider; the last non-empty degradation_reason wins so the final
            # ProviderResult always reflects the most recent failover.
            if getattr(result, "degraded", False):
                state.degraded = True
            deg_reason = getattr(result, "degradation_reason", None) or ""
            if deg_reason:
                state.degradation_reason = deg_reason
            resp_provider = getattr(result, "responding_provider", "") or ""
            if resp_provider:
                state.responding_provider = resp_provider
            pf = getattr(result, "provider_failures", None) or []
            if pf:
                state.provider_failures.extend(pf)

            state.add_tokens(
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
                cache_read_tokens=result.cache_read_tokens,
                cache_creation_tokens=result.cache_creation_tokens,
                cost_usd=usage.effective_cost_usd or 0.0,
                usage_available=usage.usage_available,
            )
            state.num_turns = _iteration_count
            if result.thinking_text:
                self.callbacks.on_thinking(result.thinking_text)
            if self._cost_tracker is not None:
                self._cost_tracker.record_turn(
                    result.input_tokens,
                    result.output_tokens,
                    resolved_model,
                    cache_read_tokens=result.cache_read_tokens,
                    cache_creation_tokens=result.cache_creation_tokens,
                    cost_usd=usage.effective_cost_usd,
                )

            if not result.tool_calls:
                if final_response_schema:
                    from brain.agent.structured_output import StructuredOutputEngine

                    engine = StructuredOutputEngine(self.provider)
                    so = engine.generate(
                        messages,
                        final_response_schema,
                        schema_name=final_schema_name,
                        timeout_s=max(10, int(budget.remaining_s())),
                    )
                    if so.ok and so.data is not None:
                        state.final_text = json.dumps(so.data, ensure_ascii=False)
                    else:
                        state.final_text = result.text or (
                            so.error or "I could not produce a structured response."
                        )
                else:
                    state.final_text = result.text or "I could not produce a response."
                self.callbacks.on_response(state.final_text)
                break

            loop_signal = loop_guard.observe_tool_calls(
                result.tool_calls,
                step=_iteration_count,
            )
            if loop_signal is not None:
                payload = loop_signal.to_payload()
                try:
                    self.callbacks.on_loop_warning(payload)
                except Exception:
                    pass
                if loop_signal.status == "blocked":
                    state.final_text = (
                        "Stopped because the agent repeated the same tool-call cycle. "
                        "Please retry with a narrower instruction or inspect diagnostics."
                    )
                    state.terminal_reason = "loop_guard"
                    self.callbacks.on_response(state.final_text)
                    break

            tc_dicts = []
            for tc in result.tool_calls:
                d: dict[str, Any] = {"id": tc.id, "name": tc.name, "arguments": tc.arguments}
                if tc.thought_signature:
                    d["thought_signature"] = tc.thought_signature
                tc_dicts.append(d)
            messages.append({"role": "assistant_tool_calls", "tool_calls": tc_dicts})
            self.callbacks.on_turn_start_tools(len(result.tool_calls))

            waves = self._scheduler.schedule(
                result.tool_calls, self.tools, parallel_enabled=self._parallel_enabled
            )
            responded_ids: set[str] = set()

            try:
                for wave_idx, wave in enumerate(waves):
                    with _TRACER.start_as_current_span("secondbrain.agent.tool_wave") as wave_span:
                        try:
                            wave_span.set_attribute("secondbrain.agent.wave.index", wave_idx)
                            wave_span.set_attribute(
                                "secondbrain.agent.wave.parallel", wave.parallel
                            )
                            wave_span.set_attribute(
                                "secondbrain.agent.wave.tool_count", len(wave.calls)
                            )
                            names_csv = ",".join(c.name for c in wave.calls)
                            if len(names_csv) > 2000:
                                names_csv = names_csv[:1997] + "..."
                            wave_span.set_attribute("secondbrain.agent.wave.tools", names_csv)
                        except Exception:
                            pass
                        if wave.parallel:
                            self.callbacks.on_tool_batch(
                                [c.name for c in wave.calls], parallel=True
                            )
                            max_workers = max(
                                1,
                                min(self._parallel_tool_max_workers, len(wave.calls)),
                            )
                            with concurrent.futures.ThreadPoolExecutor(
                                max_workers=max_workers
                            ) as pool:
                                futures = {
                                    pool.submit(
                                        self._exec_call_v2,
                                        call=tc,
                                        state=state,
                                        web_mode=web_mode,
                                        replay_control=replay_control,
                                    ): tc
                                    for tc in wave.calls
                                }
                                wave_outcomes: dict[str, ToolOutcome] = {}
                                for fut in concurrent.futures.as_completed(futures):
                                    tc = futures[fut]
                                    wave_outcomes[tc.id] = fut.result()
                            for tc in wave.calls:
                                outcome = wave_outcomes[tc.id]
                                messages.append(
                                    {
                                        "role": "tool",
                                        "tool_call_id": tc.id,
                                        "content": outcome_to_model_content(outcome),
                                    }
                                )
                                responded_ids.add(tc.id)
                                self._apply_outcome_to_state(tc.name, outcome, state)
                        else:
                            if len(waves) > 1:
                                self.callbacks.on_tool_batch(
                                    [c.name for c in wave.calls], parallel=False
                                )
                            for tc in wave.calls:
                                outcome = self._exec_call_v2(
                                    call=tc,
                                    state=state,
                                    web_mode=web_mode,
                                    replay_control=replay_control,
                                )
                                messages.append(
                                    {
                                        "role": "tool",
                                        "tool_call_id": tc.id,
                                        "content": outcome_to_model_content(outcome),
                                    }
                                )
                                responded_ids.add(tc.id)
                                self._apply_outcome_to_state(tc.name, outcome, state)
            except Exception as exc:
                for tc in result.tool_calls:
                    if tc.id not in responded_ids:
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": tc.id,
                                "content": json.dumps(
                                    {"error": f"Tool execution interrupted: {exc}"}
                                ),
                            }
                        )

            # Check for user-requested cancellation after each wave.
            if self._cancel_event.is_set():
                reason = self._cancel_reason or "cancelled"
                if not state.final_text:
                    state.final_text = f"[Interrupted: {reason}]"
                self.callbacks.on_response(state.final_text)
                break

            # Convergence cap: a weaker model can keep issuing search tool calls
            # without ever synthesising. After CHAT_TOOL_CONVERGENCE_CAP iterations,
            # stop looping and force a final no-tools answer — bounds tokens and
            # guarantees a response. Deep profiles (explicit max_steps) keep their
            # full budget and rely on the end-of-loop synthesis instead.
            if (
                allow_tools
                and not self._explicit_max_steps
                and _iteration_count >= CHAT_TOOL_CONVERGENCE_CAP
                and not state.final_text
            ):
                self._force_final_synthesis(messages, resolved_model, budget, state)
                if state.final_text:
                    state.terminal_reason = "converged"
                    break

            if self._reflection_engine.should_reflect():
                self._reflection_engine.reflect(
                    messages=messages,
                    tool_results=state.tool_results,
                    budget=budget,
                )

            if self._context_warning_tracker is not None:
                from brain.context.compaction import estimate_messages_tokens

                current_tokens = estimate_messages_tokens(messages)
                warning = self._context_warning_tracker.check(current_tokens, self._context_budget)
                if warning is not None:
                    self.callbacks.on_context_warning(warning)
                    # Reversible pre-pass first: shrink large tool outputs in
                    # place (no turns dropped). If it clears the budget, the
                    # lossy summarize below never runs.
                    if self._reversible_compactor is not None:
                        pre = self._reversible_compactor.compact(messages)
                        if pre.tokens_after < pre.tokens_before:
                            messages[:] = pre.messages
                            self._context_warning_tracker.reset()
                            current_tokens = estimate_messages_tokens(messages)
                            warning = self._context_warning_tracker.check(
                                current_tokens, self._context_budget
                            )
                    if (
                        warning is not None
                        and self._auto_compact
                        and self._compactor is not None
                        and warning.level == "critical"
                    ):
                        compact_result = self._compactor.compact(messages, force=True)
                        if compact_result.was_compacted:
                            messages[:] = compact_result.messages
                            state.context_was_compacted = True
                            self._context_warning_tracker.reset()
                            self.callbacks.on_context_compacted(
                                compact_result.original_count,
                                compact_result.compacted_count,
                                compact_result.tokens_saved,
                                summary=compact_result.summary,
                                preserved_messages=len(compact_result.messages),
                                resume_cursor=f"compact:{state.session_id}:{state.step_count}",
                            )
        else:
            # The tool loop ran to the step budget without the model voluntarily
            # answering (a weaker model can keep calling search tools forever). Force
            # ONE final no-tools synthesis so the user gets a real answer from what
            # was gathered, instead of a dead-end "max steps" message.
            if not state.final_text:
                self._force_final_synthesis(messages, resolved_model, budget, state)
            if not state.final_text:
                state.final_text = (
                    "Reached the maximum number of steps without producing a response. "
                    "Please try a more specific question or use /profile planner for deeper tasks."
                )
                self.callbacks.on_response(state.final_text)

    def _compact_stale_tool_results(self, messages: list[dict[str, Any]]) -> None:
        """Trim older ``role: tool`` results in place, keeping the most recent full.

        Message-shape-safe: each tool message keeps its ``tool_call_id`` (so the
        provider's assistant_tool_calls↔tool pairing stays intact) — only its
        ``content`` is shortened. Idempotent (already-trimmed results are skipped),
        so calling it once per iteration is cheap and stable."""
        cap = TOOL_RESULT_STALE_MAX_CHARS
        marker = "\n…[older tool result trimmed to save context]"
        # Indices of tool-result messages, oldest first.
        tool_idxs = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
        if len(tool_idxs) <= TOOL_RESULT_RECENT_FULL:
            return
        for i in tool_idxs[:-TOOL_RESULT_RECENT_FULL]:
            content = messages[i].get("content")
            # Idempotent: the marker is the "already trimmed" signal — no extra keys
            # added to the message (keeps it provider-serialization-safe).
            if not isinstance(content, str) or len(content) <= cap or content.endswith(marker):
                continue
            messages[i] = {**messages[i], "content": content[:cap] + marker}

    def _force_final_synthesis(
        self,
        messages: list[dict[str, Any]],
        resolved_model: str,
        budget: TurnBudget,
        state: TurnRuntimeState,
    ) -> None:
        """One final generation with tools disabled, to answer from gathered context.

        The escape hatch for a model that keeps calling tools without ever
        synthesising. Appends a directive and forces ``tool_choice="none"`` (empty
        schemas) so the model must produce text. Best-effort — never raises."""
        try:
            synth_messages = list(messages) + [{"role": "user", "content": FINAL_SYNTHESIS_HINT}]
            result = self._generate_with_span(
                messages=synth_messages,
                tool_schemas=[],  # no tools → provider sends tool_choice="none"
                model_name=resolved_model,
                timeout_s=max(10, int(budget.remaining_s())),
                span_name="secondbrain.agent.final_synthesis",
            )
        except Exception:
            logger.debug("forced final synthesis failed", exc_info=True)
            return
        text = (result.text or "").strip()
        if not text:
            return
        state.add_tokens(
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            cache_read_tokens=result.cache_read_tokens,
            cache_creation_tokens=result.cache_creation_tokens,
            cost_usd=0.0,
            usage_available=False,
        )
        state.final_text = text
        if state.terminal_reason in ("", "end_turn"):
            state.terminal_reason = "synthesized"
        self.callbacks.on_response(state.final_text)

    def _exec_call_v2(
        self,
        *,
        call: ToolCall,
        state: TurnRuntimeState,
        web_mode: str,
        replay_control: ReplayControl,
    ) -> ToolOutcome:
        """Pre-execution gates + BoundedToolExecutor dispatch. Never raises."""
        t0 = time.perf_counter()
        with _TRACER.start_as_current_span("secondbrain.agent.tool_call") as tool_span:
            try:
                tool_span.set_attribute("secondbrain.agent.tool.name", call.name)
            except Exception:
                pass
            self._set_correlation_attrs(tool_span)

            def _run() -> ToolOutcome:
                # Use *tc* (not *call*) for rebindings — assigning to *call* here would shadow the
                # outer parameter and trigger UnboundLocalError on earlier reads in this closure.
                tc = call
                spec = (
                    self.tools.tools.get(tc.name)
                    if isinstance(getattr(self.tools, "tools", None), dict)
                    else None
                )

                # 1. Replay dedup
                skip, reason = replay_control.should_skip(tc.name, tc.arguments, spec)
                if skip:
                    return ToolDenied(
                        call_id=tc.id, tool_name=tc.name, reason="duplicate", details=reason
                    )

                # 2. Blocked tool
                if tc.name in state.blocked_tool_names:
                    return ToolDenied(
                        call_id=tc.id,
                        tool_name=tc.name,
                        reason="blocked",
                        details=f"'{tc.name}' produced a non-retryable failure earlier this turn.",
                    )

                # 3. Pre-hook (optional global lock so callbacks are not concurrent in parallel waves)  # noqa: E501
                if self._serialize_parallel_pre_tool_callbacks:
                    with self._pre_tool_serial_lock:
                        pre_result = self.callbacks.on_pre_tool_use(tc.name, tc.arguments)
                else:
                    pre_result = self.callbacks.on_pre_tool_use(tc.name, tc.arguments)
                if not pre_result.allow:
                    # Track the denial in per-turn state (plan mode / user-denied)
                    state.permission_denials.append(tc.name)
                    return ToolDenied(
                        call_id=tc.id,
                        tool_name=tc.name,
                        reason="pre_hook",
                        details=pre_result.reason or "denied by pre_tool_use hook",
                    )
                if pre_result.arguments is not None:
                    tc = ToolCall(id=tc.id, name=tc.name, arguments=pre_result.arguments)

                # 3.5 Governance gate: out-of-model tool policy, autonomy, risk class,
                # identity scopes, data-class on args, kill switch. Records a decision
                # for every call; blocks DENY; flags high-risk for write-confirmation.
                if self._governance is not None:
                    gov = self._governance.check_tool(
                        tc.name,
                        tc.arguments,
                        safety_label=self._tool_safety_label(tc.name, tc.arguments),
                        identity_scopes=self._identity_scopes(),
                        is_write=self._tool_is_write(tc.name, tc.arguments),
                    )
                    state.governance_decisions.append(
                        {
                            "tool": tc.name,
                            "allowed": gov.allowed,
                            "requires_confirmation": gov.requires_confirmation,
                            "autonomy_mode": gov.autonomy_mode,
                            "policy_decision_id": gov.policy_decision_id,
                            "data_label": gov.data_label,
                        }
                    )
                    if not gov.allowed:
                        state.permission_denials.append(tc.name)
                        return ToolDenied(
                            call_id=tc.id,
                            tool_name=tc.name,
                            reason="policy",
                            details=gov.reason or "denied by governance policy",
                        )

                # 4. Argument validation
                if self._tool_validator is not None:
                    repair_count = state.repair_count(tc.id)
                    if repair_count < MAX_REPAIR_ATTEMPTS:
                        val = self._tool_validator.validate(tc.name, tc.arguments)
                        if not val.ok:
                            state.increment_repair(tc.id)
                            self.callbacks.on_tool_validation_error(
                                tc.name, val.errors, repair_count + 1
                            )
                            return ToolDenied(
                                call_id=tc.id,
                                tool_name=tc.name,
                                reason="validation",
                                details=str(val.errors),
                            )
                        if val.coerced_args is not None:
                            tc = ToolCall(id=tc.id, name=tc.name, arguments=val.coerced_args)

                callback_args = dict(tc.arguments)
                callback_args.setdefault("_tool_call_id", tc.id)
                self.callbacks.on_tool_call(tc.name, callback_args)
                if self._cost_tracker is not None:
                    self._cost_tracker.record_tool_call()

                # 5. Execute
                outcome = self._bounded_executor.execute(
                    tc,
                    state,
                    web_mode=web_mode,
                    budget=state.budget,
                    tool_timeout_cap_s=self._tool_timeout_cap(tc.name),
                )

                # 6. Post-hook
                if not isinstance(outcome, ToolDenied):
                    try:
                        output_dict = (
                            outcome.output if isinstance(outcome, ToolExecutionResult) else {}
                        )
                        output_dict = dict(output_dict)
                        output_dict.setdefault("tool_call_id", tc.id)
                        output_dict = self.callbacks.on_post_tool_use(
                            tc.name, tc.arguments, output_dict
                        )
                        output_dict.setdefault("tool_call_id", tc.id)
                        self.callbacks.on_tool_result(tc.name, output_dict)
                    except Exception:
                        pass

                try:
                    self.callbacks.on_tool_outcome(outcome)
                except Exception:
                    pass

                # 6.5 Feed the tool outcome to governance (Karma learning #40;
                # reversibility is already covered by the pre-mutation checkpoint).
                if self._governance is not None:
                    try:
                        self._governance.record_tool_outcome(
                            tc.name,
                            tc.arguments,
                            safety_label=self._tool_safety_label(tc.name, tc.arguments),
                            success=not outcome_is_error(outcome)
                            and not isinstance(outcome, ToolDenied),
                            trace_id=state.session_id,
                        )
                    except Exception:
                        pass

                # 7. Update replay control
                if outcome_is_error(outcome):
                    replay_control.record_failure(tc.name, tc.arguments, spec)
                elif isinstance(outcome, ToolDenied):
                    if outcome.reason != "duplicate":
                        replay_control.record_denied(tc.name, tc.arguments, spec)
                else:
                    replay_control.record_success(tc.name, tc.arguments, spec)

                return outcome

            outcome = _run()
            try:
                tool_span.set_attribute(
                    "secondbrain.agent.tool.latency_ms",
                    int((time.perf_counter() - t0) * 1000),
                )
                tool_span.set_attribute(
                    "secondbrain.agent.tool.outcome", outcome_type_label(outcome)
                )
            except Exception:
                pass
            return outcome

    def _apply_outcome_to_state(
        self, tool_name: str, outcome: ToolOutcome, state: TurnRuntimeState
    ) -> None:
        """Update blocked-tools set and extract citations from an outcome."""
        if outcome_blocks_tool(outcome):
            state.blocked_tool_names.add(tool_name)

        if not isinstance(outcome, ToolExecutionResult):
            return

        output = outcome.output
        if tool_name == "local_search":
            for chunk in output.get("chunks", []):
                anchor = chunk.get("anchor")
                if anchor:
                    state.citations.local.add(anchor)
        elif tool_name == "get_context_pack":
            for fact in output.get("context_pack", {}).get("relevant_facts", []):
                anchor = fact.get("source_anchor")
                if anchor:
                    state.citations.local.add(anchor)
        elif tool_name == "web_search":
            for src in output.get("sources", []):
                state.citations.web.append(src)
            rendered = output.get("rendered_content_path")
            if rendered:
                state.citations.rendered_paths.append(rendered)

    # ------------------------------------------------------------------ #
    # Memory context
    # ------------------------------------------------------------------ #

    def _load_memory_context(
        self,
        *,
        user_message: str,
        session_id: str,
    ) -> _MemoryContextBundle:
        if self.memory_retriever is None:
            return _MemoryContextBundle()
        # Situation-aware recall: derive the current operating window (incident /
        # offboarding / audit) from the turn deterministically, so situated
        # memories are ranked for the situation. Ordinary turns yield no situation
        # → neutral ranking (no behaviour change).
        from brain.memory.models import infer_situation_from_text

        situation = infer_situation_from_text(user_message) or None
        try:
            memory_context = self.memory_retriever.retrieve_for_context(
                user_message,
                session_id=session_id,
                top_k=12,
                situation=situation,
            )
        except Exception:
            logger.debug("Failed to retrieve memory context", exc_info=True)
            return _MemoryContextBundle()

        # Governance memory-read log (#9): record every durable-memory read with its
        # id, purpose (the turn's intent), and freshness, and honour the read policy.
        if self._governance is not None:
            purpose = getattr(self, "_current_intent_id", "chat.general")
            for item in memory_context.items:
                mem_id = str(getattr(item, "id", None) or getattr(item, "memory_id", None) or "")
                if not mem_id:
                    continue
                try:
                    self._governance.check_memory_read(
                        mem_id, purpose=purpose, age_s=getattr(item, "age_s", None)
                    )
                except Exception:
                    pass

        preferences: list[str] = []
        for item in memory_context.items:
            category = getattr(item, "category", None)
            content = getattr(item, "content", "")
            if category in {"preference", "habit"} and content:
                preferences.append(str(content))
            if getattr(item, "memory_type", None) == "preference_signal" and content:
                preferences.append(str(content))

        return _MemoryContextBundle(
            formatted_text=memory_context.formatted_text,
            preferences=preferences,
        )

    # ------------------------------------------------------------------ #
    # Tool timeout cap (tested externally)
    # ------------------------------------------------------------------ #

    def _tool_timeout_cap(self, tool_name: str) -> float:
        spec = self.tools.tools.get(tool_name)
        metadata = spec.metadata if spec is not None else {}
        configured = metadata.get("tool_timeout_s") if isinstance(metadata, dict) else None
        if configured is None:
            return float(TOOL_CALL_TIMEOUT_S)
        try:
            return float(configured)
        except (TypeError, ValueError):
            return float(TOOL_CALL_TIMEOUT_S)

    def _tool_timeout_retryable(self, tool_name: str) -> bool:
        spec = self.tools.tools.get(tool_name)
        metadata = spec.metadata if spec is not None else {}
        configured = metadata.get("retry_on_timeout") if isinstance(metadata, dict) else None
        if configured is None:
            return True
        return bool(configured)

    # ------------------------------------------------------------------ #
    # Governance helpers (used by the GATE 3.5 tool check)
    # ------------------------------------------------------------------ #

    def _tool_safety_label(self, tool_name: str, arguments: dict[str, Any]) -> str:
        getter = getattr(self.tools, "safety_class_label", None)
        if callable(getter):
            try:
                return getter(tool_name, arguments)
            except Exception:
                return "READ_ONLY"
        return "READ_ONLY"

    def _tool_is_write(self, tool_name: str, arguments: dict[str, Any]) -> bool:
        getter = getattr(self.tools, "is_write_call", None)
        if callable(getter):
            try:
                return bool(getter(tool_name, arguments))
            except Exception:
                return False
        return False

    def _identity_scopes(self) -> tuple[str, ...]:
        scopes = self._run_context_metadata.get("identity_scopes", ())
        if isinstance(scopes, (list, tuple)):
            return tuple(str(s) for s in scopes)
        return ()

    # ------------------------------------------------------------------ #
    # LLM generation with OTEL span (tested externally)
    # ------------------------------------------------------------------ #

    def _set_correlation_attrs(self, span: Any) -> None:
        """Stamp stable join ids (run_id / intent_id / release) onto a span (#3/#31/#35).

        Best-effort — never raises. Lets an engineer join every span, log line, and
        event row for a turn by ``secondbrain.run_id`` / ``secondbrain.intent_id``.
        """
        try:
            run_id = getattr(self, "_current_run_id", "")
            intent_id = getattr(self, "_current_intent_id", "")
            release = self._run_context_metadata.get("release_fingerprint", "")
            if run_id:
                span.set_attribute("secondbrain.run_id", run_id)
            if intent_id:
                span.set_attribute("secondbrain.intent_id", intent_id)
            if release:
                span.set_attribute("secondbrain.release_fingerprint", release)
        except Exception:
            pass

    def _generate_with_span(
        self,
        messages: list[dict[str, Any]],
        tool_schemas: list[dict[str, Any]],
        *,
        model_name: str,
        timeout_s: int,
        span_name: str = "secondbrain.agent.llm",
    ) -> ProviderResult:
        """Call provider.generate() wrapped in an OTEL LLM span."""
        with _TRACER.start_as_current_span(span_name) as otel_span:
            _set_llm_span_input(otel_span, model_name=model_name)
            self._set_correlation_attrs(otel_span)
            try:
                if self._prompt_id:
                    otel_span.set_attribute("secondbrain.prompt.id", self._prompt_id)
                if self._prompt_version:
                    otel_span.set_attribute("secondbrain.prompt.version", self._prompt_version)
                if self._prompt_tags:
                    otel_span.set_attribute(
                        "secondbrain.prompt.tags", ",".join(sorted(self._prompt_tags))
                    )
                if self._prompt_engine:
                    otel_span.set_attribute("secondbrain.prompt.engine", self._prompt_engine)
                if self._prompt_render_hash:
                    otel_span.set_attribute(
                        "secondbrain.prompt.render_hash", self._prompt_render_hash
                    )
                if self._prompt_variables:
                    otel_span.set_attribute(
                        "secondbrain.prompt.variables",
                        ",".join(sorted(self._prompt_variables)),
                    )
                user_msgs = [m for m in messages if m.get("role") == "user"]
                if user_msgs:
                    last_user = str(user_msgs[-1].get("content", ""))
                    from openinference.semconv.trace import SpanAttributes

                    otel_span.set_attribute(SpanAttributes.INPUT_VALUE, last_user[:2000])
            except Exception:
                pass

            tool_choice = "auto" if tool_schemas else "none"
            if self._stream and hasattr(self.provider, "generate_stream"):
                self._last_streamed = True
                result = self._consume_stream(messages, tool_schemas, tool_choice=tool_choice)
            else:
                self._last_streamed = False
                result = self.provider.generate(
                    messages=messages,
                    tools=tool_schemas,
                    tool_choice=tool_choice,
                    stream=False,
                    timeout_s=timeout_s,
                )
            _set_llm_span_output(otel_span, result=result)
        return result

    def _consume_stream(
        self,
        messages: list[dict[str, Any]],
        tool_schemas: list[dict[str, Any]],
        *,
        tool_choice: str,
    ) -> ProviderResult:
        """Consume a streaming response, emitting chunks via callbacks."""
        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        input_tokens = output_tokens = 0
        degraded = False
        degradation_reason: str | None = None
        provider_failures: list[dict[str, str]] = []
        partial = False
        cache_read_tokens = 0
        cache_creation_tokens = 0
        cost_usd = 0.0
        usage_available = True
        responding_provider = ""

        for event in self.provider.generate_stream(
            messages=messages,
            tools=tool_schemas,
            tool_choice=tool_choice,
            timeout_s=self.timeout_s,
        ):
            # Honour mid-stream cancellation.
            if self._cancel_event.is_set():
                partial = True
                break
            if event.type == "text_delta":
                text_parts.append(event.text)
                self.callbacks.on_stream_chunk(event.text)
            elif event.type == "tool_call_start" and event.tool_call:
                tool_calls.append(event.tool_call)
            elif event.type == "done":
                input_tokens = event.input_tokens
                output_tokens = event.output_tokens
                cache_read_tokens = event.cache_read_tokens
                cache_creation_tokens = event.cache_creation_tokens
                cost_usd = event.cost_usd
                usage_available = event.usage_available
                degraded = bool(event.degraded)
                degradation_reason = event.degradation_reason
                provider_failures = list(event.provider_failures or [])
                partial = bool(event.partial)
                responding_provider = event.responding_provider
                break

        return ProviderResult(
            text="".join(text_parts).strip(),
            tool_calls=tool_calls,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_creation_tokens=cache_creation_tokens,
            cost_usd=cost_usd,
            usage_available=usage_available,
            degraded=degraded,
            degradation_reason=degradation_reason,
            provider_failures=provider_failures,
            partial=partial,
            responding_provider=responding_provider,
        )
