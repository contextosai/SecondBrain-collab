"""Pydantic models for the SDK agent discovery facade."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class AgentListFilters(BaseModel):
    """Filters for read-only agent discovery."""

    tags: list[str] = Field(default_factory=list)
    intents: list[str] = Field(default_factory=list)
    domains: list[str] = Field(default_factory=list)
    patterns: list[str] = Field(default_factory=list)
    modalities: list[str] = Field(default_factory=list)
    safety_profiles: list[str] = Field(default_factory=list)
    all_status: bool = False
    status: str | None = None

    def registry_status(self) -> str | None:
        """Return the status value expected by ``AgentRegistry.list_agents``."""

        if self.status is not None:
            return self.status
        return None if self.all_status else "active"

    def to_query_items(self) -> list[tuple[str, str]]:
        """Serialize filters as repeated query-string items."""

        items: list[tuple[str, str]] = []
        for field, query_name in [
            ("tags", "tag"),
            ("intents", "intent"),
            ("domains", "domain"),
            ("patterns", "pattern"),
            ("modalities", "modality"),
            ("safety_profiles", "safety_profile"),
        ]:
            for value in getattr(self, field):
                items.append((query_name, value))
        if self.all_status:
            items.append(("all_status", "true"))
        if self.status is not None:
            items.append(("status", self.status))
        return items


class SDKAgentSummary(BaseModel):
    """SDK-safe read-only view of an agent manifest."""

    id: str
    slug: str
    name: str
    version: str
    description: str = ""
    author: str | None = None
    entrypoint: str
    runtime: dict[str, Any] = Field(default_factory=dict)
    capabilities: dict[str, Any] = Field(default_factory=dict)
    prompts: dict[str, Any] = Field(default_factory=dict)
    tools: dict[str, Any] = Field(default_factory=dict)
    subagents: dict[str, Any] = Field(default_factory=dict)
    memory: dict[str, Any] = Field(default_factory=dict)
    eval: dict[str, Any] = Field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""

    @classmethod
    def from_manifest(cls, manifest: Any) -> "SDKAgentSummary":
        """Build a summary from an ``AgentManifest`` without leaking internals."""

        return cls(
            id=manifest.id,
            slug=manifest.slug,
            name=manifest.name,
            version=manifest.version,
            description=manifest.description,
            author=manifest.author,
            entrypoint=manifest.entrypoint,
            runtime=manifest.runtime.model_dump(mode="json"),
            capabilities=manifest.capabilities.model_dump(mode="json"),
            prompts=manifest.prompts.model_dump(mode="json"),
            tools=manifest.tools.model_dump(mode="json"),
            subagents=manifest.subagents.model_dump(mode="json"),
            memory=manifest.memory.model_dump(mode="json"),
            eval=manifest.eval.model_dump(mode="json"),
            created_at=manifest.created_at,
            updated_at=manifest.updated_at,
        )


class SDKAgentPromptPack(BaseModel):
    """Resolved prompt pack content for an SDK-discovered agent."""

    pack_id: str
    agent_id: str
    version: str
    files: dict[str, str | None] = Field(default_factory=dict)
    system: str | None = None
    instructions: str | None = None
    examples: str | None = None
    tool_guides: str | None = None
    variables: dict[str, str] = Field(default_factory=dict)

    @classmethod
    def from_pack(
        cls, pack: Any, *, files: dict[str, str | None] | None = None
    ) -> "SDKAgentPromptPack":
        """Build a prompt-pack response from a loaded ``PromptPack``."""

        return cls(
            pack_id=pack.pack_id,
            agent_id=pack.agent_id,
            version=pack.version,
            files=files or {},
            system=pack.system,
            instructions=pack.instructions,
            examples=pack.examples,
            tool_guides=pack.tool_guides,
            variables=dict(pack.variables),
        )


class SDKBuiltinAgentDefinition(BaseModel):
    """SDK-safe view of a shipped built-in catalog definition."""

    ordinal: int
    agent_id: str
    slug: str
    name: str
    description: str
    prompt_id: str
    intents: list[str] = Field(default_factory=list)
    domains: list[str] = Field(default_factory=list)
    patterns: list[str] = Field(default_factory=list)
    modalities: list[str] = Field(default_factory=list)
    safety_profile: str = ""
    tool_policies: list[str] = Field(default_factory=list)
    tool_allowlist: list[str] = Field(default_factory=list)
    safety_notes: list[str] = Field(default_factory=list)
    eval_smoke: list[str] = Field(default_factory=list)
    memory_needs: list[str] = Field(default_factory=list)
    runtime: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def from_definition(cls, definition: Any) -> "SDKBuiltinAgentDefinition":
        """Build an SDK projection from ``BuiltinAgentDefinition``."""

        from brain.agent_builder.catalog import build_builtin_agent_manifest

        manifest = build_builtin_agent_manifest(definition)
        return cls(
            ordinal=definition.ordinal,
            agent_id=definition.agent_id,
            slug=definition.slug,
            name=definition.name,
            description=definition.description,
            prompt_id=definition.prompt_id,
            intents=list(definition.intents),
            domains=list(definition.profile.domains),
            patterns=list(definition.profile.patterns),
            modalities=list(definition.profile.modalities),
            safety_profile=definition.profile.safety_profile,
            tool_policies=list(definition.tool_policies),
            tool_allowlist=list(definition.tool_allowlist),
            safety_notes=list(definition.safety_notes),
            eval_smoke=list(definition.eval_smoke),
            memory_needs=[str(item) for item in definition.memory_needs],
            runtime=manifest.runtime.model_dump(mode="json"),
        )


class SDKBuiltinAgentPrompt(BaseModel):
    """Resolved built-in catalog prompt content."""

    agent_id: str
    agent_slug: str
    agent_name: str
    prompt_id: str
    version: str
    kind: str = ""
    status: str = ""
    source: str = ""
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    messages: list[dict[str, str]] = Field(default_factory=list)
    system: str = ""
    instructions: str = ""

    @classmethod
    def from_definition(cls, definition: Any) -> "SDKBuiltinAgentPrompt":
        """Resolve prompt content for one shipped catalog definition."""

        from brain.prompts import PromptStore

        template = PromptStore(allow_overrides=False).resolve(definition.prompt_id)
        messages = [
            {"role": message.role, "content": message.content} for message in template.messages
        ]
        system = next(
            (message["content"] for message in messages if message["role"] == "system"),
            "",
        )
        instructions = "\n\n".join(
            message["content"] for message in messages if message["role"] in {"developer", "user"}
        )
        return cls(
            agent_id=definition.agent_id,
            agent_slug=definition.slug,
            agent_name=definition.name,
            prompt_id=definition.prompt_id,
            version=template.version,
            kind=template.kind,
            status=template.status,
            source=template.source,
            description=template.description,
            tags=sorted(template.tags),
            messages=messages,
            system=system,
            instructions=instructions,
        )


class SDKBuiltinAgentRegistryEntry(BaseModel):
    """Registry status for one shipped built-in catalog definition."""

    ordinal: int
    agent_id: str
    slug: str
    name: str
    registered: bool = False
    prompt_pack_registered: bool = False
    default_sdk_runnable: bool = False
    definition_prompt_id: str = ""
    manifest_version: str | None = None
    manifest_prompt_pack_id: str | None = None
    prompt_pack_id: str | None = None
    prompt_pack_version: str | None = None
    issues: list[str] = Field(default_factory=list)


class SDKBuiltinCatalogRegistryStatus(BaseModel):
    """Read-only registry coverage summary for shipped catalog definitions."""

    total: int
    registered_count: int
    prompt_pack_count: int
    runnable_count: int
    missing_slugs: list[str] = Field(default_factory=list)
    prompt_pack_missing_slugs: list[str] = Field(default_factory=list)
    entries: list[SDKBuiltinAgentRegistryEntry] = Field(default_factory=list)


class AgentRunRequest(BaseModel):
    """Input for one read-only SDK agent run."""

    query: str
    intent: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    conversation_id: str | None = None
    require_advisory_read_only: bool = True


class AgentRunPolicy(BaseModel):
    """Read-only explanation of SDK agent-run eligibility."""

    agent_id: str
    agent_slug: str = ""
    agent_name: str = ""
    exists: bool = True
    default_sdk_runnable: bool = False
    advisory_read_only: bool = False
    local_executable: bool = False
    entrypoint: str = ""
    safety_profile: str = ""
    tags: list[str] = Field(default_factory=list)
    tool_allowlist: list[str] = Field(default_factory=list)
    mcp_tools: list[str] = Field(default_factory=list)
    blocked_tools: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)
    validation_errors: list[dict[str, Any]] = Field(default_factory=list)
    validation_warnings: list[dict[str, Any]] = Field(default_factory=list)


class AgentRunResult(BaseModel):
    """SDK-safe result for a blocking local agent run."""

    agent_id: str
    agent_slug: str = ""
    agent_name: str = ""
    intent: str = ""
    status: str
    text: str = ""
    message_id: str = ""
    trace_id: str = ""
    task_id: str = ""
    context_id: str = ""
    terminal_reason: str | None = None
    local_citations: list[Any] = Field(default_factory=list)
    web_citations: list[Any] = Field(default_factory=list)
    rendered_content_paths: list[str] = Field(default_factory=list)
    raw_result: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
