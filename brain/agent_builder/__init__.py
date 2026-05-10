"""AgentBuilder system for SecondBrain.

Public API
----------
AgentManifest           — full agent specification (Pydantic model)
PromptPackManifest      — index of prompt files on disk
MCPServerRef            — MCP server + tool binding
AgentRef                — sub-agent reference (A2A)
A2AEnvelope             — typed A2A message wrapper

AgentRegistry           — SQLite-backed CRUD + intent discovery
AgentRuntime            — A2A dispatch and local execution via registry
AgentScaffolder         — atomic file generation
AgentBuilderWizard      — interactive interview
AgentBuilderAgent       — high-level orchestrator (wizard→scaffold→register)
validate_agent_registration() — structured validation before registry writes
advisory_read_only_blocked_tools() — inspect write-capable tools for read-only policy

PromptPack              — resolved prompt content container
load_prompt_pack()      — load prompt files from disk
render_template()       — {var} substitution
"""

from .models import (
    A2AEnvelope,
    A2AProtocol,
    AgentManifest,
    AgentRef,
    CapabilitiesSpec,
    EvalSpec,
    IOContract,
    MCPServerRef,
    MemorySpec,
    PromptFilesSpec,
    PromptPackManifest,
    PromptsSpec,
    RuntimeSpec,
    SubagentsSpec,
    ToolsSpec,
)
from .catalog import (
    AgentCapabilityProfile,
    BuiltinAgentDefinition,
    build_builtin_agent_manifest,
    get_builtin_agent_definition,
    iter_builtin_agent_definitions,
)
from .registry import AgentRegistry
from .prompt_pack import PromptPack, load_prompt_pack, render_template
from .scaffolder import AgentScaffolder, ScaffoldResult
from .runtime import AgentRuntime, CallResult, ExecutionResult, SendMessageResult
from .wizard import AgentBuilderWizard, WizardResult, WizardSession
from .agent import AgentBuilderAgent
from .auto_builder import AutoAgentBuilder, AutoBuildError, AutoBuildResult
from .demo_runner import AgentDemoRunner, DemoResult
from .seed import seed_builtin_agents, SEED_VERSION
from .validation import (
    AgentValidationError,
    AgentValidationIssue,
    AgentValidationResult,
    advisory_read_only_blocked_tools,
    validate_agent_registration,
)

__all__ = [
    # Models
    "A2AEnvelope",
    "A2AProtocol",
    "AgentManifest",
    "AgentRef",
    "CapabilitiesSpec",
    "EvalSpec",
    "IOContract",
    "MCPServerRef",
    "MemorySpec",
    "PromptFilesSpec",
    "PromptPackManifest",
    "PromptsSpec",
    "RuntimeSpec",
    "SubagentsSpec",
    "ToolsSpec",
    # Catalog
    "AgentCapabilityProfile",
    "BuiltinAgentDefinition",
    "iter_builtin_agent_definitions",
    "get_builtin_agent_definition",
    "build_builtin_agent_manifest",
    # Registry
    "AgentRegistry",
    # Prompt pack
    "PromptPack",
    "load_prompt_pack",
    "render_template",
    # Scaffolder
    "AgentScaffolder",
    "ScaffoldResult",
    # Runtime
    "AgentRuntime",
    "CallResult",
    "ExecutionResult",
    "SendMessageResult",
    # Wizard
    "AgentBuilderWizard",
    "WizardResult",
    "WizardSession",
    # Orchestrator
    "AgentBuilderAgent",
    # Validation
    "AgentValidationError",
    "AgentValidationIssue",
    "AgentValidationResult",
    "advisory_read_only_blocked_tools",
    "validate_agent_registration",
    # Auto-builder
    "AutoAgentBuilder",
    "AutoBuildError",
    "AutoBuildResult",
    # Demo runner
    "AgentDemoRunner",
    "DemoResult",
    # Seed
    "seed_builtin_agents",
    "SEED_VERSION",
]
