"""Small helpers for Teams kernel tool registration."""

from __future__ import annotations

from typing import Any

from brain.connectors.teams import TeamsConnector


def teams_tool_ids() -> list[str]:
    return [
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
    ]


def resolve_entity(
    connector: TeamsConnector,
    *,
    kind: str,
    query: str,
    team_id: str = "",
) -> dict[str, Any]:
    normalized = str(kind or "").strip().lower()
    if normalized == "team":
        return connector.resolve_joined_teams(query)
    if normalized == "channel":
        return connector.resolve_channels(team_id, query)
    if normalized == "chat":
        return connector.resolve_chats(query)
    raise ValueError("Teams entity kind must be one of: team, channel, chat.")


def redact_args(args: dict[str, Any]) -> dict[str, Any]:
    redacted = dict(args)
    if "text" in redacted:
        redacted["text"] = f"<redacted:{len(str(args.get('text') or ''))} chars>"
    if "title" in redacted:
        redacted["title"] = f"<redacted:{len(str(args.get('title') or ''))} chars>"
    return redacted
