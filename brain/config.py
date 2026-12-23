"""Configuration management for SecondBrain."""

import os
from pathlib import Path
from typing import Any, Optional

import yaml
from pydantic import BaseModel, Field, model_validator

from brain import config_defaults as _config_defaults
from brain.config_types_core import (
    CaptureSettings,
    ChunkSettings,
    ContextSettings,
    IndriyaComputeSettings,
    IndriyaSettings,
    IngestSettings,
    MemoryDecaySettings,
    MemoryDedupSettings,
    MemoryRetrievalSettings,
    MemorySettings,
    PathSettings,
    PolicyRuleSettings,
    PolicySettings,
    PromotionSettings,
    ReasoningSettings,
    ResilienceSettings,
    RetrievalSettings,
    ScoringSettings,
)
from brain.config_types_runtime import (
    AgentProfileSettings,
    AgentSettings,
    AppleSettings,
    CalendarSettings,
    ChatSettings,
    CodifiedContextSettings,
    ConnectorGCalSettings,
    ConnectorGitHubSettings,
    ConnectorGmailSettings,
    ConnectorMicrosoft365Settings,
    ConnectorNotionSettings,
    ConnectorSettings,
    ConnectorSlackSettings,
    ControlPlaneSettings,
    DraftSettings,
    HeartbeatSettings,
    IntegrationToggleSettings,
    IntelligenceSettings,
    LocalModelProfileSettings,
    MapsGroundingSettings,
    ModelRoutingSettings,
    ModelSettings,
    ProactivitySettings,
    ResearchSettings,
    RuntimeQuotaSettings,
    RuntimeSettings,
    SandboxSettings,
    ShellExecSettings,
    SkillSettings,
    TimeSettings,
    VoiceSettings,
    VoiceStreamingSpeakSettings,
    VoiceSTTSettings,
    VoiceTTSSettings,
    VoiceVADSettings,
    WebFetchSettings,
)
from brain.registry import (
    deep_merge_dict,
    load_layered_payload,
    load_yaml_file,
    read_registry_snapshot_payload,
)

_default_mcp_server = _config_defaults._default_mcp_server
_default_control_plane_mcp_servers = _config_defaults._default_control_plane_mcp_servers
_merge_mcp_servers = _config_defaults._merge_mcp_servers
_DEFAULT_MODEL_ALIASES = _config_defaults._DEFAULT_MODEL_ALIASES
_PROJECT_OVERRIDABLE_KEYS = _config_defaults._PROJECT_OVERRIDABLE_KEYS


def _load_yaml_path(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with open(path) as f:
        payload = yaml.safe_load(f) or {}
    return payload if isinstance(payload, dict) else {}


def _coerce_import_paths(raw: Any, *, base_dir: Path) -> list[Path]:
    if raw is None:
        return []
    values = raw if isinstance(raw, list) else [raw]
    resolved: list[Path] = []
    for value in values:
        candidate = Path(str(value)).expanduser()
        if not candidate.is_absolute():
            candidate = (base_dir / candidate).resolve()
        resolved.append(candidate)
    return resolved


def _expand_config_imports(config_path: Path, payload: dict[str, Any]) -> list[Path]:
    include_dir = config_path.parent / "config.d"
    discovered = sorted(include_dir.glob("*.yaml")) + sorted(include_dir.glob("*.yml"))
    explicit = _coerce_import_paths(payload.get("imports"), base_dir=config_path.parent)
    seen: set[Path] = set()
    ordered: list[Path] = []
    for candidate in [*discovered, *explicit]:
        if candidate in seen:
            continue
        seen.add(candidate)
        ordered.append(candidate)
    return ordered


def _load_config_payload(config_path: Path) -> dict[str, Any]:
    base_payload = _load_yaml_path(config_path)
    imports = _expand_config_imports(config_path, base_payload)
    merged = dict(base_payload)
    for import_path in imports:
        merged = deep_merge_dict(merged, _load_yaml_path(import_path))
    merged.pop("imports", None)
    return merged


def _record_origin_paths(
    payload: Any,
    *,
    source_path: Path,
    prefix: str = "",
    origins: dict[str, str] | None = None,
) -> dict[str, str]:
    if origins is None:
        origins = {}
    if isinstance(payload, dict):
        for key, value in payload.items():
            dotted = f"{prefix}.{key}" if prefix else str(key)
            _record_origin_paths(
                value,
                source_path=source_path,
                prefix=dotted,
                origins=origins,
            )
    else:
        origins[prefix] = str(source_path)
    return origins


def _load_config_payload_with_sources(config_path: Path) -> tuple[dict[str, Any], dict[str, str]]:
    base_payload = _load_yaml_path(config_path)
    imports = _expand_config_imports(config_path, base_payload)
    merged = dict(base_payload)
    origins = _record_origin_paths(base_payload, source_path=config_path)
    for import_path in imports:
        import_payload = _load_yaml_path(import_path)
        merged = deep_merge_dict(merged, import_payload)
        origins = _record_origin_paths(import_payload, source_path=import_path, origins=origins)
    merged.pop("imports", None)
    origins.pop("imports", None)
    return merged, origins


def get_config_path() -> Path:
    """Get the configuration file path."""
    if env_path := os.environ.get("SB_CONFIG"):
        return Path(env_path)
    return Path.home() / ".config" / "secondbrain" / "config.yaml"


def _base_state_dir() -> Path:
    if env_path := os.environ.get("SB_STATE_DIR"):
        return Path(env_path)
    return Path.home() / ".secondbrain" / "state"


def _base_vault_dir() -> Path:
    if env_path := os.environ.get("SB_VAULT_DIR"):
        return Path(env_path)
    return Path.cwd() / "vault"


def _workspace_scope() -> Optional[str]:
    """Return the active workspace_id when ``SB_MULTI_TENANT=1`` is set, else None.

    Imported lazily so the workspace package never loads in single-tenant mode
    (preserving the byte-identical behavior promise when the flag is off).
    """
    if os.environ.get("SB_MULTI_TENANT", "").strip().lower() not in {
        "1",
        "true",
        "yes",
        "on",
    }:
        return None
    try:
        from brain.workspaces.middleware import current_workspace_id

        return current_workspace_id()
    except Exception:  # noqa: BLE001
        return None


def get_state_dir() -> Path:
    """Get the state directory path.

    When ``SB_MULTI_TENANT=1`` and a workspace ContextVar is set, the path is
    scoped to ``<base>/<workspace_id>/``. Otherwise the legacy single-tenant
    path is returned unchanged.
    """
    base = _base_state_dir()
    ws = _workspace_scope()
    if ws is None:
        return base
    return base / ws


def get_vault_dir() -> Path:
    """Get the vault directory path.

    When ``SB_MULTI_TENANT=1`` and a workspace ContextVar is set, the path is
    scoped to ``<base>/<workspace_id>/``. Otherwise the legacy single-tenant
    path is returned unchanged.
    """
    base = _base_vault_dir()
    ws = _workspace_scope()
    if ws is None:
        return base
    return base / ws


def get_prompts_dir() -> Path:
    """Get the prompt overrides directory path."""
    if env_path := os.environ.get("SB_PROMPTS_DIR"):
        return Path(env_path)
    return get_vault_dir() / "_prompts"


def get_wiki_dir() -> Path:
    """Get the wiki directory path.

    Default: <project-root>/wiki  (a sibling of vault/, git-tracked).
    Override: SB_WIKI_DIR environment variable.
    """
    if env_path := os.environ.get("SB_WIKI_DIR"):
        return Path(env_path)
    # Use the repo root (same parent as brain/ and vault/) rather than cwd()
    return Path(__file__).resolve().parents[1] / "wiki"


def get_contracts_dir() -> Path:
    """Get the runtime contracts directory path."""
    from brain.contracts.paths import runtime_contracts_dir

    return runtime_contracts_dir()


def get_repo_root() -> Path:
    """Get repository root for local policy defaults."""
    return Path(__file__).resolve().parent.parent


def get_registry_dir() -> Path:
    """Get the committed registry directory path."""
    from brain.contracts.paths import registry_contracts_dir

    return registry_contracts_dir()


def get_agent_registry_path() -> Path:
    """Get the committed agent profiles registry file path."""
    if env_path := os.environ.get("SB_AGENT_REGISTRY_PATH"):
        return Path(env_path)
    from brain.contracts.paths import registry_contract_path

    return registry_contract_path("agent_profiles.yaml")


def get_task_template_registry_path() -> Path:
    """Get the committed task template registry file path."""
    if env_path := os.environ.get("SB_TASK_TEMPLATE_REGISTRY_PATH"):
        return Path(env_path)
    from brain.contracts.paths import registry_contract_path

    return registry_contract_path("task_templates.yaml")


def get_context_subsystem_registry_path() -> Path:
    """Get the committed codified context subsystem registry file path."""
    if env_path := os.environ.get("SB_CONTEXT_SUBSYSTEM_REGISTRY_PATH"):
        return Path(env_path)
    from brain.contracts.paths import registry_contract_path

    return registry_contract_path("context_subsystems.yaml")


def get_role_protocol_registry_path() -> Path:
    """Get the committed institutional role protocol registry file path."""
    if env_path := os.environ.get("SB_ROLE_PROTOCOL_REGISTRY_PATH"):
        return Path(env_path)
    from brain.contracts.paths import registry_contract_path

    return registry_contract_path("role_protocols.yaml")


class Settings(BaseModel):
    """Main settings container."""

    paths: PathSettings = Field(default_factory=PathSettings)
    chunking: ChunkSettings = Field(default_factory=ChunkSettings)
    retrieval: RetrievalSettings = Field(default_factory=RetrievalSettings)
    memory: MemorySettings = Field(default_factory=MemorySettings)
    intelligence: IntelligenceSettings = Field(default_factory=IntelligenceSettings)
    ingest: IngestSettings = Field(default_factory=IngestSettings)
    scoring: ScoringSettings = Field(default_factory=ScoringSettings)
    promotion: PromotionSettings = Field(default_factory=PromotionSettings)
    capture: CaptureSettings = Field(default_factory=CaptureSettings)
    indriya: IndriyaSettings = Field(default_factory=IndriyaSettings)
    resilience: ResilienceSettings = Field(default_factory=ResilienceSettings)
    context: ContextSettings = Field(default_factory=ContextSettings)
    reasoning: ReasoningSettings = Field(default_factory=ReasoningSettings)
    policies: PolicySettings = Field(default_factory=PolicySettings)
    runtime: RuntimeSettings = Field(default_factory=RuntimeSettings)
    control_plane: ControlPlaneSettings = Field(default_factory=ControlPlaneSettings)
    agents: AgentSettings = Field(default_factory=AgentSettings)
    research: ResearchSettings = Field(default_factory=ResearchSettings)
    sandbox: SandboxSettings = Field(default_factory=SandboxSettings)
    connectors: ConnectorSettings = Field(default_factory=ConnectorSettings)
    shell_exec: ShellExecSettings = Field(default_factory=ShellExecSettings)
    web_fetch: WebFetchSettings = Field(default_factory=WebFetchSettings)
    time: TimeSettings = Field(default_factory=TimeSettings)
    calendar: CalendarSettings = Field(default_factory=CalendarSettings)
    apple: AppleSettings = Field(default_factory=AppleSettings)
    integrations: IntegrationToggleSettings = Field(default_factory=IntegrationToggleSettings)
    model_routing: ModelRoutingSettings = Field(default_factory=ModelRoutingSettings)
    chat: ChatSettings = Field(default_factory=ChatSettings)
    skills: SkillSettings = Field(default_factory=SkillSettings)
    codified_context: CodifiedContextSettings = Field(default_factory=CodifiedContextSettings)
    models: ModelSettings = Field(default_factory=ModelSettings)
    voice: VoiceSettings = Field(default_factory=VoiceSettings)
    maps_grounding: MapsGroundingSettings = Field(default_factory=MapsGroundingSettings)
    workflow_paths: list[str] = Field(default_factory=lambda: ["ops/workflows"])
    workflow_overlay_paths: list[str] = Field(default_factory=lambda: ["~/.secondbrain/workflows"])
    workflow_cache_enabled: bool = Field(default=True)
    allowed_file_roots: list[str] = Field(
        default_factory=lambda: [str(get_repo_root()), str(Path.cwd())]
    )
    heartbeat: HeartbeatSettings = Field(default_factory=HeartbeatSettings)
    proactivity: ProactivitySettings = Field(default_factory=ProactivitySettings)
    drafts: DraftSettings = Field(default_factory=DraftSettings)

    @model_validator(mode="after")
    def _agree_on_default_provider(self) -> "Settings":
        """Let whichever provider setting the user wrote fill in the other.

        `chat.default_provider` and `resilience.providers` both name the default
        provider, and about half the callers read each. Onboarding writes only the
        second, so `sb ask` and `sb chat` kept using the built-in default of the
        first. When both are written, both are left alone.
        """
        chosen = "default_provider" in self.chat.model_fields_set
        listed = "providers" in self.resilience.model_fields_set
        if listed and not chosen:
            first = next((name for name in self.resilience.providers if str(name).strip()), None)
            if first:
                self.chat.default_provider = first
        elif chosen and not listed:
            self.resilience.providers = [self.chat.default_provider]
        return self

    @classmethod
    def load(cls, config_path: Optional[Path] = None) -> "Settings":
        """Load settings from YAML file or use defaults.

        Layering order: user config < project config < env vars.
        Project config is loaded from ``.secondbrain/config.yaml`` in the
        current working directory and only project-safe keys are merged.
        """
        if config_path is None:
            config_path = get_config_path()

        defaults = cls()
        settings: Settings
        config_origins: dict[str, str] = {}
        if config_path.exists():
            data = _load_config_payload(config_path)
            config_origins = _record_origin_paths(data, source_path=config_path)
            settings = cls.model_validate(data)
            raw_control_plane = data.get("control_plane") if isinstance(data, dict) else None
            if isinstance(raw_control_plane, dict) and "mcp_servers" in raw_control_plane:
                settings.control_plane.mcp_servers = _merge_mcp_servers(
                    defaults.control_plane.mcp_servers,
                    raw_control_plane.get("mcp_servers"),
                )
            else:
                settings.control_plane.mcp_servers = _merge_mcp_servers(
                    defaults.control_plane.mcp_servers,
                    settings.control_plane.mcp_servers,
                )
        else:
            data = {}
            settings = defaults

        project_config_path = Path.cwd() / ".secondbrain" / "config.yaml"
        if project_config_path.exists():
            project_data = _load_config_payload(project_config_path)
            if isinstance(project_data, dict):
                safe_data = {
                    k: v for k, v in project_data.items() if k in _PROJECT_OVERRIDABLE_KEYS
                }
                if safe_data:
                    merged_data = deep_merge_dict(
                        data if isinstance(data, dict) else {},
                        safe_data,
                    )
                    settings = cls.model_validate(merged_data)
                    config_origins.update(
                        _record_origin_paths(safe_data, source_path=project_config_path)
                    )

        settings._config_origins = config_origins  # type: ignore[attr-defined]

        if env_state := os.environ.get("SB_STATE_DIR"):
            settings.paths.state_dir = Path(env_state)
        if env_vault := os.environ.get("SB_VAULT_DIR"):
            settings.paths.vault = Path(env_vault)
        if env_prompts := os.environ.get("SB_PROMPTS_DIR"):
            settings.paths.prompts_dir = Path(env_prompts)

        _apply_agent_registry_layers(settings)
        return settings

    def save(self, config_path: Optional[Path] = None) -> None:
        """Save settings to YAML file."""
        if config_path is None:
            config_path = get_config_path()

        config_path.parent.mkdir(parents=True, exist_ok=True)
        from brain.utils.atomic_write import atomic_write_text

        atomic_write_text(
            config_path,
            yaml.dump(self.model_dump(mode="json"), default_flow_style=False),
            mode=0o600,
        )


def resolve_model(alias: str, settings: "Settings | None" = None) -> str:
    """Resolve a model alias to its full model ID."""
    if settings is not None:
        resolved = settings.models.aliases.get(alias)
        if resolved:
            return resolved
    return _DEFAULT_MODEL_ALIASES.get(alias, alias)


_settings: Optional[Settings] = None


def get_settings() -> Settings:
    """Get the global settings instance."""
    global _settings
    if _settings is None:
        _settings = Settings.load()
    return _settings


def reset_settings() -> None:
    """Reset the global settings (useful for testing)."""
    global _settings
    _settings = None
    from brain.mcp.cache import reset_cache as reset_mcp_cache

    reset_mcp_cache()


def _apply_agent_registry_layers(settings: Settings) -> None:
    """Apply layered agent profile registry overrides without breaking defaults."""
    base_payload = settings.agents.model_dump(mode="python")
    repo_payload = load_yaml_file(get_agent_registry_path())
    vault_payload = load_yaml_file(settings.paths.vault / "_registries" / "agent_profiles.yaml")
    snapshot_payload = read_registry_snapshot_payload(
        settings.paths.db_path,
        scope="agent_profiles",
        snapshot_name="active",
    )
    merged_base = deep_merge_dict(
        repo_payload if isinstance(repo_payload, dict) else {}, base_payload
    )
    merged = load_layered_payload(
        base_payload=merged_base,
        repo_payload={},
        vault_payload=vault_payload,
        snapshot_payload=snapshot_payload,
    )
    merged = _normalize_agent_registry_payload(merged)
    try:
        resolved = AgentSettings.model_validate(merged)
    except Exception:
        return
    if resolved.default_profile not in resolved.profiles and resolved.profiles:
        resolved.default_profile = sorted(resolved.profiles.keys())[0]
    settings.agents = resolved


def _normalize_agent_registry_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Normalize YAML bool-coerced fields (on/off) before pydantic validation."""
    normalized = dict(payload)
    raw_profiles = normalized.get("profiles")
    if not isinstance(raw_profiles, dict):
        return normalized
    fixed_profiles: dict[str, Any] = {}
    for profile_name, profile_payload in raw_profiles.items():
        if not isinstance(profile_payload, dict):
            fixed_profiles[str(profile_name)] = profile_payload
            continue
        profile = dict(profile_payload)
        web_mode = profile.get("web_mode")
        if isinstance(web_mode, bool):
            profile["web_mode"] = "on" if web_mode else "off"
        think_level = profile.get("think_level")
        if isinstance(think_level, bool):
            profile["think_level"] = "high" if think_level else "off"
        fixed_profiles[str(profile_name)] = profile
    normalized["profiles"] = fixed_profiles
    return normalized


__all__ = [
    "AgentProfileSettings",
    "AgentSettings",
    "AppleSettings",
    "CalendarSettings",
    "CaptureSettings",
    "ChatSettings",
    "ChunkSettings",
    "CodifiedContextSettings",
    "ConnectorGitHubSettings",
    "ConnectorGmailSettings",
    "ConnectorGCalSettings",
    "ConnectorMicrosoft365Settings",
    "ConnectorSlackSettings",
    "ConnectorNotionSettings",
    "ConnectorSettings",
    "DraftSettings",
    "HeartbeatSettings",
    "ProactivitySettings",
    "ContextSettings",
    "ControlPlaneSettings",
    "IndriyaComputeSettings",
    "IndriyaSettings",
    "IngestSettings",
    "IntelligenceSettings",
    "IntegrationToggleSettings",
    "LocalModelProfileSettings",
    "MapsGroundingSettings",
    "MemoryDecaySettings",
    "MemoryDedupSettings",
    "MemoryRetrievalSettings",
    "MemorySettings",
    "ModelRoutingSettings",
    "ModelSettings",
    "PathSettings",
    "PolicyRuleSettings",
    "PolicySettings",
    "PromotionSettings",
    "ReasoningSettings",
    "ResearchSettings",
    "RuntimeQuotaSettings",
    "RuntimeSettings",
    "ResilienceSettings",
    "RetrievalSettings",
    "SandboxSettings",
    "ScoringSettings",
    "Settings",
    "ShellExecSettings",
    "SkillSettings",
    "TimeSettings",
    "VoiceSettings",
    "VoiceSTTSettings",
    "VoiceStreamingSpeakSettings",
    "VoiceTTSSettings",
    "VoiceVADSettings",
    "WebFetchSettings",
    "_load_config_payload_with_sources",
    "get_agent_registry_path",
    "get_config_path",
    "get_context_subsystem_registry_path",
    "get_contracts_dir",
    "get_prompts_dir",
    "get_registry_dir",
    "get_repo_root",
    "get_role_protocol_registry_path",
    "get_settings",
    "get_state_dir",
    "get_task_template_registry_path",
    "get_vault_dir",
    "reset_settings",
    "resolve_model",
]
