"""High-level MCP orchestration layer for SecondBrain."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING

from .protocol import MCP_PROTOCOL_VERSION, SUPPORTED_MCP_PROTOCOL_VERSIONS

if TYPE_CHECKING:
    from .approval_memory import MCPApprovalMemoryStore
    from .approvals import MCPApprovalManager
    from .client import MCPClient
    from .client import build_mcp_host
    from .client import configured_mcp_protocol_version
    from .client import discovery_cache_key
    from .discovery import MCPDiscoveryService
    from .errors import MCPConfigError, MCPError, MCPExecutionError, MCPPolicyError
    from .evals import MCPEvalRunner, load_scenarios
    from .executor import MCPExecutor
    from .feedback import MCPFeedbackService
    from .governance import MCPGovernanceStore
    from .models import (
        ApprovalConstraint,
        ApprovalDecision,
        ApprovalMemoryRecord,
        ApprovalRequest,
        ApprovalResolution,
        ApprovalRevocationRecord,
        ApprovalScope,
        ApprovalSource,
        AuthMeta,
        CanonicalCapability,
        CapabilityExposureResult,
        CapabilityKind,
        CapabilityQualityScore,
        CapabilityUsageStats,
        CompiledContextArtifact,
        CostMeta,
        DiscoveryResult,
        ExecutionRequest,
        ExecutionResult,
        ExposureDecision,
        GovernanceDecisionRecord,
        McpEvalResult,
        McpEvalRun,
        McpEvalScenario,
        McpIntelligenceSnapshot,
        McpOutcomeFeedback,
        PolicyDecision,
        PromptTemplateResult,
        RegisteredMCPServer,
        ResourceReadResult,
        SafetyMeta,
        ServerReputationScore,
    )
    from .registry import MCPServerRegistry
    from .reports import MCPReportService
    from .scoring import MCPScoringService
    from .service import MCPService
    from .stats import MCPStatsService

__all__ = [
    "ApprovalConstraint",
    "AuthMeta",
    "ApprovalDecision",
    "ApprovalMemoryRecord",
    "ApprovalRequest",
    "ApprovalResolution",
    "ApprovalRevocationRecord",
    "ApprovalScope",
    "ApprovalSource",
    "CanonicalCapability",
    "CapabilityQualityScore",
    "CapabilityExposureResult",
    "CapabilityKind",
    "CapabilityUsageStats",
    "CompiledContextArtifact",
    "CostMeta",
    "DiscoveryResult",
    "ExposureDecision",
    "ExecutionRequest",
    "ExecutionResult",
    "MCPApprovalManager",
    "MCPApprovalMemoryStore",
    "MCPClient",
    "build_mcp_host",
    "configured_mcp_protocol_version",
    "discovery_cache_key",
    "MCPConfigError",
    "MCPDiscoveryService",
    "MCPError",
    "MCPEvalRunner",
    "MCPExecutionError",
    "MCPExecutor",
    "MCPFeedbackService",
    "MCPGovernanceStore",
    "MCPPolicyError",
    "MCP_PROTOCOL_VERSION",
    "SUPPORTED_MCP_PROTOCOL_VERSIONS",
    "MCPReportService",
    "MCPScoringService",
    "MCPServerRegistry",
    "MCPService",
    "MCPStatsService",
    "GovernanceDecisionRecord",
    "McpEvalResult",
    "McpEvalRun",
    "McpEvalScenario",
    "McpIntelligenceSnapshot",
    "McpOutcomeFeedback",
    "PolicyDecision",
    "PromptTemplateResult",
    "RegisteredMCPServer",
    "ResourceReadResult",
    "SafetyMeta",
    "ServerReputationScore",
    "load_scenarios",
]

_MODULE_EXPORTS = {
    "MCPApprovalMemoryStore": ".approval_memory",
    "MCPApprovalManager": ".approvals",
    "MCPClient": ".client",
    "build_mcp_host": ".client",
    "configured_mcp_protocol_version": ".client",
    "discovery_cache_key": ".client",
    "MCPDiscoveryService": ".discovery",
    "MCPEvalRunner": ".evals",
    "load_scenarios": ".evals",
    "MCPConfigError": ".errors",
    "MCPError": ".errors",
    "MCPExecutionError": ".errors",
    "MCPPolicyError": ".errors",
    "MCPExecutor": ".executor",
    "MCPFeedbackService": ".feedback",
    "MCPGovernanceStore": ".governance",
    "ApprovalConstraint": ".models",
    "ApprovalDecision": ".models",
    "ApprovalMemoryRecord": ".models",
    "ApprovalRequest": ".models",
    "ApprovalResolution": ".models",
    "ApprovalRevocationRecord": ".models",
    "ApprovalScope": ".models",
    "ApprovalSource": ".models",
    "AuthMeta": ".models",
    "CanonicalCapability": ".models",
    "CapabilityQualityScore": ".models",
    "CapabilityExposureResult": ".models",
    "CapabilityKind": ".models",
    "CapabilityUsageStats": ".models",
    "CompiledContextArtifact": ".models",
    "CostMeta": ".models",
    "DiscoveryResult": ".models",
    "ExposureDecision": ".models",
    "ExecutionRequest": ".models",
    "ExecutionResult": ".models",
    "GovernanceDecisionRecord": ".models",
    "McpEvalResult": ".models",
    "McpEvalRun": ".models",
    "McpEvalScenario": ".models",
    "McpIntelligenceSnapshot": ".models",
    "McpOutcomeFeedback": ".models",
    "PolicyDecision": ".models",
    "PromptTemplateResult": ".models",
    "RegisteredMCPServer": ".models",
    "ResourceReadResult": ".models",
    "SafetyMeta": ".models",
    "ServerReputationScore": ".models",
    "MCPServerRegistry": ".registry",
    "MCPReportService": ".reports",
    "MCPScoringService": ".scoring",
    "MCPService": ".service",
    "MCPStatsService": ".stats",
}


def __getattr__(name: str):
    if name in {"MCP_PROTOCOL_VERSION", "SUPPORTED_MCP_PROTOCOL_VERSIONS"}:
        return globals()[name]
    module_name = _MODULE_EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = import_module(module_name, __name__)
    value = getattr(module, name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
