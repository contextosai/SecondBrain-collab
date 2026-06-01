"""gRPC transport tests for the local A2A gateway."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

# grpcio + protobuf back the optional gRPC A2A transport and ship only
# transitively (no base/extra pin). Skip the whole module when they are absent
# so the default non-integration tier collects cleanly on a slim install.
grpc = pytest.importorskip("grpc")

from google.protobuf import json_format  # noqa: E402
from google.protobuf.struct_pb2 import Struct  # noqa: E402

from brain.a2a import A2ABus, A2AListTasksRequest, create_a2a_grpc_server  # noqa: E402
from brain.a2a.grpc_server import A2AGrpcGateway  # noqa: E402
from brain.a2a.live_events import A2ALiveEventBroker  # noqa: E402
from brain.a2a.models import A2APart, A2AProtocolMessage, A2ASendMessageRequest  # noqa: E402
from brain.agent_identity import LocalIdentityKeyStore, Scope, user_principal  # noqa: E402
from brain.agent_builder.models import AgentManifest, CapabilitiesSpec  # noqa: E402
from brain.agent_builder.registry import AgentRegistry  # noqa: E402
from brain.serve import create_serve_app  # noqa: E402

pytestmark = [pytest.mark.integration]


def _struct(payload: dict) -> Struct:
    message = Struct()
    json_format.ParseDict(payload, message)
    return message


def _payload(message: Struct) -> dict:
    return json_format.MessageToDict(message, preserving_proto_field_name=False)


def _add_insecure_port_or_skip(server) -> int:  # noqa: ANN001
    try:
        return server.add_insecure_port("127.0.0.1:0")
    except RuntimeError as exc:
        pytest.skip(f"gRPC port binding unavailable in this environment: {exc}")


class _AbortError(Exception):
    def __init__(self, code: grpc.StatusCode, details: str) -> None:
        super().__init__(details)
        self.code = code
        self.details = details


class _AbortContext:
    def abort(self, code: grpc.StatusCode, details: str) -> None:
        raise _AbortError(code, details)


def _identity_request(
    *,
    tenant: str = "tenant-a",
    metadata: dict | None = None,
) -> A2ASendMessageRequest:
    return A2ASendMessageRequest(
        tenant=tenant,
        message=A2AProtocolMessage(
            messageId="msg_identity_verify",
            role="ROLE_USER",
            parts=[A2APart(text="Verify identity", mediaType="text/plain")],
        ),
        metadata=metadata or {},
    )


def test_a2a_grpc_identity_context_verifier_without_network(tmp_path) -> None:
    gateway = A2AGrpcGateway(
        settings=SimpleNamespace(paths=SimpleNamespace(state_dir=tmp_path)),
    )
    strict_gateway = A2AGrpcGateway(
        settings=SimpleNamespace(paths=SimpleNamespace(state_dir=tmp_path)),
        require_identity_claim=True,
    )
    issuer = LocalIdentityKeyStore(tmp_path).identity_issuer()
    principal = user_principal("user-123", tenant_id="tenant-a")
    claim = issuer.mint(
        subject="agent:secondbrain/grpc-identity-parent@0.1.0",
        run_id="run_grpc_identity",
        principal_chain=[principal],
        scopes=[Scope.A2A_SEND, Scope.AGENT_SPAWN, Scope.TOOLS_READ],
    )
    claim_payload = claim.model_dump(mode="json", by_alias=True)
    chain_payload = [principal.model_dump(mode="json")]
    missing_scope_claim = issuer.mint(
        subject="agent:secondbrain/grpc-identity-parent@0.1.0",
        run_id="run_grpc_identity_missing_scope",
        principal_chain=[principal],
        scopes=[Scope.AGENT_SPAWN, Scope.TOOLS_READ],
    )

    with pytest.raises(_AbortError) as missing_required_claim:
        strict_gateway._verify_identity_context(
            _identity_request(metadata={}),
            _AbortContext(),
        )
    assert missing_required_claim.value.code == grpc.StatusCode.UNAUTHENTICATED

    with pytest.raises(_AbortError) as missing_scope:
        gateway._verify_identity_context(
            _identity_request(
                metadata={
                    "on_behalf_of": chain_payload,
                    "identity_claim": missing_scope_claim.model_dump(mode="json", by_alias=True),
                },
            ),
            _AbortContext(),
        )
    assert missing_scope.value.code == grpc.StatusCode.PERMISSION_DENIED

    gateway._verify_identity_context(
        _identity_request(
            metadata={
                "on_behalf_of": chain_payload,
                "identity_claim": claim_payload,
            },
        ),
        _AbortContext(),
    )

    tampered_claim = dict(claim_payload)
    tampered_claim["model"] = "tampered"
    with pytest.raises(_AbortError) as invalid_claim:
        gateway._verify_identity_context(
            _identity_request(
                metadata={
                    "on_behalf_of": chain_payload,
                    "identity_claim": tampered_claim,
                },
            ),
            _AbortContext(),
        )
    assert invalid_claim.value.code == grpc.StatusCode.UNAUTHENTICATED

    with pytest.raises(_AbortError) as tenant_mismatch:
        gateway._verify_identity_context(
            _identity_request(
                tenant="tenant-b",
                metadata={
                    "on_behalf_of": chain_payload,
                    "identity_claim": claim_payload,
                },
            ),
            _AbortContext(),
        )
    assert tenant_mismatch.value.code == grpc.StatusCode.PERMISSION_DENIED


def test_a2a_grpc_unary_endpoints_cover_card_and_send_message(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    registry = AgentRegistry.from_settings(app.state.settings)
    manifest = AgentManifest(
        name="gRPC Agent",
        description="Agent for gRPC transport tests",
        capabilities=CapabilitiesSpec(intents=["Summarize gRPC notes"]),
    )
    registry.register_agent(manifest)

    server = create_a2a_grpc_server(
        settings=app.state.settings,
        event_log=app.state.services.event_log,
        auth_token="test-token",
    )
    port = _add_insecure_port_or_skip(server)
    server.start()
    try:
        channel = grpc.insecure_channel(f"127.0.0.1:{port}")
        metadata = (("authorization", "Bearer test-token"),)

        get_card = channel.unary_unary(
            "/secondbrain.a2a.A2AGateway/GetAgentCard",
            request_serializer=Struct.SerializeToString,
            response_deserializer=Struct.FromString,
        )
        send_message = channel.unary_unary(
            "/secondbrain.a2a.A2AGateway/SendMessage",
            request_serializer=Struct.SerializeToString,
            response_deserializer=Struct.FromString,
        )

        card_payload = _payload(get_card(_struct({"agentId": manifest.id}), metadata=metadata))
        assert card_payload["card"]["name"] == "gRPC Agent"
        assert card_payload["verification"]["ok"] is True

        send_payload = _payload(
            send_message(
                _struct(
                    {
                        "agentId": manifest.id,
                        "request": {
                            "message": {
                                "messageId": "msg_grpc_1",
                                "contextId": "ctx_grpc_1",
                                "role": "ROLE_USER",
                                "parts": [
                                    {
                                        "text": "Summarize gRPC notes",
                                        "mediaType": "text/plain",
                                    }
                                ],
                            },
                            "configuration": {"historyLength": 10},
                        },
                    }
                ),
                metadata=metadata,
            )
        )
        assert send_payload["task"]["contextId"] == "ctx_grpc_1"
        assert send_payload["task"]["history"][0]["messageId"] == "msg_grpc_1"
    finally:
        server.stop(grace=1).wait()


def test_a2a_grpc_verifies_present_identity_claim_and_tenant(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    registry = AgentRegistry.from_settings(app.state.settings)
    manifest = AgentManifest(
        name="gRPC Identity Agent",
        description="Agent for gRPC identity tests",
        capabilities=CapabilitiesSpec(intents=["Verify identity"]),
    )
    registry.register_agent(manifest)

    issuer = LocalIdentityKeyStore(app.state.settings.paths.state_dir).identity_issuer()
    principal = user_principal("user-123", tenant_id="tenant-a")
    claim = issuer.mint(
        subject="agent:secondbrain/grpc-identity-parent@0.1.0",
        run_id="run_grpc_identity",
        principal_chain=[principal],
        scopes=[Scope.A2A_SEND, Scope.AGENT_SPAWN, Scope.TOOLS_READ],
    )
    claim_payload = claim.model_dump(mode="json", by_alias=True)
    chain_payload = [principal.model_dump(mode="json")]

    server = create_a2a_grpc_server(
        settings=app.state.settings,
        event_log=app.state.services.event_log,
        auth_token="test-token",
    )
    port = _add_insecure_port_or_skip(server)
    server.start()
    try:
        channel = grpc.insecure_channel(f"127.0.0.1:{port}")
        metadata = (("authorization", "Bearer test-token"),)
        send_message = channel.unary_unary(
            "/secondbrain.a2a.A2AGateway/SendMessage",
            request_serializer=Struct.SerializeToString,
            response_deserializer=Struct.FromString,
        )

        valid_payload = _payload(
            send_message(
                _struct(
                    {
                        "agentId": manifest.id,
                        "request": {
                            "tenant": "tenant-a",
                            "message": {
                                "messageId": "msg_grpc_identity_valid",
                                "contextId": "ctx_grpc_identity",
                                "role": "ROLE_USER",
                                "parts": [{"text": "Verify identity", "mediaType": "text/plain"}],
                            },
                            "metadata": {
                                "on_behalf_of": chain_payload,
                                "identity_claim": claim_payload,
                            },
                        },
                    }
                ),
                metadata=metadata,
            )
        )
        assert valid_payload["status"] == "submitted"

        tampered_claim = dict(claim_payload)
        tampered_claim["model"] = "tampered"
        with pytest.raises(grpc.RpcError) as invalid_claim:
            send_message(
                _struct(
                    {
                        "agentId": manifest.id,
                        "request": {
                            "message": {
                                "messageId": "msg_grpc_identity_invalid",
                                "role": "ROLE_USER",
                                "parts": [{"text": "Verify identity", "mediaType": "text/plain"}],
                            },
                            "metadata": {
                                "on_behalf_of": chain_payload,
                                "identity_claim": tampered_claim,
                            },
                        },
                    }
                ),
                metadata=metadata,
            )
        assert invalid_claim.value.code() == grpc.StatusCode.UNAUTHENTICATED

        with pytest.raises(grpc.RpcError) as tenant_mismatch:
            send_message(
                _struct(
                    {
                        "agentId": manifest.id,
                        "request": {
                            "tenant": "tenant-b",
                            "message": {
                                "messageId": "msg_grpc_identity_tenant",
                                "role": "ROLE_USER",
                                "parts": [{"text": "Verify identity", "mediaType": "text/plain"}],
                            },
                            "metadata": {
                                "on_behalf_of": chain_payload,
                                "identity_claim": claim_payload,
                            },
                        },
                    }
                ),
                metadata=metadata,
            )
        assert tenant_mismatch.value.code() == grpc.StatusCode.PERMISSION_DENIED
    finally:
        server.stop(grace=1).wait()


def test_a2a_grpc_requires_auth_with_clear_challenge_metadata(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    registry = AgentRegistry.from_settings(app.state.settings)
    manifest = AgentManifest(
        name="gRPC Auth Agent",
        description="Agent for gRPC auth tests",
        capabilities=CapabilitiesSpec(intents=["Auth challenge"]),
    )
    registry.register_agent(manifest)

    server = create_a2a_grpc_server(
        settings=app.state.settings,
        event_log=app.state.services.event_log,
        auth_token="test-token",
    )
    port = _add_insecure_port_or_skip(server)
    server.start()
    try:
        channel = grpc.insecure_channel(f"127.0.0.1:{port}")
        get_card = channel.unary_unary(
            "/secondbrain.a2a.A2AGateway/GetAgentCard",
            request_serializer=Struct.SerializeToString,
            response_deserializer=Struct.FromString,
        )
        try:
            get_card(_struct({"agentId": manifest.id}))
        except grpc.RpcError as exc:
            assert exc.code() == grpc.StatusCode.UNAUTHENTICATED
            assert "authorization: Bearer" in exc.details()
            trailing = {key: value for key, value in (exc.trailing_metadata() or [])}
            assert trailing["www-authenticate"] == 'Bearer realm="SecondBrain"'
            assert "x-sb-token" in trailing["x-sb-token-hint"]
        else:
            raise AssertionError("expected unauthenticated gRPC call to fail")
    finally:
        server.stop(grace=1).wait()


def test_a2a_grpc_subscribe_to_task_receives_live_completion_event(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    registry = AgentRegistry.from_settings(app.state.settings)
    manifest = AgentManifest(
        name="gRPC Stream Agent",
        description="Agent for gRPC streaming tests",
        capabilities=CapabilitiesSpec(intents=["Stream task"]),
    )
    registry.register_agent(manifest)

    server = create_a2a_grpc_server(
        settings=app.state.settings,
        event_log=app.state.services.event_log,
        auth_token="test-token",
    )
    port = _add_insecure_port_or_skip(server)
    server.start()
    try:
        channel = grpc.insecure_channel(f"127.0.0.1:{port}")
        metadata = (("authorization", "Bearer test-token"),)
        send_message = channel.unary_unary(
            "/secondbrain.a2a.A2AGateway/SendMessage",
            request_serializer=Struct.SerializeToString,
            response_deserializer=Struct.FromString,
        )
        subscribe = channel.unary_stream(
            "/secondbrain.a2a.A2AGateway/SubscribeToTask",
            request_serializer=Struct.SerializeToString,
            response_deserializer=Struct.FromString,
        )

        send_payload = _payload(
            send_message(
                _struct(
                    {
                        "agentId": manifest.id,
                        "request": {
                            "message": {
                                "messageId": "msg_grpc_stream_1",
                                "contextId": "ctx_grpc_stream_1",
                                "role": "ROLE_USER",
                                "parts": [{"text": "Stream task", "mediaType": "text/plain"}],
                            }
                        },
                    }
                ),
                metadata=metadata,
            )
        )
        task_id = str(send_payload["task"]["id"])
        message_id = str(send_payload["messageId"])

        def _ack_later() -> None:
            time.sleep(0.1)
            app.state.services.event_log  # keep services referenced
            from brain.a2a import A2ABus

            A2ABus(
                db_path=app.state.settings.paths.db_path, event_log=app.state.services.event_log
            ).ack(
                message_id=message_id,
                result={"status": "done"},
            )

        worker = threading.Thread(target=_ack_later, daemon=True)
        worker.start()

        events = [
            _payload(item)
            for item in subscribe(
                _struct({"taskId": task_id, "timeoutSeconds": 2.0}),
                metadata=metadata,
            )
        ]
        assert any(
            event.get("task", {}).get("status", {}).get("state") == "TASK_STATE_SUBMITTED"
            for event in events
        )
        assert any(
            event.get("task", {}).get("status", {}).get("state") == "TASK_STATE_COMPLETED"
            or event.get("statusUpdate", {}).get("status", {}).get("state")
            == "TASK_STATE_COMPLETED"
            for event in events
        )
    finally:
        server.stop(grace=1).wait()


def test_a2a_grpc_send_streaming_message_yields_send_result_and_completion(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    registry = AgentRegistry.from_settings(app.state.settings)
    manifest = AgentManifest(
        name="gRPC Send Streaming Agent",
        description="Agent for gRPC send-streaming transport tests",
        capabilities=CapabilitiesSpec(intents=["Stream send task"]),
    )
    registry.register_agent(manifest)

    server = create_a2a_grpc_server(
        settings=app.state.settings,
        event_log=app.state.services.event_log,
        auth_token="test-token",
    )
    port = _add_insecure_port_or_skip(server)
    server.start()
    try:
        channel = grpc.insecure_channel(f"127.0.0.1:{port}")
        metadata = (("authorization", "Bearer test-token"),)
        send_streaming = channel.unary_stream(
            "/secondbrain.a2a.A2AGateway/SendStreamingMessage",
            request_serializer=Struct.SerializeToString,
            response_deserializer=Struct.FromString,
        )

        def _complete_later() -> None:
            message_id = ""
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                bus = A2ABus(
                    db_path=app.state.settings.paths.db_path,
                    event_log=app.state.services.event_log,
                )
                listed = bus.list_tasks(A2AListTasksRequest(pageSize=10))
                if listed.tasks:
                    message_id = listed.tasks[0].id.removeprefix("task_")
                    break
                time.sleep(0.05)
            if message_id:
                A2ABus(
                    db_path=app.state.settings.paths.db_path,
                    event_log=app.state.services.event_log,
                ).ack(message_id=message_id, result={"status": "streamed"})

        worker = threading.Thread(target=_complete_later, daemon=True)
        worker.start()

        events = [
            _payload(item)
            for item in send_streaming(
                _struct(
                    {
                        "agentId": manifest.id,
                        "request": {
                            "message": {
                                "messageId": "msg_grpc_send_stream_1",
                                "contextId": "ctx_grpc_send_stream_1",
                                "role": "ROLE_USER",
                                "parts": [{"text": "Stream send task", "mediaType": "text/plain"}],
                            }
                        },
                        "timeoutSeconds": 2.0,
                    }
                ),
                metadata=metadata,
            )
        ]
        assert events[0]["type"] == "send_result"
        assert events[0]["sendResult"]["task"]["contextId"] == "ctx_grpc_send_stream_1"
        assert any(
            event.get("task", {}).get("status", {}).get("state") == "TASK_STATE_SUBMITTED"
            for event in events
        )
        assert any(
            event.get("task", {}).get("status", {}).get("state") == "TASK_STATE_COMPLETED"
            or event.get("statusUpdate", {}).get("status", {}).get("state")
            == "TASK_STATE_COMPLETED"
            for event in events
        )
    finally:
        server.stop(grace=1).wait()


def test_a2a_grpc_subscribe_to_task_can_resume_from_sequence(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    registry = AgentRegistry.from_settings(app.state.settings)
    manifest = AgentManifest(
        name="gRPC Replay Agent",
        description="Agent for gRPC replay tests",
        capabilities=CapabilitiesSpec(intents=["Replay task"]),
    )
    registry.register_agent(manifest)

    bus = A2ABus(db_path=app.state.settings.paths.db_path, event_log=app.state.services.event_log)
    server = create_a2a_grpc_server(
        settings=app.state.settings,
        event_log=app.state.services.event_log,
        auth_token="test-token",
    )
    port = _add_insecure_port_or_skip(server)
    server.start()
    try:
        channel = grpc.insecure_channel(f"127.0.0.1:{port}")
        metadata = (("authorization", "Bearer test-token"),)
        send_message = channel.unary_unary(
            "/secondbrain.a2a.A2AGateway/SendMessage",
            request_serializer=Struct.SerializeToString,
            response_deserializer=Struct.FromString,
        )
        subscribe = channel.unary_stream(
            "/secondbrain.a2a.A2AGateway/SubscribeToTask",
            request_serializer=Struct.SerializeToString,
            response_deserializer=Struct.FromString,
        )

        send_payload = _payload(
            send_message(
                _struct(
                    {
                        "agentId": manifest.id,
                        "request": {
                            "message": {
                                "messageId": "msg_grpc_replay_1",
                                "contextId": "ctx_grpc_replay_1",
                                "role": "ROLE_USER",
                                "parts": [{"text": "Replay task", "mediaType": "text/plain"}],
                            }
                        },
                    }
                ),
                metadata=metadata,
            )
        )
        task_id = str(send_payload["task"]["id"])
        message_id = str(send_payload["messageId"])
        assert bus.ack(message_id=message_id, result={"status": "replayed"}) is True

        replay_events = [
            _payload(item)
            for item in subscribe(
                _struct({"taskId": task_id, "afterSequence": 2, "timeoutSeconds": 0.2}),
                metadata=metadata,
            )
        ]
        assert replay_events
        assert all(
            event.get("task", {}).get("status", {}).get("state") != "TASK_STATE_SUBMITTED"
            for event in replay_events
        )
        assert any(
            event.get("statusUpdate", {}).get("status", {}).get("state") == "TASK_STATE_COMPLETED"
            or event.get("artifactUpdate", {}).get("artifact", {}).get("parts", [{}])[0].get("data")
            == {"status": "replayed"}
            for event in replay_events
        )
    finally:
        server.stop(grace=1).wait()


def test_a2a_grpc_subscribe_to_task_tails_journal_for_isolated_broker_updates(test_env) -> None:
    _ = test_env
    app = create_serve_app(auth_token="test-token", enforce_approvals=True)
    registry = AgentRegistry.from_settings(app.state.settings)
    manifest = AgentManifest(
        name="gRPC Hybrid Tail Agent",
        description="Agent for cross-broker gRPC tail tests",
        capabilities=CapabilitiesSpec(intents=["Tail task"]),
    )
    registry.register_agent(manifest)

    server = create_a2a_grpc_server(
        settings=app.state.settings,
        event_log=app.state.services.event_log,
        auth_token="test-token",
    )
    port = _add_insecure_port_or_skip(server)
    server.start()
    try:
        channel = grpc.insecure_channel(f"127.0.0.1:{port}")
        metadata = (("authorization", "Bearer test-token"),)
        send_message = channel.unary_unary(
            "/secondbrain.a2a.A2AGateway/SendMessage",
            request_serializer=Struct.SerializeToString,
            response_deserializer=Struct.FromString,
        )
        subscribe = channel.unary_stream(
            "/secondbrain.a2a.A2AGateway/SubscribeToTask",
            request_serializer=Struct.SerializeToString,
            response_deserializer=Struct.FromString,
        )

        send_payload = _payload(
            send_message(
                _struct(
                    {
                        "agentId": manifest.id,
                        "request": {
                            "message": {
                                "messageId": "msg_grpc_tail_1",
                                "contextId": "ctx_grpc_tail_1",
                                "role": "ROLE_USER",
                                "parts": [{"text": "Tail task", "mediaType": "text/plain"}],
                            }
                        },
                    }
                ),
                metadata=metadata,
            )
        )
        task_id = str(send_payload["task"]["id"])
        message_id = str(send_payload["messageId"])

        def _ack_from_isolated_broker() -> None:
            time.sleep(0.2)
            A2ABus(
                db_path=app.state.settings.paths.db_path,
                event_log=app.state.services.event_log,
                live_events=A2ALiveEventBroker(),
            ).ack(message_id=message_id, result={"status": "tailed"})

        worker = threading.Thread(target=_ack_from_isolated_broker, daemon=True)
        worker.start()

        events = [
            _payload(item)
            for item in subscribe(
                _struct({"taskId": task_id, "timeoutSeconds": 1.5}),
                metadata=metadata,
            )
        ]
        assert any(
            event.get("statusUpdate", {}).get("status", {}).get("state") == "TASK_STATE_COMPLETED"
            or event.get("task", {}).get("status", {}).get("state") == "TASK_STATE_COMPLETED"
            for event in events
        )
        assert any(
            event.get("artifactUpdate", {}).get("artifact", {}).get("parts", [{}])[0].get("data")
            == {"status": "tailed"}
            for event in events
        )
    finally:
        server.stop(grace=1).wait()
