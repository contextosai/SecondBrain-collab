"""Stream kernel tool calls + run outcomes into the karma ledger.

The karma layer (:mod:`brain.antahkarana.karma`) is SecondBrain's
durable action-outcome log — every meaningful agent action is
recorded so the system can replay, learn from regret, and surface
lessons. The kernel already tracks per-tool stats via
:class:`ToolUseTracker` and per-run usage via :class:`Usage`; this
adapter writes those into the karma ledger so kernel agents
contribute to the same learning loop as the rest of SecondBrain.

Two surfaces:

* :class:`KarmaRecordingHooks` — :class:`RunHooks` subclass that
  writes one :class:`KarmaEntry` per tool call and one per run
  completion. Records ``action_type="tool_call"`` for tools and
  ``action_type="query"`` for the overall run. The action's
  ``outcome`` is ``"success"`` / ``"failure"`` / ``"error"``; the
  ``confidence`` field defaults to ``1.0`` for successes and ``0.0``
  for failures (callable hook lets you override).
* :func:`record_run_to_karma(ledger, ctx, result)` — one-shot
  helper for callers that don't want lifecycle hooks: pass a
  finished :class:`RunResult` and the entire run lands in the
  ledger as a single karma entry.

Both surfaces are best-effort observation — ledger write failures
are logged and swallowed; they never block the kernel.

Example::

    from brain.antahkarana.karma.ledger import KarmaLedger
    from brain.antahkarana.config import AntahkaranaConfig
    from brain.kernel.karma_session import KarmaRecordingHooks
    from brain.kernel import RunnerConfig

    ledger = KarmaLedger(db_path, AntahkaranaConfig())
    config = RunnerConfig(hooks=KarmaRecordingHooks(ledger))
    result = await Runner.run(agent, "...", model_call_fn=fn, config=config)
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any, Protocol

from brain.antahkarana.contracts import LayerID  # noqa: F401  re-exported for callers
from brain.antahkarana.karma.models import KarmaEntry
from brain.kernel.lifecycle import RunHooks
from brain.kernel.run_context import RunContext
from brain.kernel.run_result import RunResult

__all__ = [
    "KarmaLedgerLike",
    "KarmaRecordingHooks",
    "record_run_to_karma",
]


log = logging.getLogger(__name__)


class KarmaLedgerLike(Protocol):
    """Minimum surface of :class:`KarmaLedger` the recorder uses."""

    def record(self, entry: KarmaEntry) -> None: ...


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _summarise(value: Any, limit: int = 400) -> str:
    text = str(value) if value is not None else ""
    if len(text) > limit:
        return text[: limit - 1] + "…"
    return text


def _default_confidence(success: bool) -> float:
    return 1.0 if success else 0.0


class KarmaRecordingHooks(RunHooks):
    """Run hooks that write tool calls and run outcomes to the karma ledger.

    ``confidence_fn`` lets you compute a per-event confidence from the
    payload (default: 1.0 for success, 0.0 for failure). ``suppress_errors``
    keeps ledger write failures from crashing the agent run; failures
    are logged at WARNING. ``agent_yaml_path`` (when set) is stamped onto
    each emitted entry's :attr:`KarmaEntry.metadata` so the
    karma→autotune bridge can route regrets on this kernel agent to the
    ``kernel_agent_prompt`` lane with the right mutation target.
    """

    def __init__(
        self,
        ledger: KarmaLedgerLike,
        *,
        confidence_fn: Callable[[bool, dict[str, Any]], float] | None = None,
        record_runs: bool = True,
        record_tools: bool = True,
        suppress_errors: bool = True,
        agent_yaml_path: str | None = None,
    ) -> None:
        from collections import deque

        self.ledger = ledger
        self._confidence_fn = confidence_fn
        self.record_runs = record_runs
        self.record_tools = record_tools
        self.suppress_errors = suppress_errors
        self.agent_yaml_path = agent_yaml_path
        # Two stashes for in-flight tool starts:
        #
        # * `_args_by_call_id` — primary store keyed by the model-supplied
        #   call_id (slice 20 threaded call_id through `on_tool_start/end`).
        #   This is the only way to correctly pair args with results when
        #   parallel waves complete out of input order; per-`(agent, tool)`
        #   FIFO is *not* correct because on_tool_start fires in input
        #   order while on_tool_end fires in completion order.
        # * `_fifo_fallback` — deque per `(agent, tool)` used only when the
        #   model didn't supply a call_id. Best-effort and noted.
        self._args_by_call_id: dict[str, dict[str, Any]] = {}
        self._fifo_fallback: dict[tuple[str, str], deque[dict[str, Any]]] = {}

    def _confidence(self, success: bool, payload: dict[str, Any]) -> float:
        if self._confidence_fn is None:
            return _default_confidence(success)
        try:
            return float(self._confidence_fn(success, payload))
        except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return _default_confidence(success)

    def _write(self, entry: KarmaEntry) -> None:
        try:
            self.ledger.record(entry)
        except Exception:
            if self.suppress_errors:
                log.warning("karma ledger write failed (suppressed)", exc_info=True)
            else:
                raise

    async def on_tool_start(self, ctx, agent_name, tool_name, tool_args, call_id=None):
        if not self.record_tools:
            return
        from collections import deque

        if call_id:
            self._args_by_call_id[call_id] = dict(tool_args)
            return
        key = (agent_name, tool_name)
        q = self._fifo_fallback.get(key)
        if q is None:
            q = deque()
            self._fifo_fallback[key] = q
        q.append(dict(tool_args))

    async def on_tool_end(self, ctx, agent_name, tool_name, result, call_id=None):
        if not self.record_tools:
            return
        if call_id and call_id in self._args_by_call_id:
            args = self._args_by_call_id.pop(call_id)
        else:
            key = (agent_name, tool_name)
            q = self._fifo_fallback.get(key)
            if q:
                args = q.popleft()
                if not q:
                    self._fifo_fallback.pop(key, None)
            else:
                args = {}
        # Result is the raw tool return — runner does not surface success/error
        # via this hook signature, so we infer from None/exception sentinel.
        success = result is not None
        payload = {"agent": agent_name, "tool": tool_name, "args": args}
        entry = KarmaEntry(
            action_id=uuid.uuid4().hex[:16],
            action_type="tool_call",
            input_summary=f"{tool_name}({_summarise(args, 200)})",
            output_summary=_summarise(result, 400),
            outcome="success" if success else "no_result",
            confidence=self._confidence(success, payload),
            trace_id=ctx.trace_id,
            created_at=_now(),
            metadata=self._build_metadata(agent_name=agent_name, tool_name=tool_name),
        )
        self._write(entry)

    async def on_run_end(self, ctx, agent_name, output):
        if not self.record_runs:
            return
        # The runner stamps failure context on ctx.metadata before
        # firing on_run_end on early-exit paths (slice 19): `run_error`
        # carries the error string, `tripped_guardrails` lists names of
        # any tripped guardrails. Without these the previous version
        # always wrote outcome="success" / regret=False, which broke
        # the autotune feedback loop because the bridge filters on
        # `regret=True`.
        run_error = ctx.metadata.get("run_error")
        tripped = ctx.metadata.get("tripped_guardrails") or []
        success = run_error is None and output is not None
        payload = {"agent": agent_name, "output": output, "error": run_error}
        if success:
            outcome = "success"
            lesson = None
        else:
            outcome = f"failure:{run_error}" if run_error else "no_output"
            if tripped:
                lesson = f"guardrails tripped: {', '.join(tripped)}"
            elif run_error:
                lesson = f"run error: {run_error}"
            else:
                lesson = "run produced no final output"
        entry = KarmaEntry(
            action_id=uuid.uuid4().hex[:16],
            action_type="query",
            input_summary=_summarise(ctx.metadata.get("initial_prompt", ""), 400),
            output_summary=_summarise(output, 400),
            outcome=outcome,
            confidence=self._confidence(success, payload),
            regret=not success,
            lesson=lesson,
            trace_id=ctx.trace_id,
            created_at=_now(),
            metadata=self._build_metadata(agent_name=agent_name),
        )
        self._write(entry)

    def _build_metadata(
        self, *, agent_name: str | None = None, tool_name: str | None = None
    ) -> dict[str, Any]:
        """Compose the in-memory side-channel keys used by the autotune bridge.

        Always includes the agent name (cheap, useful for cross-referencing
        even when there's no YAML path), plus the YAML path when the hooks
        were constructed with one. Tool name is included on per-tool entries
        so kernel_agent_prompt can rank failures by which tool a regret
        clustered around.
        """
        out: dict[str, Any] = {}
        if agent_name:
            out["kernel_agent_name"] = agent_name
        if tool_name:
            out["kernel_tool_name"] = tool_name
        if self.agent_yaml_path:
            out["kernel_agent_yaml_path"] = self.agent_yaml_path
        return out


def record_run_to_karma(
    ledger: KarmaLedgerLike,
    ctx: RunContext,
    result: RunResult,
    *,
    action_type: str = "query",
    confidence: float | None = None,
    suppress_errors: bool = True,
    agent_yaml_path: str | None = None,
) -> KarmaEntry | None:
    """Persist a finished run to the karma ledger as a single entry.

    Returns the written :class:`KarmaEntry` on success, or ``None`` if
    the write was suppressed. The entry's ``outcome`` is
    ``"success"`` when ``result.ok`` is true, else
    ``"failure:<error>"``. ``regret`` is set when the run had an
    error or any tripped guardrail.
    """
    outcome = "success" if result.ok else f"failure:{result.error or 'unknown'}"
    tripped = result.tripped_guardrails
    regret = bool(result.error) or bool(tripped)
    metadata: dict[str, Any] = {"kernel_agent_name": ctx.agent_name} if ctx.agent_name else {}
    if agent_yaml_path:
        metadata["kernel_agent_yaml_path"] = agent_yaml_path
    entry = KarmaEntry(
        action_id=uuid.uuid4().hex[:16],
        action_type=action_type,
        input_summary=_summarise(ctx.metadata.get("initial_prompt", ""), 400),
        output_summary=_summarise(result.final_output, 400),
        outcome=outcome,
        confidence=(confidence if confidence is not None else (1.0 if result.ok else 0.0)),
        regret=regret,
        lesson=(f"guardrails tripped: {', '.join(tripped)}" if tripped else None),
        trace_id=ctx.trace_id,
        created_at=_now(),
        metadata=metadata,
    )
    try:
        ledger.record(entry)
    except Exception:
        if suppress_errors:
            log.warning("karma ledger write failed (suppressed)", exc_info=True)
            return None
        raise
    return entry
