"""AgentRuntime — A2A dispatch and local execution via the registry.

AgentRuntime.call_agent() resolves the target through AgentRegistry,
then delegates to A2ABus.publish() for delivery. It can also claim and
execute locally registered A2A tasks inline.

Exposes A2A as a tool ("a2a.call_agent") that LLM agents can invoke.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from brain.agent_identity import identity_audit_log_kwargs
from brain.a2a.agent_card import AgentCardRegistry
from brain.a2a.bus import A2ABus
from brain.a2a.models import (
    A2AAgentCard,
    A2AMessage,
    A2APart,
    A2AProtocolMessage,
    A2ASendMessageRequest,
    A2ATask,
    A2ATaskState,
)

from .executor import LocalA2AAgentExecutor, LocalAgentExecutor
from .models import A2AEnvelope, AgentManifest
from .registry import AgentRegistry


@dataclass
class CallResult:
    message_id: str
    trace_id: str
    to_agent_id: str
    intent: str
    status: str = "published"
    error: str | None = None
    execution: "ExecutionResult | None" = None


@dataclass
class ExecutionResult:
    message_id: str
    task_id: str
    context_id: str
    to_agent_id: str
    intent: str
    status: str
    result: dict[str, Any] | None = None
    error: str | None = None


@dataclass
class SendMessageResult:
    message_id: str
    trace_id: str
    to_agent_id: str
    status: str
    task: A2ATask | None = None
    message: A2AProtocolMessage | None = None
    execution: ExecutionResult | None = None
    error: str | None = None


class AgentRuntime:
    """Thin dispatch layer that routes A2A calls through the AgentRegistry."""

    def __init__(
        self,
        db_path: Path,
        *,
        from_agent_id: str = "system",
        ttl_seconds: int = 300,
        state_dir: Path | None = None,
        event_log: Any | None = None,
        local_executor: LocalAgentExecutor | None = None,
    ) -> None:
        self.db_path = db_path
        self.from_agent_id = from_agent_id
        self.ttl_seconds = ttl_seconds
        self.state_dir = state_dir
        self.event_log = event_log
        self._registry = AgentRegistry(db_path=db_path)
        self._bus = A2ABus(db_path=db_path, event_log=event_log)
        self._card_registry = AgentCardRegistry(db_path=db_path)
        self._local_executor = local_executor
        self._default_local_executor: LocalA2AAgentExecutor | None = None

    # ------------------------------------------------------------------
    # Core call
    # ------------------------------------------------------------------

    def call_agent(
        self,
        to_agent_id: str,
        intent: str,
        payload: dict[str, Any] | None = None,
        *,
        conversation_id: str | None = None,
        execute_local: bool = False,
        on_behalf_of: Any = None,
        identity_claim: Any = None,
    ) -> CallResult:
        """Dispatch a task to *to_agent_id* via the A2A bus.

        If *to_agent_id* is not a known agent ID, the registry is queried by
        intent to find the best candidate.

        Args:
            to_agent_id: Target agent ID, slug, or "*" to route by intent.
            intent: Intent label for the task.
            payload: Arbitrary JSON-serialisable task payload.
            conversation_id: Optional correlation ID.

        Returns:
            CallResult with message_id and status.
        """
        payload = payload or {}
        parts = [A2APart(text=intent, mediaType="text/plain")]
        if payload:
            parts.append(A2APart(data=payload, mediaType="application/json"))

        request_metadata: dict[str, Any] = {"source": "agent_runtime.call_agent"}
        if on_behalf_of:
            request_metadata["on_behalf_of"] = on_behalf_of
        if identity_claim:
            request_metadata["identity_claim"] = identity_claim

        send_result = self.send_message(
            to_agent_id,
            A2ASendMessageRequest(
                message=A2AProtocolMessage(
                    contextId=conversation_id,
                    role="ROLE_USER",
                    parts=parts,
                    metadata={
                        "source": "agent_runtime.call_agent",
                        "intent": intent,
                    },
                ),
                configuration={
                    "blocking": execute_local,
                    "acceptedOutputModes": ["text/plain", "application/json"],
                },
                metadata=request_metadata,
            ),
            ttl_seconds=self.ttl_seconds,
        )
        if send_result.status == "error":
            return CallResult(
                message_id=send_result.message_id,
                trace_id=send_result.trace_id,
                to_agent_id=send_result.to_agent_id,
                intent=intent,
                status="error",
                error=send_result.error,
                execution=send_result.execution,
            )

        return CallResult(
            message_id=send_result.message_id,
            trace_id=send_result.trace_id,
            to_agent_id=send_result.to_agent_id,
            intent=intent,
            status="completed" if send_result.status == "completed" else "published",
            error=send_result.error,
            execution=send_result.execution,
        )

    def call_by_intent(
        self,
        intent: str,
        payload: dict[str, Any] | None = None,
        *,
        execute_local: bool = False,
        on_behalf_of: Any = None,
        identity_claim: Any = None,
    ) -> CallResult:
        """Resolve the best agent for *intent* and dispatch to it."""
        return self.call_agent(
            "*",
            intent,
            payload,
            execute_local=execute_local,
            on_behalf_of=on_behalf_of,
            identity_claim=identity_claim,
        )

    def send_message(
        self,
        to_agent_id: str,
        request: A2ASendMessageRequest,
        *,
        ttl_seconds: int | None = None,
    ) -> SendMessageResult:
        resolved_message, task_lookup_error = self._resolved_request_message(request.message)
        if task_lookup_error is not None:
            return SendMessageResult(
                message_id="",
                trace_id="",
                to_agent_id=to_agent_id,
                status="error",
                error=task_lookup_error,
            )

        resolved = self._resolve_target_agent(
            to_agent_id,
            self._intent_from_protocol_message(resolved_message),
        )
        if resolved is None:
            return SendMessageResult(
                message_id="",
                trace_id="",
                to_agent_id=to_agent_id,
                status="error",
                error=f"No active agent found for id={to_agent_id!r}",
            )

        accepted_output_modes = list(
            (request.configuration.accepted_output_modes if request.configuration else []) or []
        )
        if not self._accepted_output_modes_supported(resolved, accepted_output_modes):
            return SendMessageResult(
                message_id="",
                trace_id="",
                to_agent_id=resolved.id,
                status="error",
                error="Requested acceptedOutputModes are not supported by the local binding.",
            )

        request_metadata = self._normalized_identity_metadata(request.metadata)
        message_metadata = self._normalized_identity_metadata(resolved_message.metadata)
        delegated_identity, delegation_error = self._delegated_identity_metadata(
            resolved,
            resolved_message,
            request_metadata=request_metadata,
            message_metadata=message_metadata,
        )
        if delegation_error:
            return SendMessageResult(
                message_id="",
                trace_id="",
                to_agent_id=resolved.id,
                status="error",
                error=delegation_error,
            )
        if delegated_identity:
            request_metadata.update(delegated_identity)
            message_metadata.update(delegated_identity)

        normalized_message = resolved_message.model_copy(
            update={
                "metadata": message_metadata,
            }
        )
        normalized_request = request.model_copy(
            update={
                "message": normalized_message,
                "metadata": request_metadata,
            }
        )
        payload = self._message_payload(normalized_request)

        envelope = A2AEnvelope(
            from_agent_id=self.from_agent_id,
            to_agent_id=resolved.id,
            kind="task",
            intent=self._intent_from_protocol_message(resolved_message),
            payload=payload,
            conversation_id=resolved_message.context_id,
            on_behalf_of=self._identity_metadata_value(
                normalized_request,
                "on_behalf_of",
                "principal_chain",
            )
            or [],
            identity_claim=self._identity_metadata_value(
                normalized_request,
                "identity_claim",
                "agent_identity_claim",
            )
            or {},
        )
        payload["envelope"] = envelope.model_dump()

        history_length = (
            request.configuration.history_length if request.configuration is not None else None
        )
        task_id = resolved_message.task_id
        if task_id:
            existing_task = self._bus.get_task(task_id, history_length=None)
            if self._task_has_message(existing_task, resolved_message.message_id):
                response_task = existing_task.with_history_limit(history_length)
                if not bool(getattr(request.configuration, "accepted_output_modes", [])):
                    response_task = response_task.without_artifacts()
                return SendMessageResult(
                    message_id=str(existing_task.metadata.get("message_id", "")),
                    trace_id="",
                    to_agent_id=resolved.id,
                    status=self._status_from_task(existing_task),
                    task=response_task,
                    message=None,
                    execution=None,
                    error=None,
                )
            task = self._bus.continue_task(
                task_id=task_id,
                task=self._task_text_from_protocol_message(resolved_message),
                payload=payload,
                correlation_id=resolved_message.context_id,
                ttl_seconds=ttl_seconds or self.ttl_seconds,
            )
            message_id = str(task.metadata.get("message_id", ""))
        else:
            message_id = self._idempotent_message_id(
                to_agent_id=resolved.id,
                message=resolved_message,
            )
            task_id = f"task_{message_id}"
            try:
                task = self._bus.get_task(task_id, history_length=history_length)
            except ValueError:
                try:
                    message_id = self._bus.publish(
                        from_agent=self.from_agent_id,
                        to_agent=resolved.id,
                        task=self._task_text_from_protocol_message(resolved_message),
                        payload=payload,
                        correlation_id=resolved_message.context_id,
                        ttl_seconds=ttl_seconds or self.ttl_seconds,
                        message_id=message_id,
                    )
                except ValueError:  # silent-ok: fail-soft, surface via metric/log elsewhere
                    task = self._bus.get_task(task_id, history_length=history_length)
                    if not bool(getattr(request.configuration, "accepted_output_modes", [])):
                        task = task.without_artifacts()
                    return SendMessageResult(
                        message_id=message_id,
                        trace_id="",
                        to_agent_id=resolved.id,
                        status=self._status_from_task(task),
                        task=task,
                        message=None,
                        execution=None,
                        error=None,
                    )
                else:
                    task = None
            else:
                if not bool(getattr(request.configuration, "accepted_output_modes", [])):
                    task = task.without_artifacts()
                return SendMessageResult(
                    message_id=message_id,
                    trace_id="",
                    to_agent_id=resolved.id,
                    status=self._status_from_task(task),
                    task=task,
                    message=None,
                    execution=None,
                    error=None,
                )

        if request.configuration and request.configuration.task_push_notification_config:
            push_config = request.configuration.task_push_notification_config
            self._bus.create_push_notification_config(
                task_id=task_id,
                url=push_config.url,
                token=push_config.token,
                authentication=(
                    push_config.authentication.model_dump(exclude_none=True)
                    if push_config.authentication is not None
                    else None
                ),
                metadata=dict(push_config.metadata),
            )

        if self.event_log is not None:
            try:
                event_inputs: dict[str, Any] = {
                    "from_agent": self.from_agent_id,
                    "to_agent": resolved.id,
                    "message_id": message_id,
                    "context_id": resolved_message.context_id,
                }
                event_metadata: dict[str, Any] = {}
                if envelope.on_behalf_of:
                    event_metadata["on_behalf_of"] = envelope.on_behalf_of
                audit = identity_audit_log_kwargs(
                    actor=self.from_agent_id,
                    trace_id=envelope.trace_id,
                    metadata=event_metadata,
                    claim=envelope.identity_claim,
                )
                self.event_log.log_event(
                    event_type="a2a_send_message",
                    inputs=event_inputs,
                    outputs={"status": "submitted"},
                    status="completed",
                    latency_ms=0,
                    **audit,
                )
            except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
                pass

        execute_local = False
        if request.configuration is not None:
            if request.configuration.blocking is not None:
                execute_local = bool(request.configuration.blocking)
            elif "return_immediately" in request.configuration.model_fields_set:
                execute_local = not bool(request.configuration.return_immediately)
        execution: ExecutionResult | None = None
        status = "submitted"
        if execute_local:
            execution = self.execute_message(message_id, manifest=resolved)
            if execution.status == "completed":
                status = "completed"
            elif execution.status == "unsupported":
                status = "submitted"
            else:
                status = "error"

        task = self._bus.get_task(task_id, history_length=history_length)
        if not bool(getattr(request.configuration, "accepted_output_modes", [])):
            task = task.without_artifacts() if not execute_local else task
        return SendMessageResult(
            message_id=message_id,
            trace_id=envelope.trace_id,
            to_agent_id=resolved.id,
            status=status,
            task=task,
            message=None if task is not None else request.message,
            execution=execution,
            error=(
                execution.error
                if execution is not None and execution.status != "completed"
                else None
            ),
        )

    def can_execute_locally(self, agent_id_or_slug: str) -> bool:
        manifest = self._registry.get_agent(agent_id_or_slug)
        if manifest is None or manifest.revoked:
            return False
        executor = self._get_local_executor()
        if executor is None:
            return False
        if isinstance(executor, LocalA2AAgentExecutor):
            return executor.supports_manifest(manifest)
        return True

    def execute_message(
        self,
        message_id: str,
        *,
        manifest: AgentManifest | None = None,
    ) -> ExecutionResult:
        claimed = self._bus.claim_message(message_id)
        if claimed.message is None:
            status = "unsupported" if claimed.reason == "not_pending" else "error"
            return ExecutionResult(
                message_id=message_id,
                task_id=f"task_{message_id}",
                context_id=f"ctx_{message_id}",
                to_agent_id=manifest.id if manifest is not None else "",
                intent="",
                status=status,
                error=f"Unable to claim message: {claimed.reason}",
            )

        message = claimed.message
        resolved_manifest = manifest or self._registry.get_agent(message.to_agent)
        intent = self._intent_for_message(message)
        if resolved_manifest is None or resolved_manifest.revoked:
            error = f"No active agent found for id={message.to_agent!r}"
            self._bus.nack(message_id=message.message_id, error=error)
            return ExecutionResult(
                message_id=message.message_id,
                task_id=message.task_id,
                context_id=message.context_id,
                to_agent_id=message.to_agent,
                intent=intent,
                status="error",
                error=error,
            )

        executor = self._get_local_executor()
        if executor is None:
            self._bus.nack(
                message_id=message.message_id, error="Local A2A executor is not configured."
            )
            return ExecutionResult(
                message_id=message.message_id,
                task_id=message.task_id,
                context_id=message.context_id,
                to_agent_id=resolved_manifest.id,
                intent=intent,
                status="error",
                error="Local A2A executor is not configured.",
            )

        if isinstance(executor, LocalA2AAgentExecutor) and not executor.supports_manifest(
            resolved_manifest
        ):
            self._bus.nack(
                message_id=message.message_id,
                error=f"Unsupported A2A entrypoint for local execution: {resolved_manifest.entrypoint}",  # noqa: E501
            )
            return ExecutionResult(
                message_id=message.message_id,
                task_id=message.task_id,
                context_id=message.context_id,
                to_agent_id=resolved_manifest.id,
                intent=intent,
                status="unsupported",
                error=f"Unsupported A2A entrypoint for local execution: {resolved_manifest.entrypoint}",  # noqa: E501
            )

        try:
            result = (
                executor(resolved_manifest, message)
                if callable(executor)
                else executor.execute(resolved_manifest, message)
            )
            normalized = result if isinstance(result, dict) else {"text": str(result)}
            self._bus.ack(message_id=message.message_id, result=normalized)
            return ExecutionResult(
                message_id=message.message_id,
                task_id=message.task_id,
                context_id=message.context_id,
                to_agent_id=resolved_manifest.id,
                intent=intent,
                status="completed",
                result=normalized,
            )
        except Exception as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
            self._bus.nack(message_id=message.message_id, error=str(exc))
            return ExecutionResult(
                message_id=message.message_id,
                task_id=message.task_id,
                context_id=message.context_id,
                to_agent_id=resolved_manifest.id,
                intent=intent,
                status="error",
                error=str(exc),
            )

    # ------------------------------------------------------------------
    # Sync the registry into the A2A card store
    # ------------------------------------------------------------------

    def sync_registry_to_cards(self) -> int:
        """Upsert an A2AAgentCard for every active agent in the registry.

        Returns count of cards synced.
        """
        for manifest in self._registry.list_agents(status=""):
            if manifest.revoked:
                self._card_registry.delete(manifest.id)

        agents = self._registry.list_agents(status="active")
        for manifest in agents:
            card = A2AAgentCard.local(
                agent_id=manifest.id,
                name=manifest.name,
                version=manifest.version,
                description=manifest.description,
                endpoint=f"internal://a2a/{manifest.slug}",
                capability_labels=manifest.capabilities.intents + manifest.capabilities.tags,
                agent_urn=manifest.agent_urn,
                metadata={
                    "identity": {
                        "localSlug": manifest.slug,
                    },
                },
            )
            self._card_registry.upsert(card)
        return len(agents)

    # ------------------------------------------------------------------
    # Tool descriptor (for AgentToolRegistry integration)
    # ------------------------------------------------------------------

    @staticmethod
    def tool_spec() -> dict[str, Any]:
        """Return a ToolSpec-compatible dict for LLM tool registration."""
        return {
            "name": "a2a.call_agent",
            "description": (
                "Dispatch a task to another registered SecondBrain agent via the A2A bus. "
                "Use this when you need to delegate work to a specialised agent."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "agent_id": {
                        "type": "string",
                        "description": "Target agent ID or slug. Use '*' to route by intent.",
                    },
                    "intent": {
                        "type": "string",
                        "description": "Intent label for the delegated task.",
                    },
                    "payload": {
                        "type": "object",
                        "description": "Task data to pass to the target agent.",
                    },
                },
                "required": ["agent_id", "intent"],
            },
        }

    @classmethod
    def from_settings(
        cls,
        settings: Any,
        *,
        from_agent_id: str = "system",
        event_log: Any | None = None,
        local_executor: LocalAgentExecutor | None = None,
    ) -> "AgentRuntime":
        return cls(
            db_path=settings.paths.db_path,
            from_agent_id=from_agent_id,
            state_dir=settings.paths.state_dir,
            event_log=event_log,
            local_executor=local_executor,
        )

    def _get_local_executor(self) -> LocalAgentExecutor | LocalA2AAgentExecutor | None:
        if self._local_executor is not None:
            return self._local_executor
        if self._default_local_executor is None:
            self._default_local_executor = LocalA2AAgentExecutor(
                db_path=self.db_path,
                event_log=self.event_log,
            )
        return self._default_local_executor

    @staticmethod
    def _intent_for_message(message: A2AMessage) -> str:
        envelope = message.payload.get("envelope")
        if isinstance(envelope, dict):
            intent = envelope.get("intent")
            if isinstance(intent, str) and intent.strip():
                return intent
        return message.task

    def _resolve_target_agent(self, to_agent_id: str, intent: str) -> AgentManifest | None:
        resolved: AgentManifest | None = None
        if to_agent_id != "*":
            resolved = self._registry.get_agent(to_agent_id)
            if resolved is not None and resolved.revoked:
                return None
        if resolved is None and intent:
            candidates = self._registry.resolve_by_intent(intent)
            if candidates:
                resolved = candidates[0]
        if resolved is not None and resolved.revoked:
            return None
        return resolved

    @staticmethod
    def _intent_from_protocol_message(message: A2AProtocolMessage) -> str:
        for part in message.parts:
            if part.text and part.text.strip():
                return part.text.strip()
        return "A2A message"

    def _resolved_request_message(
        self,
        message: A2AProtocolMessage,
    ) -> tuple[A2AProtocolMessage, str | None]:
        if not message.task_id:
            return message, None
        try:
            task = self._bus.get_task(message.task_id, history_length=0)
        except ValueError as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return message, str(exc)
        if task.context_id and message.context_id and task.context_id != message.context_id:
            return message, "Task continuation contextId does not match the existing task context."
        return (
            message.model_copy(
                update={
                    "context_id": message.context_id or task.context_id,
                    "task_id": task.id,
                }
            ),
            None,
        )

    def _idempotent_message_id(
        self,
        *,
        to_agent_id: str,
        message: A2AProtocolMessage,
    ) -> str:
        payload = {
            "from": self.from_agent_id,
            "to": to_agent_id,
            "contextId": message.context_id or "",
            "messageId": message.message_id,
        }
        digest = hashlib.sha256(
            json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode(
                "utf-8"
            )
        ).hexdigest()
        return f"a2a_idem_{digest[:32]}"

    @staticmethod
    def _task_has_message(task: A2ATask, message_id: str) -> bool:
        return any(message.message_id == message_id for message in (task.history or []))

    @staticmethod
    def _status_from_task(task: A2ATask) -> str:
        state = task.status.state
        if state == A2ATaskState.COMPLETED:
            return "completed"
        if state in {A2ATaskState.FAILED, A2ATaskState.CANCELED, A2ATaskState.REJECTED}:
            return "error"
        return "submitted"

    @classmethod
    def _task_text_from_protocol_message(cls, message: A2AProtocolMessage) -> str:
        return cls._intent_from_protocol_message(message)

    @staticmethod
    def _message_payload(request: A2ASendMessageRequest) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "a2a_message": request.message.model_dump(by_alias=True, exclude_none=True),
            "a2a_metadata": dict(request.metadata),
        }
        if request.configuration is not None:
            payload["a2a_configuration"] = request.configuration.model_dump(
                by_alias=True,
                exclude_none=True,
            )
        data_parts = [part.data for part in request.message.parts if part.data is not None]
        if len(data_parts) == 1 and isinstance(data_parts[0], dict):
            payload.update(data_parts[0])
        elif data_parts:
            payload["a2a_data_parts"] = data_parts
        text_parts = [part.text for part in request.message.parts if part.text]
        if text_parts:
            payload["a2a_text_parts"] = text_parts
        return payload

    @staticmethod
    def _identity_metadata_value(
        request: A2ASendMessageRequest,
        *names: str,
    ) -> Any:
        for metadata in (request.metadata, request.message.metadata):
            for name in names:
                value = metadata.get(name)
                if value not in (None, "", [], {}):
                    return value
        return None

    @staticmethod
    def _normalized_identity_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
        normalized = dict(metadata)

        chain = normalized.get("on_behalf_of") or normalized.get("principal_chain")
        if chain:
            from brain.agent_identity import principal_chain_from_dicts, principal_chain_to_dicts

            normalized["on_behalf_of"] = principal_chain_to_dicts(principal_chain_from_dicts(chain))
        normalized.pop("principal_chain", None)

        claim = normalized.get("identity_claim") or normalized.get("agent_identity_claim")
        if claim:
            from brain.agent_identity import claim_to_dict

            normalized["identity_claim"] = claim_to_dict(claim)
        normalized.pop("agent_identity_claim", None)

        return normalized

    def _delegated_identity_metadata(
        self,
        manifest: AgentManifest,
        message: A2AProtocolMessage,
        *,
        request_metadata: dict[str, Any],
        message_metadata: dict[str, Any],
    ) -> tuple[dict[str, Any], str]:
        parent_payload = request_metadata.get("identity_claim") or message_metadata.get(
            "identity_claim"
        )
        if not parent_payload:
            return {}, ""
        if self.state_dir is None:
            return {}, "Cannot verify parent identity claim without a configured state directory."

        from brain.agent_identity import (
            LocalIdentityKeyStore,
            Scope,
            agent_subject_for_manifest,
            claim_to_dict,
            has_required_scopes,
            normalize_identity_claim,
        )

        try:
            parent_claim = normalize_identity_claim(parent_payload)
        except Exception as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return {}, f"Malformed parent identity claim: {exc}"

        issuer = LocalIdentityKeyStore(self.state_dir).identity_issuer()
        verification = issuer.verify(parent_claim)
        if not verification.ok:
            return {}, f"Invalid parent identity claim: {verification.error}"
        if not has_required_scopes(parent_claim.scopes, [Scope.AGENT_SPAWN]):
            return {}, "Parent identity claim is missing required delegation scope: agent:spawn."

        if manifest.identity_scopes:
            requested_scopes = tuple(manifest.identity_scopes)
            ceiling_scopes = tuple(manifest.identity_scopes)
        else:
            requested_scopes = tuple(
                scope for scope in parent_claim.scopes if scope != Scope.AGENT_SPAWN.value
            )
            ceiling_scopes = ()
        try:
            child_claim = issuer.mint_child(
                parent_claim,
                subject=agent_subject_for_manifest(manifest),
                run_id=f"a2a:{message.message_id}",
                requested_scopes=requested_scopes,
                ceiling_scopes=ceiling_scopes or None,
                ttl_s=min(self.ttl_seconds, 300),
            )
        except Exception as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return {}, f"Unable to mint delegated identity claim: {exc}"

        return {
            "on_behalf_of": [
                principal.model_dump(mode="json") for principal in child_claim.principal_chain
            ],
            "identity_claim": claim_to_dict(child_claim),
        }, ""

    @staticmethod
    def _accepted_output_modes_supported(
        manifest: AgentManifest,
        accepted_output_modes: list[str],
    ) -> bool:
        if not accepted_output_modes:
            return True
        supported = {"text/plain", "application/json"}
        return any(mode in supported for mode in accepted_output_modes)
