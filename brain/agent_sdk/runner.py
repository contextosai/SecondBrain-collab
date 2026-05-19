"""SecondBrainRunner — wraps claude_agent_sdk.query() with observability.

Adds:
  - SecondBrain MCP server auto-wiring
  - CLAUDE.md system prompt injection
  - Cost tracking → EventLog
  - Session ID persistence → EventLog
  - Sync wrapper for non-async callers
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator
from uuid import uuid4

from claude_agent_sdk import query
from claude_agent_sdk.types import (
    AgentDefinition,
    AssistantMessage,
    ClaudeAgentOptions,
    HookMatcher,
    ResultMessage,
    SystemMessage,
)

from brain.agent.prompt_hardening import trusted_metadata_block
from brain.agent_identity import (
    DEFAULT_AGENT_VERSION,
    IdentityClaim,
    LocalIdentityKeyStore,
    Scope,
    claim_to_dict,
    identity_audit_log_kwargs,
    normalize_identity_claim,
    slugify_agent_name,
)

from .hooks import default_hook_matchers, merge_hooks

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[2]
_CLAUDE_MD = REPO_ROOT / "CLAUDE.md"

# Env vars that conflict with a Claude Code parent's keychain auth. When the
# SDK spawns the ``claude`` subprocess under a Claude Code parent (CLAUDECODE=1)
# and inherits these vars (commonly loaded from ``.env`` files by CLI startup),
# the subprocess sees two auth sources and exits 1.
_CONFLICTING_AUTH_ENV_VARS: tuple[str, ...] = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
)


@contextlib.contextmanager
def _scrubbed_subprocess_env():
    """Temporarily strip env vars that would clash with the parent's auth.

    No-op when not running under a Claude Code parent — standalone SDK callers
    legitimately rely on ANTHROPIC_API_KEY for auth.
    """
    if os.environ.get("CLAUDECODE") != "1":
        yield
        return
    saved: dict[str, str] = {}
    for key in _CONFLICTING_AUTH_ENV_VARS:
        if key in os.environ:
            saved[key] = os.environ.pop(key)
    if saved:
        logger.debug("SecondBrainRunner scrubbed conflicting env vars: %s", sorted(saved))
    try:
        yield
    finally:
        for key, value in saved.items():
            os.environ[key] = value


_PYTHON = str(REPO_ROOT / ".venv" / "bin" / "python")


@dataclass
class SecondBrainRunResult:
    """Result of a single SecondBrain SDK run."""

    text: str
    session_id: str
    cost_usd: float
    input_tokens: int
    output_tokens: int
    duration_s: float
    stop_reason: str
    raw_messages: list[Any] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return bool(self.text) and self.stop_reason not in ("error", "timeout")


class SecondBrainRunner:
    """Thin async runner wrapping claude_agent_sdk.query() for SecondBrain tasks.

    Parameters
    ----------
    options:
        Base ClaudeAgentOptions. If omitted, uses ``research_config()`` which
        pre-wires the secondbrain MCP server.
    inject_claude_md:
        Prepend CLAUDE.md content to the system prompt so every run starts
        with full SecondBrain context (vault layout, commands, namespaces).
    track_costs:
        If True and the EventLog is available, append a ``sdk_run`` event with
        token usage and cost after every run.
    """

    def __init__(
        self,
        options: ClaudeAgentOptions | None = None,
        *,
        inject_claude_md: bool = True,
        track_costs: bool = True,
        enable_default_hooks: bool = False,
        extra_hooks: dict[str, list[HookMatcher]] | None = None,
        agents: dict[str, AgentDefinition] | None = None,
        can_use_tool: Any | None = None,
        agent_identity_claim: IdentityClaim | dict[str, Any] | None = None,
        agent_identity_state_dir: Path | None = None,
        agent_identity_name: str = "SecondBrain SDK Runner",
        agent_identity_scopes: list[Scope | str] | tuple[Scope | str, ...] = (Scope.TOOLS_READ,),
    ) -> None:
        if options is None:
            from .configs import research_config

            options = research_config()
        self._base_options = options
        self._inject_claude_md = inject_claude_md
        self._track_costs = track_costs
        self._enable_default_hooks = enable_default_hooks
        self._extra_hooks = extra_hooks
        self._agents = agents
        self._can_use_tool = can_use_tool
        self._agent_identity_claim = agent_identity_claim
        self._agent_identity_state_dir = (
            Path(agent_identity_state_dir) if agent_identity_state_dir else None
        )
        self._agent_identity_name = agent_identity_name
        self._agent_identity_scopes = tuple(agent_identity_scopes)

    # ── public API ────────────────────────────────────────────────────────────

    async def stream(
        self,
        prompt: str,
        *,
        resume: str | None = None,
        max_turns: int | None = None,
        fork_session: bool = False,
    ) -> AsyncIterator[AssistantMessage | SystemMessage | ResultMessage]:
        """Yield SDK messages as they arrive. Caller handles aggregation."""
        opts, _identity_claim = self._build_options_with_identity(
            resume=resume,
            max_turns=max_turns,
            fork_session=fork_session,
        )
        with _scrubbed_subprocess_env():
            async for msg in query(prompt=prompt, options=opts):
                yield msg

    async def run(
        self,
        prompt: str,
        *,
        resume: str | None = None,
        max_turns: int | None = None,
        fork_session: bool = False,
    ) -> SecondBrainRunResult:
        """Run prompt to completion and return a structured result."""
        opts, identity_claim = self._build_options_with_identity(
            resume=resume,
            max_turns=max_turns,
            fork_session=fork_session,
        )
        t0 = time.monotonic()
        messages: list[Any] = []
        session_id = ""
        result_text = ""
        cost_usd = 0.0
        input_tokens = 0
        output_tokens = 0
        stop_reason = "unknown"

        with _scrubbed_subprocess_env():
            async for msg in query(prompt=prompt, options=opts):
                messages.append(msg)
                if isinstance(msg, SystemMessage) and getattr(msg, "subtype", "") == "init":
                    session_id = getattr(msg, "session_id", "")
                elif isinstance(msg, ResultMessage):
                    result_text = getattr(msg, "result", "") or ""
                    stop_reason = getattr(msg, "stop_reason", "end_turn") or "end_turn"
                    usage = getattr(msg, "usage", None)
                    if usage:
                        input_tokens = getattr(usage, "input_tokens", 0) or 0
                        output_tokens = getattr(usage, "output_tokens", 0) or 0
                    cost_obj = getattr(msg, "cost_usd", None)
                    if cost_obj is not None:
                        try:
                            cost_usd = float(cost_obj)
                        except (
                            TypeError,
                            ValueError,
                        ):  # silent-ok: fail-soft, surface via metric/log elsewhere
                            pass

        duration_s = time.monotonic() - t0
        result = SecondBrainRunResult(
            text=result_text,
            session_id=session_id,
            cost_usd=cost_usd,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            duration_s=duration_s,
            stop_reason=stop_reason,
            raw_messages=messages,
        )
        self._log_event(prompt, result, identity_claim=identity_claim)
        return result

    def run_sync(
        self,
        prompt: str,
        *,
        resume: str | None = None,
        max_turns: int | None = None,
        fork_session: bool = False,
    ) -> SecondBrainRunResult:
        """Synchronous wrapper around ``run()`` for CLI and non-async callers."""
        coro = self.run(prompt, resume=resume, max_turns=max_turns, fork_session=fork_session)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # silent-ok: fail-soft, surface via metric/log elsewhere
            loop = None

        if loop is not None and loop.is_running():
            # Already inside an event loop (e.g. Jupyter, async server) — run in thread.
            import concurrent.futures

            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                return pool.submit(asyncio.run, coro).result()
        return asyncio.run(coro)

    # ── internals ─────────────────────────────────────────────────────────────

    def _build_options(
        self,
        *,
        resume: str | None,
        max_turns: int | None,
        fork_session: bool = False,
    ) -> ClaudeAgentOptions:
        options, _identity_claim = self._build_options_with_identity(
            resume=resume,
            max_turns=max_turns,
            fork_session=fork_session,
        )
        return options

    def _build_options_with_identity(
        self,
        *,
        resume: str | None,
        max_turns: int | None,
        fork_session: bool = False,
    ) -> tuple[ClaudeAgentOptions, IdentityClaim | None]:
        base = self._base_options
        system_prompt = base.system_prompt or ""
        identity_claim = self._resolve_identity_claim(
            resume=resume,
            fork_session=fork_session,
        )

        if self._inject_claude_md and _CLAUDE_MD.exists():
            claude_md = _CLAUDE_MD.read_text(encoding="utf-8")
            # Prepend only the first 3000 chars to keep context lean
            header = claude_md[:3000]
            system_prompt = f"{header}\n\n---\n\n{system_prompt}".strip()
        if identity_claim is not None:
            block = trusted_metadata_block(
                "SecondBrain Agent Identity",
                {
                    "claim": _prompt_identity_claim(identity_claim),
                    "source": "secondbrain.agent_sdk",
                },
            )
            system_prompt = f"{block}\n\n---\n\n{system_prompt}".strip()

        hooks = merge_hooks(
            default_hook_matchers() if self._enable_default_hooks else None,
            self._extra_hooks,
        )

        env = dict(getattr(base, "env", None) or {})
        if identity_claim is not None:
            env.update(_identity_env(identity_claim))

        kwargs: dict[str, Any] = dict(
            allowed_tools=base.allowed_tools,
            mcp_servers=base.mcp_servers,
            permission_mode=base.permission_mode,
            model=base.model,
            cwd=base.cwd,
            system_prompt=system_prompt or None,
            resume=resume,
            max_turns=max_turns or base.max_turns,
            fork_session=fork_session,
        )
        # Forward optional transport-level fields when set on the base options
        # so callers can inspect subprocess stderr, inject env vars, etc.
        for field_name in ("stderr", "extra_args"):
            value = getattr(base, field_name, None)
            if value:
                kwargs[field_name] = value
        if env:
            kwargs["env"] = env
        if hooks:
            kwargs["hooks"] = hooks
        if self._agents:
            kwargs["agents"] = self._agents
        if self._can_use_tool is not None:
            kwargs["can_use_tool"] = self._can_use_tool
        return ClaudeAgentOptions(**kwargs), identity_claim

    def _resolve_identity_claim(
        self,
        *,
        resume: str | None,
        fork_session: bool,
    ) -> IdentityClaim | None:
        if self._agent_identity_claim is None and self._agent_identity_state_dir is None:
            return None

        issuer = (
            LocalIdentityKeyStore(self._agent_identity_state_dir).identity_issuer()
            if self._agent_identity_state_dir is not None
            else None
        )
        parent_claim = (
            normalize_identity_claim(self._agent_identity_claim)
            if self._agent_identity_claim is not None
            else None
        )
        if fork_session and parent_claim is not None:
            if issuer is None:
                raise ValueError("agent_identity_state_dir is required to mint forked claims.")
            verification = issuer.verify(parent_claim)
            if not verification.ok:
                raise ValueError(f"Cannot fork invalid agent identity claim: {verification.error}")
            return issuer.mint_child(
                parent_claim,
                subject=_runner_subject(self._agent_identity_name),
                run_id=f"sdk:fork:{resume or uuid4().hex}",
                requested_scopes=[
                    scope for scope in parent_claim.scopes if scope != Scope.AGENT_SPAWN.value
                ],
                ttl_s=300,
            )
        if parent_claim is not None:
            return parent_claim
        if issuer is None:
            return None
        return issuer.mint(
            subject=_runner_subject(self._agent_identity_name),
            run_id=f"sdk:{uuid4().hex}",
            scopes=self._agent_identity_scopes,
            provider="anthropic",
            model=str(getattr(self._base_options, "model", "") or ""),
            permission_mode=str(getattr(self._base_options, "permission_mode", "") or ""),
        )

    def _log_event(
        self,
        prompt: str,
        result: SecondBrainRunResult,
        *,
        identity_claim: IdentityClaim | None = None,
    ) -> None:
        if not self._track_costs:
            return
        try:
            from brain.cli._factory import get_event_log
            from brain.runtime.service_factory import ensure_runtime_initialized

            ensure_runtime_initialized()
            log = get_event_log()
            audit = identity_audit_log_kwargs(
                claim=identity_claim,
                actor="agent_sdk",
                session_id=result.session_id,
                metadata={"surface": "claude_agent_sdk"},
            )
            log.log_event(
                event_type="sdk_run",
                inputs={"prompt_prefix": prompt[:120]},
                outputs={
                    "cost_usd": result.cost_usd,
                    "input_tokens": result.input_tokens,
                    "output_tokens": result.output_tokens,
                    "duration_s": round(result.duration_s, 2),
                    "stop_reason": result.stop_reason,
                },
                status="completed" if result.ok else "failed",
                latency_ms=int(result.duration_s * 1000),
                **audit,
            )
        except Exception as exc:
            logger.debug("SDK cost tracking skipped: %s", exc)


def _runner_subject(agent_name: str) -> str:
    return f"agent:secondbrain/{slugify_agent_name(agent_name)}@{DEFAULT_AGENT_VERSION}"


def _prompt_identity_claim(claim: IdentityClaim) -> dict[str, Any]:
    data = claim_to_dict(claim)
    return {
        "sub": data.get("sub"),
        "run_id": data.get("run_id"),
        "session_id": data.get("session_id"),
        "scopes": data.get("scopes"),
        "principal_chain": data.get("principal_chain"),
        "claim_hash": data.get("claim_hash"),
        "kid": data.get("kid"),
        "exp": data.get("exp"),
    }


def _identity_env(claim: IdentityClaim) -> dict[str, str]:
    data = claim_to_dict(claim)
    return {
        "SB_AGENT_IDENTITY_SUBJECT": str(data.get("sub") or ""),
        "SB_AGENT_IDENTITY_CLAIM_HASH": str(data.get("claim_hash") or ""),
        "SB_AGENT_IDENTITY_CLAIM": json.dumps(data, ensure_ascii=True, sort_keys=True),
    }
