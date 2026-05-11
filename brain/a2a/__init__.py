"""A2A typed coordination primitives."""

from .adk_transport import ADKA2ATransport
from .agent_card import AgentCardRegistry
from .bus import A2ABus
from .card_signing import A2AAgentCardSigner, A2ACardVerificationResult
from .live_events import (
    A2AAsyncSubscription,
    A2ALiveEventBroker,
    A2ASyncSubscription,
    get_a2a_live_event_broker,
)
from .models import (
    A2AAgentCapabilities,
    A2AAgentCard,
    A2AAgentExtension,
    A2AAgentInterface,
    A2AAgentProvider,
    A2AAgentSkill,
    A2AArtifact,
    A2AAuthenticationInfo,
    A2ACancelTaskRequest,
    A2AConsumeBatchResult,
    A2AConsumeResult,
    A2ADeleteTaskPushNotificationConfigRequest,
    A2AGetTaskPushNotificationConfigRequest,
    A2AGetTaskRequest,
    A2AListTaskPushNotificationConfigsRequest,
    A2AListTaskPushNotificationConfigsResponse,
    A2AListTasksRequest,
    A2AListTasksResponse,
    A2AMessage,
    A2AMessageRole,
    A2APart,
    A2AProtocolMessage,
    A2APushNotificationConfig,
    A2ASendMessageConfiguration,
    A2ASendMessageRequest,
    A2AStreamResponse,
    A2ASubscribeToTaskRequest,
    A2ATask,
    A2ATaskArtifactUpdateEvent,
    A2ATaskState,
    A2ATaskStatus,
    A2ATaskStatusUpdateEvent,
)

try:
    from .grpc_server import A2AGrpcGateway, create_a2a_grpc_server
except ModuleNotFoundError as exc:
    if exc.name not in {"grpc", "google", "google.protobuf"}:
        raise
    A2AGrpcGateway = None  # type: ignore[assignment]

    def create_a2a_grpc_server(*args, **kwargs):  # type: ignore[no-redef]
        raise RuntimeError(
            "gRPC A2A support requires grpcio and protobuf in the runtime environment."
        )


__all__ = [
    "A2ABus",
    "ADKA2ATransport",
    "A2AAgentCardSigner",
    "A2AGrpcGateway",
    "A2AAsyncSubscription",
    "A2AAuthenticationInfo",
    "A2AMessage",
    "A2AConsumeResult",
    "A2AAgentCard",
    "A2AAgentCapabilities",
    "A2AAgentExtension",
    "A2AAgentInterface",
    "A2AAgentProvider",
    "A2AAgentSkill",
    "A2AArtifact",
    "A2ACancelTaskRequest",
    "A2AConsumeBatchResult",
    "A2ADeleteTaskPushNotificationConfigRequest",
    "A2AGetTaskPushNotificationConfigRequest",
    "A2AGetTaskRequest",
    "A2AListTaskPushNotificationConfigsRequest",
    "A2AListTaskPushNotificationConfigsResponse",
    "A2AListTasksRequest",
    "A2AListTasksResponse",
    "A2ALiveEventBroker",
    "A2AMessageRole",
    "A2APart",
    "A2APushNotificationConfig",
    "A2AProtocolMessage",
    "A2ASendMessageConfiguration",
    "A2ASendMessageRequest",
    "A2AStreamResponse",
    "A2ASubscribeToTaskRequest",
    "A2ATask",
    "A2ATaskArtifactUpdateEvent",
    "A2ATaskState",
    "A2ATaskStatusUpdateEvent",
    "A2ATaskStatus",
    "A2ACardVerificationResult",
    "A2ASyncSubscription",
    "AgentCardRegistry",
    "create_a2a_grpc_server",
    "get_a2a_live_event_broker",
]
