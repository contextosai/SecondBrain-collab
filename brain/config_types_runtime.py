"""Runtime typed settings models for SecondBrain configuration."""

from pathlib import Path
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator

from brain.config_defaults import _DEFAULT_MODEL_ALIASES, _default_control_plane_mcp_servers
from brain.mcp.protocol import MCP_PROTOCOL_VERSION


def _get_contracts_dir() -> Path:
    from brain.config import get_contracts_dir

    return get_contracts_dir()


def _normalize_runtime_contracts_dir(value: Any) -> Path:
    candidate = Path(value).expanduser()

    nested_runtime = candidate / "runtime"
    if (nested_runtime / "observability.v1.schema.json").is_file():
        return nested_runtime

    if candidate.name == "contextos":
        sibling_runtime = candidate.parent / "runtime"
        if (sibling_runtime / "observability.v1.schema.json").is_file():
            return sibling_runtime

    return candidate


def _get_role_protocol_registry_path() -> Path:
    from brain.config import get_role_protocol_registry_path

    return get_role_protocol_registry_path()


def _get_repo_root() -> Path:
    from brain.config import get_repo_root

    return get_repo_root()


def _get_context_subsystem_registry_path() -> Path:
    from brain.config import get_context_subsystem_registry_path

    return get_context_subsystem_registry_path()


def _default_skill_roots() -> list[Path]:
    import brain.config as facade

    return [facade.Path.cwd() / "skills"]


class ControlPlaneSettings(BaseModel):
    """Control-plane contract/config references and protocol pins."""

    contracts_dir: Path = Field(default_factory=_get_contracts_dir)
    context_pack_contract: str = Field(default="context-pack.v1.schema.json")
    compiler_contract: str = Field(default="compiler.v1.spec.json")
    tool_manager_contract: str = Field(default="tool-manager.v1.schema.json")
    orchestrator_contract: str = Field(default="orchestrator.v1.schema.json")
    observability_contract: str = Field(default="observability.v1.schema.json")
    role_protocol_contract: str = Field(default="role_protocol.schema.json")
    run_graph_contract: str = Field(default="run_graph.schema.json")
    challenge_report_contract: str = Field(default="challenge_report.schema.json")
    verification_result_contract: str = Field(default="verification_result.schema.json")
    memory_write_proposal_contract: str = Field(default="memory_write_proposal.schema.json")
    institutional_memory_contract: str = Field(default="institutional_memory_record.schema.json")
    role_protocol_registry_path: Path = Field(default_factory=_get_role_protocol_registry_path)
    institutional_shadow_mode: bool = True
    institutional_enforcement: bool = False
    policy_config_path: Optional[Path] = Field(
        default=None,
        description="Optional path to policy control-plane config.",
    )
    routing_config_path: Optional[Path] = Field(
        default=None,
        description="Optional path to routing control-plane config.",
    )
    evaluation_config_path: Optional[Path] = Field(
        default=None,
        description="Optional path to evaluation control-plane config.",
    )
    mcp_servers: list[dict[str, Any]] = Field(
        default_factory=_default_control_plane_mcp_servers,
        description="Configured MCP servers with pinned protocol versions.",
    )
    mcp_protocol_version: str = Field(
        default=MCP_PROTOCOL_VERSION,
        description="Pinned MCP protocol version for adapter compatibility checks.",
    )
    mcp_stdio_allowed_commands: list[str] = Field(
        default_factory=list,
        description=(
            "Reviewed allowlist for stdio MCP executable names or absolute paths. "
            "Enabled stdio servers are blocked unless their command appears here or in "
            "the server-specific stdio_allowed_commands list."
        ),
    )

    @field_validator("contracts_dir", mode="before")
    @classmethod
    def normalize_contracts_dir(cls, value: Any) -> Path:
        if value is None:
            return _get_contracts_dir()
        return _normalize_runtime_contracts_dir(value)


class RuntimeQuotaSettings(BaseModel):
    """Default runtime quota thresholds shared by chat and background surfaces."""

    enabled: bool = True
    enforcement_mode: Literal["observe", "approval", "pause", "hard_stop"] = "approval"
    max_session_tokens: int | None = Field(default=100_000, ge=1)
    max_turn_tokens: int | None = Field(default=None, ge=1)
    max_cost_usd: float | None = Field(default=5.0, ge=0.0)
    max_context_usage_pct: float | None = Field(default=95.0, ge=0.0, le=100.0)
    warn_at_pct: float = Field(default=80.0, ge=1.0, le=100.0)
    context_warning_pct: float = Field(default=75.0, ge=0.0, le=100.0)
    context_compaction_pct: float = Field(default=85.0, ge=0.0, le=100.0)
    context_approval_pct: float = Field(default=95.0, ge=0.0, le=100.0)
    max_requests_per_minute: int | None = Field(default=None, ge=1)
    max_tokens_per_minute: int | None = Field(default=None, ge=1)


class RuntimeSettings(BaseModel):
    """Shared runtime settings."""

    quota: RuntimeQuotaSettings = Field(default_factory=RuntimeQuotaSettings)


class AgentProfileSettings(BaseModel):
    """Configuration for a named agent profile."""

    description: str = Field(default="General-purpose agent profile")
    think_level: str = Field(
        default="off",
        description="Thinking intensity: off, low, medium, high",
    )
    web_mode: Literal["on", "off", "auto"] = Field(
        default="auto",
        description="Default web mode for this profile",
    )
    top_k: int = Field(
        default=5,
        ge=1,
        le=50,
        description="Default retrieval top-k for this profile",
    )
    max_steps: int = Field(
        default=6,
        ge=1,
        le=20,
        description="Max tool-calling steps per turn for this profile",
    )
    timeout_s: int = Field(
        default=60,
        ge=5,
        le=600,
        description="Max seconds per turn for this profile",
    )
    lane: str = Field(
        default="default",
        description="Execution lane for sub-agent tasks",
    )
    tool_sets: list[str] = Field(
        default_factory=lambda: [
            "code",
            "git",
            "people",
            "projects",
            "research",
            "testing",
            "workflow",
            "travel",
        ],
        description="Enabled modular tool sets for this profile",
    )


class AgentSettings(BaseModel):
    """Multi-agent profile registry settings."""

    default_profile: str = Field(
        default="default",
        description="Profile used when none is explicitly requested",
    )
    profiles: dict[str, AgentProfileSettings] = Field(
        default_factory=lambda: {
            "default": AgentProfileSettings(
                description="Balanced everyday assistant",
                think_level="off",
                web_mode="auto",
                top_k=5,
                max_steps=6,
                timeout_s=120,
                lane="default",
                tool_sets=[
                    "code",
                    "git",
                    "people",
                    "projects",
                    "research",
                    "testing",
                    "workflow",
                    "travel",
                ],
            ),
            "research": AgentProfileSettings(
                description="Deeper research with broader retrieval",
                think_level="medium",
                web_mode="auto",
                top_k=8,
                max_steps=8,
                timeout_s=120,
                lane="research",
            ),
            "fast": AgentProfileSettings(
                description="Low-latency quick answers",
                think_level="off",
                web_mode="off",
                top_k=3,
                max_steps=4,
                timeout_s=30,
                lane="fast",
            ),
            "planner": AgentProfileSettings(
                description="Deliberate planning and decomposition",
                think_level="high",
                web_mode="auto",
                top_k=6,
                max_steps=10,
                timeout_s=180,
                lane="default",
            ),
            "critic": AgentProfileSettings(
                description="Review and risk-check analysis",
                think_level="high",
                web_mode="off",
                top_k=6,
                max_steps=8,
                timeout_s=120,
                lane="default",
            ),
            "coder": AgentProfileSettings(
                description="Code generation and refactoring assistant",
                think_level="high",
                web_mode="off",
                top_k=8,
                max_steps=12,
                timeout_s=180,
                lane="coder",
            ),
            "pm": AgentProfileSettings(
                description="Project management and tracking",
                think_level="medium",
                web_mode="off",
                top_k=5,
                max_steps=10,
                timeout_s=120,
                lane="default",
            ),
            "researcher": AgentProfileSettings(
                description="Deep research and synthesis with web access",
                think_level="high",
                web_mode="on",
                top_k=10,
                max_steps=12,
                timeout_s=240,
                lane="research",
            ),
            "workflow": AgentProfileSettings(
                description="Workflow automation and task scheduling",
                think_level="medium",
                web_mode="auto",
                top_k=5,
                max_steps=15,
                timeout_s=300,
                lane="workflow",
            ),
            "travel": AgentProfileSettings(
                description="Cognitive travel planning with goal-driven search, simulation, and booking",  # noqa: E501
                think_level="medium",
                web_mode="on",
                top_k=5,
                max_steps=12,
                timeout_s=180,
                lane="default",
                tool_sets=["travel"],
            ),
        }
    )


class ResearchSettings(BaseModel):
    """Research and competitive intelligence configuration."""

    sources: list[str] = Field(
        default_factory=list,
        description="Default source URLs/paths for daily brief (RSS, web, local dirs)",
    )
    charters: list[str] = Field(
        default=["agents", "eval", "martech", "travel tech", "privacy"],
        description="Relevance filter charters for brief ranking",
    )
    max_items_per_run: int = Field(
        default=25,
        ge=5,
        le=100,
        description="Maximum source items to process per brief run",
    )
    briefs_dir: str = Field(
        default="vault/05_playbooks/briefs",
        description="Output directory for daily briefs",
    )
    prototypes_dir: str = Field(
        default="vault/05_playbooks/prototypes",
        description="Output directory for prototype analyses",
    )
    spikes_dir: str = Field(
        default="experiments/spikes",
        description="Output directory for spike scaffolds",
    )
    enable_web: bool = Field(
        default=True,
        description="Allow web fetching for source retrieval (respects provider availability)",
    )


class SandboxSettings(BaseModel):
    """Sandboxed code execution settings."""

    backend: Literal["docker", "e2b", "local"] = Field(
        default="docker",
        description="Execution backend: docker (preferred), e2b (cloud), or local (unsafe fallback)",  # noqa: E501
    )
    timeout_s: int = Field(default=30, ge=1, le=300)
    mem_limit: str = Field(default="256m", description="Docker memory limit")
    image: str = Field(default="python:3.12-slim", description="Docker image for sandbox")
    fail_if_unavailable: bool = Field(
        default=True,
        description="Fail closed instead of falling back to unsafe local execution.",
    )


class ConnectorNotionSettings(BaseModel):
    """Notion connector settings."""

    token_env: str = Field(
        default="NOTION_TOKEN",
        description="Environment variable holding the Notion integration token",
    )
    root_pages: list[str] = Field(
        default_factory=list,
        description="Notion page IDs to sync recursively",
    )


class ConnectorGitHubSettings(BaseModel):
    """GitHub connector settings."""

    token_env: str = Field(
        default="GITHUB_TOKEN",
        description="Environment variable holding the GitHub PAT",
    )
    repos: list[str] = Field(
        default_factory=list,
        description="GitHub repos to sync (owner/repo format)",
    )
    sync_issues: bool = Field(default=True)
    sync_wiki: bool = Field(default=False)
    sync_discussions: bool = Field(default=False)


class ConnectorDiscordSettings(BaseModel):
    """Discord connector settings."""

    webhook_env: str = Field(
        default="DISCORD_WEBHOOK_URL",
        description="Environment variable holding the Discord webhook URL",
    )
    bot_token_env: str = Field(
        default="DISCORD_BOT_TOKEN",
        description="Environment variable holding the Discord bot token (for listen mode)",
    )
    default_channel_id: str = Field(default="", description="Default channel ID for bot sends")
    briefing_webhook_env: str = Field(
        default="DISCORD_BRIEFING_WEBHOOK_URL",
        description="Webhook URL for heartbeat briefing posts (can differ from default)",
    )
    enabled: bool = Field(default=False)


class ConnectorObsidianSettings(BaseModel):
    """Obsidian local vault connector settings."""

    vault_path: str = Field(
        default="",
        description="Path to local Obsidian vault directory",
    )
    skip_dirs: list[str] = Field(
        default_factory=lambda: [".obsidian", ".trash", ".git"],
        description="Directory names to skip during ingest",
    )
    enabled: bool = Field(default=False)


class ConnectorLinearSettings(BaseModel):
    """Linear connector settings."""

    api_key_env: str = Field(
        default="LINEAR_API_KEY",
        description="Environment variable holding the Linear API key",
    )
    default_states: list[str] = Field(
        default_factory=lambda: ["Todo", "In Progress"],
        description="Issue states to include in heartbeat gather",
    )
    enabled: bool = Field(default=False)


class ConnectorAsanaSettings(BaseModel):
    """Asana connector settings."""

    pat_env: str = Field(
        default="ASANA_PAT",
        description="Environment variable holding the Asana personal access token",
    )
    workspace_gid: str = Field(
        default="", description="Asana workspace GID (leave blank to auto-detect)"
    )
    enabled: bool = Field(default=False)


class ConnectorGmailSettings(BaseModel):
    """Gmail connector settings (Google OAuth2)."""

    credentials_path: Path = Field(
        default_factory=lambda: Path.home() / ".config" / "secondbrain" / "gmail_credentials.json",
        description="Path to Google OAuth2 client credentials JSON",
    )
    token_path: Path = Field(
        default_factory=lambda: Path.home() / ".config" / "secondbrain" / "gmail_token.json",
        description="Path to cached OAuth2 token",
    )
    scopes: list[str] = Field(
        default_factory=lambda: [
            "https://www.googleapis.com/auth/gmail.readonly",
            "https://www.googleapis.com/auth/gmail.send",
        ],
    )
    max_results: int = Field(default=20, ge=1, le=200)
    enabled: bool = Field(default=False)


class ConnectorGCalSettings(BaseModel):
    """Google Calendar connector settings (shared OAuth2 with Gmail)."""

    credentials_path: Path = Field(
        default_factory=lambda: Path.home() / ".config" / "secondbrain" / "gmail_credentials.json",
        description="Path to Google OAuth2 client credentials JSON (shared with Gmail)",
    )
    token_path: Path = Field(
        default_factory=lambda: Path.home() / ".config" / "secondbrain" / "gcal_token.json",
        description="Path to cached OAuth2 token",
    )
    scopes: list[str] = Field(
        default_factory=lambda: ["https://www.googleapis.com/auth/calendar.readonly"],
    )
    calendar_ids: list[str] = Field(
        default_factory=lambda: ["primary"],
        description="Calendar IDs to query",
    )
    days_ahead: int = Field(default=7, ge=1, le=90)
    enabled: bool = Field(default=False)


class ConnectorSlackSettings(BaseModel):
    """Slack connector settings."""

    bot_token_env: str = Field(
        default="SLACK_BOT_TOKEN",
        description="Environment variable holding the Slack bot token",
    )
    app_token_env: str = Field(
        default="SLACK_APP_TOKEN",
        description="Environment variable holding the Slack app-level token (Socket Mode)",
    )
    default_channel: str = Field(default="", description="Default channel for notifications")
    enabled: bool = Field(default=False)


class ConnectorTeamsSettings(BaseModel):
    """Microsoft Teams connector settings."""

    auth_provider: Literal["auto", "keychain", "azure_cli", "device_code"] = Field(
        default="auto",
        description=(
            "How Teams resolves Graph tokens: auto tries env/keychain, cached device-code "
            "refresh, then Azure CLI; keychain uses only the configured token_env, "
            "azure_cli uses az account tokens, device_code uses cached device-code tokens."
        ),
    )
    token_env: str = Field(
        default="TEAMS_GRAPH_TOKEN",
        description="Environment variable holding a Microsoft Graph access token",
    )
    base_url: str = Field(
        default="https://graph.microsoft.com/v1.0",
        description="Microsoft Graph API base URL",
    )
    azure_cli_timeout_s: int = Field(
        default=15,
        ge=1,
        le=120,
        description="Timeout for Azure CLI token retrieval.",
    )
    oauth_client_id: str = Field(
        default="",
        description="Optional Microsoft Entra public-client application ID for device-code login.",
    )
    oauth_client_id_env: str = Field(
        default="TEAMS_GRAPH_CLIENT_ID",
        description="Environment variable holding the Teams device-code public client ID.",
    )
    oauth_tenant: str = Field(
        default="organizations",
        description="Microsoft identity tenant for device-code login.",
    )
    oauth_scopes: list[str] = Field(
        default_factory=lambda: [
            "User.Read",
            "User.ReadBasic.All",
            "Team.ReadBasic.All",
            "ChannelMessage.Read.All",
            "ChannelMessage.Send",
            "Chat.ReadBasic",
            "Chat.ReadWrite",
            "Tasks.ReadWrite",
            "offline_access",
            "openid",
            "profile",
        ],
        description="Microsoft Graph delegated scopes requested by Teams device-code login.",
    )
    default_chat_id: str = Field(default="", description="Default Teams chat ID for sends")
    enabled: bool = Field(default=False)


class ConnectorMicrosoft365Settings(BaseModel):
    """Microsoft 365 connector settings for Graph-backed personal work data."""

    auth_provider: Literal["auto", "keychain", "azure_cli", "device_code"] = Field(
        default="auto",
        description=(
            "How Microsoft 365 resolves Graph tokens: auto tries env/keychain, cached "
            "device-code refresh, then Azure CLI."
        ),
    )
    token_env: str = Field(
        default="M365_GRAPH_TOKEN",
        description="Environment variable or keychain name holding a Microsoft Graph access token.",
    )
    fallback_token_envs: list[str] = Field(
        default_factory=lambda: ["TEAMS_GRAPH_TOKEN"],
        description="Fallback token names to try when token_env is missing.",
    )
    base_url: str = Field(
        default="https://graph.microsoft.com/v1.0",
        description="Microsoft Graph API base URL.",
    )
    azure_cli_timeout_s: int = Field(
        default=15,
        ge=1,
        le=120,
        description="Timeout for Azure CLI token retrieval.",
    )
    oauth_client_id: str = Field(
        default="",
        description="Optional Microsoft Entra public-client application ID for device-code login.",
    )
    oauth_client_id_env: str = Field(
        default="M365_GRAPH_CLIENT_ID",
        description="Environment variable holding the Microsoft 365 device-code public client ID.",
    )
    oauth_tenant: str = Field(
        default="organizations",
        description="Microsoft identity tenant for device-code login.",
    )
    oauth_scopes: list[str] = Field(
        default_factory=lambda: [
            "User.Read",
            "Mail.Read",
            "Calendars.Read",
            "Files.Read",
            "Chat.Read",
            "Chat.ReadBasic",
            "Team.ReadBasic.All",
            "ChannelMessage.Read.All",
            "offline_access",
            "openid",
            "profile",
        ],
        description="Microsoft Graph delegated scopes requested by Microsoft 365 sync.",
    )
    default_sources: list[str] = Field(
        default_factory=lambda: ["mail", "calendar", "files", "teams"],
        description="Sources used by `sb connectors m365-sync` when --source is omitted.",
    )
    mail_folder_id: str = Field(default="inbox", description="Mail folder id to sync.")
    mail_query: str = Field(default="", description="Optional Microsoft Graph mail search query.")
    mail_limit: int = Field(default=25, ge=1, le=200)
    calendar_days_back: int = Field(default=7, ge=0, le=365)
    calendar_days_ahead: int = Field(default=30, ge=1, le=365)
    calendar_limit: int = Field(default=50, ge=1, le=500)
    drive_limit: int = Field(default=50, ge=1, le=500)
    chats_limit: int = Field(default=10, ge=0, le=100)
    chat_messages_per_chat: int = Field(default=10, ge=0, le=100)
    team_channel_ids: list[str] = Field(
        default_factory=list,
        description="Optional Teams channel ids as TEAM_ID/CHANNEL_ID or TEAM_ID|CHANNEL_ID.",
    )
    channel_messages_per_channel: int = Field(default=20, ge=0, le=100)
    download_files: bool = Field(
        default=False,
        description="Download supported OneDrive files in addition to metadata notes.",
    )
    download_extensions: list[str] = Field(
        default_factory=lambda: [
            ".md",
            ".markdown",
            ".txt",
            ".html",
            ".htm",
            ".csv",
            ".pdf",
            ".docx",
            ".doc",
            ".pptx",
            ".ppt",
            ".xlsx",
            ".xls",
        ],
        description="File extensions eligible for OneDrive downloads.",
    )
    max_file_bytes: int = Field(default=2_000_000, ge=1024, le=50_000_000)
    output_dir: str = Field(default="02_sources/microsoft365")
    enabled: bool = Field(default=False)


class ConnectorSettings(BaseModel):
    """SaaS source connector settings."""

    notion: ConnectorNotionSettings = Field(default_factory=ConnectorNotionSettings)
    github: ConnectorGitHubSettings = Field(default_factory=ConnectorGitHubSettings)
    gmail: ConnectorGmailSettings = Field(default_factory=ConnectorGmailSettings)
    gcal: ConnectorGCalSettings = Field(default_factory=ConnectorGCalSettings)
    slack: ConnectorSlackSettings = Field(default_factory=ConnectorSlackSettings)
    teams: ConnectorTeamsSettings = Field(default_factory=ConnectorTeamsSettings)
    microsoft365: ConnectorMicrosoft365Settings = Field(
        default_factory=ConnectorMicrosoft365Settings
    )
    linear: ConnectorLinearSettings = Field(default_factory=ConnectorLinearSettings)
    asana: ConnectorAsanaSettings = Field(default_factory=ConnectorAsanaSettings)
    discord: ConnectorDiscordSettings = Field(default_factory=ConnectorDiscordSettings)
    obsidian: ConnectorObsidianSettings = Field(default_factory=ConnectorObsidianSettings)


class ShellExecSettings(BaseModel):
    """Governed local shell execution policy."""

    enabled: bool = Field(default=False)
    isolation_backend: Literal["docker", "e2b", "local"] = Field(
        default="local",
        description="Isolation backend used for shell_exec preflight decisions.",
    )
    network_mode: Literal["none", "restricted", "on"] = Field(
        default="on",
        description="Network isolation mode used for shell_exec preflight decisions.",
    )
    require_hard_sandbox_for_writes: bool = Field(
        default=True,
        description="Require docker/e2b isolation for write-like shell_exec commands.",
    )
    allow_unsafe_local: bool = Field(
        default=False,
        description="Allow write-like shell_exec commands to run on the local host executor.",
    )
    allowlist: list[str] = Field(
        default_factory=lambda: ["git", "ls", "pytest", "python", "python3", "ruff"],
        description="Allowed executable names for shell_exec.",
    )
    denylist: list[str] = Field(
        default_factory=lambda: [
            "rm",
            "mv",
            "chmod",
            "chown",
            "dd",
            "mkfs",
            "shutdown",
            "reboot",
            "curl",
            "wget",
            "ssh",
        ],
        description="Blocked executable names for shell_exec.",
    )
    timeout_s: int = Field(default=30, ge=1, le=600)
    cwd_root: Path = Field(default_factory=_get_repo_root)
    writable_roots: list[Path] = Field(
        default_factory=list,
        description="Optional roots where write-like shell_exec commands may operate.",
    )
    stdout_limit_bytes: int = Field(default=20000, ge=512, le=200000)
    stderr_limit_bytes: int = Field(default=20000, ge=512, le=200000)


class WebFetchSettings(BaseModel):
    """Readable web fetch/extraction policy."""

    enabled: bool = Field(default=True)
    timeout_s: int = Field(default=15, ge=1, le=120)
    allow_domains: list[str] = Field(default_factory=list)
    deny_domains: list[str] = Field(default_factory=list)
    cache_enabled: bool = Field(default=True)
    cache_ttl_seconds: int = Field(default=21600, ge=0, le=604800)
    max_content_chars: int = Field(default=20000, ge=1000, le=500000)


class CalendarSettings(BaseModel):
    """Local calendar context configuration."""

    ics_paths: list[Path] = Field(default_factory=list)
    enable_local_ics: bool = Field(default=True)


class TimeSettings(BaseModel):
    """Global local-time interpretation and display policy."""

    timezone_source: Literal["system", "utc"] = Field(default="system")
    timezone: str | None = Field(default=None)
    apply_local_timezone_to_prompts: bool = Field(default=True)
    assume_naive_datetimes_are_local: bool = Field(default=True)


class AppleSettings(BaseModel):
    """Local Apple Mail/Calendar/Reminders integration settings."""

    enabled: bool = Field(default=False)
    preferred_provider: Literal["auto", "native", "mcp"] = Field(default="auto")
    preferred_mail_account_names: list[str] = Field(default_factory=list)
    preferred_calendar_names: list[str] = Field(default_factory=list)
    mcp_server_name: str | None = Field(default=None)
    mcp_timeout_s: int = Field(default=5, ge=1, le=120)
    native_timeout_s: int = Field(default=5, ge=1, le=120)
    index_rebuild_timeout_s: int = Field(default=60, ge=5, le=600)
    local_index_enabled: bool = Field(default=False)
    body_preview_limit: int = Field(default=280, ge=80, le=2000)
    unread_lookback_days: int = Field(default=14, ge=1, le=365)
    default_limit: int = Field(default=20, ge=1, le=200)


class IntegrationToggleSettings(BaseModel):
    """Feature flags for optional integrations."""

    github_enabled: bool = Field(default=False)
    slack_enabled: bool = Field(default=False)
    slack_export_paths: list[Path] = Field(default_factory=list)
    email_enabled: bool = Field(default=False)
    email_mbox_paths: list[Path] = Field(default_factory=list)
    notion_enabled: bool = Field(default=False)
    notion_sync_mapping_path: Path | None = None
    obsidian_enabled: bool = Field(default=True)
    obsidian_canvas_paths: list[Path] = Field(default_factory=list)


class ModelRoutingSettings(BaseModel):
    """Task-aware provider routing knobs."""

    enabled: bool = Field(default=True)
    cheap_tier_max_context_tokens: int = Field(default=4000, ge=256, le=64000)
    prefer_fast_for_latency_sensitive: bool = Field(default=True)
    prefer_deep_when_tools_required: bool = Field(default=True)
    default_reasoning_depth: Literal["low", "medium", "high"] = Field(default="medium")
    preferred_local_profile: str | None = Field(
        default=None,
        description="Preferred hardware-aware local model profile id when available.",
    )


class ChatSettings(BaseModel):
    """Chat UX defaults."""

    streaming_enabled: bool = Field(default=True)
    default_provider: str = Field(default="openai", description="Default LLM provider for sb chat")
    default_model: str | None = Field(
        default=None, description="Default model override (None = provider default)"
    )


class IntelligenceSettings(BaseModel):
    """Intelligence layer configuration."""

    enabled: bool = Field(default=True, description="Enable the intelligence subsystem")
    lookback_days: int = Field(
        default=30,
        ge=1,
        le=365,
        description="Default lookback window for dream cycles",
    )
    auto_promote_threshold: float = Field(
        default=0.8,
        ge=0.0,
        le=1.0,
        description="Importance threshold for auto-promoting insights to LTM",
    )
    dedup_threshold: float = Field(
        default=0.85,
        ge=0.0,
        le=1.0,
        description="Cosine similarity threshold for insight deduplication",
    )
    strategy_tips_limit: int = Field(
        default=20,
        ge=1,
        le=100,
        description="Maximum strategy tips injected into prompt context",
    )
    insights_limit: int = Field(
        default=12,
        ge=1,
        le=50,
        description="Maximum insights injected into prompt context",
    )
    autonomous_research_enabled: bool = Field(
        default=True,
        description="Enable autonomous research queue and processing capabilities",
    )
    ignorance_auto_queue: bool = Field(
        default=True,
        description="Automatically enqueue research tasks when assistant expresses uncertainty",
    )
    research_queue_max_pending: int = Field(
        default=200,
        ge=1,
        le=5000,
        description="Upper bound for pending autonomous research queue items",
    )
    research_patch_dir: str = Field(
        default="vault/05_playbooks/knowledge_patches",
        description="Relative or absolute directory for autonomous knowledge patch outputs",
    )
    chief_of_staff_enabled: bool = Field(
        default=True,
        description="Enable proactive chief-of-staff note generation",
    )


class SkillSettings(BaseModel):
    """First-class SKILL.md subsystem configuration."""

    enabled: bool = Field(default=True, description="Enable skill routing in chat")
    roots: list[Path] = Field(
        default_factory=_default_skill_roots,
        description="Skill root directories to scan",
    )
    include_codex_home: bool = Field(
        default=False,
        description="Also scan $CODEX_HOME/skills",
    )
    max_selected: int = Field(
        default=3,
        ge=1,
        le=10,
        description="Max skills to inject per turn",
    )
    strict_validation: bool = Field(
        default=True,
        description="Use strict validation rules",
    )
    persist_registry: bool = Field(
        default=True,
        description="Persist skill registry to SQLite",
    )
    score_threshold: float = Field(
        default=0.10,
        ge=0.0,
        le=1.0,
        description="Minimum routing score for skill selection",
    )


class CodifiedContextSettings(BaseModel):
    """Codified-context routing and drift-detection settings."""

    enabled: bool = Field(default=True, description="Enable codified-context routing helpers")
    registry_path: Path = Field(
        default_factory=_get_context_subsystem_registry_path,
        description="Subsystem registry YAML path for codified context services",
    )
    default_top_k: int = Field(
        default=5,
        ge=1,
        le=50,
        description="Default top-k for codified-context matching",
    )
    drift_check_enabled: bool = Field(
        default=True,
        description="Enable preflight context drift checks for pack/tasks commands",
    )
    drift_base_ref: str = Field(
        default="HEAD~1",
        description="Git base ref used by drift detector",
    )
    drift_strict: bool = Field(
        default=False,
        description="Block command execution when drift is detected",
    )


class LocalModelProfileSettings(BaseModel):
    """User-configurable hardware-aware local model profile."""

    profile_id: str = Field(description="Stable profile id, e.g. ollama-qwen3.5-9b-q4")
    provider: str = Field(description="Provider name, e.g. ollama, huggingface, local")
    model: str = Field(description="Provider model id or tag")
    backend: str = Field(default="", description="Runtime backend label; defaults to provider")
    locality: Literal["local", "remote"] = Field(default="local")
    parameter_count_b: float | None = Field(default=None, ge=0)
    quantization: str = Field(default="unknown")
    weight_format: str = Field(default="unknown")
    context_tokens: int = Field(default=4096, ge=1)
    context_policy: Literal["fixed", "ollama-vram"] = Field(default="fixed")
    min_ram_gib: float | None = Field(default=None, ge=0)
    recommended_ram_gib: float | None = Field(default=None, ge=0)
    min_vram_gib: float | None = Field(default=None, ge=0)
    recommended_vram_gib: float | None = Field(default=None, ge=0)
    supports_native_tool_calling: bool = Field(default=False)
    supports_streaming: bool = Field(default=True)
    notes: list[str] = Field(default_factory=list)


class ModelSettings(BaseModel):
    """Model alias configuration."""

    aliases: dict[str, str] = Field(default_factory=lambda: dict(_DEFAULT_MODEL_ALIASES))
    context_windows: dict[str, int] = Field(
        default_factory=lambda: {
            "claude-opus-4-7": 1_000_000,
            "claude-sonnet-4-6": 1_000_000,
            "gpt-5.5": 1_050_000,
            "openai/gpt-5.5": 1_050_000,
            "anthropic.claude-opus-4-7": 1_000_000,
            "claude-sonnet-4-20250514": 200_000,
            "claude-opus-4-20250514": 200_000,
            "gpt-4o": 128_000,
            "gpt-4o-mini": 128_000,
            "gpt-oss-120b": 131_072,
            "openai/gpt-oss-120b": 131_072,
            "accounts/fireworks/models/gpt-oss-120b": 131_072,
            "gemini-3.1-pro-preview": 1_048_576,
            "gemini-3-flash-preview": 1_048_576,
            "gemini-flash-latest": 1_048_576,
            "gemini-2.0-flash": 1_000_000,
            "gemini-2.0-pro": 1_000_000,
            "gemini-2.5-flash": 1_000_000,
            "gemini-2.5-pro": 1_000_000,
            "grok-4.3": 1_000_000,
            "mistral-medium-3-5": 262_144,
            "command-a-03-2025": 256_000,
            "sonar-pro": 200_000,
            "qwen3-coder-plus": 1_000_000,
            "qwen3-coder-flash": 1_000_000,
            "qwen3-coder-next": 262_144,
            "qwen3-coder-480b-a35b-instruct": 262_144,
            "qwen3-coder-30b-a3b-instruct": 262_144,
            "qwen3.5:9b": 32_000,
        },
        description="Known model context window sizes in tokens",
    )
    local_profiles: list[LocalModelProfileSettings] = Field(
        default_factory=list,
        description="Additional or overriding hardware-aware local model profiles.",
    )


class MapsGroundingSettings(BaseModel):
    """Settings for Gemini Grounding with Google Maps."""

    provider: str = Field(
        default="gemini_api",
        description="Provider: gemini_api | vertex_ai (env: SB_TRAVEL_MAPS_GROUNDING_PROVIDER)",
    )
    model: str = Field(
        default="gemini-2.5-flash",
        description="Gemini model for grounding. Must be 2.x/2.5 (env: SB_TRAVEL_MAPS_GROUNDING_MODEL)",  # noqa: E501
    )
    enable_widget: bool = Field(
        default=False,
        description="Request Maps widget context token by default (env: SB_TRAVEL_MAPS_GROUNDING_ENABLE_WIDGET)",  # noqa: E501
    )
    cache_ttl_seconds: int = Field(
        default=21600,
        ge=0,
        description="Cache TTL in seconds (env: SB_TRAVEL_MAPS_GROUNDING_CACHE_TTL_SECONDS)",
    )
    timeout_seconds: int = Field(
        default=30,
        ge=1,
        le=300,
        description="Per-request timeout (env: SB_TRAVEL_MAPS_GROUNDING_TIMEOUT_SECONDS)",
    )
    max_retries: int = Field(
        default=2,
        ge=0,
        le=10,
        description="Retries on transient errors (env: SB_TRAVEL_MAPS_GROUNDING_MAX_RETRIES)",
    )

    @classmethod
    def from_env(cls) -> "MapsGroundingSettings":
        """Build settings from environment variables (takes priority over YAML)."""
        import os

        def _bool(key: str, default: bool) -> bool:
            v = os.environ.get(key, "").lower()
            if v in ("1", "true", "yes"):
                return True
            if v in ("0", "false", "no"):
                return False
            return default

        def _int(key: str, default: int) -> int:
            try:
                return int(os.environ[key])
            except (KeyError, ValueError):
                return default

        return cls(
            provider=os.environ.get("SB_TRAVEL_MAPS_GROUNDING_PROVIDER", "gemini_api"),
            model=os.environ.get("SB_TRAVEL_MAPS_GROUNDING_MODEL", "gemini-2.5-flash"),
            enable_widget=_bool("SB_TRAVEL_MAPS_GROUNDING_ENABLE_WIDGET", False),
            cache_ttl_seconds=_int("SB_TRAVEL_MAPS_GROUNDING_CACHE_TTL_SECONDS", 21600),
            timeout_seconds=_int("SB_TRAVEL_MAPS_GROUNDING_TIMEOUT_SECONDS", 30),
            max_retries=_int("SB_TRAVEL_MAPS_GROUNDING_MAX_RETRIES", 2),
        )


class VoiceSTTSettings(BaseModel):
    """Speech-to-text provider settings."""

    provider: str = Field(default="whisper-cli")
    model: str = Field(default="base")
    lang: str = Field(default="en")


class VoiceTTSSettings(BaseModel):
    """Text-to-speech provider settings."""

    provider: str = Field(default="system")
    voice_id: str | None = Field(default=None)
    rate: int = Field(default=175, ge=60, le=450)
    elevenlabs_model: str = Field(default="eleven_multilingual_v2")
    elevenlabs_output_format: str = Field(default="mp3_22050_32")


class VoiceVADSettings(BaseModel):
    """Voice activity detection settings."""

    mode: Literal["webrtcvad", "energy"] = Field(default="energy")
    silence_stop_ms: int = Field(default=900, ge=200, le=4000)


class VoiceStreamingSpeakSettings(BaseModel):
    """Assistant streaming speech rendering settings."""

    enabled: bool = Field(default=False)


class VoiceSettings(BaseModel):
    """Voice interaction settings for chat."""

    enabled: bool = Field(default=False)
    mode: Literal["push-to-talk", "vad", "hot-mic", "wake-word"] = Field(default="push-to-talk")
    wake_word: str | None = Field(default=None)
    barge_in: bool = Field(default=True)
    stt: VoiceSTTSettings = Field(default_factory=VoiceSTTSettings)
    tts: VoiceTTSSettings = Field(default_factory=VoiceTTSSettings)
    vad: VoiceVADSettings = Field(default_factory=VoiceVADSettings)
    streaming_speak: VoiceStreamingSpeakSettings = Field(
        default_factory=VoiceStreamingSpeakSettings
    )


class HeartbeatSettings(BaseModel):
    """Heartbeat daemon settings."""

    enabled: bool = Field(default=False)
    schedule: str = Field(
        default="0 7 * * *",
        description="Cron expression for heartbeat schedule (default: 07:00 daily)",
    )
    briefing_dir: str = Field(
        default="vault/daily",
        description="Directory for daily briefing files (relative to repo root)",
    )
    dry_run: bool = Field(
        default=False,
        description="Skip LLM synthesis; write raw connector data to daily log only",
    )
    launchagent_label: str = Field(default="com.secondbrain.heartbeat")


class ProactivitySettings(BaseModel):
    """Proactivity level settings."""

    level: Literal["observer", "advisor", "assistant", "partner"] = Field(
        default="advisor",
        description=(
            "observer: log only | advisor: briefings, no side effects | "
            "assistant: drafts with approval | partner: fully autonomous"
        ),
    )


class DraftSettings(BaseModel):
    """Draft management settings."""

    active_dir: str = Field(default="vault/drafts/active")
    sent_dir: str = Field(default="vault/drafts/sent")
    expired_dir: str = Field(default="vault/drafts/expired")
    expiry_days: int = Field(default=1, ge=1, le=30, description="Days until draft expires")
