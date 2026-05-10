"""Register Microsoft Teams capabilities as governed kernel tools."""

from __future__ import annotations

import logging
import time
from typing import Any

from brain.config import Settings, get_settings
from brain.connectors.teams import TeamsConnector
from brain.kernel.contracts import SafetyClass, ToolArgSchema, ToolReturnSchema, ToolSpec
from brain.kernel.tooling.registry import ToolRegistry
from brain.plugins import get_default_plugin_registry, plugin_enabled
from brain.state.event_log import EventLog

from .bridge_utils import redact_args, resolve_entity
from .planner_tools import planner_tool_specs

logger = logging.getLogger(__name__)


class TeamsRegistryBridge:
    """Register Teams Graph operations as ToolSpecs."""

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        settings: Settings | None = None,
        event_log: EventLog | None = None,
        connector: TeamsConnector | None = None,
    ) -> None:
        self._registry = registry
        self._settings = settings or get_settings()
        self._event_log = event_log
        self._connector = connector or TeamsConnector.from_settings(self._settings.connectors.teams)

    def register_all(self) -> None:
        manifest = get_default_plugin_registry().get("teams")
        if manifest is not None and not plugin_enabled(manifest, settings=self._settings):
            logger.info("Teams plugin disabled; skipping Teams tool registration")
            return
        for spec, fn in self._tool_specs():
            self._registry.register(spec, fn, check_fn=self._connector.is_configured)
            logger.debug("Teams: registered tool %s", spec.tool_id)

    def _tool_specs(self) -> list[tuple[ToolSpec, Any]]:
        common = {
            "returns_schema": ToolReturnSchema(
                type="object",
                description="Microsoft Graph response payload.",
            ),
            "emit_trace": True,
            "emit_metric": True,
            "max_retries": 1,
            "timeout_ms": 30_000,
        }
        return [
            (
                ToolSpec(
                    tool_id="teams.profile.get",
                    name="Get Teams Profile",
                    description="Read the signed-in Microsoft Graph user profile.",
                    safety_class=SafetyClass.NETWORK,
                    idempotent=True,
                    args_schema=[],
                    metadata=_metadata("network_read", approval_required=False),
                    **common,
                ),
                self._logged("teams.profile.get", lambda **_: self._connector.get_profile()),
            ),
            (
                ToolSpec(
                    tool_id="teams.chats.list",
                    name="List Teams Chats",
                    description="List recent Teams chats visible to the signed-in user.",
                    safety_class=SafetyClass.NETWORK,
                    idempotent=True,
                    args_schema=[
                        ToolArgSchema(
                            name="limit",
                            type="integer",
                            required=False,
                            description="Maximum chats to return.",
                            default=20,
                        )
                    ],
                    metadata=_metadata("network_read", approval_required=False),
                    **common,
                ),
                self._logged(
                    "teams.chats.list",
                    lambda limit=20, **_: self._connector.list_chats(limit=limit),
                ),
            ),
            (
                ToolSpec(
                    tool_id="teams.chat.messages.list",
                    name="List Teams Chat Messages",
                    description="Read recent messages from one Teams chat.",
                    safety_class=SafetyClass.NETWORK,
                    idempotent=True,
                    args_schema=[
                        ToolArgSchema(
                            name="chat_id",
                            type="string",
                            required=True,
                            description="Microsoft Teams chat ID.",
                        ),
                        ToolArgSchema(
                            name="limit",
                            type="integer",
                            required=False,
                            description="Maximum messages to return.",
                            default=20,
                        ),
                    ],
                    metadata=_metadata("network_read", approval_required=False),
                    **common,
                ),
                self._logged(
                    "teams.chat.messages.list",
                    lambda chat_id, limit=20, **_: self._connector.list_chat_messages(
                        chat_id=chat_id,
                        limit=limit,
                    ),
                ),
            ),
            (
                ToolSpec(
                    tool_id="teams.chat.message.get",
                    name="Get Teams Chat Message",
                    description="Fetch one Teams chat message by ID.",
                    safety_class=SafetyClass.NETWORK,
                    idempotent=True,
                    args_schema=[
                        ToolArgSchema(
                            name="chat_id",
                            type="string",
                            required=True,
                            description="Microsoft Teams chat ID.",
                        ),
                        ToolArgSchema(
                            name="message_id",
                            type="string",
                            required=True,
                            description="Microsoft Teams chat message ID.",
                        ),
                    ],
                    metadata=_metadata("network_read", approval_required=False),
                    **common,
                ),
                self._logged(
                    "teams.chat.message.get",
                    lambda chat_id, message_id, **_: self._connector.get_chat_message(
                        chat_id=chat_id,
                        message_id=message_id,
                    ),
                ),
            ),
            (
                ToolSpec(
                    tool_id="teams.chat.message.send",
                    name="Send Teams Chat Message",
                    description="Post a message to an existing Teams chat.",
                    safety_class=SafetyClass.DESTRUCTIVE,
                    idempotent=False,
                    args_schema=[
                        ToolArgSchema(
                            name="chat_id",
                            type="string",
                            required=True,
                            description="Microsoft Teams chat ID.",
                        ),
                        ToolArgSchema(
                            name="text",
                            type="string",
                            required=True,
                            description="Plain text message to post.",
                        ),
                    ],
                    requires_permission=["teams.chat.write"],
                    metadata=_metadata("external_write", approval_required=True),
                    **common,
                ),
                self._logged(
                    "teams.chat.message.send",
                    lambda chat_id, text, **_: self._connector.send_chat_message(
                        chat_id=chat_id,
                        text=text,
                    ),
                ),
            ),
            (
                ToolSpec(
                    tool_id="teams.joined_teams.list",
                    name="List Joined Teams",
                    description="List Microsoft Teams teams joined by the signed-in user.",
                    safety_class=SafetyClass.NETWORK,
                    idempotent=True,
                    args_schema=[
                        ToolArgSchema(
                            name="limit",
                            type="integer",
                            required=False,
                            description="Maximum teams to return.",
                            default=20,
                        )
                    ],
                    metadata=_metadata("network_read", approval_required=False),
                    **common,
                ),
                self._logged(
                    "teams.joined_teams.list",
                    lambda limit=20, **_: self._connector.list_joined_teams(limit=limit),
                ),
            ),
            (
                ToolSpec(
                    tool_id="teams.team.channels.list",
                    name="List Teams Channels",
                    description="List channels for one Microsoft Teams team.",
                    safety_class=SafetyClass.NETWORK,
                    idempotent=True,
                    args_schema=[
                        ToolArgSchema(
                            name="team_id",
                            type="string",
                            required=True,
                            description="Microsoft Teams team ID.",
                        ),
                        ToolArgSchema(
                            name="limit",
                            type="integer",
                            required=False,
                            description="Maximum channels to return.",
                            default=50,
                        ),
                    ],
                    metadata=_metadata("network_read", approval_required=False),
                    **common,
                ),
                self._logged(
                    "teams.team.channels.list",
                    lambda team_id, limit=50, **_: self._connector.list_channels(
                        team_id=team_id,
                        limit=limit,
                    ),
                ),
            ),
            (
                ToolSpec(
                    tool_id="teams.channel.messages.list",
                    name="List Teams Channel Messages",
                    description="Read recent messages from one Microsoft Teams channel.",
                    safety_class=SafetyClass.NETWORK,
                    idempotent=True,
                    args_schema=[
                        ToolArgSchema(
                            name="team_id",
                            type="string",
                            required=True,
                            description="Microsoft Teams team ID.",
                        ),
                        ToolArgSchema(
                            name="channel_id",
                            type="string",
                            required=True,
                            description="Microsoft Teams channel ID.",
                        ),
                        ToolArgSchema(
                            name="limit",
                            type="integer",
                            required=False,
                            description="Maximum messages to return.",
                            default=20,
                        ),
                    ],
                    metadata=_metadata("network_read", approval_required=False),
                    **common,
                ),
                self._logged(
                    "teams.channel.messages.list",
                    lambda team_id, channel_id, limit=20, **_: (
                        self._connector.list_channel_messages(
                            team_id=team_id,
                            channel_id=channel_id,
                            limit=limit,
                        )
                    ),
                ),
            ),
            (
                ToolSpec(
                    tool_id="teams.channel.message.replies.list",
                    name="List Teams Channel Message Replies",
                    description="Read replies under one Microsoft Teams channel message.",
                    safety_class=SafetyClass.NETWORK,
                    idempotent=True,
                    args_schema=[
                        ToolArgSchema(
                            name="team_id",
                            type="string",
                            required=True,
                            description="Microsoft Teams team ID.",
                        ),
                        ToolArgSchema(
                            name="channel_id",
                            type="string",
                            required=True,
                            description="Microsoft Teams channel ID.",
                        ),
                        ToolArgSchema(
                            name="message_id",
                            type="string",
                            required=True,
                            description="Microsoft Teams channel message ID.",
                        ),
                        ToolArgSchema(
                            name="limit",
                            type="integer",
                            required=False,
                            description="Maximum replies to return.",
                            default=20,
                        ),
                    ],
                    metadata=_metadata("network_read", approval_required=False),
                    **common,
                ),
                self._logged(
                    "teams.channel.message.replies.list",
                    lambda team_id, channel_id, message_id, limit=20, **_: (
                        self._connector.list_channel_message_replies(
                            team_id=team_id,
                            channel_id=channel_id,
                            message_id=message_id,
                            limit=limit,
                        )
                    ),
                ),
            ),
            (
                ToolSpec(
                    tool_id="teams.channel.message.get",
                    name="Get Teams Channel Message",
                    description="Fetch one Microsoft Teams channel message by ID.",
                    safety_class=SafetyClass.NETWORK,
                    idempotent=True,
                    args_schema=[
                        ToolArgSchema(
                            name="team_id",
                            type="string",
                            required=True,
                            description="Microsoft Teams team ID.",
                        ),
                        ToolArgSchema(
                            name="channel_id",
                            type="string",
                            required=True,
                            description="Microsoft Teams channel ID.",
                        ),
                        ToolArgSchema(
                            name="message_id",
                            type="string",
                            required=True,
                            description="Microsoft Teams channel message ID.",
                        ),
                    ],
                    metadata=_metadata("network_read", approval_required=False),
                    **common,
                ),
                self._logged(
                    "teams.channel.message.get",
                    lambda team_id, channel_id, message_id, **_: (
                        self._connector.get_channel_message(
                            team_id=team_id,
                            channel_id=channel_id,
                            message_id=message_id,
                        )
                    ),
                ),
            ),
            (
                ToolSpec(
                    tool_id="teams.channel.message.send",
                    name="Send Teams Channel Message",
                    description="Post a message to a Microsoft Teams channel.",
                    safety_class=SafetyClass.DESTRUCTIVE,
                    idempotent=False,
                    args_schema=[
                        ToolArgSchema(
                            name="team_id",
                            type="string",
                            required=True,
                            description="Microsoft Teams team ID.",
                        ),
                        ToolArgSchema(
                            name="channel_id",
                            type="string",
                            required=True,
                            description="Microsoft Teams channel ID.",
                        ),
                        ToolArgSchema(
                            name="text",
                            type="string",
                            required=True,
                            description="Plain text message to post.",
                        ),
                    ],
                    requires_permission=["teams.channel.write"],
                    metadata=_metadata("external_write", approval_required=True),
                    **common,
                ),
                self._logged(
                    "teams.channel.message.send",
                    lambda team_id, channel_id, text, **_: self._connector.send_channel_message(
                        team_id=team_id,
                        channel_id=channel_id,
                        text=text,
                    ),
                ),
            ),
            (
                ToolSpec(
                    tool_id="teams.channel.message.reply.send",
                    name="Send Teams Channel Message Reply",
                    description="Post a reply under a Microsoft Teams channel message.",
                    safety_class=SafetyClass.DESTRUCTIVE,
                    idempotent=False,
                    args_schema=[
                        ToolArgSchema(
                            name="team_id",
                            type="string",
                            required=True,
                            description="Microsoft Teams team ID.",
                        ),
                        ToolArgSchema(
                            name="channel_id",
                            type="string",
                            required=True,
                            description="Microsoft Teams channel ID.",
                        ),
                        ToolArgSchema(
                            name="message_id",
                            type="string",
                            required=True,
                            description="Microsoft Teams channel message ID.",
                        ),
                        ToolArgSchema(
                            name="text",
                            type="string",
                            required=True,
                            description="Plain text reply to post.",
                        ),
                    ],
                    requires_permission=["teams.channel.write"],
                    metadata=_metadata("external_write", approval_required=True),
                    **common,
                ),
                self._logged(
                    "teams.channel.message.reply.send",
                    lambda team_id, channel_id, message_id, text, **_: (
                        self._connector.reply_to_channel_message(
                            team_id=team_id,
                            channel_id=channel_id,
                            message_id=message_id,
                            text=text,
                        )
                    ),
                ),
            ),
            (
                ToolSpec(
                    tool_id="teams.users.resolve",
                    name="Resolve Teams Users",
                    description="Resolve Microsoft Entra users by name or email prefix.",
                    safety_class=SafetyClass.NETWORK,
                    idempotent=True,
                    args_schema=[
                        ToolArgSchema(
                            name="query",
                            type="string",
                            required=True,
                            description="Display name, email, or user principal prefix.",
                        ),
                        ToolArgSchema(
                            name="limit",
                            type="integer",
                            required=False,
                            description="Maximum users to return.",
                            default=10,
                        ),
                    ],
                    metadata=_metadata("network_read", approval_required=False),
                    **common,
                ),
                self._logged(
                    "teams.users.resolve",
                    lambda query, limit=10, **_: self._connector.resolve_users(
                        query=query,
                        limit=limit,
                    ),
                ),
            ),
            (
                ToolSpec(
                    tool_id="teams.entities.resolve",
                    name="Resolve Teams Entities",
                    description="Resolve joined teams, channels, and chats by visible names.",
                    safety_class=SafetyClass.NETWORK,
                    idempotent=True,
                    args_schema=[
                        ToolArgSchema(
                            name="kind",
                            type="string",
                            required=True,
                            description="Entity kind: team, channel, or chat.",
                        ),
                        ToolArgSchema(
                            name="query",
                            type="string",
                            required=True,
                            description="Name or visible text to match.",
                        ),
                        ToolArgSchema(
                            name="team_id",
                            type="string",
                            required=False,
                            description="Team ID, required for channel resolution.",
                            default="",
                        ),
                    ],
                    metadata=_metadata("network_read", approval_required=False),
                    **common,
                ),
                self._logged(
                    "teams.entities.resolve",
                    lambda kind, query, team_id="", **_: resolve_entity(
                        self._connector,
                        kind=kind,
                        query=query,
                        team_id=team_id,
                    ),
                ),
            ),
            *planner_tool_specs(
                self._connector,
                self._logged,
                common,
                lambda side_effect: _metadata(
                    side_effect,
                    approval_required=side_effect != "network_read",
                ),
            ),
        ]

    def _logged(self, tool_id: str, fn: Any) -> Any:
        event_log = self._event_log

        def _invoke(**kwargs: Any) -> dict[str, Any]:
            start = time.monotonic()
            payload = fn(**kwargs)
            latency_ms = int((time.monotonic() - start) * 1000)
            if payload.get("error"):
                raise RuntimeError(str(payload.get("error")))
            if event_log is not None:
                event_log.log_event(
                    event_type="teams.tool.invoked",
                    actor="agent",
                    inputs={"tool_id": tool_id, "args": redact_args(kwargs)},
                    outputs={
                        "status_code": payload.get("status_code"),
                        "has_json": payload.get("json") is not None,
                    },
                    status="completed",
                    latency_ms=latency_ms,
                    metadata={
                        "adapter_kind": "teams",
                        "transport_mode": "microsoft_graph",
                        "tool_name": tool_id,
                    },
                )
            return payload

        return _invoke


def _metadata(side_effect: str, *, approval_required: bool) -> dict[str, Any]:
    return {
        "plugin_id": "teams",
        "adapter_kind": "teams",
        "transport_mode": "microsoft_graph",
        "side_effect_level": side_effect,
        "approval_required": approval_required,
    }
