"""Shared MCP marketplace entry types and config-template helpers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


TrustLevel = Literal["trusted", "cautious", "unknown"]
Category = Literal[
    "development",
    "productivity",
    "data",
    "communication",
    "search",
    "infrastructure",
    "knowledge",
    "finance",
]


@dataclass
class MarketplaceEntry:
    """A single entry in the MCP marketplace."""

    id: str
    name: str
    description: str
    category: Category
    author: str
    trust: TrustLevel
    tags: list[str]
    install: dict[str, str]  # {"npm": "...", "pip": "...", "docker": "..."}
    config_template: dict  # SecondBrain mcp server config snippet
    homepage: str = ""
    docs: str = ""
    secondbrain_notes: str = ""  # SecondBrain-specific integration notes

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "category": self.category,
            "author": self.author,
            "trust": self.trust,
            "tags": self.tags,
            "install": self.install,
            "config_template": self.config_template,
            "homepage": self.homepage,
            "docs": self.docs,
            "secondbrain_notes": self.secondbrain_notes,
        }


def stdio_config_template(
    *,
    server_id: str,
    command: str,
    args: list[str],
    env: dict[str, str] | None = None,
) -> dict:
    payload = {
        "server_id": server_id,
        "name": server_id,
        "transport": "stdio",
        "command": command,
        "args": args,
        "stdio_allowed_commands": [command],
        "manifest_digest": "sha256:<reviewed-manifest-digest>",
        "manifest_signature": "<reviewed-manifest-signature>",
        "sandbox_profile": "restricted",
        "client_consent_required": True,
        "client_consent": "approved",
    }
    if env:
        payload["env"] = env
    return payload


def remote_http_config_template(
    *,
    server_id: str,
    url: str,
    auth_token_env: str | None = None,
    headers: dict[str, str] | None = None,
    require_approval: list[str] | None = None,
    policy_profile: str = "approved_write_with_approval",
) -> dict:
    payload = {
        "server_id": server_id,
        "name": server_id,
        "transport": "streamable_http",
        "url": url,
        "headers": headers or {},
        "policy_profile": policy_profile,
        "client_consent_required": True,
        "client_consent": "approved",
    }
    if auth_token_env:
        payload["auth_token_env"] = auth_token_env
        payload["auth_mode"] = "env"
    if require_approval:
        payload["require_approval"] = require_approval
    return payload
