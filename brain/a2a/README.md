# A2A In SecondBrain

This package implements SecondBrain's A2A layer.

It now follows the Google A2A / A2A protocol vocabulary closely enough that the package can represent:

- agent discovery via Agent Cards
- task-oriented execution
- typed messages and parts
- artifacts
- streaming-style task updates
- push-notification configuration objects

SecondBrain still uses a local SQLite-backed queue as its runtime transport. That is an implementation choice, not a protocol claim. The queue is the local binding; the package models that binding in terms of canonical A2A objects.

## Source References

This package was aligned against:

- Google ADK A2A Quickstart: exposing and consuming agents
- Google ADK A2A extension docs
- A2A Protocol Specification v1.0: https://a2a-protocol.org/latest/specification/
- A2A Protocol Definition v1.0: https://a2a-protocol.org/latest/definitions/

Relevant protocol areas:

- Core operations: `SendMessage`, `SendStreamingMessage`, `GetTask`, `ListTasks`, `CancelTask`, `SubscribeToTask`
- Core objects: `Task`, `TaskStatus`, `TaskState`, `Message`, `Part`, `Artifact`
- Streaming events: `TaskStatusUpdateEvent`, `TaskArtifactUpdateEvent`
- Agent discovery: `AgentCard`, `AgentCapabilities`, `AgentSkill`, `AgentInterface`
- Push notifications: `PushNotificationConfig`, `AuthenticationInfo`, stream-response payload shape

## Package Layout

- `models.py`
  - Protocol-shaped objects and request/response wrappers
  - Local queue envelope projection into canonical A2A `Message` and `Task`
- `bus.py`
  - SQLite-backed local binding
  - Publish/consume/ack/nack/DLQ
  - Task retrieval/listing/cancel helpers
  - Push-notification config persistence and delivery hooks
  - Stream payload builders
- `agent_card.py`
  - Local card registry
- `push_delivery.py`
  - Best-effort webhook delivery for persisted push configs
- `card_signing.py`
  - Local agent-card signing and verification
- `adk_transport.py`
  - Optional Google ADK relay to remote A2A agents
- `__init__.py`
  - Package exports

## Core Design

### 1. Local Binding

`brain/a2a` still uses the SQLite queue as its transport/runtime primitive.

That has not changed.

What has changed is the edge surface around it:

- `brain/a2a` owns the canonical local binding and task/message/card models
- `sb serve` now exposes an HTTP+JSON A2A edge on top of that binding
- the local queue remains the source of truth for task durability and execution state

The durable runtime data is still stored in:

- `a2a_messages` is the durable local delivery primitive
- `a2a_dlq` stores dead-lettered deliveries
- `a2a_agent_cards` stores local discovery metadata
- `a2a_push_notification_configs` stores task webhook configuration metadata
- `a2a_task_events` stores replayable task-stream events with per-task sequence numbers

For local-only routing, Agent Cards advertise:

- `supportedInterfaces[0].url = internal://a2a/<agent>`
- `supportedInterfaces[0].protocolBinding = SECOND_BRAIN_LOCAL`
- `supportedInterfaces[0].protocolVersion = local-queue`

That is deliberate. The package does not pretend that the SQLite queue is a public JSON-RPC or HTTP+JSON endpoint.

Instead, the HTTP+JSON serve layer translates network requests into the local binding explicitly.

### 2. Queue Message -> A2A Task

The local queue envelope is `A2AMessage`.

It projects into protocol objects as follows:

- `message_id` -> `Message.messageId`
- `correlation_id` -> `Message.contextId` and `Task.contextId`
- `task_<message_id>` -> `Task.id`
- `task` text -> first `Part(text=...)`
- `payload` JSON -> second `Part(data=...)` when present

Local queue status maps to protocol task state:

- `pending` -> `TASK_STATE_SUBMITTED`
- `in_progress` -> `TASK_STATE_WORKING`
- `acked` -> `TASK_STATE_COMPLETED`
- `failed` -> `TASK_STATE_FAILED`
- `dlq` -> `TASK_STATE_FAILED`
- `canceled` -> `TASK_STATE_CANCELED`
- `input_required` -> `TASK_STATE_INPUT_REQUIRED`
- `rejected` -> `TASK_STATE_REJECTED`
- `auth_required` -> `TASK_STATE_AUTH_REQUIRED`

### 3. Task History

The current local binding models one durable queue row as one A2A task.

That means:

- initial task history is the original request message
- repeated `SendMessage` calls with the same `taskId` continue that same durable local task in place
- ack results are projected into task artifacts
- status updates are projected from queue state and timestamps

This is good protocol alignment for the current runtime shape, and the serve layer now exposes it over HTTP+JSON, JSON-RPC, SSE, and optional gRPC.

### 4. Local Agent Execution

SecondBrain can now execute some local A2A tasks directly instead of stopping at queue publication.

Current behavior:

- publishing still creates the durable `a2a_messages` row first
- local execution claims that exact queue row and moves it to `in_progress`
- registered agents in `brain/agent_builder` can execute inline through `AgentRuntime`
- successful execution is persisted via `ack(...)`
- the ack payload becomes the canonical A2A task artifact

This matters because A2A is no longer only an operator/debug transport inside SecondBrain. It can now serve as the durable delegation record and result surface for local registered-agent execution.

Local execution currently supports:

- `template_runtime` agents via a managed `AgentHarness`
- dotted entrypoints that expose `execute_a2a(...)`, `handle_a2a(...)`, or a compatible callable

If a target is not a registered executable local agent, queue-only behavior remains unchanged.

## Models Provided

`models.py` now defines these protocol-facing concepts:

- `A2APart`
- `A2AProtocolMessage`
- `A2AArtifact`
- `A2ATaskStatus`
- `A2ATask`
- `A2ATaskStatusUpdateEvent`
- `A2ATaskArtifactUpdateEvent`
- `A2AAuthenticationInfo`
- `A2APushNotificationConfig`
- `A2ASendMessageConfiguration`
- `A2ASendMessageRequest`
- `A2AStreamResponse`
- `A2AGetTaskRequest`
- `A2AListTasksRequest`
- `A2AListTasksResponse`
- `A2ACancelTaskRequest`
- `A2ASubscribeToTaskRequest`
- push-config request/response wrappers
- `A2AAgentCard`, `A2AAgentCapabilities`, `A2AAgentSkill`, `A2AAgentInterface`

Important validation behavior:

- `Part` must contain exactly one of `text`, `raw`, `url`, or `data`
- `Message.parts` must be non-empty
- `Artifact.parts` must be non-empty
- `StreamResponse` must contain exactly one of `task`, `message`, `statusUpdate`, or `artifactUpdate`

## Bus Operations

`A2ABus` now exposes both the original queue methods and protocol-oriented task helpers.

### Delivery

- `publish(...)`
- `claim_message(message_id)`
- `consume(to_agent=...)`
- `execute_message(...)` via `AgentRuntime`
- `ack(message_id=..., result=...)`
- `nack(message_id=..., error=...)`
- `dlq_items(...)`
- `replay_dlq(...)`

### Task-Oriented Helpers

- `get_task(task_id | A2AGetTaskRequest)`
- `list_tasks(A2AListTasksRequest)`
- `cancel_task(task_id, metadata=None)`
- `subscribe_to_task(task_id)`
- `build_task_stream(task_id)`

### Push Config Helpers

- `create_push_notification_config(...)`
- `get_push_notification_config(...)`
- `list_push_notification_configs(...)`
- `delete_push_notification_config(...)`

Push configs are now more than metadata. The bus will attempt webhook delivery when:

- a push config is created
- a task transitions to `in_progress`
- a task is acked, nacked, canceled, or continued

Push config URLs must be absolute `http://` or `https://` webhook URLs.

Delivery is best-effort and currently sends a JSON body containing:

- the current canonical `task`
- the current stream-style `events` payload built from `build_task_stream(...)`

Failures do not fail the task itself.

## Agent Cards

SecondBrain local Agent Cards are stored with an extra `agent_id` because the local registry needs a stable internal key.

`A2AAgentCard.protocol_card()` strips local-only fields and returns the protocol-facing card shape.

The local convenience constructor:

```python
from brain.a2a import A2AAgentCard

card = A2AAgentCard.local(
    agent_id="agent.research.v1",
    name="Research Agent",
    description="Research and retrieval specialist",
    endpoint="internal://a2a/research",
    capability_labels=["retrieve", "summarize"],
)
```

This produces:

- structured `skills`
- `supportedInterfaces`
- default input/output modes
- protocol-aligned `capabilities`

Local and serve-exposed cards can now also be signed.

Current signing behavior:

- cards returned by `sb serve` are signed with a local HMAC-based signing key
- the signing key is persisted under the local state directory
- verification is supported for both well-known gateway cards and served agent cards

This is intentionally pragmatic and local-first. It provides integrity for the daemon surface without introducing new heavyweight crypto dependencies.

## ADK Relay

`ADKA2ATransport` is still optional and best-effort.

What it does now:

- validates Google ADK and `a2a` SDK presence
- normalizes agent card URLs
- sends an A2A-shaped request payload containing:
  - protocol version
  - canonical message object
  - canonical task snapshot
  - local transport metadata

What it does not do:

- turn SecondBrain into a public remote A2A server
- replace proper protocol bindings

## Serve Edge

`sb serve` now exposes a real A2A network edge on top of the local binding. HTTP+JSON and JSON-RPC are standard A2A protocol bindings; SSE is available for live task streaming. A local Struct-based gRPC binding is available when the daemon is started with `--grpc-port`, but it is advertised as a SecondBrain custom binding rather than standard `GRPC`.

Gateway protocol routes advertised by the well-known Agent Card:

- `GET /.well-known/agent-card.json`
- `GET /.well-known/agent.json`
- `POST /a2a/message:send`
- `POST /a2a/message:stream`
- `GET /a2a/tasks`
- `GET /a2a/tasks/{task_id}`
- `POST /a2a/tasks/{task_id}:cancel`
- `POST /a2a/tasks/{task_id}:subscribe`
- `POST /a2a/tasks/{task_id}/pushNotificationConfigs`
- `GET /a2a/tasks/{task_id}/pushNotificationConfigs`
- `GET /a2a/tasks/{task_id}/pushNotificationConfigs/{config_id}`
- `DELETE /a2a/tasks/{task_id}/pushNotificationConfigs/{config_id}`
- `GET /a2a/extendedAgentCard`
- `POST /a2a/jsonrpc`

Agent-scoped protocol routes:

- `GET /a2a/agents/{agent_id}/extendedAgentCard`
- `POST /a2a/agents/{agent_id}/message:send`
- `POST /a2a/agents/{agent_id}/message:stream`
- `GET /a2a/agents/{agent_id}/tasks`
- `GET /a2a/agents/{agent_id}/tasks/{task_id}`
- `POST /a2a/agents/{agent_id}/tasks/{task_id}:cancel`
- `POST /a2a/agents/{agent_id}/tasks/{task_id}:subscribe`
- `POST /a2a/agents/{agent_id}/tasks/{task_id}/pushNotificationConfigs`
- `GET /a2a/agents/{agent_id}/tasks/{task_id}/pushNotificationConfigs`
- `GET /a2a/agents/{agent_id}/tasks/{task_id}/pushNotificationConfigs/{config_id}`
- `DELETE /a2a/agents/{agent_id}/tasks/{task_id}/pushNotificationConfigs/{config_id}`
- `POST /a2a/agents/{agent_id}/jsonrpc`

Current optional custom gRPC service:

- service: `secondbrain.a2a.A2AGateway`
- methods: `GetAgentCard`, `SendMessage`, `SendStreamingMessage`, `GetTask`, `ListTasks`, `CancelTask`, `SubscribeToTask`
- payload encoding: `google.protobuf.Struct`
- auth: `authorization: Bearer <token>` or `x-sb-token: <token>`

Important behavior:

- canonical protocol routes require `A2A-Version: 1.0`; an empty value is treated as unsupported `0.3` for v1 interfaces
- the well-known card exposes the local daemon as an HTTP+JSON A2A gateway
- well-known and extended Agent Card responses include `Cache-Control` and weak `ETag` validators; matching `If-None-Match` returns `304 Not Modified`
- gateway requests use the A2A `tenant` field or query parameter to select the target local agent
- when `sb serve --grpc-port <port>` is enabled, the well-known card also advertises `https://secondbrain.local/a2a/bindings/grpc-struct/v1`
- the well-known card and served agent cards are signed with the v1 `AgentCardSignature` shape
- the well-known card explicitly advertises both `bearerAuth` and `sbTokenAuth` security schemes using the v1 `SecurityScheme` shape
- the extended-card route is auth-protected when `sb serve` auth is enabled
- HTTP+JSON request bodies accept `application/a2a+json` and `application/json`; JSON-RPC request bodies require `application/json`
- malformed HTTP+JSON requests return `application/a2a+json` status payloads with `ErrorInfo` and `BadRequest` details, and malformed JSON-RPC requests return JSON-RPC errors with matching structured `data`
- task routes are thin wrappers around the canonical `A2ABus` and `AgentRuntime` behavior
- new `SendMessage` requests are idempotent by target, context, and protocol `messageId`; retries return the existing task instead of queueing duplicate work, and repeated task-continuation messages do not duplicate history
- task events are journaled durably in SQLite with per-task monotonic sequence numbers
- SSE task-event routes emit protocol `StreamResponse` payloads and are backed by a live in-process broker for low-latency delivery and the durable journal for replay/resume
- when another daemon instance updates the same shared SQLite runtime, subscribers can still observe those updates by tailing the durable journal between broker wakeups
- JSON-RPC is exposed at the advertised gateway and agent-scoped endpoints and supports v1 method names such as `SendMessage`, `GetTask`, and `CreateTaskPushNotificationConfig`
- the custom gRPC binding exposes the same task/card primitives over a generic service without requiring generated repo-local stubs
- unauthorized HTTP responses return a plain 401 JSON error without a browser auth challenge, and unauthorized gRPC responses include matching challenge metadata plus an `x-sb-token` hint

## Local Runtime Integration

`brain/agent_builder/runtime.py` now bridges registry-backed agents onto the A2A bus more directly.

Important capabilities:

- `send_message(...)` is the canonical local A2A dispatch path
- `call_agent(..., execute_local=False)` is now a compatibility wrapper over `send_message(...)`
- `call_agent(..., execute_local=True)` dispatches through `send_message(...)` and then executes the exact queued task locally
- `execute_message(message_id)` claims a specific queue row, runs the local agent, and acks or nacks it

`brain/orchestrator/runtime.py` also uses this path for `a2a_delegate` steps when:

- the delegate route is `via=local`
- the target resolves to a registered local agent
- local execution is enabled for the delegate config

That keeps unresolved or remote-style delegates queue-based, while letting local registered agents behave like actual A2A workers.

The `sb chat` REPL now also uses protocol-shaped message sends for `/agent run`:

- request content is built as A2A `Message.parts`
- the chat session id is used as the default `contextId`
- `--task-id` continues an existing local A2A task in place
- `--wait` maps to blocking execution on the local binding
- asynchronous follow-up uses task-oriented commands such as `/a2a get-task` and `/a2a subscribe`

## Compliance Status

### Implemented In This Package

- Protocol-shaped core objects
- Protocol-shaped Agent Cards
- HTTP+JSON A2A serve routes for discovery and task operations
- SSE task-event streaming over the serve layer
- JSON-RPC A2A endpoint over the serve layer
- custom gRPC Struct endpoint over the serve layer
- Agent-card signing and verification
- Task retrieval/listing/cancel semantics on top of the local binding
- Stream-response object generation
- Push notification config persistence and best-effort webhook delivery
- Protocol field naming aligned to spec JSON names
- A2A artifact projection from ack results
- Inline execution of locally registered A2A tasks with acked result artifacts

### Implemented As Local Binding Semantics

- `SendMessage` maps to local publish
- `SendMessage` with `taskId` maps to in-place continuation of the existing local task
- `GetTask` maps to reading the queue-backed task snapshot
- `ListTasks` maps to queue-backed task listing with cursor tokens
- `CancelTask` maps to a local task state transition
- `SubscribeToTask` maps to durable journal replay plus live broker-backed task updates

### Remaining Limitations

The major documented transport gaps are now closed for the local daemon. Remaining limitations are narrower:

- cross-instance delivery now works over the shared SQLite journal, but truly immediate shared real-time fanout across multiple daemon instances would still need an external broker
- auth negotiation is still the local daemon bearer-token model, not a broader protocol-level federation/auth handshake
- standard A2A `GRPC` is not advertised until generated `lf.a2a.v1.A2AService` stubs are shipped; the current gRPC server remains a custom local binding

Those are operational and packaging concerns around the same local binding, not missing core transport surfaces.

## Usage Examples

### Queue + Task Snapshot

```python
from brain.a2a import A2ABus

bus = A2ABus(db_path=settings.paths.db_path)

message_id = bus.publish(
    from_agent="planner",
    to_agent="researcher",
    task="Summarize the release notes",
    payload={"topic": "release-notes"},
    correlation_id="ctx_release_1",
)

task = bus.get_task(f"task_{message_id}")
```

### List Tasks

```python
from brain.a2a import A2AListTasksRequest, A2ATaskState

response = bus.list_tasks(
    A2AListTasksRequest(
        status=A2ATaskState.WORKING,
        pageSize=20,
        includeArtifacts=False,
    )
)
```

### Push Notification Config

```python
config = bus.create_push_notification_config(
    task_id=task.id,
    url="https://client.example.com/a2a/webhook",
    token="task-token",
    authentication={"scheme": "Bearer", "credentials": "secret"},
)
```

### HTTP+JSON SendMessage

```bash
curl -s http://127.0.0.1:8000/a2a/agents/agent.research.v1/message:send \
  -H "Authorization: Bearer <token>" \
  -H "A2A-Version: 1.0" \
  -H "Content-Type: application/a2a+json" \
  -d '{
    "message": {
      "contextId": "ctx_release_1",
      "role": "ROLE_USER",
      "parts": [
        {"text": "Summarize release notes", "mediaType": "text/plain"},
        {"data": {"topic": "release-notes"}, "mediaType": "application/json"}
      ]
    },
    "configuration": {
      "returnImmediately": true,
      "historyLength": 10,
      "acceptedOutputModes": ["text/plain", "application/json"]
    }
  }'
```

### SSE Task Events

```bash
curl -N http://127.0.0.1:8000/a2a/agents/agent.research.v1/message:stream \
  -H "Authorization: Bearer <token>" \
  -H "A2A-Version: 1.0" \
  -H "Content-Type: application/a2a+json" \
  -d '{"message":{"messageId":"msg_1","role":"ROLE_USER","parts":[{"text":"Summarize release notes"}]}}'
```

### JSON-RPC

```bash
curl -s http://127.0.0.1:8000/a2a/agents/agent.research.v1/jsonrpc \
  -H "Authorization: Bearer <token>" \
  -H "A2A-Version: 1.0" \
  -H "Content-Type: application/json" \
  -d '{
    "jsonrpc": "2.0",
    "id": 1,
    "method": "GetTask",
    "params": {"id": "task_a2a_123"}
  }'
```

## Practical Guidance

- Use `A2ABus` when you need local SecondBrain task delegation.
- Use `A2AAgentCard.protocol_card()` when you need protocol-facing card JSON.
- Use `sb serve` routes when you need a networked HTTP+JSON, SSE, or JSON-RPC edge for local A2A operations.
- Use `ADKA2ATransport` only when you truly need remote ADK relay.
- Treat `SECOND_BRAIN_LOCAL` as a local custom binding, not as a replacement for standard A2A server bindings.
