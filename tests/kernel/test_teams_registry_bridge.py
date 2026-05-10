"""Tests for Teams kernel tool registration."""

from __future__ import annotations

from typing import Any

from brain.config import get_settings
from brain.integrations.teams import TeamsRegistryBridge
from brain.kernel import RunContext
from brain.kernel.contracts import SafetyClass, ToolErrorCode
from brain.kernel.tooling.executor import ToolExecutor
from brain.kernel.tooling.permissions import ToolPolicy
from brain.kernel.tooling.registry import ToolRegistry
from brain.plugins import PluginStateStore, get_default_plugin_registry


class _FakeTeamsConnector:
    def __init__(self, configured: bool = True) -> None:
        self.configured = configured

    def is_configured(self) -> bool:
        return self.configured

    def get_profile(self) -> dict[str, Any]:
        return {"status_code": 200, "json": {"displayName": "A User"}}

    def list_chats(self, *, limit: int = 20) -> dict[str, Any]:
        return {"status_code": 200, "json": {"value": [{"id": "chat1"}], "limit": limit}}

    def list_chat_messages(self, chat_id: str, *, limit: int = 20) -> dict[str, Any]:
        return {"status_code": 200, "json": {"value": [{"chatId": chat_id}], "limit": limit}}

    def get_chat_message(self, chat_id: str, message_id: str) -> dict[str, Any]:
        return {"status_code": 200, "json": {"chatId": chat_id, "id": message_id}}

    def send_chat_message(self, chat_id: str, text: str) -> dict[str, Any]:
        return {"status_code": 201, "json": {"chatId": chat_id, "text": text}}

    def list_joined_teams(self, *, limit: int = 20) -> dict[str, Any]:
        return {"status_code": 200, "json": {"value": [{"id": "team1"}], "limit": limit}}

    def list_channels(self, team_id: str, *, limit: int = 50) -> dict[str, Any]:
        return {"status_code": 200, "json": {"value": [{"teamId": team_id}], "limit": limit}}

    def list_channel_messages(
        self,
        team_id: str,
        channel_id: str,
        *,
        limit: int = 20,
    ) -> dict[str, Any]:
        return {
            "status_code": 200,
            "json": {"value": [{"teamId": team_id, "channelId": channel_id}], "limit": limit},
        }

    def get_channel_message(
        self,
        team_id: str,
        channel_id: str,
        message_id: str,
    ) -> dict[str, Any]:
        return {
            "status_code": 200,
            "json": {"teamId": team_id, "channelId": channel_id, "id": message_id},
        }

    def list_channel_message_replies(
        self,
        team_id: str,
        channel_id: str,
        message_id: str,
        *,
        limit: int = 20,
    ) -> dict[str, Any]:
        return {
            "status_code": 200,
            "json": {
                "value": [{"teamId": team_id, "channelId": channel_id, "messageId": message_id}],
                "limit": limit,
            },
        }

    def send_channel_message(self, team_id: str, channel_id: str, text: str) -> dict[str, Any]:
        return {
            "status_code": 201,
            "json": {"teamId": team_id, "channelId": channel_id, "text": text},
        }

    def reply_to_channel_message(
        self,
        team_id: str,
        channel_id: str,
        message_id: str,
        text: str,
    ) -> dict[str, Any]:
        return {
            "status_code": 201,
            "json": {
                "teamId": team_id,
                "channelId": channel_id,
                "messageId": message_id,
                "text": text,
            },
        }

    def list_planner_plans(self, group_id: str) -> dict[str, Any]:
        return {"status_code": 200, "json": {"value": [{"owner": group_id}]}}

    def list_planner_buckets(self, plan_id: str) -> dict[str, Any]:
        return {"status_code": 200, "json": {"value": [{"planId": plan_id}]}}

    def list_planner_tasks(self, plan_id: str) -> dict[str, Any]:
        return {"status_code": 200, "json": {"value": [{"planId": plan_id}]}}

    def get_planner_task(self, task_id: str) -> dict[str, Any]:
        return {"status_code": 200, "json": {"id": task_id}}

    def get_planner_task_details(self, task_id: str) -> dict[str, Any]:
        return {"status_code": 200, "json": {"id": task_id, "description": "Details"}}

    def create_planner_task(
        self,
        plan_id: str,
        bucket_id: str,
        title: str,
        *,
        due_date_time: str = "",
        start_date_time: str = "",
        assignee_user_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        return {
            "status_code": 201,
            "json": {
                "planId": plan_id,
                "bucketId": bucket_id,
                "title": title,
                "dueDateTime": due_date_time,
                "startDateTime": start_date_time,
                "assigneeUserIds": assignee_user_ids or [],
            },
        }

    def update_planner_task(
        self,
        task_id: str,
        *,
        etag: str = "",
        title: str | None = None,
        bucket_id: str | None = None,
        due_date_time: str | None = None,
        start_date_time: str | None = None,
        percent_complete: int | None = None,
        priority: int | None = None,
        assignee_user_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        return {
            "status_code": 200,
            "json": {
                "id": task_id,
                "etag": etag,
                "title": title,
                "bucketId": bucket_id,
                "dueDateTime": due_date_time,
                "startDateTime": start_date_time,
                "percentComplete": percent_complete,
                "priority": priority,
                "assigneeUserIds": assignee_user_ids,
            },
        }

    def delete_planner_task(self, task_id: str, *, etag: str = "") -> dict[str, Any]:
        return {"status_code": 204, "json": {"id": task_id, "etag": etag}}

    def update_planner_task_details(
        self,
        task_id: str,
        *,
        etag: str = "",
        description: str | None = None,
        preview_type: str | None = None,
        checklist_items: list[str] | None = None,
        checklist: dict[str, Any] | None = None,
        references: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {
            "status_code": 200,
            "json": {
                "id": task_id,
                "etag": etag,
                "description": description,
                "previewType": preview_type,
                "checklistItems": checklist_items,
                "checklist": checklist,
                "references": references,
            },
        }

    def resolve_users(self, query: str, *, limit: int = 10) -> dict[str, Any]:
        return {"status_code": 200, "json": {"value": [{"query": query}], "limit": limit}}

    def resolve_joined_teams(self, query: str, *, limit: int = 100) -> dict[str, Any]:
        return {"status_code": 200, "json": {"value": [{"query": query}], "limit": limit}}

    def resolve_channels(self, team_id: str, query: str, *, limit: int = 100) -> dict[str, Any]:
        return {
            "status_code": 200,
            "json": {"value": [{"teamId": team_id, "query": query}], "limit": limit},
        }

    def resolve_chats(self, query: str, *, limit: int = 100) -> dict[str, Any]:
        return {"status_code": 200, "json": {"value": [{"query": query}], "limit": limit}}


def test_teams_bridge_registers_tools_with_safety_metadata(test_env) -> None:
    registry = ToolRegistry()
    TeamsRegistryBridge(registry, connector=_FakeTeamsConnector()).register_all()

    assert registry.get("teams.profile.get").safety_class == SafetyClass.NETWORK
    assert registry.get("teams.chat.message.get").safety_class == SafetyClass.NETWORK
    send = registry.get("teams.chat.message.send")
    assert send is not None
    assert send.safety_class == SafetyClass.DESTRUCTIVE
    assert send.metadata["side_effect_level"] == "external_write"
    channel_send = registry.get("teams.channel.message.send")
    assert channel_send is not None
    assert channel_send.safety_class == SafetyClass.DESTRUCTIVE
    assert channel_send.metadata["side_effect_level"] == "external_write"
    assert registry.is_available("teams.chats.list") is True
    assert registry.is_available("teams.joined_teams.list") is True
    channel_messages = registry.get("teams.channel.messages.list")
    assert channel_messages is not None
    assert channel_messages.safety_class == SafetyClass.NETWORK
    assert channel_messages.metadata["side_effect_level"] == "network_read"
    channel_get = registry.get("teams.channel.message.get")
    assert channel_get is not None
    assert channel_get.safety_class == SafetyClass.NETWORK
    replies = registry.get("teams.channel.message.replies.list")
    assert replies is not None
    assert replies.safety_class == SafetyClass.NETWORK
    assert replies.metadata["side_effect_level"] == "network_read"
    reply_send = registry.get("teams.channel.message.reply.send")
    assert reply_send is not None
    assert reply_send.safety_class == SafetyClass.DESTRUCTIVE
    assert reply_send.metadata["side_effect_level"] == "external_write"
    planner_tasks = registry.get("teams.planner.tasks.list")
    assert planner_tasks is not None
    assert planner_tasks.safety_class == SafetyClass.NETWORK
    planner_get = registry.get("teams.planner.task.get")
    assert planner_get is not None
    assert planner_get.safety_class == SafetyClass.NETWORK
    planner_details = registry.get("teams.planner.task.details.get")
    assert planner_details is not None
    assert planner_details.safety_class == SafetyClass.NETWORK
    planner_create = registry.get("teams.planner.task.create")
    assert planner_create is not None
    assert planner_create.safety_class == SafetyClass.DESTRUCTIVE
    assert planner_create.metadata["side_effect_level"] == "external_write"
    planner_update = registry.get("teams.planner.task.update")
    assert planner_update is not None
    assert planner_update.safety_class == SafetyClass.DESTRUCTIVE
    planner_delete = registry.get("teams.planner.task.delete")
    assert planner_delete is not None
    assert planner_delete.safety_class == SafetyClass.DESTRUCTIVE
    planner_details_update = registry.get("teams.planner.task.details.update")
    assert planner_details_update is not None
    assert planner_details_update.safety_class == SafetyClass.DESTRUCTIVE
    assert registry.get("teams.users.resolve").safety_class == SafetyClass.NETWORK
    assert registry.get("teams.entities.resolve").safety_class == SafetyClass.NETWORK


def test_teams_send_requires_kernel_approval(test_env) -> None:
    registry = ToolRegistry()
    TeamsRegistryBridge(registry, connector=_FakeTeamsConnector()).register_all()
    executor = ToolExecutor(registry, ToolPolicy.normal())
    ctx = RunContext.create(session_id="teams-test", agent_name="tester")

    result = executor.execute(
        ctx,
        "teams.chat.message.send",
        {"chat_id": "chat1", "text": "hello"},
    )

    assert result.success is False
    assert result.error_code == ToolErrorCode.PERMISSION_DENIED
    assert "Approval required" in result.error_message


def test_teams_channel_send_requires_kernel_approval(test_env) -> None:
    registry = ToolRegistry()
    TeamsRegistryBridge(registry, connector=_FakeTeamsConnector()).register_all()
    executor = ToolExecutor(registry, ToolPolicy.normal())
    ctx = RunContext.create(session_id="teams-channel-test", agent_name="tester")

    result = executor.execute(
        ctx,
        "teams.channel.message.send",
        {"team_id": "team1", "channel_id": "channel1", "text": "hello"},
    )

    assert result.success is False
    assert result.error_code == ToolErrorCode.PERMISSION_DENIED
    assert "Approval required" in result.error_message


def test_teams_channel_reply_send_requires_kernel_approval(test_env) -> None:
    registry = ToolRegistry()
    TeamsRegistryBridge(registry, connector=_FakeTeamsConnector()).register_all()
    executor = ToolExecutor(registry, ToolPolicy.normal())
    ctx = RunContext.create(session_id="teams-channel-reply-test", agent_name="tester")

    result = executor.execute(
        ctx,
        "teams.channel.message.reply.send",
        {
            "team_id": "team1",
            "channel_id": "channel1",
            "message_id": "message1",
            "text": "hello",
        },
    )

    assert result.success is False
    assert result.error_code == ToolErrorCode.PERMISSION_DENIED
    assert "Approval required" in result.error_message


def test_teams_planner_task_create_requires_kernel_approval(test_env) -> None:
    registry = ToolRegistry()
    TeamsRegistryBridge(registry, connector=_FakeTeamsConnector()).register_all()
    executor = ToolExecutor(registry, ToolPolicy.normal())
    ctx = RunContext.create(session_id="teams-planner-test", agent_name="tester")

    result = executor.execute(
        ctx,
        "teams.planner.task.create",
        {"plan_id": "plan1", "bucket_id": "bucket1", "title": "Follow up"},
    )

    assert result.success is False
    assert result.error_code == ToolErrorCode.PERMISSION_DENIED
    assert "Approval required" in result.error_message


def test_teams_planner_task_update_requires_kernel_approval(test_env) -> None:
    registry = ToolRegistry()
    TeamsRegistryBridge(registry, connector=_FakeTeamsConnector()).register_all()
    executor = ToolExecutor(registry, ToolPolicy.normal())
    ctx = RunContext.create(session_id="teams-planner-update-test", agent_name="tester")

    result = executor.execute(
        ctx,
        "teams.planner.task.update",
        {"task_id": "task1", "title": "Renamed"},
    )

    assert result.success is False
    assert result.error_code == ToolErrorCode.PERMISSION_DENIED
    assert "Approval required" in result.error_message


def test_teams_planner_task_delete_requires_kernel_approval(test_env) -> None:
    registry = ToolRegistry()
    TeamsRegistryBridge(registry, connector=_FakeTeamsConnector()).register_all()
    executor = ToolExecutor(registry, ToolPolicy.normal())
    ctx = RunContext.create(session_id="teams-planner-delete-test", agent_name="tester")

    result = executor.execute(ctx, "teams.planner.task.delete", {"task_id": "task1"})

    assert result.success is False
    assert result.error_code == ToolErrorCode.PERMISSION_DENIED
    assert "Approval required" in result.error_message


def test_teams_planner_task_details_update_requires_kernel_approval(test_env) -> None:
    registry = ToolRegistry()
    TeamsRegistryBridge(registry, connector=_FakeTeamsConnector()).register_all()
    executor = ToolExecutor(registry, ToolPolicy.normal())
    ctx = RunContext.create(session_id="teams-planner-details-test", agent_name="tester")

    result = executor.execute(
        ctx,
        "teams.planner.task.details.update",
        {"task_id": "task1", "description": "New details"},
    )

    assert result.success is False
    assert result.error_code == ToolErrorCode.PERMISSION_DENIED
    assert "Approval required" in result.error_message


def test_teams_tools_unavailable_without_connector_config(test_env) -> None:
    registry = ToolRegistry()
    TeamsRegistryBridge(registry, connector=_FakeTeamsConnector(configured=False)).register_all()

    assert registry.get("teams.chats.list") is not None
    assert registry.is_available("teams.chats.list") is False
    assert registry.get("teams.team.channels.list") is not None
    assert registry.is_available("teams.team.channels.list") is False
    assert registry.get("teams.channel.messages.list") is not None
    assert registry.is_available("teams.channel.messages.list") is False
    assert registry.get("teams.channel.message.replies.list") is not None
    assert registry.is_available("teams.channel.message.replies.list") is False
    assert registry.get("teams.planner.plans.list") is not None
    assert registry.is_available("teams.planner.plans.list") is False


def test_teams_bridge_skips_registration_when_plugin_disabled(test_env) -> None:
    manifest = get_default_plugin_registry().get("teams")
    assert manifest is not None
    PluginStateStore(settings=get_settings()).set_enabled(manifest, False)

    registry = ToolRegistry()
    TeamsRegistryBridge(registry, connector=_FakeTeamsConnector()).register_all()

    assert registry.get("teams.profile.get") is None
