"""Gateway config loader for YAML/JSON files."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

from brain.policies import ResolvedExecutionMode, resolve_execution_mode


def default_gateway_config_path() -> Path:
    return Path.home() / ".secondbrain" / "gateway.yaml"


class HttpChannelConfig(BaseModel):
    enabled: bool = True
    host: str = "127.0.0.1"
    port: int = 8787
    rate_limit_per_minute: int = 0
    auth_mode: Literal["none", "token", "trusted_proxy"] = "none"
    auth_token: str | None = None
    trusted_proxies: list[str] = Field(default_factory=list)
    trusted_proxy_user_header: str = "x-forwarded-user"
    trusted_proxy_required_headers: list[str] = Field(default_factory=list)
    trusted_proxy_allow_users: list[str] = Field(default_factory=list)
    inbound_dedupe_ttl_s: int = 24 * 60 * 60
    inbound_dedupe_max_rows: int = 20000


class TelegramChannelConfig(BaseModel):
    enabled: bool = False
    token: str | None = None
    allowed_peer_ids: list[str] = Field(default_factory=list)
    codex_enabled: bool = True
    unsafe_allow_all_peers: bool = False


class TeamsChannelConfig(BaseModel):
    enabled: bool = False
    host: str = "127.0.0.1"
    port: int = 3978
    path: str = "/api/messages"
    auth_mode: Literal["none", "token", "trusted_proxy"] = "token"
    auth_token: str | None = None
    rate_limit_per_minute: int = 0
    allowed_tenant_ids: list[str] = Field(default_factory=list)
    trusted_proxies: list[str] = Field(default_factory=list)
    trusted_proxy_user_header: str = "x-forwarded-user"
    trusted_proxy_required_headers: list[str] = Field(default_factory=list)
    trusted_proxy_allow_users: list[str] = Field(default_factory=list)


class ChannelsConfig(BaseModel):
    http: HttpChannelConfig = Field(default_factory=HttpChannelConfig)
    telegram: TelegramChannelConfig = Field(default_factory=TelegramChannelConfig)
    teams: TeamsChannelConfig = Field(default_factory=TeamsChannelConfig)


class AgentConfig(BaseModel):
    id: str
    name: str = "Agent"
    soul_path: Path
    constitution_path: Path
    provider: str = "local"
    model: str = "local-echo"
    tools_allowlist: list[str] = Field(default_factory=list)
    routing_prefixes: list[str] = Field(default_factory=list)
    evidence_mode: bool = False
    max_steps: int = 6
    timeout_s: int = 60
    token_limit: int = 6000
    preserve_recent_events: int = 14


class HeartbeatConfig(BaseModel):
    id: str
    schedule: str
    agent_id: str
    prompt: str
    target_channels: list[str] = Field(default_factory=list)
    target_peer_ids: list[str] = Field(default_factory=list)
    person_id: str = "system"
    session_isolation: bool = True


class GatewayConfig(BaseModel):
    channels: ChannelsConfig = Field(default_factory=ChannelsConfig)
    session_scope: Literal["per_peer", "per_channel_peer", "per_thread", "main_only"] = "per_peer"
    approval_mode: Literal["read_only", "safe", "full"] | None = None
    permission_mode: Literal["ask", "plan", "auto_edit", "bypass"] | None = None
    stale_outbound_recovery_s: int = 300
    workspace_root: Path = Field(default_factory=Path.cwd)
    agents: list[AgentConfig] = Field(default_factory=list)
    heartbeats: list[HeartbeatConfig] = Field(default_factory=list)

    def get_agent(self, agent_id: str) -> AgentConfig | None:
        for agent in self.agents:
            if agent.id == agent_id:
                return agent
        return None

    def resolved_execution_mode(self) -> ResolvedExecutionMode:
        return resolve_execution_mode(
            requested_permission_mode=self.permission_mode,
            requested_approval_mode=self.approval_mode,
            default_permission_mode="ask",
        )


def load_gateway_config(path: Path | None = None) -> GatewayConfig:
    cfg_path = Path(path or default_gateway_config_path()).expanduser()
    if not cfg_path.exists():
        return GatewayConfig()

    cfg_path = cfg_path.resolve()
    base_dir = cfg_path.parent
    raw = cfg_path.read_text(encoding="utf-8")
    if cfg_path.suffix.lower() == ".json":
        data = json.loads(raw or "{}")
    else:
        data = yaml.safe_load(raw) or {}
    config = GatewayConfig.model_validate(data)

    if not config.workspace_root.is_absolute():
        config.workspace_root = (base_dir / config.workspace_root).resolve()
    else:
        config.workspace_root = config.workspace_root.resolve()

    for agent in config.agents:
        if not agent.soul_path.is_absolute():
            agent.soul_path = (base_dir / agent.soul_path).resolve()
        else:
            agent.soul_path = agent.soul_path.resolve()
        if not agent.constitution_path.is_absolute():
            agent.constitution_path = (base_dir / agent.constitution_path).resolve()
        else:
            agent.constitution_path = agent.constitution_path.resolve()

    if not config.agents:
        agents_root = (base_dir / "agents").resolve()
        config.agents = [
            AgentConfig(
                id="main",
                name="Main Agent",
                soul_path=agents_root / "main" / "SOUL.md",
                constitution_path=agents_root / "CONSTITUTION.md",
                routing_prefixes=[],
            ),
            AgentConfig(
                id="researcher",
                name="Researcher Agent",
                soul_path=agents_root / "researcher" / "SOUL.md",
                constitution_path=agents_root / "CONSTITUTION.md",
                routing_prefixes=["/research", "/cite"],
                evidence_mode=True,
            ),
        ]
    return config
