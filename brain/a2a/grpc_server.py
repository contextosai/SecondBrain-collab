"""Optional gRPC transport for the local A2A gateway."""

from __future__ import annotations

import queue
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any, Iterator

import grpc
from google.protobuf import json_format
from google.protobuf.struct_pb2 import Struct

from .agent_card import AgentCardRegistry
from .bus import A2ABus
from .card_signing import A2AAgentCardSigner
from .live_events import get_a2a_live_event_broker
from .models import (
    A2AGetTaskRequest,
    A2AListTasksRequest,
    A2ASendMessageRequest,
    A2ATaskState,
)

if TYPE_CHECKING:
    from brain.agent_builder.runtime import AgentRuntime, SendMessageResult


_SERVICE_NAME = "secondbrain.a2a.A2AGateway"
_TERMINAL_STATE_VALUES = {
    A2ATaskState.COMPLETED.value,
    A2ATaskState.FAILED.value,
    A2ATaskState.CANCELED.value,
    A2ATaskState.REJECTED.value,
}
_JOURNAL_TAIL_INTERVAL_SECONDS = 0.25
_AUTH_CHALLENGE = 'Bearer realm="SecondBrain"'


def _dict_to_struct(payload: dict[str, Any]) -> Struct:
    message = Struct()
    json_format.ParseDict(payload, message)
    return message


def _struct_to_dict(message: Struct) -> dict[str, Any]:
    return json_format.MessageToDict(message, preserving_proto_field_name=False)


@dataclass
class A2AGrpcGateway:
    settings: Any
    event_log: Any | None = None
    auth_token: str | None = None
    require_identity_claim: bool = False

    def _require_auth(self, context: grpc.ServicerContext) -> None:
        if not self.auth_token:
            return
        metadata = {key.lower(): value for key, value in context.invocation_metadata()}
        token = ""
        authorization = metadata.get("authorization", "")
        if authorization.lower().startswith("bearer "):
            token = authorization[7:].strip()
        if not token:
            token = str(metadata.get("x-sb-token", "")).strip()
        if token != self.auth_token:
            context.set_trailing_metadata(
                (
                    ("www-authenticate", _AUTH_CHALLENGE),
                    ("x-sb-token-hint", "Provide x-sb-token metadata with the local daemon token."),
                )
            )
            context.abort(
                grpc.StatusCode.UNAUTHENTICATED,
                "Unauthorized. Provide authorization: Bearer <token> or x-sb-token metadata.",
            )

    def _runtime(self) -> AgentRuntime:
        from brain.agent_builder.runtime import AgentRuntime

        return AgentRuntime.from_settings(
            self.settings,
            from_agent_id="serve:a2a:grpc",
            event_log=self.event_log,
        )

    def _bus(self) -> A2ABus:
        return A2ABus(db_path=self.settings.paths.db_path, event_log=self.event_log)

    def _card_registry(self) -> AgentCardRegistry:
        return AgentCardRegistry(db_path=self.settings.paths.db_path)

    def _card_signer(self) -> A2AAgentCardSigner:
        return A2AAgentCardSigner(state_dir=self.settings.paths.state_dir)

    def _sync_cards(self) -> None:
        self._runtime().sync_registry_to_cards()

    def _verification_payload(self, card: dict[str, Any]) -> dict[str, Any]:
        result = self._card_signer().verify_card(card)
        return {"ok": result.ok, "keyId": result.key_id, "error": result.error}

    @staticmethod
    def _send_message_payload(result: SendMessageResult) -> dict[str, Any]:
        return {
            "messageId": result.message_id,
            "traceId": result.trace_id,
            "toAgentId": result.to_agent_id,
            "status": result.status,
            "task": (
                result.task.model_dump(by_alias=True, exclude_none=True, mode="json")
                if result.task is not None
                else None
            ),
            "message": (
                result.message.model_dump(by_alias=True, exclude_none=True, mode="json")
                if result.message is not None
                else None
            ),
            "execution": asdict(result.execution) if result.execution is not None else None,
            "error": result.error,
        }

    @staticmethod
    def _normalize_task_state(value: str | None) -> A2ATaskState | None:
        if value is None:
            return None
        normalized = value.strip().upper()
        if not normalized.startswith("TASK_STATE_"):
            normalized = f"TASK_STATE_{normalized}"
        return A2ATaskState(normalized)

    def _task_stream_payloads(self, task_id: str) -> list[dict[str, Any]]:
        return [
            event.model_dump(by_alias=True, exclude_none=True, mode="json")
            for event in self._bus().build_task_stream(task_id)
        ]

    def _task_replay_events(
        self,
        task_id: str,
        *,
        after_sequence: int | None = None,
    ) -> list[tuple[int, dict[str, Any]]]:
        events = self._bus().list_task_events(task_id, after_sequence=after_sequence)
        if events:
            return [(event.sequence, event.payload) for event in events]
        if after_sequence is not None and after_sequence > 0:
            return []
        return [(0, payload) for payload in self._task_stream_payloads(task_id)]

    @staticmethod
    def _payload_terminal(payload: dict[str, Any]) -> bool:
        if "task" in payload:
            return str(payload["task"]["status"]["state"]) in _TERMINAL_STATE_VALUES
        if "statusUpdate" in payload:
            return str(payload["statusUpdate"]["status"]["state"]) in _TERMINAL_STATE_VALUES
        return False

    def _verify_identity_context(
        self,
        request: A2ASendMessageRequest,
        context: grpc.ServicerContext,
    ) -> None:
        claim_payload = self._identity_metadata_value(
            request,
            "identity_claim",
            "agent_identity_claim",
        )
        chain_payload = self._identity_metadata_value(
            request,
            "on_behalf_of",
            "principal_chain",
        )
        if self.require_identity_claim and not claim_payload:
            context.abort(
                grpc.StatusCode.UNAUTHENTICATED,
                "A2A identity claim is required for this gateway.",
            )

        claim_chain = ()
        if claim_payload:
            from brain.agent_identity import (
                LocalIdentityKeyStore,
                Scope,
                has_required_scopes,
                normalize_identity_claim,
            )

            try:
                claim = normalize_identity_claim(claim_payload)
            except Exception as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
                context.abort(
                    grpc.StatusCode.INVALID_ARGUMENT,
                    f"Malformed agent identity claim: {exc}",
                )
            issuer = LocalIdentityKeyStore(self.settings.paths.state_dir).identity_issuer()
            verification = issuer.verify(claim)
            if not verification.ok:
                context.abort(
                    grpc.StatusCode.UNAUTHENTICATED,
                    f"Invalid agent identity claim: {verification.error}",
                )
            if not has_required_scopes(claim.scopes, [Scope.A2A_SEND]):
                context.abort(
                    grpc.StatusCode.PERMISSION_DENIED,
                    "A2A identity claim is missing required scope: a2a:send.",
                )
            claim_chain = claim.principal_chain

        if chain_payload:
            from brain.agent_identity import principal_chain_from_dicts

            try:
                envelope_chain = principal_chain_from_dicts(chain_payload)
            except Exception as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
                context.abort(
                    grpc.StatusCode.INVALID_ARGUMENT,
                    f"Malformed on_behalf_of principal chain: {exc}",
                )
            if claim_payload and tuple(envelope_chain) != tuple(claim_chain):
                context.abort(
                    grpc.StatusCode.PERMISSION_DENIED,
                    "A2A on_behalf_of chain does not match the signed identity claim.",
                )
            self._verify_tenant_boundary(request.tenant, envelope_chain, context)
            return

        self._verify_tenant_boundary(request.tenant, claim_chain, context)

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
    def _verify_tenant_boundary(
        tenant: str | None,
        chain: Any,
        context: grpc.ServicerContext,
    ) -> None:
        tenant_ids = {
            str(getattr(principal, "tenant_id", "")).strip()
            for principal in chain
            if str(getattr(principal, "tenant_id", "")).strip()
        }
        if len(tenant_ids) > 1:
            context.abort(
                grpc.StatusCode.PERMISSION_DENIED,
                "A2A identity principal chain crosses multiple tenants.",
            )
        requested_tenant = str(tenant or "").strip()
        if requested_tenant and tenant_ids and requested_tenant not in tenant_ids:
            context.abort(
                grpc.StatusCode.PERMISSION_DENIED,
                "A2A tenant does not match the identity principal chain.",
            )

    def get_agent_card(self, request: Struct, context: grpc.ServicerContext) -> Struct:
        self._require_auth(context)
        payload = _struct_to_dict(request)
        agent_id = str(payload.get("agentId", "")).strip()
        extended = bool(payload.get("extended", False))
        if not agent_id:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Missing agentId.")
        self._sync_cards()
        card = self._card_registry().get(agent_id)
        if card is None:
            context.abort(grpc.StatusCode.NOT_FOUND, "Agent card not found.")
        serialized = (
            card.model_dump(by_alias=True, exclude_none=True, mode="json")
            if extended
            else card.protocol_card()
        )
        signed = self._card_signer().sign_card(serialized)
        return _dict_to_struct({"card": signed, "verification": self._verification_payload(signed)})

    def send_message(self, request: Struct, context: grpc.ServicerContext) -> Struct:
        self._require_auth(context)
        payload = _struct_to_dict(request)
        agent_id = str(payload.get("agentId", "")).strip()
        request_payload = payload.get("request")
        if not agent_id or not isinstance(request_payload, dict):
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Missing agentId or request.")
        a2a_request = A2ASendMessageRequest.model_validate(request_payload)
        self._verify_identity_context(a2a_request, context)
        result = self._runtime().send_message(
            agent_id,
            a2a_request,
        )
        if result.status == "error":
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, result.error or "A2A send failed.")
        return _dict_to_struct(self._send_message_payload(result))

    def send_streaming_message(
        self,
        request: Struct,
        context: grpc.ServicerContext,
    ) -> Iterator[Struct]:
        self._require_auth(context)
        payload = _struct_to_dict(request)
        agent_id = str(payload.get("agentId", "")).strip()
        request_payload = payload.get("request")
        timeout_seconds = float(payload.get("timeoutSeconds", 5.0) or 5.0)
        after_sequence = payload.get("afterSequence")
        if not agent_id or not isinstance(request_payload, dict):
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Missing agentId or request.")
        a2a_request = A2ASendMessageRequest.model_validate(request_payload)
        self._verify_identity_context(a2a_request, context)
        result = self._runtime().send_message(
            agent_id,
            a2a_request,
        )
        if result.status == "error" or result.task is None:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, result.error or "A2A send failed.")

        yield _dict_to_struct(
            {"type": "send_result", "sendResult": self._send_message_payload(result)}
        )

        broker = get_a2a_live_event_broker()
        subscription = broker.subscribe_sync(result.task.id)
        try:
            last_sequence = int(after_sequence) if after_sequence is not None else 0
            replay_events = self._task_replay_events(result.task.id, after_sequence=after_sequence)
            for sequence, item in replay_events:
                yield _dict_to_struct(item)
                last_sequence = max(last_sequence, sequence)
            if any(self._payload_terminal(item) for _, item in replay_events):
                return

            deadline = time.monotonic() + timeout_seconds
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    batch = subscription.queue.get(
                        timeout=min(remaining, _JOURNAL_TAIL_INTERVAL_SECONDS)
                    )
                except queue.Empty:  # silent-ok: fail-soft, surface via metric/log elsewhere
                    batch = []
                terminal_seen = False
                for event in batch:
                    if event.sequence <= last_sequence:
                        continue
                    yield _dict_to_struct(event.payload)
                    last_sequence = event.sequence
                    terminal_seen = terminal_seen or self._payload_terminal(event.payload)
                if not terminal_seen:
                    replay_events = self._task_replay_events(
                        result.task.id,
                        after_sequence=last_sequence,
                    )
                    for sequence, item in replay_events:
                        if sequence <= last_sequence:
                            continue
                        yield _dict_to_struct(item)
                        last_sequence = sequence
                        terminal_seen = terminal_seen or self._payload_terminal(item)
                if terminal_seen:
                    break
        finally:
            broker.unsubscribe_sync(subscription)

    def get_task(self, request: Struct, context: grpc.ServicerContext) -> Struct:
        self._require_auth(context)
        payload = _struct_to_dict(request)
        task_id = str(payload.get("taskId") or payload.get("id") or "").strip()
        if not task_id:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Missing taskId.")
        try:
            task = self._bus().get_task(
                A2AGetTaskRequest(id=task_id, historyLength=payload.get("historyLength"))
            )
        except ValueError as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
            context.abort(grpc.StatusCode.NOT_FOUND, str(exc))
        return _dict_to_struct(
            {"task": task.model_dump(by_alias=True, exclude_none=True, mode="json")}
        )

    def list_tasks(self, request: Struct, context: grpc.ServicerContext) -> Struct:
        self._require_auth(context)
        payload = _struct_to_dict(request)
        try:
            response = self._bus().list_tasks(
                A2AListTasksRequest(
                    contextId=payload.get("contextId"),
                    status=self._normalize_task_state(payload.get("status")),
                    pageSize=int(payload.get("pageSize", 50)),
                    pageToken=str(payload.get("pageToken", "")),
                    historyLength=payload.get("historyLength"),
                    statusTimestampAfter=payload.get("statusTimestampAfter"),
                    includeArtifacts=bool(payload.get("includeArtifacts", False)),
                )
            )
        except (
            TypeError,
            ValueError,
        ) as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))
        return _dict_to_struct(response.model_dump(by_alias=True, exclude_none=True, mode="json"))

    def cancel_task(self, request: Struct, context: grpc.ServicerContext) -> Struct:
        self._require_auth(context)
        payload = _struct_to_dict(request)
        task_id = str(payload.get("taskId") or payload.get("id") or "").strip()
        if not task_id:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Missing taskId.")
        try:
            task = self._bus().cancel_task(task_id, metadata=payload.get("metadata"))
        except ValueError as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))
        return _dict_to_struct(
            {"task": task.model_dump(by_alias=True, exclude_none=True, mode="json")}
        )

    def subscribe_to_task(
        self,
        request: Struct,
        context: grpc.ServicerContext,
    ) -> Iterator[Struct]:
        self._require_auth(context)
        payload = _struct_to_dict(request)
        task_id = str(payload.get("taskId") or payload.get("id") or "").strip()
        timeout_seconds = float(payload.get("timeoutSeconds", 5.0) or 5.0)
        after_sequence = payload.get("afterSequence")
        if not task_id:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Missing taskId.")
        try:
            self._bus().get_task(task_id)
        except ValueError as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
            context.abort(grpc.StatusCode.NOT_FOUND, str(exc))

        broker = get_a2a_live_event_broker()
        subscription = broker.subscribe_sync(task_id)
        try:
            last_sequence = int(after_sequence) if after_sequence is not None else 0
            replay_events = self._task_replay_events(task_id, after_sequence=after_sequence)
            for sequence, item in replay_events:
                yield _dict_to_struct(item)
                last_sequence = max(last_sequence, sequence)
            if any(self._payload_terminal(item) for _, item in replay_events):
                return

            deadline = time.monotonic() + timeout_seconds
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    batch = subscription.queue.get(
                        timeout=min(remaining, _JOURNAL_TAIL_INTERVAL_SECONDS)
                    )
                except queue.Empty:  # silent-ok: fail-soft, surface via metric/log elsewhere
                    batch = []
                terminal_seen = False
                for event in batch:
                    if event.sequence <= last_sequence:
                        continue
                    yield _dict_to_struct(event.payload)
                    last_sequence = event.sequence
                    terminal_seen = terminal_seen or self._payload_terminal(event.payload)
                if not terminal_seen:
                    replay_events = self._task_replay_events(
                        task_id,
                        after_sequence=last_sequence,
                    )
                    for sequence, item in replay_events:
                        if sequence <= last_sequence:
                            continue
                        yield _dict_to_struct(item)
                        last_sequence = sequence
                        terminal_seen = terminal_seen or self._payload_terminal(item)
                if terminal_seen:
                    break
        finally:
            broker.unsubscribe_sync(subscription)


def create_a2a_grpc_server(
    *,
    settings: Any,
    event_log: Any | None = None,
    auth_token: str | None = None,
    require_identity_claim: bool = False,
    max_workers: int = 16,
) -> grpc.Server:
    gateway = A2AGrpcGateway(
        settings=settings,
        event_log=event_log,
        auth_token=auth_token,
        require_identity_claim=require_identity_claim,
    )
    server = grpc.server(ThreadPoolExecutor(max_workers=max_workers))
    handlers = {
        "GetAgentCard": grpc.unary_unary_rpc_method_handler(
            gateway.get_agent_card,
            request_deserializer=Struct.FromString,
            response_serializer=Struct.SerializeToString,
        ),
        "SendMessage": grpc.unary_unary_rpc_method_handler(
            gateway.send_message,
            request_deserializer=Struct.FromString,
            response_serializer=Struct.SerializeToString,
        ),
        "SendStreamingMessage": grpc.unary_stream_rpc_method_handler(
            gateway.send_streaming_message,
            request_deserializer=Struct.FromString,
            response_serializer=Struct.SerializeToString,
        ),
        "GetTask": grpc.unary_unary_rpc_method_handler(
            gateway.get_task,
            request_deserializer=Struct.FromString,
            response_serializer=Struct.SerializeToString,
        ),
        "ListTasks": grpc.unary_unary_rpc_method_handler(
            gateway.list_tasks,
            request_deserializer=Struct.FromString,
            response_serializer=Struct.SerializeToString,
        ),
        "CancelTask": grpc.unary_unary_rpc_method_handler(
            gateway.cancel_task,
            request_deserializer=Struct.FromString,
            response_serializer=Struct.SerializeToString,
        ),
        "SubscribeToTask": grpc.unary_stream_rpc_method_handler(
            gateway.subscribe_to_task,
            request_deserializer=Struct.FromString,
            response_serializer=Struct.SerializeToString,
        ),
    }
    generic_handler = grpc.method_handlers_generic_handler(_SERVICE_NAME, handlers)
    server.add_generic_rpc_handlers((generic_handler,))
    return server
