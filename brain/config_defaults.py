"""Static defaults and merge helpers for SecondBrain configuration."""

from typing import Any

from brain.mcp.protocol import MCP_PROTOCOL_VERSION
from brain.registry import deep_merge_dict


def _default_mcp_server(
    name: str,
    *,
    transport: str,
    enabled: bool,
    url: str | None = None,
    auth_token_env: str | None = None,
    trust_tier: str = "reviewed",
    policy_profile: str = "approved_write_with_approval",
    tags: list[str] | None = None,
    require_approval: list[str] | None = None,
    allowed_kinds: list[str] | None = None,
    timeout_s: int = 30,
    retries: int = 2,
    cooldown_seconds: int = 60,
    failure_threshold: int = 3,
    data_sensitivity: str = "standard",
    network_zone: str = "default",
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "name": name,
        "protocol": "mcp",
        "protocol_version": MCP_PROTOCOL_VERSION,
        "transport": transport,
        "headers": {},
        "enabled": enabled,
        "trust_tier": trust_tier,
        "policy_profile": policy_profile,
        "allowed_kinds": list(allowed_kinds or ["tool", "resource", "prompt"]),
        "require_approval": list(
            require_approval
            or [
                "create*",
                "update*",
                "delete*",
                "remove*",
                "write*",
                "post*",
                "send*",
                "merge*",
                "close*",
                "comment*",
                "archive*",
                "invite*",
            ]
        ),
        "tags": list(tags or []),
        "timeout_s": timeout_s,
        "retries": retries,
        "cooldown_seconds": cooldown_seconds,
        "failure_threshold": failure_threshold,
        "data_sensitivity": data_sensitivity,
        "network_zone": network_zone,
    }
    if url is not None:
        payload["url"] = url
    else:
        payload["url"] = None
    if auth_token_env:
        payload["auth_token_env"] = auth_token_env
        payload["auth_mode"] = "env"
    return payload


def _default_control_plane_mcp_servers() -> list[dict[str, Any]]:
    return [
        {
            "name": "flights",
            "protocol": "mcp",
            "protocol_version": MCP_PROTOCOL_VERSION,
            "transport": "streamable_http",
            "url": "",
            "headers": {},
            "enabled": True,
        },
        {
            "name": "hotels",
            "protocol": "mcp",
            "protocol_version": MCP_PROTOCOL_VERSION,
            "transport": "streamable_http",
            "url": "",
            "headers": {},
            "enabled": True,
        },
        _default_mcp_server(
            "github_remote",
            transport="streamable_http",
            url="https://api.githubcopilot.com/mcp/",
            enabled=False,
            auth_token_env="GITHUB_TOKEN",
            trust_tier="reviewed",
            policy_profile="approved_write_with_approval",
            tags=["github", "engineering", "remote"],
            data_sensitivity="internal",
            network_zone="external",
        ),
        _default_mcp_server(
            "atlassian_rovo",
            transport="streamable_http",
            url="https://mcp.atlassian.com/v1/mcp",
            enabled=False,
            auth_token_env="ATLASSIAN_MCP_TOKEN",
            trust_tier="reviewed",
            policy_profile="approved_write_with_approval",
            tags=["atlassian", "jira", "confluence", "remote"],
            data_sensitivity="internal",
            network_zone="external",
        ),
        # Notion hosted MCP (user-OAuth, remote) — https://mcp.notion.com/mcp
        # Set NOTION_MCP_TOKEN to the OAuth bearer token obtained after connecting
        # your Notion workspace via https://developers.notion.com/guides/mcp
        # Disabled by default: human-in-the-loop OAuth flow required.
        _default_mcp_server(
            "notion_remote",
            transport="streamable_http",
            url="https://mcp.notion.com/mcp",
            enabled=False,
            auth_token_env="NOTION_MCP_TOKEN",
            trust_tier="reviewed",
            policy_profile="approved_write_with_approval",
            require_approval=[
                "create*",
                "update*",
                "delete*",
                "archive*",
                "move*",
                "append*",
                "write*",
                "comment*",
            ],
            tags=["notion", "knowledge", "remote", "oauth"],
            data_sensitivity="internal",
            network_zone="external",
            timeout_s=45,
        ),
        # Notion local MCP (stdio, uses @notionhq/notion-mcp-server via npx)
        # Requires: npm install -g @notionhq/notion-mcp-server (or npx auto-install)
        # Set NOTION_TOKEN to a Notion integration secret from
        # https://www.notion.so/profile/integrations
        {
            "name": "notion_local",
            "protocol": "mcp",
            "protocol_version": MCP_PROTOCOL_VERSION,
            "transport": "stdio",
            "command": "npx",
            "args": ["-y", "@notionhq/notion-mcp-server"],
            "headers": {},
            "enabled": False,
            "trust_tier": "reviewed",
            "policy_profile": "approved_write_with_approval",
            "require_approval": [
                "create*",
                "update*",
                "delete*",
                "archive*",
                "move*",
                "append*",
                "write*",
                "comment*",
            ],
            "tags": ["notion", "knowledge", "stdio", "local"],
            "timeout_s": 60,
            "retries": 1,
            "cooldown_seconds": 60,
            "failure_threshold": 3,
            "data_sensitivity": "internal",
            "network_zone": "local",
            "auth_token_env": "NOTION_TOKEN",
            "auth_mode": "env",
            "stdio_allowed_commands": ["npx"],
            "sandbox_profile": "restricted",
            "client_consent_required": True,
        },
        {
            "name": "gitlab_local",
            "protocol": "mcp",
            "protocol_version": MCP_PROTOCOL_VERSION,
            "transport": "stdio",
            "command": "glab",
            "args": ["mcp", "serve"],
            "headers": {},
            "enabled": False,
            "trust_tier": "experimental",
            "policy_profile": "approved_write_with_approval",
            "require_approval": [
                "create*",
                "update*",
                "delete*",
                "merge*",
                "close*",
                "note*",
                "comment*",
            ],
            "tags": ["gitlab", "engineering", "stdio", "experimental"],
            "timeout_s": 30,
            "retries": 1,
            "cooldown_seconds": 60,
            "failure_threshold": 3,
            "data_sensitivity": "internal",
            "network_zone": "local",
            "stdio_allowed_commands": ["glab"],
            "sandbox_profile": "restricted",
            "client_consent_required": True,
        },
        _default_mcp_server(
            "mcp_CalendarTools",
            transport="streamable_http",
            url=None,
            enabled=False,
            auth_token_env="MS365_MCP_TOKEN",
            trust_tier="reviewed",
            policy_profile="approved_write_with_approval",
            tags=["microsoft", "calendar", "remote"],
            data_sensitivity="sensitive",
            network_zone="external",
        ),
        _default_mcp_server(
            "mcp_MailTools",
            transport="streamable_http",
            url=None,
            enabled=False,
            auth_token_env="MS365_MCP_TOKEN",
            trust_tier="reviewed",
            policy_profile="approved_write_with_approval",
            tags=["microsoft", "mail", "remote"],
            data_sensitivity="sensitive",
            network_zone="external",
        ),
        _default_mcp_server(
            "mcp_ODSPRemoteServer",
            transport="streamable_http",
            url=None,
            enabled=False,
            auth_token_env="MS365_MCP_TOKEN",
            trust_tier="experimental",
            policy_profile="experimental_blocked",
            tags=["microsoft", "odsp", "deprecated"],
            data_sensitivity="sensitive",
            network_zone="external",
        ),
    ]


def _merge_mcp_servers(
    default_servers: list[dict[str, Any]],
    configured_servers: Any,
) -> list[dict[str, Any]]:
    if configured_servers is None:
        return [dict(item) for item in default_servers if isinstance(item, dict)]
    if not isinstance(configured_servers, list):
        return [dict(item) for item in default_servers if isinstance(item, dict)]
    if not configured_servers:
        return []

    configured_rows = [dict(item) for item in configured_servers if isinstance(item, dict)]
    configured_by_name = {
        str(item.get("name", "")).strip(): item
        for item in configured_rows
        if str(item.get("name", "")).strip()
    }

    merged: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for default in default_servers:
        if not isinstance(default, dict):
            continue
        base = dict(default)
        name = str(base.get("name", "")).strip()
        if name and name in configured_by_name:
            merged.append(deep_merge_dict(base, configured_by_name[name]))
            seen_names.add(name)
            continue
        merged.append(base)
        if name:
            seen_names.add(name)

    for configured in configured_rows:
        name = str(configured.get("name", "")).strip()
        if name and name in seen_names:
            continue
        merged.append(configured)
        if name:
            seen_names.add(name)
    return merged


_DEFAULT_MODEL_ALIASES: dict[str, str] = {
    "default": "claude-opus-4-7",
    "fast": "claude-haiku-4-5-20251001",
    "powerful": "claude-opus-4-7",
    "qwen-coder": "qwen3-coder-plus",
    "qwen-coder-latest": "qwen3-coder-plus",
    "qwen3-coder": "qwen3-coder-plus",
    "qwen-coder-next": "qwen3-coder-next",
    "embed": "BAAI/bge-small-en-v1.5",
    "embed-mini": "all-MiniLM-L6-v2",
}


_PROJECT_OVERRIDABLE_KEYS: frozenset[str] = frozenset(
    {
        "context",
        "skills",
        "agents",
        "reasoning",
        "chat",
        "shell_exec",
        "allowed_file_roots",
        "workflow_paths",
    }
)
