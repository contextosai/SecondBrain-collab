"""Gateway runtime orchestrating channels, routing, lanes, and agent runners."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shutil
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from brain.agent_runtime import (
    AgentRunner,
    AgentRuntimeConfig,
    AgentRuntimeContext,
    PermissionPolicy,
    PromptComposer,
    RuntimeMemory,
    ToolRegistry,
)
from brain.agent_runtime.runner import IntelligenceContext
from brain.chat.session_store import SessionStore
from brain.config import get_settings
from brain.db.topology import StateDatabase, resolve_db_path
from brain.gateway.config import GatewayConfig, HeartbeatConfig, load_gateway_config
from brain.gateway.envelope import MessageEnvelope
from brain.gateway.inbound_dedupe import (
    CachedReply,
    IdempotencyConflictError,
    InboundDedupeStore,
    PendingReply,
)
from brain.gateway.lanes import SessionLaneManager
from brain.gateway.outbound_queue import OutboundDelivery, OutboundDeliveryQueue
from brain.gateway.routing import IdentityRouter
from brain.gateway.schedule import build_heartbeat_trigger
from brain.integrations import IntegrationStore
from brain.open_loops import scan_open_loops
from brain.providers import make_provider
from brain.retrieve import HybridRetriever
from brain.security import redact_text
from brain.state import EventLog, VectorStore, assert_split_ready, run_migrations
from brain.state.db import get_connection, get_write_queue
from brain.web.adk_search import ADKSearchClient

try:  # pragma: no cover - optional dependency path
    from apscheduler.schedulers.asyncio import AsyncIOScheduler
except Exception:  # pragma: no cover - optional dependency path
    AsyncIOScheduler = None  # type: ignore[assignment]

LOGGER = logging.getLogger(__name__)
MAX_OUTBOUND_ATTEMPTS = 5
HEARTBEAT_NOISE_RESPONSES: set[str] = {
    "no response generated.",
    "i hit the max runtime steps for this turn.",
}
OUTBOUND_RECOVERY_INTERVAL_S = 15.0
INBOUND_DEDUPE_PRUNE_INTERVAL_S = 300.0
CODEX_BRIDGE_TIMEOUT_S = 600
CODEX_BRIDGE_MAX_REPLY_CHARS = 3500
UNAUTHORIZED_TEXT = "Unauthorized channel identity."
CODEX_DISABLED_TEXT = "Codex bridge is disabled for Telegram."


@dataclass(frozen=True)
class GatewayReply:
    text: str
    session_id: str
    agent_id: str
    approval_request_id: str | None = None
    degraded: bool = False
    degradation_reason: str | None = None
    provider_failures: list[dict[str, str]] | None = None


class _NullMemory:
    def save(self, **_: Any) -> str:  # pragma: no cover - fallback path
        return ""

    def search(self, query: str, top_k: int = 5) -> list[str]:  # pragma: no cover - fallback path
        _ = (query, top_k)
        return []


class GatewayRuntime:
    """Persistent runtime serving multiple channels over shared sessions/memory."""

    def __init__(self, config_path: Path | None = None):
        settings = get_settings()
        assert_split_ready(settings.paths.state_dir)
        run_migrations(settings.paths.db_path)
        self.settings = settings
        self.config: GatewayConfig = load_gateway_config(config_path)
        self.config.workspace_root = self.config.workspace_root.resolve()
        self.execution_mode = self.config.resolved_execution_mode()
        self.event_log = EventLog(settings.paths.db_path)
        self.session_store = SessionStore(self.event_log)
        self.router = IdentityRouter(settings.paths.db_path, self.config)
        self.policy = PermissionPolicy(
            settings.paths.db_path,
            approval_mode=self.execution_mode.approval_mode,
        )
        self.integration_store = IntegrationStore(settings.paths.db_path)
        self.lanes = SessionLaneManager()
        self.outbound_queue = OutboundDeliveryQueue(settings.paths.db_path)
        self.inbound_dedupe = InboundDedupeStore(
            settings.paths.db_path,
            ttl_s=self.config.channels.http.inbound_dedupe_ttl_s,
            max_rows=self.config.channels.http.inbound_dedupe_max_rows,
        )
        self.adapters: dict[str, Any] = {}
        self._scheduler = None
        self._outbound_recovery_task: asyncio.Task[None] | None = None
        self._inflight_idempotency: dict[str, tuple[str, asyncio.Future[GatewayReply]]] = {}
        self._inflight_idempotency_lock = asyncio.Lock()
        self._last_inbound_prune_ts = 0.0
        self._metrics: dict[str, int] = {
            "messages_total": 0,
            "messages_errors_total": 0,
            "idempotency_conflicts_total": 0,
            "approval_requests_total": 0,
            "approval_grants_total": 0,
            "approval_denies_total": 0,
            "approval_rejects_total": 0,
            "outbound_retries_total": 0,
            "outbound_failures_total": 0,
            "heartbeats_run_total": 0,
            "heartbeats_errors_total": 0,
        }

        try:
            self.runtime_memory = RuntimeMemory(settings.paths.db_path)
        except Exception:  # pragma: no cover - fallback path
            self.runtime_memory = _NullMemory()

        self.runners: dict[str, AgentRunner] = {}
        LOGGER.info(
            "Gateway execution mode initialized: approval_mode=%s permission_mode=%s source=%s bypass=%s",  # noqa: E501
            self.execution_mode.approval_mode.value,
            self.execution_mode.permission_mode.value,
            self.execution_mode.source,
            self.execution_mode.bypass_enabled,
        )
        self._build_runners()

    def _build_runners(self) -> None:
        web_search_client = ADKSearchClient(state_dir=self.settings.paths.state_dir)
        intelligence = self._build_intelligence_context()
        for agent in self.config.agents:
            provider = make_provider(agent.provider, agent.model)
            tools = ToolRegistry(
                workspace_root=self.config.workspace_root,
                permission_policy=self.policy,
                tools_allowlist=agent.tools_allowlist,
                web_search_client=web_search_client,
            )
            runner = AgentRunner(
                agent_id=agent.id,
                provider=provider,
                session_store=self.session_store,
                tools=tools,
                prompt_composer=PromptComposer(
                    constitution_path=agent.constitution_path,
                    soul_path=agent.soul_path,
                    working_dir=self.config.workspace_root,
                ),
                runtime_memory=self.runtime_memory,
                config=AgentRuntimeConfig(
                    max_steps=agent.max_steps,
                    timeout_s=agent.timeout_s,
                    token_limit=agent.token_limit,
                    preserve_recent_events=agent.preserve_recent_events,
                ),
                evidence_mode=agent.evidence_mode,
                intelligence=intelligence,
            )
            self.runners[agent.id] = runner

    def _build_intelligence_context(self) -> IntelligenceContext:
        """Construct an IntelligenceContext from the intelligence subsystem.

        Returns a no-op context if the intelligence or memory subsystem
        is disabled, keeping the gateway functional without intelligence.
        """
        settings = self.settings
        if not settings.memory.enabled or not settings.intelligence.enabled:
            return IntelligenceContext()
        try:
            from brain.intelligence import (
                AutonomousResearchLearner,
                FeedbackStore,
                IgnoranceDetector,
                InsightStore,
                MetaCognition,
                ResearchQueueStore,
            )
            from brain.state import EventLog

            db_path = settings.paths.db_path
            event_log = EventLog(db_path)
            insight_store = InsightStore(db_path, event_log=event_log)
            feedback_store = FeedbackStore(db_path, event_log=event_log)
            meta_cognition = MetaCognition(feedback_store=feedback_store, event_log=event_log)
            autonomous_learner = None
            if settings.intelligence.autonomous_research_enabled:
                try:
                    retriever = HybridRetriever(
                        VectorStore(
                            settings.paths.chroma_dir,
                            model_name=settings.retrieval.embedding_model,
                            fallback_model_names=settings.retrieval.embedding_fallback_models,
                        ),
                        settings.paths.vault,
                    )
                    autonomous_learner = AutonomousResearchLearner(
                        queue_store=ResearchQueueStore(db_path, event_log=event_log),
                        retriever=retriever,
                        event_log=event_log,
                        vault_path=settings.paths.vault,
                        patch_dir=settings.intelligence.research_patch_dir,
                        detector=IgnoranceDetector(),
                        enabled=settings.intelligence.autonomous_research_enabled,
                        auto_queue=settings.intelligence.ignorance_auto_queue,
                        max_pending=settings.intelligence.research_queue_max_pending,
                    )
                except Exception:
                    LOGGER.debug(
                        "Autonomous learner unavailable, continuing without it", exc_info=True
                    )
            return IntelligenceContext(
                insight_store=insight_store,
                feedback_store=feedback_store,
                meta_cognition=meta_cognition,
                autonomous_learner=autonomous_learner,
                tips_limit=settings.intelligence.strategy_tips_limit,
                insights_limit=settings.intelligence.insights_limit,
            )
        except Exception:
            LOGGER.debug("Intelligence context unavailable, using no-op", exc_info=True)
            return IntelligenceContext()

    @staticmethod
    def _is_loopback_host(host: str) -> bool:
        normalized = str(host or "").strip().lower()
        return normalized in {"127.0.0.1", "localhost", "::1"}

    def validate_startup_config(self) -> None:
        http_cfg = self.config.channels.http
        if (
            self.config.channels.telegram.enabled
            and self.config.channels.telegram.token
            and not self.config.channels.telegram.allowed_peer_ids
            and not self.config.channels.telegram.unsafe_allow_all_peers
        ):
            raise RuntimeError(
                "Refusing startup: Telegram enabled without allowed_peer_ids. "
                "Set allowed_peer_ids or enable unsafe_allow_all_peers."
            )

        teams_cfg = self.config.channels.teams
        if teams_cfg.enabled:
            teams_mode = str(teams_cfg.auth_mode or "token").strip().lower()
            teams_host = str(teams_cfg.host or "").strip()
            if teams_mode == "none" and not self._is_loopback_host(teams_host):
                raise RuntimeError(
                    f"Refusing startup: Teams auth_mode=none on non-loopback host ({teams_host}). "
                    "Use auth_mode=token or trusted_proxy."
                )
            if teams_mode == "token" and not str(teams_cfg.auth_token or "").strip():
                raise RuntimeError("Refusing startup: Teams auth_mode=token requires auth_token.")
            if teams_mode == "trusted_proxy" and not [
                item for item in teams_cfg.trusted_proxies if str(item).strip()
            ]:
                raise RuntimeError(
                    "Refusing startup: Teams trusted_proxy auth requires trusted_proxies entries."
                )
            if teams_mode not in {"none", "token", "trusted_proxy"}:
                raise RuntimeError(f"Refusing startup: unsupported Teams auth mode '{teams_mode}'.")

        if not http_cfg.enabled:
            return
        mode = str(http_cfg.auth_mode or "none").strip().lower()
        host = str(http_cfg.host or "").strip()

        if mode == "none":
            if not self._is_loopback_host(host):
                raise RuntimeError(
                    f"Refusing startup: HTTP auth_mode=none on non-loopback host ({host}). "
                    "Use auth_mode=token or trusted_proxy."
                )
            return

        if mode == "token":
            if not str(http_cfg.auth_token or "").strip():
                raise RuntimeError("Refusing startup: HTTP auth_mode=token requires auth_token.")
            return

        if mode == "trusted_proxy":
            trusted = [item for item in http_cfg.trusted_proxies if str(item).strip()]
            if not trusted:
                raise RuntimeError(
                    "Refusing startup: trusted_proxy auth requires trusted_proxies entries."
                )
            return

        raise RuntimeError(f"Refusing startup: unsupported HTTP auth mode '{mode}'.")

    def _is_authorized_envelope(self, envelope: MessageEnvelope) -> bool:
        if envelope.channel == "teams":
            allowed_tenants = {
                str(item).strip()
                for item in self.config.channels.teams.allowed_tenant_ids
                if str(item).strip()
            }
            if not allowed_tenants:
                return True
            tenant_id = str(envelope.metadata.get("tenant_id") or "").strip()
            return tenant_id in allowed_tenants
        if envelope.channel != "telegram":
            return True
        if not (
            self.config.channels.telegram.enabled and bool(self.config.channels.telegram.token)
        ):
            return True
        if self.config.channels.telegram.unsafe_allow_all_peers:
            return True
        allowed = {
            str(peer).strip()
            for peer in self.config.channels.telegram.allowed_peer_ids
            if str(peer).strip()
        }
        if not allowed:
            return False
        return str(envelope.peer_id).strip() in allowed

    def _unauthorized_reply(self) -> GatewayReply:
        fallback_agent_id = self.config.agents[0].id if self.config.agents else "main"
        return GatewayReply(
            text=UNAUTHORIZED_TEXT,
            session_id=f"{fallback_agent_id}:unauthorized",
            agent_id=fallback_agent_id,
            approval_request_id=None,
        )

    async def handle_message(self, envelope: MessageEnvelope) -> GatewayReply:
        dedupe_key, dedupe_fingerprint = self._idempotency_identity(envelope)
        if dedupe_key:
            return await self._handle_message_with_idempotency(
                envelope=envelope,
                dedupe_key=dedupe_key,
                request_fingerprint=dedupe_fingerprint,
            )
        return await self._handle_message_inner(envelope)

    async def _handle_message_inner(self, envelope: MessageEnvelope) -> GatewayReply:
        self._inc_metric("messages_total")
        if not self._is_authorized_envelope(envelope):
            self._inc_metric("messages_errors_total")
            return self._unauthorized_reply()
        text = envelope.text.strip()
        if text.startswith("/approve ") or text.startswith("/deny "):
            approve = text.startswith("/approve ")
            request_id = text.split(maxsplit=1)[1].strip()
            if not request_id:
                fallback_agent_id = self.config.agents[0].id if self.config.agents else "main"
                person_id = self.router.resolve_person_id(
                    channel=envelope.channel,
                    external_peer_id=envelope.peer_id,
                    person_hint=None,
                )
                return GatewayReply(
                    text="Usage: /approve <request_id> or /deny <request_id>",
                    session_id=f"{fallback_agent_id}:p:{person_id}",
                    agent_id=fallback_agent_id,
                    approval_request_id=None,
                )
            return await self.resolve_approval_request(
                request_id=request_id,
                approve=approve,
                channel=envelope.channel,
                peer_id=envelope.peer_id,
            )
        if text == "/approve" or text == "/deny":
            fallback_agent_id = self.config.agents[0].id if self.config.agents else "main"
            person_id = self.router.resolve_person_id(
                channel=envelope.channel,
                external_peer_id=envelope.peer_id,
                person_hint=None,
            )
            return GatewayReply(
                text="Usage: /approve <request_id> or /deny <request_id>",
                session_id=f"{fallback_agent_id}:p:{person_id}",
                agent_id=fallback_agent_id,
                approval_request_id=None,
            )

        explicit_agent = envelope.metadata.get("agent")
        resolved = self.router.resolve(
            envelope, explicit_agent=str(explicit_agent) if explicit_agent else None
        )
        if text == "/myday" or text == "/ops":
            return await self._handle_myday_brief(envelope=envelope, resolved=resolved)
        if text == "/codex" or text.startswith("/codex "):
            return await self._handle_codex_bridge(envelope=envelope, resolved=resolved)

        runner = self.runners.get(resolved.agent.id)
        if runner is None:
            self._inc_metric("messages_errors_total")
            error = RuntimeError(f"Runner is not configured for agent: {resolved.agent.id}")
            LOGGER.error(
                "Missing runner for resolved agent: session=%s agent=%s",
                resolved.session_id,
                resolved.agent.id,
            )
            await self._record_runtime_error(
                session_id=resolved.session_id,
                agent_id=resolved.agent.id,
                channel=envelope.channel,
                peer_id=envelope.peer_id,
                exc=error,
            )
            fallback_text = "I hit an internal runtime error while handling that request."
            await asyncio.to_thread(
                self.session_store.append_event,
                resolved.session_id,
                "assistant_text",
                {"text": fallback_text},
            )
            return GatewayReply(
                text=fallback_text,
                session_id=resolved.session_id,
                agent_id=resolved.agent.id,
                approval_request_id=None,
                degraded=True,
                degradation_reason="runtime_error",
                provider_failures=[],
            )

        async def _run_turn() -> GatewayReply:
            turn = await runner.run_turn(
                text=resolved.normalized_text,
                context=AgentRuntimeContext(
                    agent_id=resolved.agent.id,
                    session_id=resolved.session_id,
                    channel=envelope.channel,
                    peer_id=resolved.person_id,
                    thread_id=envelope.thread_id,
                    metadata=envelope.metadata,
                ),
            )
            return GatewayReply(
                text=turn.assistant_text,
                session_id=resolved.session_id,
                agent_id=resolved.agent.id,
                approval_request_id=turn.approval_request_id,
                degraded=bool(turn.degraded),
                degradation_reason=turn.degradation_reason,
                provider_failures=list(turn.provider_failures or []),
            )

        try:
            reply = await self.lanes.submit_realtime(resolved.session_id, _run_turn)
        except Exception as exc:
            self._inc_metric("messages_errors_total")
            LOGGER.exception(
                "Realtime run failed: session=%s agent=%s channel=%s",
                resolved.session_id,
                resolved.agent.id,
                envelope.channel,
            )
            await self._record_runtime_error(
                session_id=resolved.session_id,
                agent_id=resolved.agent.id,
                channel=envelope.channel,
                peer_id=envelope.peer_id,
                exc=exc,
            )
            fallback_text = "I hit an internal runtime error while handling that request."
            await asyncio.to_thread(
                self.session_store.append_event,
                resolved.session_id,
                "assistant_text",
                {"text": fallback_text},
            )
            return GatewayReply(
                text=fallback_text,
                session_id=resolved.session_id,
                agent_id=resolved.agent.id,
                approval_request_id=None,
                degraded=True,
                degradation_reason="runtime_error",
                provider_failures=[],
            )
        if reply.approval_request_id:
            self._inc_metric("approval_requests_total")
        return reply

    async def _handle_codex_bridge(
        self, *, envelope: MessageEnvelope, resolved: Any
    ) -> GatewayReply:
        text = envelope.text.strip()
        if envelope.channel == "telegram" and not bool(self.config.channels.telegram.codex_enabled):
            return GatewayReply(
                text=CODEX_DISABLED_TEXT,
                session_id=resolved.session_id,
                agent_id=resolved.agent.id,
                approval_request_id=None,
            )
        prompt = text[6:].strip() if len(text) >= 6 else ""
        usage_text = (
            "Usage: /codex <instruction>\n"
            "Example: /codex review the last commit and list risks.\n"
            "Each /codex request requires explicit approval."
        )
        if not prompt:
            return GatewayReply(
                text=usage_text,
                session_id=resolved.session_id,
                agent_id=resolved.agent.id,
                approval_request_id=None,
            )

        await asyncio.to_thread(
            self._ensure_gateway_session, resolved.session_id, resolved.agent.id
        )
        prompt_event_id = await asyncio.to_thread(
            self.session_store.append_event,
            resolved.session_id,
            "user_message",
            {
                "text": text,
                "channel": envelope.channel,
                "peer_id": resolved.person_id,
                "thread_id": envelope.thread_id,
            },
        )

        approval_id = await asyncio.to_thread(
            self.policy.create_approval_request,
            session_id=resolved.session_id,
            agent_id=resolved.agent.id,
            person_id=resolved.person_id,
            tool_name="codex_bridge",
            payload={
                "display": "/codex <instruction>",
                "prompt_event_id": int(prompt_event_id),
                "reason": "Codex bridge request requires explicit approval.",
            },
        )
        approval_text = f"Approval required. /approve {approval_id} or /deny {approval_id}"
        await asyncio.to_thread(
            self.session_store.append_event,
            resolved.session_id,
            "approval_request",
            {
                "request_id": approval_id,
                "tool_name": "codex_bridge",
                "reason": "Codex bridge request requires explicit approval.",
            },
        )
        await asyncio.to_thread(
            self.session_store.append_event,
            resolved.session_id,
            "assistant_text",
            {"text": approval_text},
        )
        self._inc_metric("approval_requests_total")
        return GatewayReply(
            text=approval_text,
            session_id=resolved.session_id,
            agent_id=resolved.agent.id,
            approval_request_id=approval_id,
        )

    async def _handle_myday_brief(
        self, *, envelope: MessageEnvelope, resolved: Any
    ) -> GatewayReply:
        text = envelope.text.strip()
        await asyncio.to_thread(
            self._ensure_gateway_session, resolved.session_id, resolved.agent.id
        )
        await asyncio.to_thread(
            self.session_store.append_event,
            resolved.session_id,
            "user_message",
            {
                "text": text,
                "channel": envelope.channel,
                "peer_id": resolved.person_id,
                "thread_id": envelope.thread_id,
            },
        )

        brief_text = await asyncio.to_thread(self._build_myday_brief)
        await asyncio.to_thread(
            self.session_store.append_event,
            resolved.session_id,
            "assistant_text",
            {"text": brief_text},
        )
        return GatewayReply(
            text=brief_text,
            session_id=resolved.session_id,
            agent_id=resolved.agent.id,
            approval_request_id=None,
        )

    def _codex_bridge_command(self) -> tuple[list[str], str, Path]:
        output_path = self.settings.paths.state_dir / "codex_gateway_last_message.txt"
        model_name = str(os.environ.get("SB_CODEX_BRIDGE_MODEL", "gpt-5") or "").strip()
        argv = [
            "codex",
            "exec",
        ]
        if model_name:
            argv.extend(["-m", model_name])
        argv.extend(
            [
                "--color",
                "never",
                "--cd",
                str(self.config.workspace_root),
                "--skip-git-repo-check",
                "--output-last-message",
                str(output_path),
                "-",
            ]
        )
        return argv, str(self.config.workspace_root), output_path

    async def _run_codex_exec(
        self,
        *,
        prompt: str,
        argv: list[str],
        cwd: str,
        output_path: Path,
    ) -> tuple[bool, str]:
        binary = shutil.which(argv[0]) or ""
        if not binary:
            return False, "`codex` CLI was not found in PATH."

        command = [binary, *argv[1:]]
        await asyncio.to_thread(output_path.parent.mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread(output_path.write_text, "", encoding="utf-8")
        try:
            proc = await asyncio.create_subprocess_exec(
                *command,
                cwd=cwd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(input=prompt.encode("utf-8")),
                timeout=CODEX_BRIDGE_TIMEOUT_S,
            )
        except asyncio.TimeoutError:
            with contextlib.suppress(Exception):
                proc.kill()  # type: ignore[name-defined]
            return False, f"Timed out after {CODEX_BRIDGE_TIMEOUT_S}s."
        except Exception as exc:  # pragma: no cover - defensive path
            return False, str(exc)

        output_text = ""
        if output_path.exists():
            output_text = await asyncio.to_thread(
                output_path.read_text, encoding="utf-8", errors="ignore"
            )
        if not output_text.strip():
            output_text = stdout.decode("utf-8", errors="ignore")
        stderr_text = stderr.decode("utf-8", errors="ignore")

        if proc.returncode == 0:
            final_text = output_text.strip() or "Codex completed with no final message."
            return True, final_text

        error_tail = (stderr_text.strip() or output_text.strip() or "Unknown codex error.")[-1500:]
        return False, f"exit_code={proc.returncode}\n{error_tail}"

    @staticmethod
    def _truncate_bridge_text(text: str) -> str:
        value = str(text or "").strip()
        if len(value) <= CODEX_BRIDGE_MAX_REPLY_CHARS:
            return value
        return f"{value[:CODEX_BRIDGE_MAX_REPLY_CHARS]}..."

    def _ensure_gateway_session(self, session_id: str, agent_id: str) -> None:
        if self.session_store.exists(session_id):
            return
        runner = self.runners.get(agent_id)
        provider_name = getattr(getattr(runner, "provider", None), "name", "gateway")
        model_name = getattr(getattr(runner, "provider", None), "model", "gateway-bridge")
        self.session_store.create(
            session_id=session_id,
            provider=str(provider_name),
            model=str(model_name),
            web_mode="off",
            title=f"Gateway {agent_id}",
        )

    @staticmethod
    def _parse_iso_ts(value: str | None) -> datetime | None:
        raw = str(value or "").strip()
        if not raw:
            return None
        normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError:
            return None
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed

    def _runtime_error_counts_24h(self) -> tuple[int, int]:
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
        runtime_errors = 0
        heartbeat_errors = 0
        runtime_db_path = resolve_db_path(self.settings.paths.db_path, StateDatabase.RUNTIME)
        with get_connection(runtime_db_path) as conn:
            rows = conn.execute(
                """
                SELECT type, COUNT(*)
                FROM session_events
                WHERE type IN ('runtime_error', 'heartbeat_error') AND ts >= ?
                GROUP BY type
                """,
                (cutoff,),
            ).fetchall()
        for row_type, row_count in rows:
            if str(row_type) == "runtime_error":
                runtime_errors = int(row_count or 0)
            elif str(row_type) == "heartbeat_error":
                heartbeat_errors = int(row_count or 0)
        return runtime_errors, heartbeat_errors

    def _build_myday_brief(self) -> str:
        now_utc = datetime.now(timezone.utc)
        loops = scan_open_loops(self.settings.paths.vault, limit=300)
        todo_count = sum(1 for row in loops if str(row.get("kind")) == "TODO")
        openloop_count = sum(1 for row in loops if str(row.get("kind")) == "OPENLOOP")
        loop_samples = loops[:3]

        approval_counts = self.policy.pending_request_counts(stale_after_hours=24.0)
        pending_approvals = self.policy.list_requests(status="pending", limit=5)
        pending_ids = [
            str(row.get("request_id") or "").strip()
            for row in pending_approvals
            if row.get("request_id")
        ]
        pending_ids = [value for value in pending_ids if value]

        integrations = self.integration_store.list(limit=500)
        active_integrations = [row for row in integrations if str(row.status).lower() == "active"]
        cutoff_dt = now_utc - timedelta(hours=24)
        failing_integrations = [
            row for row in active_integrations if str(row.last_error or "").strip()
        ]
        stale_integrations: list[str] = []
        for row in active_integrations:
            last_success = self._parse_iso_ts(row.last_success_at)
            if last_success is None or last_success < cutoff_dt:
                stale_integrations.append(row.name)

        runtime_errors_24h, heartbeat_errors_24h = self._runtime_error_counts_24h()

        lines: list[str] = []
        lines.append(f"MyDay Brief (UTC {now_utc.strftime('%Y-%m-%d %H:%M')})")
        lines.append(
            f"Open loops: {len(loops)} total (TODO {todo_count}, OPENLOOP {openloop_count})"
        )
        if loop_samples:
            lines.append("Top loops:")
            for row in loop_samples:
                path = str(row.get("path") or "?")
                line_no = int(row.get("line") or 0)
                kind = str(row.get("kind") or "ITEM")
                text = str(row.get("text") or "").strip().replace("\n", " ")
                lines.append(f"- {kind} {path}:{line_no} {text[:100]}")

        pending_total = int(approval_counts.get("pending") or 0)
        pending_stale = int(approval_counts.get("pending_stale") or 0)
        lines.append(f"Approvals: pending={pending_total}, stale_24h={pending_stale}")
        if pending_ids:
            lines.append(f"Pending IDs: {', '.join(pending_ids[:3])}")

        lines.append(
            "Integrations: total={total}, active={active}, failing={failing}, stale_24h={stale}".format(  # noqa: E501
                total=len(integrations),
                active=len(active_integrations),
                failing=len(failing_integrations),
                stale=len(stale_integrations),
            )
        )
        if failing_integrations:
            failing_names = ", ".join(row.name for row in failing_integrations[:3])
            lines.append(f"Failing: {failing_names}")

        lines.append(
            f"Gateway errors (24h): runtime={runtime_errors_24h}, heartbeat={heartbeat_errors_24h}"
        )

        actions: list[str] = []
        if pending_ids:
            actions.append(f"/approve {pending_ids[0]} or /deny {pending_ids[0]}")
        if stale_integrations:
            actions.append("Run integration sync for stale connectors.")
        if loop_samples:
            first = loop_samples[0]
            actions.append(
                "Close one loop: {path}:{line}".format(
                    path=str(first.get("path") or "?"),
                    line=int(first.get("line") or 0),
                )
            )
        if not actions:
            actions.append("No urgent blockers detected.")

        lines.append("Do next:")
        for idx, action in enumerate(actions[:3], start=1):
            lines.append(f"{idx}. {action}")

        return "\n".join(lines)

    def _load_event_payload(self, *, session_id: str, event_id: int) -> dict[str, Any] | None:
        runtime_db_path = resolve_db_path(self.settings.paths.db_path, StateDatabase.RUNTIME)
        with get_connection(runtime_db_path) as conn:
            row = conn.execute(
                """
                SELECT payload_json
                FROM session_events
                WHERE session_id = ? AND event_id = ?
                LIMIT 1
                """,
                (session_id, int(event_id)),
            ).fetchone()
        if row is None:
            return None
        try:
            payload = json.loads(str(row[0] or "{}"))
        except json.JSONDecodeError:
            return None
        if not isinstance(payload, dict):
            return None
        return payload

    @staticmethod
    def _extract_codex_prompt(text: str) -> str:
        value = str(text or "").strip()
        if value.startswith("/codex "):
            return value[7:].strip()
        if value == "/codex":
            return ""
        return value

    async def _handle_message_with_idempotency(
        self,
        *,
        envelope: MessageEnvelope,
        dedupe_key: str,
        request_fingerprint: str,
    ) -> GatewayReply:
        try:
            cached = await asyncio.to_thread(
                self.inbound_dedupe.get,
                dedupe_key=dedupe_key,
                request_fingerprint=request_fingerprint,
            )
        except IdempotencyConflictError:
            self._inc_metric("idempotency_conflicts_total")
            raise
        if isinstance(cached, CachedReply):
            return GatewayReply(
                text=cached.text,
                session_id=cached.session_id,
                agent_id=cached.agent_id,
                approval_request_id=cached.approval_request_id,
                degraded=bool(cached.degraded),
                degradation_reason=cached.degradation_reason,
                provider_failures=list(cached.provider_failures or []),
            )

        owner = False
        future: asyncio.Future[GatewayReply] | None = None
        async with self._inflight_idempotency_lock:
            existing = self._inflight_idempotency.get(dedupe_key)
            if existing is not None:
                existing_fingerprint, existing_future = existing
                if existing_fingerprint != request_fingerprint:
                    self._inc_metric("idempotency_conflicts_total")
                    raise IdempotencyConflictError(
                        "Idempotency key is already in use by another request payload."
                    )
                future = existing_future
            else:
                future = asyncio.get_running_loop().create_future()
                self._inflight_idempotency[dedupe_key] = (request_fingerprint, future)
                owner = True

        if isinstance(cached, PendingReply) and not owner:
            assert future is not None
            return await future

        if not owner:
            assert future is not None
            return await future

        assert future is not None
        try:
            if cached is None:
                await asyncio.to_thread(
                    self.inbound_dedupe.reserve,
                    dedupe_key=dedupe_key,
                    request_fingerprint=request_fingerprint,
                    channel=envelope.channel,
                    peer_id=envelope.peer_id,
                    thread_id=envelope.thread_id,
                )
            reply = await self._handle_message_inner(envelope)
            await asyncio.to_thread(
                self.inbound_dedupe.complete,
                dedupe_key=dedupe_key,
                request_fingerprint=request_fingerprint,
                channel=envelope.channel,
                peer_id=envelope.peer_id,
                thread_id=envelope.thread_id,
                text=reply.text,
                session_id=reply.session_id,
                agent_id=reply.agent_id,
                approval_request_id=reply.approval_request_id,
                degraded=bool(reply.degraded),
                degradation_reason=reply.degradation_reason,
                provider_failures=list(reply.provider_failures or []),
            )
            if not future.done():
                future.set_result(reply)
            return reply
        except Exception as exc:
            if not future.done():
                future.set_exception(exc)
            raise
        finally:
            async with self._inflight_idempotency_lock:
                current = self._inflight_idempotency.get(dedupe_key)
                if current is not None and current[1] is future:
                    self._inflight_idempotency.pop(dedupe_key, None)

    @staticmethod
    def _idempotency_identity(envelope: MessageEnvelope) -> tuple[str | None, str]:
        token = str(envelope.metadata.get("idempotency_key") or "").strip()
        if not token:
            return None, ""
        request_payload = {
            "v": 1,
            "channel": envelope.channel,
            "peer_id": envelope.peer_id,
            "thread_id": envelope.thread_id,
            "text": envelope.text.strip(),
            "agent": envelope.metadata.get("agent"),
            "person_id": envelope.metadata.get("person_id"),
        }
        dedupe_key = InboundDedupeStore.dedupe_key(
            channel=envelope.channel,
            peer_id=envelope.peer_id,
            thread_id=envelope.thread_id,
            token=token[:240],
        )
        fingerprint = InboundDedupeStore.request_fingerprint(request_payload)
        return dedupe_key, fingerprint

    async def resolve_approval_request(
        self,
        *,
        request_id: str,
        approve: bool,
        channel: str,
        peer_id: str,
    ) -> GatewayReply:
        request = self.policy.get_request(request_id)
        requester_person_id = self.router.resolve_person_id(
            channel=channel,
            external_peer_id=peer_id,
            person_hint=None,
        )
        if request is None:
            self._inc_metric("approval_rejects_total")
            fallback_agent_id = self.config.agents[0].id if self.config.agents else "main"
            return GatewayReply(
                text="Approval request not found.",
                session_id=f"{fallback_agent_id}:p:{requester_person_id}",
                agent_id=fallback_agent_id,
                approval_request_id=None,
            )

        expected_person_id = str(request.get("payload", {}).get("person_id") or "").strip()
        if expected_person_id and requester_person_id != expected_person_id:
            self._inc_metric("approval_rejects_total")
            await asyncio.to_thread(
                self.session_store.append_event,
                request["session_id"],
                "approval_deny",
                {
                    "request_id": request_id,
                    "tool_name": request.get("tool_name"),
                    "decision": "deny",
                    "reason": "identity_mismatch",
                    "channel": channel,
                    "peer_id": peer_id,
                    "requester_person_id": requester_person_id,
                    "expected_person_id": expected_person_id,
                },
            )
            return GatewayReply(
                text="Approval request belongs to a different identity.",
                session_id=str(request["session_id"]),
                agent_id=str(request.get("agent_id") or self.config.agents[0].id),
                approval_request_id=None,
            )

        tool_name = str(request.get("tool_name") or "").strip()
        persist_rule = tool_name == "run_command"
        ok, result_text = self.policy.resolve_approval(
            request_id,
            approve=approve,
            scope="person",
            persist_rule=persist_rule,
        )
        if ok:
            event_type = "approval_grant" if approve else "approval_deny"
            self._inc_metric("approval_grants_total" if approve else "approval_denies_total")
            await asyncio.to_thread(
                self.session_store.append_event,
                request["session_id"],
                event_type,
                {
                    "request_id": request_id,
                    "tool_name": request.get("tool_name"),
                    "decision": "allow" if approve else "deny",
                    "channel": channel,
                    "peer_id": peer_id,
                },
            )
            if tool_name == "codex_bridge" and approve:
                payload = request.get("payload", {})
                prompt_event_id = int(payload.get("prompt_event_id") or 0)
                prompt_payload = await asyncio.to_thread(
                    self._load_event_payload,
                    session_id=str(request["session_id"]),
                    event_id=prompt_event_id,
                )
                prompt_text = self._extract_codex_prompt(
                    str((prompt_payload or {}).get("text") or "")
                )
                if not prompt_text:
                    bridge_text = (
                        "Codex bridge request was approved, but the original prompt is unavailable."
                    )
                else:
                    argv, cwd, output_path = self._codex_bridge_command()
                    exec_ok, bridge_result = await self._run_codex_exec(
                        prompt=prompt_text,
                        argv=argv,
                        cwd=cwd,
                        output_path=output_path,
                    )
                    bridge_text = (
                        bridge_result if exec_ok else f"Codex bridge failed.\n{bridge_result}"
                    )
                final_text = self._truncate_bridge_text(bridge_text)
                await asyncio.to_thread(
                    self.session_store.append_event,
                    str(request["session_id"]),
                    "assistant_text",
                    {"text": final_text},
                )
                return GatewayReply(
                    text=final_text,
                    session_id=str(request["session_id"]),
                    agent_id=str(request.get("agent_id") or self.config.agents[0].id),
                    approval_request_id=request_id,
                )
            return GatewayReply(
                text=result_text,
                session_id=str(request["session_id"]),
                agent_id=str(request.get("agent_id") or self.config.agents[0].id),
                approval_request_id=request_id,
            )

        fallback_agent_id = self.config.agents[0].id if self.config.agents else "main"
        self._inc_metric("approval_rejects_total")
        return GatewayReply(
            text=result_text,
            session_id=f"{fallback_agent_id}:p:{requester_person_id}",
            agent_id=fallback_agent_id,
            approval_request_id=None,
        )

    async def run_heartbeat(self, heartbeat: HeartbeatConfig) -> None:
        runner = self.runners.get(heartbeat.agent_id)
        if runner is None:
            LOGGER.warning(
                "Skipping heartbeat %s: no runner for agent %s", heartbeat.id, heartbeat.agent_id
            )
            return
        session_id = self._heartbeat_session_id(heartbeat)
        await asyncio.to_thread(
            self._ensure_heartbeat_session, session_id, heartbeat.agent_id, runner
        )

        async def _run() -> GatewayReply:
            result = await runner.run_turn(
                text=heartbeat.prompt,
                context=AgentRuntimeContext(
                    agent_id=heartbeat.agent_id,
                    session_id=session_id,
                    channel="heartbeat",
                    peer_id=heartbeat.person_id,
                    metadata={"heartbeat_id": heartbeat.id},
                ),
            )
            return GatewayReply(
                text=result.assistant_text,
                session_id=session_id,
                agent_id=heartbeat.agent_id,
                approval_request_id=result.approval_request_id,
            )

        try:
            reply = await self.lanes.submit_heartbeat(session_id, _run)
        except Exception as exc:
            LOGGER.exception(
                "Heartbeat run failed: id=%s agent=%s", heartbeat.id, heartbeat.agent_id
            )
            self._inc_metric("heartbeats_errors_total")
            await self._record_heartbeat_error(session_id, heartbeat, exc)
            return
        self._inc_metric("heartbeats_run_total")

        await asyncio.to_thread(
            self.session_store.append_event,
            session_id,
            "heartbeat_run",
            {
                "heartbeat_id": heartbeat.id,
                "agent_id": heartbeat.agent_id,
                "person_id": heartbeat.person_id,
                "approval_request_id": reply.approval_request_id,
            },
        )
        delivery = await self._deliver_heartbeat_reply(heartbeat, reply)
        await asyncio.to_thread(
            self.session_store.append_event,
            session_id,
            "heartbeat_delivery",
            {
                "heartbeat_id": heartbeat.id,
                "agent_id": heartbeat.agent_id,
                **delivery,
            },
        )

    async def _deliver_heartbeat_reply(
        self, heartbeat: HeartbeatConfig, reply: GatewayReply
    ) -> dict[str, Any]:
        should_deliver, skip_reason = self._should_deliver_heartbeat_reply(reply)
        if not should_deliver:
            return {
                "attempted": 0,
                "delivered": 0,
                "failed": 0,
                "errors": [],
                "skipped": 1,
                "skip_reason": skip_reason,
            }
        attempted = 0
        delivered = 0
        failed = 0
        errors: list[str] = []
        for channel_name in heartbeat.target_channels:
            channel_attempts = len(heartbeat.target_peer_ids)
            attempted += channel_attempts
            adapter = self.adapters.get(channel_name)
            for peer_id in heartbeat.target_peer_ids:
                queue_id = await asyncio.to_thread(
                    self.outbound_queue.enqueue,
                    channel=channel_name,
                    peer_id=peer_id,
                    thread_id=None,
                    text_payload=reply.text,
                    session_id=reply.session_id,
                    agent_id=reply.agent_id,
                    heartbeat_id=heartbeat.id,
                )
                if adapter is None:
                    failed += 1
                    await asyncio.to_thread(
                        self.outbound_queue.mark_retry,
                        queue_id,
                        attempts=0,
                        error=f"adapter unavailable: {channel_name}",
                    )
                    errors.append(f"adapter_unavailable:{channel_name}:{queue_id}")
                    continue
                try:
                    await self._deliver_outbound_item(
                        adapter=adapter,
                        delivery=await asyncio.to_thread(self.outbound_queue.get, queue_id),
                    )
                    delivered += 1
                except Exception as exc:
                    failed += 1
                    errors.append(f"{channel_name}:{peer_id}:{queue_id}:{exc}")
        return {
            "attempted": attempted,
            "delivered": delivered,
            "failed": failed,
            "errors": errors[:20],
            "skipped": 0,
            "skip_reason": None,
        }

    @staticmethod
    def _should_deliver_heartbeat_reply(reply: GatewayReply) -> tuple[bool, str | None]:
        if reply.approval_request_id:
            return False, "approval_required_response"
        text = str(reply.text or "").strip()
        if not text:
            return False, "empty_response"
        normalized = " ".join(text.lower().split())
        if normalized.startswith("approval required. /approve "):
            return False, "approval_required_response"
        if normalized in HEARTBEAT_NOISE_RESPONSES:
            return False, "noise_only_response"
        return True, None

    async def _deliver_outbound_item(
        self,
        *,
        adapter: Any,
        delivery: OutboundDelivery | None,
        already_claimed: bool = False,
    ) -> None:
        if delivery is None:
            return
        attempts: int | None = (
            delivery.attempts
            if already_claimed
            else await asyncio.to_thread(
                self.outbound_queue.mark_attempt,
                delivery.queue_id,
            )
        )
        if attempts is None:
            return
        try:
            await adapter.send(
                peer_id=delivery.peer_id, text=delivery.text_payload, thread_id=delivery.thread_id
            )
        except Exception as exc:
            if attempts >= MAX_OUTBOUND_ATTEMPTS:
                self._inc_metric("outbound_failures_total")
                await asyncio.to_thread(
                    self.outbound_queue.mark_failed,
                    delivery.queue_id,
                    error=str(exc),
                )
            else:
                self._inc_metric("outbound_retries_total")
                await asyncio.to_thread(
                    self.outbound_queue.mark_retry,
                    delivery.queue_id,
                    attempts=attempts,
                    error=str(exc),
                )
            raise
        await asyncio.to_thread(self.outbound_queue.mark_delivered, delivery.queue_id)

    async def recover_pending_outbound_deliveries(self, *, limit: int = 100) -> dict[str, int]:
        pending = await asyncio.to_thread(self.outbound_queue.claim_due_pending, limit=limit)
        recovered = 0
        failed = 0
        skipped = 0
        for delivery in pending:
            adapter = self.adapters.get(delivery.channel)
            if adapter is None:
                skipped += 1
                if delivery.attempts >= MAX_OUTBOUND_ATTEMPTS:
                    self._inc_metric("outbound_failures_total")
                    await asyncio.to_thread(
                        self.outbound_queue.mark_failed,
                        delivery.queue_id,
                        error=f"adapter unavailable: {delivery.channel}",
                    )
                else:
                    self._inc_metric("outbound_retries_total")
                    await asyncio.to_thread(
                        self.outbound_queue.mark_retry,
                        delivery.queue_id,
                        attempts=delivery.attempts,
                        error=f"adapter unavailable: {delivery.channel}",
                    )
                continue
            try:
                await self._deliver_outbound_item(
                    adapter=adapter, delivery=delivery, already_claimed=True
                )
                recovered += 1
            except Exception:
                failed += 1
        return {"recovered": recovered, "failed": failed, "skipped": skipped}

    async def _outbound_recovery_loop(self) -> None:
        while True:
            try:
                await asyncio.to_thread(
                    self.outbound_queue.recover_stale_sending,
                    stale_after_s=self.config.stale_outbound_recovery_s,
                )
                await self.recover_pending_outbound_deliveries(limit=200)
                now = time.monotonic()
                if now - self._last_inbound_prune_ts >= INBOUND_DEDUPE_PRUNE_INTERVAL_S:
                    await asyncio.to_thread(self.inbound_dedupe.prune_expired)
                    self._last_inbound_prune_ts = now
            except Exception:  # pragma: no cover - defensive containment
                LOGGER.exception("Outbound recovery loop failed")
            await asyncio.sleep(OUTBOUND_RECOVERY_INTERVAL_S)

    def _start_scheduler(self) -> None:
        if not self.config.heartbeats or AsyncIOScheduler is None:
            return
        scheduler = AsyncIOScheduler()
        for heartbeat in self.config.heartbeats:
            trigger = self._heartbeat_trigger(heartbeat.schedule)
            if trigger is None:
                LOGGER.warning(
                    "Skipping heartbeat %s due to invalid schedule: %s",
                    heartbeat.id,
                    heartbeat.schedule,
                )
                continue
            scheduler.add_job(
                self._schedule_heartbeat_job,
                trigger=trigger,
                kwargs={"heartbeat_id": heartbeat.id},
                id=f"heartbeat:{heartbeat.id}",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
                misfire_grace_time=30,
            )
        scheduler.start()
        self._scheduler = scheduler

    def _heartbeat_trigger(self, schedule: str):
        return build_heartbeat_trigger(schedule)

    async def _schedule_heartbeat_job(self, heartbeat_id: str) -> None:
        heartbeat = next((h for h in self.config.heartbeats if h.id == heartbeat_id), None)
        if heartbeat is None:
            LOGGER.warning("Heartbeat job missing config for id=%s", heartbeat_id)
            return
        try:
            await self.run_heartbeat(heartbeat)
        except Exception:  # pragma: no cover - defensive scheduler containment
            LOGGER.exception("Unhandled heartbeat job failure: id=%s", heartbeat_id)

    @staticmethod
    def _heartbeat_session_id(heartbeat: HeartbeatConfig) -> str:
        if heartbeat.session_isolation:
            return f"{heartbeat.agent_id}:cron:{heartbeat.id}:{heartbeat.person_id}"
        return f"{heartbeat.agent_id}:p:{heartbeat.person_id}"

    def _ensure_heartbeat_session(
        self, session_id: str, agent_id: str, runner: AgentRunner
    ) -> None:
        if self.session_store.exists(session_id):
            return
        self.session_store.create(
            session_id=session_id,
            provider=getattr(runner.provider, "name", "unknown"),
            model=getattr(runner.provider, "model", "unknown"),
            web_mode="off",
            title=f"Heartbeat {agent_id}",
        )

    async def _record_heartbeat_error(
        self, session_id: str, heartbeat: HeartbeatConfig, exc: Exception
    ) -> None:
        safe_error = redact_text(str(exc))
        await asyncio.to_thread(
            self.session_store.append_event,
            session_id,
            "heartbeat_error",
            {
                "heartbeat_id": heartbeat.id,
                "agent_id": heartbeat.agent_id,
                "person_id": heartbeat.person_id,
                "error": safe_error,
                "error_type": type(exc).__name__,
            },
        )

    async def _record_runtime_error(
        self,
        *,
        session_id: str,
        agent_id: str,
        channel: str,
        peer_id: str,
        exc: Exception,
    ) -> None:
        safe_error = redact_text(str(exc))
        await asyncio.to_thread(
            self.session_store.append_event,
            session_id,
            "runtime_error",
            {
                "agent_id": agent_id,
                "channel": channel,
                "peer_id": peer_id,
                "error": safe_error,
                "error_type": type(exc).__name__,
            },
        )

    async def health_snapshot(self) -> dict[str, Any]:
        outbound_counts = await asyncio.to_thread(
            self.outbound_queue.counts,
            stale_after_s=self.config.stale_outbound_recovery_s,
        )
        inbound_counts = await asyncio.to_thread(self.inbound_dedupe.counts)
        approval_counts = await asyncio.to_thread(
            self.policy.pending_request_counts, stale_after_hours=24.0
        )
        write_queue = await asyncio.to_thread(get_write_queue(self.settings.paths.db_path).snapshot)
        inflight_idempotency = await self._inflight_idempotency_count()
        return {
            "status": "ok",
            "adapters": sorted(self.adapters.keys()),
            "configured_channels": {
                "http": bool(self.config.channels.http.enabled),
                "telegram": bool(
                    self.config.channels.telegram.enabled and self.config.channels.telegram.token
                ),
                "teams": bool(self.config.channels.teams.enabled),
            },
            "execution_mode": {
                "approval_mode": self.execution_mode.approval_mode.value,
                "permission_mode": self.execution_mode.permission_mode.value,
                "source": self.execution_mode.source,
                "bypass_enabled": bool(self.execution_mode.bypass_enabled),
            },
            "scheduler_running": bool(
                self._scheduler is not None and bool(getattr(self._scheduler, "running", False))
            ),
            "runner_count": len(self.runners),
            "active_lane_sessions": self.lanes.active_session_count(),
            "inflight_idempotency": inflight_idempotency,
            "outbound_queue": outbound_counts,
            "inbound_dedupe": inbound_counts,
            "approval_requests": approval_counts,
            "write_queue": write_queue,
            "metrics": dict(self._metrics),
        }

    async def metrics_snapshot(self) -> dict[str, int]:
        outbound = await asyncio.to_thread(
            self.outbound_queue.counts,
            stale_after_s=self.config.stale_outbound_recovery_s,
        )
        inbound = await asyncio.to_thread(self.inbound_dedupe.counts)
        approvals = await asyncio.to_thread(
            self.policy.pending_request_counts, stale_after_hours=24.0
        )
        write_queue = await asyncio.to_thread(get_write_queue(self.settings.paths.db_path).snapshot)
        inflight_idempotency = await self._inflight_idempotency_count()
        snapshot = dict(self._metrics)
        snapshot["active_lane_sessions"] = self.lanes.active_session_count()
        snapshot["runner_count"] = len(self.runners)
        snapshot["scheduler_running"] = (
            1
            if bool(
                self._scheduler is not None and bool(getattr(self._scheduler, "running", False))
            )
            else 0
        )
        snapshot["inflight_idempotency"] = inflight_idempotency
        snapshot["outbound_pending"] = int(outbound.get("pending") or 0)
        snapshot["outbound_sending"] = int(outbound.get("sending") or 0)
        snapshot["outbound_failed"] = int(outbound.get("failed") or 0)
        snapshot["outbound_delivered"] = int(outbound.get("delivered") or 0)
        snapshot["outbound_oldest_pending_age_s"] = int(outbound.get("oldest_pending_age_s") or 0)
        snapshot["outbound_stale_sending"] = int(outbound.get("stale_sending") or 0)
        snapshot["inbound_dedupe_active"] = int(inbound.get("active") or 0)
        snapshot["inbound_dedupe_pending"] = int(inbound.get("pending") or 0)
        snapshot["inbound_dedupe_completed"] = int(inbound.get("completed") or 0)
        snapshot["inbound_dedupe_expired"] = int(inbound.get("expired") or 0)
        snapshot["approval_pending"] = int(approvals.get("pending") or 0)
        snapshot["approval_pending_stale_24h"] = int(approvals.get("pending_stale") or 0)
        snapshot["write_queue_depth"] = int(write_queue.get("queue_depth") or 0)
        snapshot["write_queue_inflight"] = int(write_queue.get("inflight") or 0)
        snapshot["write_queue_lock_retries"] = int(write_queue.get("lock_retries") or 0)
        snapshot["write_queue_last_latency_ms"] = int(write_queue.get("last_latency_ms") or 0)
        snapshot["write_queue_avg_latency_ms"] = int(write_queue.get("avg_latency_ms") or 0)
        approval_mode = self.execution_mode.approval_mode.value
        permission_mode = self.execution_mode.permission_mode.value
        snapshot["execution_mode_approval_read_only"] = 1 if approval_mode == "read_only" else 0
        snapshot["execution_mode_approval_safe"] = 1 if approval_mode == "safe" else 0
        snapshot["execution_mode_approval_full"] = 1 if approval_mode == "full" else 0
        snapshot["execution_mode_permission_ask"] = 1 if permission_mode == "ask" else 0
        snapshot["execution_mode_permission_plan"] = 1 if permission_mode == "plan" else 0
        snapshot["execution_mode_permission_auto_edit"] = 1 if permission_mode == "auto_edit" else 0
        snapshot["execution_mode_permission_bypass"] = 1 if permission_mode == "bypass" else 0
        snapshot["execution_mode_bypass_enabled"] = (
            1 if bool(self.execution_mode.bypass_enabled) else 0
        )
        return snapshot

    @staticmethod
    def format_prometheus_metrics(metrics: dict[str, int]) -> str:
        help_map = {
            "messages_total": "Total inbound gateway messages processed.",
            "messages_errors_total": "Total inbound gateway messages that failed with runtime errors.",  # noqa: E501
            "idempotency_conflicts_total": "Total idempotency key conflicts where payloads differed.",  # noqa: E501
            "approval_requests_total": "Total approval requests emitted by runtime.",
            "approval_grants_total": "Total approval grants applied.",
            "approval_denies_total": "Total approval denies applied.",
            "approval_rejects_total": "Total rejected approval actions (not found, mismatched identity, or unresolved).",  # noqa: E501
            "approval_pending": "Current count of pending approval requests.",
            "approval_pending_stale_24h": "Current count of pending approval requests older than 24 hours.",  # noqa: E501
            "execution_mode_approval_read_only": "1 when gateway approval_mode is read_only.",
            "execution_mode_approval_safe": "1 when gateway approval_mode is safe.",
            "execution_mode_approval_full": "1 when gateway approval_mode is full.",
            "execution_mode_permission_ask": "1 when resolved permission_mode is ask.",
            "execution_mode_permission_plan": "1 when resolved permission_mode is plan.",
            "execution_mode_permission_auto_edit": "1 when resolved permission_mode is auto_edit.",
            "execution_mode_permission_bypass": "1 when resolved permission_mode is bypass.",
            "execution_mode_bypass_enabled": "1 when execution mode bypass is enabled.",
            "outbound_retries_total": "Total outbound delivery retry transitions.",
            "outbound_failures_total": "Total outbound delivery failure transitions.",
            "outbound_oldest_pending_age_s": "Age in seconds of the oldest pending outbound delivery.",  # noqa: E501
            "outbound_stale_sending": "Current count of stale outbound deliveries stuck in sending state.",  # noqa: E501
            "inbound_dedupe_pending": "Current count of pending inbound dedupe reservations.",
            "inbound_dedupe_completed": "Current count of completed inbound dedupe rows.",
            "write_queue_depth": "Current SQLite write queue depth.",
            "write_queue_inflight": "Current number of SQLite write tasks in flight.",
            "write_queue_lock_retries": "Total SQLite lock retries observed by the write queue.",
            "write_queue_last_latency_ms": "Latency in milliseconds for the last completed SQLite write task.",  # noqa: E501
            "write_queue_avg_latency_ms": "Average latency in milliseconds for completed SQLite write tasks.",  # noqa: E501
            "heartbeats_run_total": "Total heartbeat runs completed successfully.",
            "heartbeats_errors_total": "Total heartbeat run errors.",
        }
        lines: list[str] = []
        for key in sorted(metrics.keys()):
            metric_name = f"sb_gateway_{key}"
            metric_type = "counter" if key.endswith("_total") else "gauge"
            if key in help_map:
                lines.append(f"# HELP {metric_name} {help_map[key]}")
            lines.append(f"# TYPE {metric_name} {metric_type}")
            lines.append(f"{metric_name} {int(metrics[key])}")
        return "\n".join(lines) + "\n"

    def _inc_metric(self, key: str, amount: int = 1) -> None:
        self._metrics[key] = int(self._metrics.get(key, 0)) + int(amount)

    async def _inflight_idempotency_count(self) -> int:
        async with self._inflight_idempotency_lock:
            return len(self._inflight_idempotency)

    async def run(self) -> None:
        from brain.channels.http import HTTPChannelAdapter
        from brain.channels.teams import TeamsChannelAdapter
        from brain.channels.telegram import TelegramChannelAdapter

        self.validate_startup_config()
        self._start_scheduler()
        tasks: list[asyncio.Task[Any]] = []

        if self.config.channels.http.enabled:
            http_adapter = HTTPChannelAdapter(
                host=self.config.channels.http.host,
                port=self.config.channels.http.port,
                runtime=self,
                rate_limit_per_minute=self.config.channels.http.rate_limit_per_minute,
                auth_mode=self.config.channels.http.auth_mode,
                auth_token=self.config.channels.http.auth_token,
                trusted_proxies=tuple(self.config.channels.http.trusted_proxies),
                trusted_proxy_user_header=self.config.channels.http.trusted_proxy_user_header,
                trusted_proxy_required_headers=tuple(
                    self.config.channels.http.trusted_proxy_required_headers
                ),
                trusted_proxy_allow_users=tuple(
                    self.config.channels.http.trusted_proxy_allow_users
                ),
            )
            self.adapters["http"] = http_adapter
            tasks.append(asyncio.create_task(http_adapter.start(self.handle_message)))

        if self.config.channels.telegram.enabled and self.config.channels.telegram.token:
            telegram_adapter = TelegramChannelAdapter(token=self.config.channels.telegram.token)
            self.adapters["telegram"] = telegram_adapter
            tasks.append(asyncio.create_task(telegram_adapter.start(self.handle_message)))

        if self.config.channels.teams.enabled:
            teams_adapter = TeamsChannelAdapter(
                host=self.config.channels.teams.host,
                port=self.config.channels.teams.port,
                path=self.config.channels.teams.path,
                state_dir=self.settings.paths.state_dir,
                auth_mode=self.config.channels.teams.auth_mode,
                auth_token=self.config.channels.teams.auth_token,
                rate_limit_per_minute=self.config.channels.teams.rate_limit_per_minute,
                trusted_proxies=tuple(self.config.channels.teams.trusted_proxies),
                trusted_proxy_user_header=self.config.channels.teams.trusted_proxy_user_header,
                trusted_proxy_required_headers=tuple(
                    self.config.channels.teams.trusted_proxy_required_headers
                ),
                trusted_proxy_allow_users=tuple(
                    self.config.channels.teams.trusted_proxy_allow_users
                ),
            )
            self.adapters["teams"] = teams_adapter
            tasks.append(asyncio.create_task(teams_adapter.start(self.handle_message)))

        if not tasks:
            raise RuntimeError("No enabled channels in gateway config.")
        await asyncio.to_thread(self.inbound_dedupe.prune_expired)
        await asyncio.to_thread(
            self.outbound_queue.recover_stale_sending,
            stale_after_s=self.config.stale_outbound_recovery_s,
        )
        self._last_inbound_prune_ts = time.monotonic()
        await self.recover_pending_outbound_deliveries(limit=200)
        self._outbound_recovery_task = asyncio.create_task(self._outbound_recovery_loop())
        try:
            await asyncio.gather(*tasks)
        finally:
            if self._scheduler is not None:
                with contextlib.suppress(Exception):
                    self._scheduler.shutdown(wait=False)
                self._scheduler = None
            if self._outbound_recovery_task is not None:
                self._outbound_recovery_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._outbound_recovery_task
                self._outbound_recovery_task = None
