"""gRPC transport tests for the local A2A gateway."""

from __future__ import annotations

import threading
import time

import grpc
import pytest
from google.protobuf import json_format
from google.protobuf.struct_pb2 import Struct

from brain.a2a import A2ABus, A2AListTasksRequest, create_a2a_grpc_server
from brain.a2a.live_events import A2ALiveEventBroker
from brain.agent_builder.models import AgentManifest, CapabilitiesSpec
from brain.agent_builder.registry import AgentRegistry
from brain.serve import create_serve_app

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
