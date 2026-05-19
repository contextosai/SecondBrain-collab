"""Typed A2A contracts for agent-to-agent delegation.

SecondBrain uses a local SQLite-backed queue as its delivery primitive, but the
contracts in this module map that queue onto the canonical A2A concepts from the
Google ADK documentation and the A2A protocol specification:

- Agent cards advertise skills, capabilities, and interfaces.
- Messages are structured as parts instead of a single opaque payload blob.
- Tasks represent long-running work with explicit lifecycle state.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from enum import Enum
from ipaddress import ip_address
from typing import Any, Literal
from urllib.parse import urlparse
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

A2A_PROTOCOL_VERSION = "1.0"
LOCAL_A2A_BINDING = "SECOND_BRAIN_LOCAL"
LOCAL_A2A_BINDING_VERSION = "local-queue"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _slugify(value: str) -> str:
    text = re.sub(r"[^a-zA-Z0-9]+", "-", value.strip().lower()).strip("-")
    return text or f"skill-{uuid4().hex[:8]}"


class A2ABaseModel(BaseModel):
    model_config = ConfigDict(
        extra="ignore",
        populate_by_name=True,
        ser_json_bytes="base64",
        validate_assignment=True,
        val_json_bytes="base64",
        str_strip_whitespace=True,
    )


class A2ATaskState(str, Enum):
    UNSPECIFIED = "TASK_STATE_UNSPECIFIED"
    SUBMITTED = "TASK_STATE_SUBMITTED"
    WORKING = "TASK_STATE_WORKING"
    COMPLETED = "TASK_STATE_COMPLETED"
    FAILED = "TASK_STATE_FAILED"
    CANCELED = "TASK_STATE_CANCELED"
    INPUT_REQUIRED = "TASK_STATE_INPUT_REQUIRED"
    REJECTED = "TASK_STATE_REJECTED"
    AUTH_REQUIRED = "TASK_STATE_AUTH_REQUIRED"


class A2AMessageRole(str, Enum):
    USER = "ROLE_USER"
    AGENT = "ROLE_AGENT"

    @classmethod
    def normalize(cls, value: str) -> str:
        normalized = value.strip().upper()
        if normalized in {"USER", "ROLE_USER"}:
            return cls.USER.value
        if normalized in {"AGENT", "ROLE_AGENT"}:
            return cls.AGENT.value
        return value


class A2APart(A2ABaseModel):
    text: str | None = None
    raw: bytes | None = None
    url: str | None = None
    data: Any | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    filename: str | None = None
    media_type: str | None = Field(default=None, alias="mediaType")

    @model_validator(mode="after")
    def _validate_union(self) -> "A2APart":
        populated = sum(value is not None for value in (self.text, self.raw, self.url, self.data))
        if populated != 1:
            raise ValueError("A2APart requires exactly one of text, raw, url, or data.")
        return self


class A2AProtocolMessage(A2ABaseModel):
    message_id: str = Field(
        default_factory=lambda: f"msg_{uuid4().hex[:16]}",
        alias="messageId",
    )
    context_id: str | None = Field(default=None, alias="contextId")
    task_id: str | None = Field(default=None, alias="taskId")
    role: A2AMessageRole = A2AMessageRole.USER
    parts: list[A2APart] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    extensions: list[str] = Field(default_factory=list)
    reference_task_ids: list[str] = Field(default_factory=list, alias="referenceTaskIds")

    @field_validator("role", mode="before")
    @classmethod
    def _normalize_role(cls, value: Any) -> Any:
        if isinstance(value, str):
            return A2AMessageRole.normalize(value)
        return value

    @field_validator("parts")
    @classmethod
    def _validate_parts(cls, value: list[A2APart]) -> list[A2APart]:
        if not value:
            raise ValueError("A2AProtocolMessage.parts must contain at least one part.")
        return value


class A2AArtifact(A2ABaseModel):
    artifact_id: str = Field(
        default_factory=lambda: f"artifact_{uuid4().hex[:16]}",
        alias="artifactId",
    )
    name: str | None = None
    description: str | None = None
    parts: list[A2APart] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    extensions: list[str] = Field(default_factory=list)

    @field_validator("parts")
    @classmethod
    def _validate_parts(cls, value: list[A2APart]) -> list[A2APart]:
        if not value:
            raise ValueError("A2AArtifact.parts must contain at least one part.")
        return value


class A2ATaskStatus(A2ABaseModel):
    state: A2ATaskState
    message: A2AProtocolMessage | None = None
    timestamp: str = Field(default_factory=_utc_now_iso)


class A2ATask(A2ABaseModel):
    id: str = Field(default_factory=lambda: f"task_{uuid4().hex[:16]}")
    context_id: str | None = Field(default=None, alias="contextId")
    status: A2ATaskStatus
    artifacts: list[A2AArtifact] | None = None
    history: list[A2AProtocolMessage] | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    def with_history_limit(self, history_length: int | None) -> "A2ATask":
        if history_length is None:
            return self
        if history_length <= 0:
            return self.model_copy(update={"history": None})
        history = list(self.history or [])
        return self.model_copy(update={"history": history[-history_length:]})

    def without_artifacts(self) -> "A2ATask":
        return self.model_copy(update={"artifacts": None})


class A2ATaskStatusUpdateEvent(A2ABaseModel):
    task_id: str = Field(alias="taskId")
    context_id: str = Field(alias="contextId")
    status: A2ATaskStatus
    metadata: dict[str, Any] = Field(default_factory=dict)


class A2ATaskArtifactUpdateEvent(A2ABaseModel):
    task_id: str = Field(alias="taskId")
    context_id: str = Field(alias="contextId")
    artifact: A2AArtifact
    append: bool = False
    last_chunk: bool = Field(default=False, alias="lastChunk")
    metadata: dict[str, Any] = Field(default_factory=dict)


class A2AAuthenticationInfo(A2ABaseModel):
    scheme: str
    credentials: str | None = None


class A2APushNotificationConfig(A2ABaseModel):
    id: str = Field(default_factory=lambda: f"push_{uuid4().hex[:16]}")
    tenant: str | None = None
    task_id: str = Field(alias="taskId")
    url: str
    token: str | None = None
    authentication: A2AAuthenticationInfo | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=_utc_now_iso, alias="createdAt")
    updated_at: str = Field(default_factory=_utc_now_iso, alias="updatedAt")

    @field_validator("url")
    @classmethod
    def _validate_webhook_url(cls, value: str) -> str:
        parsed = urlparse(value)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            raise ValueError("A2A push notification url must be an absolute HTTP(S) URL.")
        host = (parsed.hostname or "").strip().lower()
        if host in {"localhost"} or host.endswith(".localhost"):
            raise ValueError("A2A push notification url must not target localhost.")
        try:
            parsed_ip = ip_address(host.strip("[]"))
        except ValueError:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return value
        if (
            parsed_ip.is_loopback
            or parsed_ip.is_private
            or parsed_ip.is_link_local
            or parsed_ip.is_unspecified
            or parsed_ip.is_multicast
        ):
            raise ValueError("A2A push notification url must not target private or local IPs.")
        return value


class A2ASendMessageConfiguration(A2ABaseModel):
    accepted_output_modes: list[str] = Field(default_factory=list, alias="acceptedOutputModes")
    history_length: int | None = Field(default=None, alias="historyLength", ge=0)
    task_push_notification_config: A2APushNotificationConfig | None = Field(
        default=None,
        alias="taskPushNotificationConfig",
    )
    return_immediately: bool = Field(default=False, alias="returnImmediately")
    blocking: bool | None = Field(default=None, exclude=True)

    @model_validator(mode="before")
    @classmethod
    def _normalize_legacy_inputs(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        data = dict(value)
        legacy_push = data.get("pushNotificationConfig") or data.get("push_notification_config")
        if legacy_push is not None and not (
            data.get("taskPushNotificationConfig") or data.get("task_push_notification_config")
        ):
            data["taskPushNotificationConfig"] = legacy_push
        if (
            "blocking" in data
            and "returnImmediately" not in data
            and "return_immediately" not in data
        ):
            data["returnImmediately"] = not bool(data.get("blocking"))
        return data

    @property
    def push_notification_config(self) -> A2APushNotificationConfig | None:
        return self.task_push_notification_config

    @property
    def should_block(self) -> bool:
        if self.blocking is not None:
            return bool(self.blocking)
        return not self.return_immediately


class A2ASendMessageRequest(A2ABaseModel):
    tenant: str | None = None
    message: A2AProtocolMessage
    configuration: A2ASendMessageConfiguration | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class A2AStreamResponse(A2ABaseModel):
    task: A2ATask | None = None
    message: A2AProtocolMessage | None = None
    status_update: A2ATaskStatusUpdateEvent | None = Field(default=None, alias="statusUpdate")
    artifact_update: A2ATaskArtifactUpdateEvent | None = Field(
        default=None,
        alias="artifactUpdate",
    )

    @model_validator(mode="after")
    def _validate_union(self) -> "A2AStreamResponse":
        populated = sum(
            value is not None
            for value in (self.task, self.message, self.status_update, self.artifact_update)
        )
        if populated != 1:
            raise ValueError(
                "A2AStreamResponse requires exactly one of task, message, statusUpdate, or artifactUpdate."  # noqa: E501
            )
        return self


class A2AGetTaskRequest(A2ABaseModel):
    id: str
    history_length: int | None = Field(default=None, alias="historyLength", ge=0)
    tenant: str | None = None


class A2AListTasksRequest(A2ABaseModel):
    tenant: str | None = None
    context_id: str | None = Field(default=None, alias="contextId")
    status: A2ATaskState | None = None
    page_size: int = Field(default=50, alias="pageSize", ge=1, le=100)
    page_token: str = Field(default="", alias="pageToken")
    history_length: int | None = Field(default=None, alias="historyLength", ge=0)
    status_timestamp_after: str | None = Field(default=None, alias="statusTimestampAfter")
    include_artifacts: bool = Field(default=False, alias="includeArtifacts")


class A2AListTasksResponse(A2ABaseModel):
    tasks: list[A2ATask]
    next_page_token: str = Field(default="", alias="nextPageToken")
    page_size: int = Field(alias="pageSize")
    total_size: int = Field(alias="totalSize")


class A2ACancelTaskRequest(A2ABaseModel):
    id: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    tenant: str | None = None


class A2ASubscribeToTaskRequest(A2ABaseModel):
    id: str
    tenant: str | None = None


class A2AGetTaskPushNotificationConfigRequest(A2ABaseModel):
    task_id: str = Field(alias="taskId")
    id: str
    tenant: str | None = None


class A2AListTaskPushNotificationConfigsRequest(A2ABaseModel):
    task_id: str = Field(alias="taskId")
    page_size: int = Field(default=50, alias="pageSize", ge=1, le=100)
    page_token: str = Field(default="", alias="pageToken")
    tenant: str | None = None


class A2AListTaskPushNotificationConfigsResponse(A2ABaseModel):
    configs: list[A2APushNotificationConfig]
    next_page_token: str = Field(default="", alias="nextPageToken")
    page_size: int = Field(alias="pageSize")
    total_size: int = Field(alias="totalSize")


class A2ADeleteTaskPushNotificationConfigRequest(A2ABaseModel):
    task_id: str = Field(alias="taskId")
    id: str
    tenant: str | None = None


class A2AAgentExtension(A2ABaseModel):
    uri: str
    description: str | None = None
    required: bool = False
    params: dict[str, Any] = Field(default_factory=dict)


class A2AAgentCapabilities(A2ABaseModel):
    streaming: bool = False
    push_notifications: bool = Field(default=False, alias="pushNotifications")
    state_transition_history: bool = Field(default=False, alias="stateTransitionHistory")
    extended_agent_card: bool = Field(default=False, alias="extendedAgentCard")
    extensions: list[A2AAgentExtension] = Field(default_factory=list)


class A2AAgentProvider(A2ABaseModel):
    organization: str
    url: str


class A2AAgentInterface(A2ABaseModel):
    url: str
    protocol_binding: str = Field(alias="protocolBinding")
    protocol_version: str = Field(alias="protocolVersion")
    tenant: str | None = None


class A2AAgentSkill(A2ABaseModel):
    id: str
    name: str
    description: str
    tags: list[str] = Field(default_factory=list)
    examples: list[str] = Field(default_factory=list)
    input_modes: list[str] = Field(default_factory=list, alias="inputModes")
    output_modes: list[str] = Field(default_factory=list, alias="outputModes")
    security_requirements: list[dict[str, Any]] = Field(
        default_factory=list,
        alias="securityRequirements",
    )


class A2AAgentCard(A2ABaseModel):
    """SecondBrain-local card model with protocol-aligned fields.

    `agent_id` remains a local registry key. The rest of the shape follows the
    published A2A card concepts closely enough to be serialized into protocol-like
    JSON or adapted to the ADK/A2A SDK later.
    """

    agent_id: str | None = Field(default=None, min_length=1)
    agent_urn: str | None = Field(default=None, alias="agentUrn")
    name: str = Field(min_length=1)
    description: str = ""
    version: str = "1.0.0"
    provider: A2AAgentProvider | None = None
    documentation_url: str | None = Field(default=None, alias="documentationUrl")
    icon_url: str | None = Field(default=None, alias="iconUrl")
    capabilities: A2AAgentCapabilities = Field(default_factory=A2AAgentCapabilities)
    skills: list[A2AAgentSkill] = Field(default_factory=list)
    supported_interfaces: list[A2AAgentInterface] = Field(
        default_factory=list,
        alias="supportedInterfaces",
    )
    default_input_modes: list[str] = Field(
        default_factory=lambda: ["text/plain"],
        alias="defaultInputModes",
    )
    default_output_modes: list[str] = Field(
        default_factory=lambda: ["text/plain"],
        alias="defaultOutputModes",
    )
    security_schemes: dict[str, Any] = Field(default_factory=dict, alias="securitySchemes")
    security_requirements: list[dict[str, Any]] = Field(
        default_factory=list,
        alias="securityRequirements",
    )
    metadata: dict[str, Any] = Field(default_factory=dict)
    signatures: list[dict[str, Any]] = Field(default_factory=list)
    endpoint: str | None = None
    supports_authenticated_extended_card: bool | None = Field(
        default=None,
        alias="supportsAuthenticatedExtendedCard",
    )

    @staticmethod
    def _interface_payload(url: str) -> dict[str, str]:
        if url.startswith("internal://"):
            return {
                "url": url,
                "protocolBinding": LOCAL_A2A_BINDING,
                "protocolVersion": LOCAL_A2A_BINDING_VERSION,
            }
        return {
            "url": url,
            "protocolBinding": "JSONRPC",
            "protocolVersion": A2A_PROTOCOL_VERSION,
        }

    @classmethod
    def _skills_from_labels(
        cls,
        labels: list[str],
        *,
        input_modes: list[str],
        output_modes: list[str],
    ) -> list[dict[str, Any]]:
        return [
            {
                "id": _slugify(label),
                "name": label,
                "description": f"SecondBrain local A2A skill: {label}",
                "tags": [label],
                "examples": [],
                "inputModes": input_modes,
                "outputModes": output_modes,
            }
            for label in labels
            if label.strip()
        ]

    @model_validator(mode="before")
    @classmethod
    def _normalize_legacy_inputs(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value

        data = dict(value)

        input_modes = list(
            data.get("defaultInputModes") or data.get("default_input_modes") or ["text/plain"]
        )
        output_modes = list(
            data.get("defaultOutputModes") or data.get("default_output_modes") or ["text/plain"]
        )

        legacy_capabilities = data.get("capabilities")
        if isinstance(legacy_capabilities, list):
            data["skills"] = data.get("skills") or cls._skills_from_labels(
                [str(item) for item in legacy_capabilities],
                input_modes=input_modes,
                output_modes=output_modes,
            )
            data["capabilities"] = {}

        if (
            data.get("supports_authenticated_extended_card") is not None
            or data.get("supportsAuthenticatedExtendedCard") is not None
        ):
            extended = bool(
                data.get(
                    "supports_authenticated_extended_card",
                    data.get("supportsAuthenticatedExtendedCard"),
                )
            )
            capabilities = data.get("capabilities") or {}
            if isinstance(capabilities, dict) and (
                "extendedAgentCard" not in capabilities
                and "extended_agent_card" not in capabilities
            ):
                capabilities = dict(capabilities)
                capabilities["extendedAgentCard"] = extended
                data["capabilities"] = capabilities

        endpoint = data.get("endpoint") or data.get("url")
        if (
            endpoint
            and not data.get("supportedInterfaces")
            and not data.get("supported_interfaces")
        ):
            data["supportedInterfaces"] = [cls._interface_payload(str(endpoint))]
        if endpoint and not data.get("endpoint"):
            data["endpoint"] = endpoint

        agent_urn = data.get("agentUrn") or data.get("agent_urn")
        if agent_urn and not data.get("agentUrn"):
            data["agentUrn"] = str(agent_urn)

        return data

    @model_validator(mode="after")
    def _fill_derived_fields(self) -> "A2AAgentCard":
        if not self.description:
            self.description = f"A2A agent card for {self.name}"
        if self.endpoint is None and self.supported_interfaces:
            self.endpoint = self.supported_interfaces[0].url
        if self.supports_authenticated_extended_card is None:
            self.supports_authenticated_extended_card = self.capabilities.extended_agent_card
        self._fill_identity_metadata()
        return self

    def _fill_identity_metadata(self) -> None:
        if not self.agent_urn:
            return
        metadata = dict(self.metadata)
        identity = dict(metadata.get("identity") or {})
        identity.setdefault("agentUrn", self.agent_urn)
        identity.setdefault("protocol", "A2A")
        identity.setdefault("protocolVersion", A2A_PROTOCOL_VERSION)
        if self.agent_id:
            identity.setdefault("localAgentId", self.agent_id)
        if self.primary_interface is not None:
            identity.setdefault("localBinding", self.primary_interface.protocol_binding)
            identity.setdefault("localBindingVersion", self.primary_interface.protocol_version)
        metadata["identity"] = identity
        object.__setattr__(self, "metadata", metadata)

    @property
    def primary_interface(self) -> A2AAgentInterface | None:
        return self.supported_interfaces[0] if self.supported_interfaces else None

    @property
    def skill_ids(self) -> list[str]:
        return [skill.id for skill in self.skills]

    @property
    def skill_names(self) -> list[str]:
        return [skill.name for skill in self.skills]

    def protocol_card(self) -> dict[str, Any]:
        """Return the protocol-facing shape, excluding SecondBrain-only fields."""
        payload = self.model_dump(by_alias=True, exclude_none=True, mode="json")
        payload.pop("agent_id", None)
        payload.pop("endpoint", None)
        payload.pop("supportsAuthenticatedExtendedCard", None)
        capabilities = payload.get("capabilities")
        if isinstance(capabilities, dict):
            capabilities.pop("stateTransitionHistory", None)
        return payload

    @classmethod
    def local(
        cls,
        *,
        agent_id: str,
        name: str,
        description: str = "",
        version: str = "1.0.0",
        endpoint: str | None = None,
        capability_labels: list[str] | None = None,
        default_input_modes: list[str] | None = None,
        default_output_modes: list[str] | None = None,
        agent_urn: str | None = None,
        metadata: dict[str, Any] | None = None,
        streaming: bool = False,
        push_notifications: bool = False,
        extended_agent_card: bool = False,
    ) -> "A2AAgentCard":
        input_modes = list(default_input_modes or ["text/plain", "application/json"])
        output_modes = list(default_output_modes or ["text/plain", "application/json"])
        resolved_endpoint = endpoint or f"internal://a2a/{agent_id}"
        labels = [label for label in (capability_labels or []) if label.strip()]
        return cls(
            agent_id=agent_id,
            agentUrn=agent_urn,
            name=name,
            description=description,
            version=version,
            endpoint=resolved_endpoint,
            capabilities=A2AAgentCapabilities(
                streaming=streaming,
                pushNotifications=push_notifications,
                extendedAgentCard=extended_agent_card,
            ),
            skills=cls._skills_from_labels(
                labels,
                input_modes=input_modes,
                output_modes=output_modes,
            ),
            defaultInputModes=input_modes,
            defaultOutputModes=output_modes,
            metadata=metadata or {},
            supportsAuthenticatedExtendedCard=extended_agent_card,
        )


class A2AMessage(A2ABaseModel):
    """SecondBrain's local queue envelope with canonical A2A projections."""

    message_id: str = Field(default_factory=lambda: f"a2a_{uuid4().hex[:16]}")
    from_agent: str = Field(min_length=1)
    to_agent: str = Field(min_length=1)
    task: str = Field(min_length=1)
    payload: dict[str, Any] = Field(default_factory=dict)
    correlation_id: str | None = None
    ttl_seconds: int = Field(default=300, ge=1, le=86400)
    attempt: int = Field(default=0, ge=0)
    status: Literal[
        "pending",
        "in_progress",
        "acked",
        "failed",
        "dlq",
        "canceled",
        "input_required",
        "rejected",
        "auth_required",
    ] = "pending"
    created_at: str = Field(default_factory=_utc_now_iso)
    status_updated_at: str | None = None

    def expires_at(self) -> str:
        base = datetime.fromisoformat(self.created_at.replace("Z", "+00:00"))
        return (
            (base + timedelta(seconds=self.ttl_seconds))
            .astimezone(timezone.utc)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )

    @property
    def effective_status_timestamp(self) -> str:
        return self.status_updated_at or self.created_at

    @property
    def context_id(self) -> str:
        return self.correlation_id or f"ctx_{self.message_id}"

    @property
    def task_id(self) -> str:
        return f"task_{self.message_id}"

    def task_state(self) -> A2ATaskState:
        return {
            "pending": A2ATaskState.SUBMITTED,
            "in_progress": A2ATaskState.WORKING,
            "acked": A2ATaskState.COMPLETED,
            "failed": A2ATaskState.FAILED,
            "dlq": A2ATaskState.FAILED,
            "canceled": A2ATaskState.CANCELED,
            "input_required": A2ATaskState.INPUT_REQUIRED,
            "rejected": A2ATaskState.REJECTED,
            "auth_required": A2ATaskState.AUTH_REQUIRED,
        }.get(self.status, A2ATaskState.UNSPECIFIED)

    def request_parts(self) -> list[A2APart]:
        embedded = self._embedded_protocol_message()
        if embedded is not None:
            return list(embedded.parts)
        parts = [A2APart(text=self.task, mediaType="text/plain")]
        if self.payload:
            parts.append(A2APart(data=self.payload, mediaType="application/json"))
        return parts

    def request_message(self) -> A2AProtocolMessage:
        queue_metadata = {
            "from_agent": self.from_agent,
            "to_agent": self.to_agent,
            "ttl_seconds": self.ttl_seconds,
            "attempt": self.attempt,
            "queue_status": self.status,
            "status_updated_at": self.effective_status_timestamp,
        }
        embedded = self._embedded_protocol_message()
        if embedded is not None:
            updates: dict[str, Any] = {}
            if embedded.context_id is None:
                updates["context_id"] = self.context_id
            if embedded.task_id != self.task_id:
                updates["task_id"] = self.task_id
            updates["metadata"] = {**embedded.metadata, **queue_metadata}
            if updates:
                return embedded.model_copy(update=updates)
            return embedded
        return A2AProtocolMessage(
            messageId=self.message_id,
            contextId=self.context_id,
            taskId=self.task_id,
            role=A2AMessageRole.USER,
            parts=self.request_parts(),
            metadata=queue_metadata,
        )

    def _embedded_protocol_message(self) -> A2AProtocolMessage | None:
        candidate = self.payload.get("a2a_message")
        return self._protocol_message_from_payload(candidate)

    @staticmethod
    def _protocol_message_from_payload(candidate: Any) -> A2AProtocolMessage | None:
        if not isinstance(candidate, dict):
            return None
        try:
            return A2AProtocolMessage.model_validate(candidate)
        except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return None

    def _history_messages(self) -> list[A2AProtocolMessage]:
        history: list[A2AProtocolMessage] = []
        raw_history = self.payload.get("a2a_history")
        if isinstance(raw_history, list):
            for entry in raw_history:
                message = self._protocol_message_from_payload(entry)
                if message is not None:
                    if message.context_id is None or message.task_id != self.task_id:
                        message = message.model_copy(
                            update={
                                "context_id": message.context_id or self.context_id,
                                "task_id": self.task_id,
                            }
                        )
                    history.append(message)
        history.append(self.request_message())
        return history

    def status_message(self) -> A2AProtocolMessage:
        return A2AProtocolMessage(
            messageId=f"{self.message_id}_status",
            contextId=self.context_id,
            taskId=self.task_id,
            role=A2AMessageRole.AGENT,
            parts=[A2APart(text=self.task, mediaType="text/plain")],
            metadata={
                "from_agent": self.to_agent,
                "to_agent": self.from_agent,
                "queue_status": self.status,
                "status_updated_at": self.effective_status_timestamp,
            },
        )

    def response_artifacts(self, result: dict[str, Any] | None = None) -> list[A2AArtifact]:
        if not result:
            return []
        return [
            A2AArtifact(
                artifactId=f"artifact_{self.message_id}",
                name=f"Result for {self.task}",
                parts=[A2APart(data=result, mediaType="application/json")],
                metadata={"message_id": self.message_id},
            )
        ]

    def to_task(self, *, result: dict[str, Any] | None = None) -> A2ATask:
        return A2ATask(
            id=self.task_id,
            contextId=self.context_id,
            status=A2ATaskStatus(
                state=self.task_state(),
                message=self.status_message(),
                timestamp=self.effective_status_timestamp,
            ),
            artifacts=self.response_artifacts(result=result) or None,
            history=self._history_messages(),
            metadata={
                "message_id": self.message_id,
                "from_agent": self.from_agent,
                "to_agent": self.to_agent,
                "ttl_seconds": self.ttl_seconds,
                "attempt": self.attempt,
                "queue_status": self.status,
                "status_updated_at": self.effective_status_timestamp,
            },
        )


class A2AConsumeResult(A2ABaseModel):
    message: A2AMessage | None = None
    reason: str = ""

    @property
    def task(self) -> A2ATask | None:
        if self.message is None:
            return None
        return self.message.to_task()


class A2AConsumeBatchResult(A2ABaseModel):
    messages: list[A2AMessage] = Field(default_factory=list)
    reason: str = ""

    @property
    def tasks(self) -> list[A2ATask]:
        return [msg.to_task() for msg in self.messages]
