"""SaaS connector tools for developer, incident, and workplace systems."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from brain.runtime.auth_http import AuthProfileStore, http_request

if TYPE_CHECKING:
    from brain.agent.tools import AgentToolRegistry


def register_connector_tools(registry: "AgentToolRegistry") -> None:
    from brain.agent.tools import ToolSpec

    registry.tools["github_list_pull_requests"] = ToolSpec(
        name="github_list_pull_requests",
        description="List pull requests from GitHub using a saved auth profile.",
        parameters=_repo_params("state"),
        fn=lambda args: _github_list_pull_requests(registry, args),
    )
    registry.tools["github_list_issues"] = ToolSpec(
        name="github_list_issues",
        description="List issues from GitHub using a saved auth profile.",
        parameters=_repo_params("state"),
        fn=lambda args: _github_list_issues(registry, args),
    )
    registry.tools["jira_search_issues"] = ToolSpec(
        name="jira_search_issues",
        description="Search Jira issues via JQL using a saved auth profile.",
        parameters={
            "type": "object",
            "properties": {
                "profile": {"type": "string"},
                "jql": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            "required": ["profile", "jql"],
        },
        fn=lambda args: _jira_search_issues(registry, args),
    )
    registry.tools["sentry_list_issues"] = ToolSpec(
        name="sentry_list_issues",
        description="List Sentry issues for an org/project using a saved auth profile.",
        parameters={
            "type": "object",
            "properties": {
                "profile": {"type": "string"},
                "org_slug": {"type": "string"},
                "project_slug": {"type": "string"},
                "query": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            "required": ["profile", "org_slug"],
        },
        fn=lambda args: _sentry_list_issues(registry, args),
    )
    registry.tools["calendar_list_events"] = ToolSpec(
        name="calendar_list_events",
        description="List Google/Outlook calendar events using a saved auth profile.",
        parameters={
            "type": "object",
            "properties": {
                "profile": {"type": "string"},
                "provider": {"type": "string", "enum": ["google", "outlook"]},
                "calendar_id": {"type": "string"},
                "start": {"type": "string"},
                "end": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            "required": ["profile", "provider"],
        },
        fn=lambda args: _calendar_list_events(registry, args),
    )
    registry.tools["email_search_messages"] = ToolSpec(
        name="email_search_messages",
        description="Search Gmail/Outlook messages using a saved auth profile.",
        parameters={
            "type": "object",
            "properties": {
                "profile": {"type": "string"},
                "provider": {"type": "string", "enum": ["gmail", "outlook"]},
                "query": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            "required": ["profile", "provider"],
        },
        fn=lambda args: _email_search_messages(registry, args),
    )
    registry.tools["chat_send_message"] = ToolSpec(
        name="chat_send_message",
        description="Send a Slack or Teams message using a saved auth profile.",
        parameters={
            "type": "object",
            "properties": {
                "profile": {"type": "string"},
                "provider": {"type": "string", "enum": ["slack", "teams"]},
                "channel": {"type": "string"},
                "text": {"type": "string"},
            },
            "required": ["profile", "provider", "channel", "text"],
        },
        fn=lambda args: _chat_send_message(registry, args),
    )
    registry.tools["tasks_list_items"] = ToolSpec(
        name="tasks_list_items",
        description="List Todoist, Linear, or generic task items using a saved auth profile.",
        parameters={
            "type": "object",
            "properties": {
                "profile": {"type": "string"},
                "provider": {"type": "string", "enum": ["todoist", "linear"]},
                "project": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            "required": ["profile", "provider"],
        },
        fn=lambda args: _tasks_list_items(registry, args),
    )
    registry.tools["tasks_create_item"] = ToolSpec(
        name="tasks_create_item",
        description="Create a Todoist or Linear task using a saved auth profile.",
        parameters={
            "type": "object",
            "properties": {
                "profile": {"type": "string"},
                "provider": {"type": "string", "enum": ["todoist", "linear"]},
                "title": {"type": "string"},
                "project": {"type": "string"},
                "due_date": {"type": "string"},
                "description": {"type": "string"},
            },
            "required": ["profile", "provider", "title"],
        },
        fn=lambda args: _tasks_create_item(registry, args),
    )
    registry._write_tools.update({"chat_send_message", "tasks_create_item"})


def _repo_params(optional_field: str) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "profile": {"type": "string"},
            "repo": {"type": "string", "description": "owner/repo"},
            optional_field: {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100},
        },
        "required": ["profile", "repo"],
    }


def _store(registry: "AgentToolRegistry") -> AuthProfileStore:
    return AuthProfileStore(registry.settings.paths.state_dir / "auth_profiles.json")


def _profile_or_error(registry: "AgentToolRegistry", name: str):
    profile = _store(registry).get_profile(name)
    if profile is None:
        return None, {"error": f"Unknown auth profile: {name}"}
    return profile, None


def _github_list_pull_requests(
    registry: "AgentToolRegistry", arguments: dict[str, Any]
) -> dict[str, Any]:
    profile, error = _profile_or_error(registry, str(arguments.get("profile", "")).strip())
    if error:
        return error
    repo = str(arguments.get("repo", "")).strip()
    return http_request(
        profile=profile,
        path_or_url=f"/repos/{repo}/pulls",
        query={
            "state": arguments.get("state") or "open",
            "per_page": int(arguments.get("limit") or 20),
        },
    )


def _github_list_issues(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    profile, error = _profile_or_error(registry, str(arguments.get("profile", "")).strip())
    if error:
        return error
    repo = str(arguments.get("repo", "")).strip()
    return http_request(
        profile=profile,
        path_or_url=f"/repos/{repo}/issues",
        query={
            "state": arguments.get("state") or "open",
            "per_page": int(arguments.get("limit") or 20),
        },
    )


def _jira_search_issues(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    profile, error = _profile_or_error(registry, str(arguments.get("profile", "")).strip())
    if error:
        return error
    return http_request(
        profile=profile,
        path_or_url="/rest/api/3/search/jql",
        query={
            "jql": str(arguments.get("jql", "")).strip(),
            "maxResults": int(arguments.get("limit") or 20),
        },
    )


def _sentry_list_issues(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    profile, error = _profile_or_error(registry, str(arguments.get("profile", "")).strip())
    if error:
        return error
    org = str(arguments.get("org_slug", "")).strip()
    project = str(arguments.get("project_slug", "")).strip()
    path = (
        f"/api/0/projects/{org}/{project}/issues/"
        if project
        else f"/api/0/organizations/{org}/issues/"
    )
    query = {
        "query": str(arguments.get("query", "")).strip(),
        "limit": int(arguments.get("limit") or 20),
    }
    return http_request(profile=profile, path_or_url=path, query=query)


def _calendar_list_events(
    registry: "AgentToolRegistry", arguments: dict[str, Any]
) -> dict[str, Any]:
    profile, error = _profile_or_error(registry, str(arguments.get("profile", "")).strip())
    if error:
        return error
    provider = str(arguments.get("provider", "")).strip().lower()
    limit = int(arguments.get("limit") or 20)
    if provider == "google":
        calendar_id = str(arguments.get("calendar_id", "primary")).strip() or "primary"
        return http_request(
            profile=profile,
            path_or_url=f"/calendar/v3/calendars/{calendar_id}/events",
            query={
                "timeMin": arguments.get("start"),
                "timeMax": arguments.get("end"),
                "maxResults": limit,
                "singleEvents": "true",
                "orderBy": "startTime",
            },
        )
    return http_request(
        profile=profile,
        path_or_url="/v1.0/me/calendarview",
        query={
            "startDateTime": arguments.get("start"),
            "endDateTime": arguments.get("end"),
            "$top": limit,
        },
    )


def _email_search_messages(
    registry: "AgentToolRegistry", arguments: dict[str, Any]
) -> dict[str, Any]:
    profile, error = _profile_or_error(registry, str(arguments.get("profile", "")).strip())
    if error:
        return error
    provider = str(arguments.get("provider", "")).strip().lower()
    limit = int(arguments.get("limit") or 20)
    query = str(arguments.get("query", "")).strip()
    if provider == "gmail":
        return http_request(
            profile=profile,
            path_or_url="/gmail/v1/users/me/messages",
            query={"q": query, "maxResults": limit},
        )
    return http_request(
        profile=profile,
        path_or_url="/v1.0/me/messages",
        query={"$search": f'"{query}"', "$top": limit},
        headers={"ConsistencyLevel": "eventual"},
    )


def _chat_send_message(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    profile, error = _profile_or_error(registry, str(arguments.get("profile", "")).strip())
    if error:
        return error
    provider = str(arguments.get("provider", "")).strip().lower()
    channel = str(arguments.get("channel", "")).strip()
    text = str(arguments.get("text", "")).strip()
    if provider == "slack":
        return http_request(
            profile=profile,
            path_or_url="/api/chat.postMessage",
            method="POST",
            json_body={"channel": channel, "text": text},
        )
    return http_request(
        profile=profile,
        path_or_url=channel,
        method="POST",
        json_body={"text": text},
    )


def _tasks_list_items(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    profile, error = _profile_or_error(registry, str(arguments.get("profile", "")).strip())
    if error:
        return error
    provider = str(arguments.get("provider", "")).strip().lower()
    limit = int(arguments.get("limit") or 20)
    project = str(arguments.get("project", "")).strip()
    if provider == "todoist":
        return http_request(
            profile=profile,
            path_or_url="/rest/v2/tasks",
            query={"project_id": project or None, "limit": limit},
        )
    query = {"query": "{ issues(first: %d) { nodes { id title url } } }" % limit}
    if project:
        query["query"] = (
            "{ issues(first: %d, filter: { project: { name: { eq: %s } } }) { nodes { id title url } } }"  # noqa: E501
            % (limit, json.dumps(project))
        )
    return http_request(profile=profile, path_or_url="/graphql", method="POST", json_body=query)


def _tasks_create_item(registry: "AgentToolRegistry", arguments: dict[str, Any]) -> dict[str, Any]:
    profile, error = _profile_or_error(registry, str(arguments.get("profile", "")).strip())
    if error:
        return error
    provider = str(arguments.get("provider", "")).strip().lower()
    title = str(arguments.get("title", "")).strip()
    project = str(arguments.get("project", "")).strip()
    due_date = str(arguments.get("due_date", "")).strip()
    description = str(arguments.get("description", "")).strip()
    if provider == "todoist":
        return http_request(
            profile=profile,
            path_or_url="/rest/v2/tasks",
            method="POST",
            json_body={
                "content": title,
                "description": description or None,
                "project_id": project or None,
                "due_date": due_date or None,
            },
        )
    mutation = (
        "mutation { issueCreate(input: { title: %s, description: %s }) { success issue { id title url } } }"  # noqa: E501
        % (json.dumps(title), json.dumps(description or ""))
    )
    return http_request(
        profile=profile, path_or_url="/graphql", method="POST", json_body={"query": mutation}
    )
