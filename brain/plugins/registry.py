"""Built-in plugin registry and lookup helpers."""

from __future__ import annotations

from brain.kernel.contracts import SafetyClass

from .models import (
    PluginCapability,
    PluginCapabilityKind,
    PluginManifest,
    PluginSideEffect,
)


class PluginRegistry:
    """In-memory registry of plugin manifests.

    This intentionally stores metadata only. Runtime execution still flows
    through connectors, MCP, skills, or the kernel tool registry.
    """

    def __init__(self, manifests: list[PluginManifest] | None = None) -> None:
        self._manifests: dict[str, PluginManifest] = {}
        for manifest in manifests or []:
            self.register(manifest)

    def register(self, manifest: PluginManifest) -> None:
        self._manifests[manifest.plugin_id] = manifest

    def get(self, plugin_id: str) -> PluginManifest | None:
        return self._manifests.get(_normalize_id(plugin_id))

    def list(self, *, category: str | None = None) -> list[PluginManifest]:
        manifests = sorted(self._manifests.values(), key=lambda item: item.plugin_id)
        if not category:
            return manifests
        needle = category.strip().casefold()
        return [
            manifest
            for manifest in manifests
            if needle in {item.casefold() for item in manifest.categories}
        ]

    def capabilities(self, *, plugin_id: str | None = None) -> list[PluginCapability]:
        if plugin_id:
            manifest = self.get(plugin_id)
            return list(manifest.capabilities) if manifest else []
        rows: list[PluginCapability] = []
        for manifest in self.list():
            rows.extend(manifest.capabilities)
        return rows


def first_party_plugin_manifests() -> list[PluginManifest]:
    return [_teams_manifest()]


def get_default_plugin_registry() -> PluginRegistry:
    return PluginRegistry(first_party_plugin_manifests())


def _normalize_id(value: str) -> str:
    return value.strip().casefold().replace("_", "-")


def _teams_manifest() -> PluginManifest:
    token_env = "TEAMS_GRAPH_TOKEN"
    return PluginManifest(
        plugin_id="teams",
        name="Microsoft Teams",
        version="0.1.0",
        provider="microsoft",
        description=(
            "Microsoft Teams plugin with Graph-backed background reads/writes and "
            "a Bot Framework adapter for conversational inbound turns."
        ),
        source="builtin",
        categories=[
            "connector",
            "workplace",
            "microsoft-365",
            "chat",
            "channels",
            "planner",
            "tasks",
            "bot",
            "conversation-adapter",
        ],
        setup_hint=(
            "Use sb teams device-login for Graph reads/writes. For conversational Teams "
            "ingress, enable channels.teams in the gateway config and expose its "
            "/api/messages endpoint through Azure Bot Service or a trusted tunnel."
        ),
        capabilities=[
            PluginCapability(
                capability_id="teams.bot.inbound",
                name="Receive Teams Bot Activities",
                description=(
                    "Accept Bot Framework message activities, normalize Teams context, "
                    "and route the turn through the gateway runtime."
                ),
                kind=PluginCapabilityKind.CONNECTOR,
                safety_class=SafetyClass.NETWORK,
                side_effect=PluginSideEffect.LOCAL_WRITE,
                metadata={
                    "endpoint": "/api/messages",
                    "gateway_channel": "teams",
                    "stores": ["conversation_reference"],
                    "adapter": "gateway_channel",
                    "outbound_sender": "bot_connector",
                },
            ),
            PluginCapability(
                capability_id="teams.bot.conversation_reference.store",
                name="Store Teams Conversation References",
                description=(
                    "Persist Bot Framework conversation references so later workflows "
                    "can send proactive Teams replies."
                ),
                kind=PluginCapabilityKind.RESOURCE,
                safety_class=SafetyClass.READ_ONLY,
                side_effect=PluginSideEffect.LOCAL_WRITE,
                metadata={
                    "path": "state/teams/conversation_references.json",
                    "purpose": "proactive_messaging",
                },
            ),
            PluginCapability(
                capability_id="teams.profile.read",
                name="Read Teams Profile",
                description="Read the signed-in Microsoft Graph user profile.",
                kind=PluginCapabilityKind.KERNEL_TOOL,
                safety_class=SafetyClass.NETWORK,
                side_effect=PluginSideEffect.NETWORK_READ,
                tool_id="teams.profile.get",
                requires_env=[token_env],
            ),
            PluginCapability(
                capability_id="teams.chats.list",
                name="List Teams Chats",
                description="List recent Teams chats visible to the signed-in user.",
                kind=PluginCapabilityKind.KERNEL_TOOL,
                safety_class=SafetyClass.NETWORK,
                side_effect=PluginSideEffect.NETWORK_READ,
                tool_id="teams.chats.list",
                requires_env=[token_env],
            ),
            PluginCapability(
                capability_id="teams.chat.messages.list",
                name="List Teams Chat Messages",
                description="Read recent messages from one Teams chat.",
                kind=PluginCapabilityKind.KERNEL_TOOL,
                safety_class=SafetyClass.NETWORK,
                side_effect=PluginSideEffect.NETWORK_READ,
                tool_id="teams.chat.messages.list",
                requires_env=[token_env],
            ),
            PluginCapability(
                capability_id="teams.chat.message.get",
                name="Get Teams Chat Message",
                description="Fetch one Teams chat message by ID.",
                kind=PluginCapabilityKind.KERNEL_TOOL,
                safety_class=SafetyClass.NETWORK,
                side_effect=PluginSideEffect.NETWORK_READ,
                tool_id="teams.chat.message.get",
                requires_env=[token_env],
            ),
            PluginCapability(
                capability_id="teams.chat.message.send",
                name="Send Teams Chat Message",
                description="Post a message to an existing Teams chat.",
                kind=PluginCapabilityKind.KERNEL_TOOL,
                safety_class=SafetyClass.DESTRUCTIVE,
                side_effect=PluginSideEffect.EXTERNAL_WRITE,
                tool_id="teams.chat.message.send",
                requires_env=[token_env],
                metadata={"approval_reason": "Posts content to an external chat."},
            ),
            PluginCapability(
                capability_id="teams.joined_teams.list",
                name="List Joined Teams",
                description="List Microsoft Teams teams joined by the signed-in user.",
                kind=PluginCapabilityKind.KERNEL_TOOL,
                safety_class=SafetyClass.NETWORK,
                side_effect=PluginSideEffect.NETWORK_READ,
                tool_id="teams.joined_teams.list",
                requires_env=[token_env],
            ),
            PluginCapability(
                capability_id="teams.team.channels.list",
                name="List Teams Channels",
                description="List channels for one Microsoft Teams team.",
                kind=PluginCapabilityKind.KERNEL_TOOL,
                safety_class=SafetyClass.NETWORK,
                side_effect=PluginSideEffect.NETWORK_READ,
                tool_id="teams.team.channels.list",
                requires_env=[token_env],
            ),
            PluginCapability(
                capability_id="teams.channel.messages.list",
                name="List Teams Channel Messages",
                description="Read recent messages from one Microsoft Teams channel.",
                kind=PluginCapabilityKind.KERNEL_TOOL,
                safety_class=SafetyClass.NETWORK,
                side_effect=PluginSideEffect.NETWORK_READ,
                tool_id="teams.channel.messages.list",
                requires_env=[token_env],
            ),
            PluginCapability(
                capability_id="teams.channel.message.get",
                name="Get Teams Channel Message",
                description="Fetch one Microsoft Teams channel message by ID.",
                kind=PluginCapabilityKind.KERNEL_TOOL,
                safety_class=SafetyClass.NETWORK,
                side_effect=PluginSideEffect.NETWORK_READ,
                tool_id="teams.channel.message.get",
                requires_env=[token_env],
            ),
            PluginCapability(
                capability_id="teams.channel.message.replies.list",
                name="List Teams Channel Message Replies",
                description="Read replies under one Microsoft Teams channel message.",
                kind=PluginCapabilityKind.KERNEL_TOOL,
                safety_class=SafetyClass.NETWORK,
                side_effect=PluginSideEffect.NETWORK_READ,
                tool_id="teams.channel.message.replies.list",
                requires_env=[token_env],
            ),
            PluginCapability(
                capability_id="teams.channel.message.send",
                name="Send Teams Channel Message",
                description="Post a message to a Microsoft Teams channel.",
                kind=PluginCapabilityKind.KERNEL_TOOL,
                safety_class=SafetyClass.DESTRUCTIVE,
                side_effect=PluginSideEffect.EXTERNAL_WRITE,
                tool_id="teams.channel.message.send",
                requires_env=[token_env],
                metadata={"approval_reason": "Posts content to an external channel."},
            ),
            PluginCapability(
                capability_id="teams.channel.message.reply.send",
                name="Send Teams Channel Message Reply",
                description="Post a reply under a Microsoft Teams channel message.",
                kind=PluginCapabilityKind.KERNEL_TOOL,
                safety_class=SafetyClass.DESTRUCTIVE,
                side_effect=PluginSideEffect.EXTERNAL_WRITE,
                tool_id="teams.channel.message.reply.send",
                requires_env=[token_env],
                metadata={"approval_reason": "Posts a reply to an external channel thread."},
            ),
            PluginCapability(
                capability_id="teams.planner.plans.list",
                name="List Planner Plans",
                description="List Planner plans owned by one Microsoft 365 group or team.",
                kind=PluginCapabilityKind.KERNEL_TOOL,
                safety_class=SafetyClass.NETWORK,
                side_effect=PluginSideEffect.NETWORK_READ,
                tool_id="teams.planner.plans.list",
                requires_env=[token_env],
                metadata={"graph_permissions": ["Tasks.Read"]},
            ),
            PluginCapability(
                capability_id="teams.planner.buckets.list",
                name="List Planner Buckets",
                description="List Planner buckets for one plan.",
                kind=PluginCapabilityKind.KERNEL_TOOL,
                safety_class=SafetyClass.NETWORK,
                side_effect=PluginSideEffect.NETWORK_READ,
                tool_id="teams.planner.buckets.list",
                requires_env=[token_env],
                metadata={"graph_permissions": ["Tasks.Read"]},
            ),
            PluginCapability(
                capability_id="teams.planner.tasks.list",
                name="List Planner Tasks",
                description="List Planner tasks for one plan.",
                kind=PluginCapabilityKind.KERNEL_TOOL,
                safety_class=SafetyClass.NETWORK,
                side_effect=PluginSideEffect.NETWORK_READ,
                tool_id="teams.planner.tasks.list",
                requires_env=[token_env],
                metadata={"graph_permissions": ["Tasks.Read"]},
            ),
            PluginCapability(
                capability_id="teams.planner.task.get",
                name="Get Planner Task",
                description="Fetch one Microsoft Planner task by ID.",
                kind=PluginCapabilityKind.KERNEL_TOOL,
                safety_class=SafetyClass.NETWORK,
                side_effect=PluginSideEffect.NETWORK_READ,
                tool_id="teams.planner.task.get",
                requires_env=[token_env],
                metadata={"graph_permissions": ["Tasks.Read"]},
            ),
            PluginCapability(
                capability_id="teams.planner.task.details.get",
                name="Get Planner Task Details",
                description="Fetch one Microsoft Planner task details object.",
                kind=PluginCapabilityKind.KERNEL_TOOL,
                safety_class=SafetyClass.NETWORK,
                side_effect=PluginSideEffect.NETWORK_READ,
                tool_id="teams.planner.task.details.get",
                requires_env=[token_env],
                metadata={"graph_permissions": ["Tasks.Read"]},
            ),
            PluginCapability(
                capability_id="teams.planner.task.create",
                name="Create Planner Task",
                description="Create a task in one Microsoft Planner plan bucket.",
                kind=PluginCapabilityKind.KERNEL_TOOL,
                safety_class=SafetyClass.DESTRUCTIVE,
                side_effect=PluginSideEffect.EXTERNAL_WRITE,
                tool_id="teams.planner.task.create",
                requires_env=[token_env],
                metadata={
                    "approval_reason": "Creates a task in an external Planner board.",
                    "graph_permissions": ["Tasks.ReadWrite"],
                },
            ),
            PluginCapability(
                capability_id="teams.planner.task.update",
                name="Update Planner Task",
                description="Update a Microsoft Planner task using an ETag-safe write.",
                kind=PluginCapabilityKind.KERNEL_TOOL,
                safety_class=SafetyClass.DESTRUCTIVE,
                side_effect=PluginSideEffect.EXTERNAL_WRITE,
                tool_id="teams.planner.task.update",
                requires_env=[token_env],
                metadata={
                    "approval_reason": "Updates a task in an external Planner board.",
                    "graph_permissions": ["Tasks.ReadWrite"],
                },
            ),
            PluginCapability(
                capability_id="teams.planner.task.delete",
                name="Delete Planner Task",
                description="Delete a Microsoft Planner task using an ETag-safe write.",
                kind=PluginCapabilityKind.KERNEL_TOOL,
                safety_class=SafetyClass.DESTRUCTIVE,
                side_effect=PluginSideEffect.EXTERNAL_WRITE,
                tool_id="teams.planner.task.delete",
                requires_env=[token_env],
                metadata={
                    "approval_reason": "Deletes a task from an external Planner board.",
                    "graph_permissions": ["Tasks.ReadWrite"],
                },
            ),
            PluginCapability(
                capability_id="teams.planner.task.details.update",
                name="Update Planner Task Details",
                description="Update Planner task details using an ETag-safe write.",
                kind=PluginCapabilityKind.KERNEL_TOOL,
                safety_class=SafetyClass.DESTRUCTIVE,
                side_effect=PluginSideEffect.EXTERNAL_WRITE,
                tool_id="teams.planner.task.details.update",
                requires_env=[token_env],
                metadata={
                    "approval_reason": "Updates details on a task in an external Planner board.",
                    "graph_permissions": ["Tasks.ReadWrite"],
                },
            ),
            PluginCapability(
                capability_id="teams.users.resolve",
                name="Resolve Teams Users",
                description="Resolve Microsoft Entra users by name or email prefix.",
                kind=PluginCapabilityKind.KERNEL_TOOL,
                safety_class=SafetyClass.NETWORK,
                side_effect=PluginSideEffect.NETWORK_READ,
                tool_id="teams.users.resolve",
                requires_env=[token_env],
                metadata={"graph_permissions": ["User.ReadBasic.All"]},
            ),
            PluginCapability(
                capability_id="teams.entities.resolve",
                name="Resolve Teams Entities",
                description="Resolve joined teams, channels, and chats by visible names.",
                kind=PluginCapabilityKind.KERNEL_TOOL,
                safety_class=SafetyClass.NETWORK,
                side_effect=PluginSideEffect.NETWORK_READ,
                tool_id="teams.entities.resolve",
                requires_env=[token_env],
            ),
        ],
        metadata={"auth_provider": "microsoft_graph"},
    )
