"""Tests for first-party plugin manifest registry."""

from __future__ import annotations

from brain.kernel.contracts import SafetyClass
from brain.plugins import PluginSideEffect, get_default_plugin_registry


def test_default_registry_includes_teams_plugin() -> None:
    registry = get_default_plugin_registry()
    manifest = registry.get("teams")

    assert manifest is not None
    assert manifest.provider == "microsoft"
    assert {item.tool_id for item in manifest.capabilities} >= {
        "teams.profile.get",
        "teams.chats.list",
        "teams.chat.messages.list",
        "teams.chat.message.get",
        "teams.chat.message.send",
        "teams.joined_teams.list",
        "teams.team.channels.list",
        "teams.channel.messages.list",
        "teams.channel.message.get",
        "teams.channel.message.replies.list",
        "teams.channel.message.send",
        "teams.channel.message.reply.send",
        "teams.planner.plans.list",
        "teams.planner.buckets.list",
        "teams.planner.tasks.list",
        "teams.planner.task.get",
        "teams.planner.task.details.get",
        "teams.planner.task.create",
        "teams.planner.task.update",
        "teams.planner.task.delete",
        "teams.planner.task.details.update",
        "teams.users.resolve",
        "teams.entities.resolve",
    }
    assert {item.capability_id for item in manifest.capabilities} >= {
        "teams.bot.inbound",
        "teams.bot.conversation_reference.store",
    }


def test_teams_send_capability_is_external_write_and_approval_gated() -> None:
    manifest = get_default_plugin_registry().get("teams")
    assert manifest is not None

    send = next(item for item in manifest.capabilities if item.tool_id == "teams.chat.message.send")

    assert send.side_effect == PluginSideEffect.EXTERNAL_WRITE
    assert send.safety_class == SafetyClass.DESTRUCTIVE
    assert send.approval_required is True
    assert "TEAMS_GRAPH_TOKEN" in send.requires_env


def test_teams_channel_send_capability_is_external_write_and_approval_gated() -> None:
    manifest = get_default_plugin_registry().get("teams")
    assert manifest is not None

    send = next(
        item for item in manifest.capabilities if item.tool_id == "teams.channel.message.send"
    )

    assert send.side_effect == PluginSideEffect.EXTERNAL_WRITE
    assert send.safety_class == SafetyClass.DESTRUCTIVE
    assert send.approval_required is True
    assert "external channel" in send.metadata["approval_reason"]


def test_teams_channel_reply_send_capability_is_external_write_and_approval_gated() -> None:
    manifest = get_default_plugin_registry().get("teams")
    assert manifest is not None

    send = next(
        item for item in manifest.capabilities if item.tool_id == "teams.channel.message.reply.send"
    )

    assert send.side_effect == PluginSideEffect.EXTERNAL_WRITE
    assert send.safety_class == SafetyClass.DESTRUCTIVE
    assert send.approval_required is True
    assert "external channel thread" in send.metadata["approval_reason"]


def test_teams_planner_task_create_is_external_write_and_approval_gated() -> None:
    manifest = get_default_plugin_registry().get("teams")
    assert manifest is not None

    create = next(
        item for item in manifest.capabilities if item.tool_id == "teams.planner.task.create"
    )

    assert create.side_effect == PluginSideEffect.EXTERNAL_WRITE
    assert create.safety_class == SafetyClass.DESTRUCTIVE
    assert create.approval_required is True
    assert create.metadata["graph_permissions"] == ["Tasks.ReadWrite"]


def test_teams_planner_update_delete_are_external_write_and_approval_gated() -> None:
    manifest = get_default_plugin_registry().get("teams")
    assert manifest is not None

    by_tool = {item.tool_id: item for item in manifest.capabilities}

    for tool_id in (
        "teams.planner.task.update",
        "teams.planner.task.delete",
        "teams.planner.task.details.update",
    ):
        capability = by_tool[tool_id]
        assert capability.side_effect == PluginSideEffect.EXTERNAL_WRITE
        assert capability.safety_class == SafetyClass.DESTRUCTIVE
        assert capability.approval_required is True
        assert capability.metadata["graph_permissions"] == ["Tasks.ReadWrite"]
