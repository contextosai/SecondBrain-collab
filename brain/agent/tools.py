"""Tool registry exposed to the chat agent harness."""

from __future__ import annotations

import json
import math
import re
import threading
import time
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Literal

from brain.agent.capability_registry import CapabilityRegistry
from brain.agent.execution_guard import ExecutionGuard
from brain.config import Settings
from brain.context_packs.service import ContextPackService
from brain.contracts import FunctionToolSpec as ToolSpec
from brain.contracts import ToolFn
from brain.decisions import RuntimeDecisionStore
from brain.ingest import IngestOptions, IngestService
from brain.kernel import RunContext
from brain.kernel.tools.local_platform import LocalPlatformToolService
from brain.kernel.tools.platform_catalog import PLATFORM_TOOL_DEFINITIONS, platform_write_tool_names
from brain.memory import (
    LongTermMemory,
    MemoryConsolidator,
    MemoryPolicy,
    MemoryRetriever,
    MemorySemanticIndex,
    MemoryStore,
    content_hash,
)
from brain.mutation_checkpoints import create_mutation_checkpoint
from brain.open_loops import scan_open_loops
from brain.policies import PermissionMode
from brain.retrieve import HybridRetriever
from brain.runtime import DelegationBudget, ToolCallBudget, ToolResult
from brain.runtime.tool_contract_baselines import (
    ToolContractBaselineStore,
    ToolContractSnapshot,
)
from brain.skills import discover_skills, resolve_skill_roots
from brain.state import EventLog, FileHashStore, VectorStore
from brain.tasks import AgentTaskStore
from brain.web.adk_search import ADKSearchClient

if TYPE_CHECKING:
    from brain.agent.subagent import SubAgentRegistry


class AgentToolRegistry:
    """Build and execute chat tools against existing local-first primitives."""

    AVAILABLE_TOOL_SETS: set[str] = {
        "analytics",
        "browser",
        "checklist",
        "code",
        "connectors",
        "eval",
        "extract",
        "git",
        "http",
        "mcp",
        "people",
        "perception",
        "projects",
        "research",
        "sandbox",
        "testing",
        "workflow",
        "workspace",
        "workers",
        "travel",
    }

    def __init__(
        self,
        settings: Settings,
        retriever: HybridRetriever,
        event_log: EventLog,
        vector_store: VectorStore,
        file_hash_store: FileHashStore,
        web_search_client: ADKSearchClient,
        subagent_registry: "SubAgentRegistry | None" = None,
        harness_factory: Callable[..., Any] | None = None,
        permission_mode: PermissionMode = PermissionMode.ASK,
        enabled_tool_sets: list[str] | None = None,
        skill_roots: list[Path] | None = None,
        include_codex_home_skills: bool = False,
        contract_enforcement: Literal["off", "observe", "enforce"] = "observe",
        contract_baseline_store: ToolContractBaselineStore | None = None,
        contract_baseline_surface: str = "runtime",
    ):
        if contract_enforcement not in {"off", "observe", "enforce"}:
            raise ValueError("contract_enforcement must be one of: off, observe, enforce")
        self.settings = settings
        self.retriever = retriever
        self.event_log = event_log
        self.vector_store = vector_store
        self.file_hash_store = file_hash_store
        self.web_search_client = web_search_client
        self._subagent_registry = subagent_registry
        self._harness_factory = harness_factory
        self._agent_profiles = settings.agents.profiles
        self._permission_mode = permission_mode
        self._contract_enforcement = contract_enforcement
        self._contract_baseline_store = contract_baseline_store
        self._contract_baseline_surface = contract_baseline_surface
        self._write_tools: set[str] = {
            "ingest_path",
            "memory_store",
            "memory_update",
            *platform_write_tool_names(),
        }
        self._mcp_tool_metadata: dict[tuple[str, str], dict[str, Any]] = {}
        self._mcp_alias_metadata: dict[str, dict[str, Any]] = {}
        self._registered_contract_fingerprints: dict[str, str] = {}
        self._capability_registry = CapabilityRegistry.default()
        self._active_run_context = threading.local()
        # Active provider/model — updated by /provider and /model commands
        self.active_provider_name: str | None = None
        self.active_model: str | None = None
        self._memory_store: MemoryStore | None = None
        self._memory_retriever: MemoryRetriever | None = None
        if self.settings.memory.enabled:
            from brain.memory.indexes import resolve_persist_root

            semantic_index = MemorySemanticIndex(
                resolve_persist_root(self.settings) / "memory",
                model_name=self.settings.retrieval.embedding_model,
                fallback_model_names=list(self.settings.retrieval.embedding_fallback_models),
            )
            self._memory_store = MemoryStore(
                self.settings.paths.db_path,
                event_log=self.event_log,
                semantic_index=semantic_index,
            )
            self._memory_retriever = MemoryRetriever(
                self._memory_store,
                policy=MemoryPolicy(self.settings.memory),
                semantic_index=semantic_index,
                token_budget=self.settings.memory.token_budget,
                topk_semantic=self.settings.memory.retrieval.topk_semantic,
                topk_fts=self.settings.memory.retrieval.topk_fts,
            )
        self._execution_guard = ExecutionGuard(
            db_path=self.settings.paths.db_path,
            settings=self.settings,
        )
        self.context_pack_service = ContextPackService(
            db_path=self.settings.paths.db_path,
            state_dir=self.settings.paths.state_dir,
            vault_path=self.settings.paths.vault,
            retriever=self.retriever,
            event_log=self.event_log,
        )
        self._platform_tools = LocalPlatformToolService(
            settings=self.settings,
            event_log=self.event_log,
            task_store=AgentTaskStore(self.settings.paths.db_path),
            runtime_decision_store=RuntimeDecisionStore(self.settings.paths.db_path),
            memory_store=self._memory_store,
            memory_retriever=self._memory_retriever,
            context_pack_service=self.context_pack_service,
        )
        self._available_tool_sets: set[str] = set(self.AVAILABLE_TOOL_SETS)
        self._enabled_tool_sets: tuple[str, ...] = self._resolve_enabled_tool_sets(
            enabled_tool_sets
        )
        self._skill_roots: tuple[Path, ...] = tuple(
            resolve_skill_roots(
                skill_roots,
                include_codex_home=include_codex_home_skills,
            )
        )
        self._loaded_skills: tuple[str, ...] = ()
        self._loaded_skill_tools: tuple[str, ...] = ()

        self.tools: dict[str, ToolSpec] = {}
        self._deferred_tools: dict[str, ToolSpec] = {}
        self._register_tools()
        self._snapshot_tool_contracts()

    def close(self) -> None:
        """Release resources owned by the registry."""
        seen: set[int] = set()
        for candidate in (
            getattr(self._memory_store, "semantic_index", None),
            getattr(self._memory_retriever, "semantic_index", None),
        ):
            if candidate is None or id(candidate) in seen:
                continue
            seen.add(id(candidate))
            close = getattr(candidate, "close", None)
            if callable(close):
                close()

    def _register_tools(self) -> None:
        self.tools["local_search"] = ToolSpec(
            name="local_search",
            description="Search local vault chunks via hybrid retrieval.",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "top_k": {"type": "integer", "minimum": 1, "maximum": 20},
                },
                "required": ["query"],
            },
            fn=self._local_search,
        )
        self.tools["open_loops"] = ToolSpec(
            name="open_loops",
            description="Return TODO/OPENLOOP markers from vault markdown files.",
            parameters={"type": "object", "properties": {}},
            fn=self._open_loops,
        )
        self.tools["list_agent_profiles"] = ToolSpec(
            name="list_agent_profiles",
            description="List available agent profiles and their behavior defaults.",
            parameters={"type": "object", "properties": {}},
            fn=self._list_agent_profiles,
        )
        self.tools["get_context_pack"] = ToolSpec(
            name="get_context_pack",
            description=(
                "Build the compatibility JSON context pack view for a user intent "
                "(schema_version=context_pack.v1_compat)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query_or_intent": {"type": "string"},
                    "top_k": {"type": "integer", "minimum": 1, "maximum": 20},
                },
                "required": ["query_or_intent"],
            },
            fn=self._get_context_pack,
        )
        self.tools["inspect_data"] = ToolSpec(
            name="inspect_data",
            description="Inspect a SQLite table: schema, rowcount, and sample rows.",
            parameters={
                "type": "object",
                "properties": {
                    "source": {"type": "string", "description": "SQLite table name"},
                    "db_path": {"type": "string", "description": "Optional SQLite database path"},
                    "sample_limit": {"type": "integer", "minimum": 1, "maximum": 30},
                },
                "required": ["source"],
            },
            fn=self._inspect_data,
        )
        self.tools["preview_file"] = ToolSpec(
            name="preview_file",
            description="Safely preview the first N lines of a file under allowed roots.",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "lines": {"type": "integer", "minimum": 1, "maximum": 400},
                },
                "required": ["path"],
            },
            fn=self._preview_file,
        )
        self.tools["validate_join_keys"] = ToolSpec(
            name="validate_join_keys",
            description="Validate join-key health using table.column descriptors.",
            parameters={
                "type": "object",
                "properties": {
                    "a": {"type": "string", "description": "Left key descriptor: table.column"},
                    "b": {"type": "string", "description": "Right key descriptor: table.column"},
                    "db_path": {"type": "string", "description": "Optional SQLite database path"},
                },
                "required": ["a", "b"],
            },
            fn=self._validate_join_keys,
        )
        self.tools["web_search"] = ToolSpec(
            name="web_search",
            description="Search the web with ADK google_search grounding. Do NOT use this for flight or hotel queries if specialized travel tools are available.",  # noqa: E501
            parameters={
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
            fn=self._web_search,
        )
        self.tools["ingest_path"] = ToolSpec(
            name="ingest_path",
            description="Ingest a local file or directory into the local vector index.",
            parameters={
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
            fn=self._ingest_path,
        )
        self.tools["ask_data_agent"] = ToolSpec(
            name="ask_data_agent",
            description=(
                "Answer a question using the full Data Agent pipeline: 6-layer Context Pyramid "
                "retrieval (usage, annotation, code, institutional, memory, runtime), optional SQL "
                "execution via ExecutionGuard, workflow routing, and LLM synthesis. "
                "Use this for data questions, vault Q&A, workflow lookups, or any question "
                "that benefits from grounded multi-source context. "
                "Returns answer text + sources + assumptions + corrections applied."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "question": {
                        "type": "string",
                        "description": "The question to answer",
                    },
                    "top_k": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 30,
                        "description": "Max context items to retrieve (default 12)",
                    },
                    "intent_hint": {
                        "type": "string",
                        "enum": ["sql", "workflow", "synthesis", "code"],
                        "description": "Optional intent override; auto-detected if omitted",
                    },
                    "agentic": {
                        "type": "boolean",
                        "description": "Enable agentic planning loop (default true)",
                    },
                    "max_iterations": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 4,
                        "description": "Max agentic planning/repair iterations (default 2)",
                    },
                    "llm_intent": {
                        "type": "boolean",
                        "description": "Enable LLM-assisted hybrid intent classification",
                    },
                },
                "required": ["question"],
            },
            fn=self._ask_data_agent,
        )
        self._register_platform_tools()
        if self._memory_retriever is not None:
            self.tools["memory_recall"] = ToolSpec(
                name="memory_recall",
                description="Recall persistent memory using hybrid semantic and keyword search.",
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "top_k": {"type": "integer", "minimum": 1, "maximum": 30},
                        "category": {"type": "string"},
                        "status": {"type": "string"},
                    },
                    "required": ["query"],
                },
                fn=self._memory_recall,
            )
            self.tools["memory_store"] = ToolSpec(
                name="memory_store",
                description="Store a long-term memory entry (governed; pending by default).",
                parameters={
                    "type": "object",
                    "properties": {
                        "content": {"type": "string"},
                        "category": {"type": "string"},
                        "importance": {"type": "number", "minimum": 0, "maximum": 1},
                        "source_type": {"type": "string"},
                        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                    },
                    "required": ["content", "category"],
                },
                fn=self._memory_store_tool,
            )
            self.tools["memory_update"] = ToolSpec(
                name="memory_update",
                description="Update/pin/merge/reinforce/deprecate/approve/delete a memory entry.",
                parameters={
                    "type": "object",
                    "properties": {
                        "memory_id": {"type": "string"},
                        "action": {
                            "type": "string",
                            "enum": [
                                "edit",
                                "pin",
                                "unpin",
                                "merge",
                                "reinforce",
                                "deprecate",
                                "approve",
                                "delete",
                            ],
                        },
                        "other_memory_id": {"type": "string"},
                        "content": {"type": "string"},
                        "category": {"type": "string"},
                        "status": {"type": "string"},
                        "importance": {"type": "number", "minimum": 0, "maximum": 1},
                        "reason": {"type": "string"},
                        "amount": {"type": "number"},
                    },
                    "required": ["memory_id", "action"],
                },
                fn=self._memory_update_tool,
            )

        # Register modular tool sets
        if "checklist" in self._enabled_tool_sets:
            from brain.agent.toolsets.checklist import register_checklist_tools

            register_checklist_tools(self)
        if "code" in self._enabled_tool_sets:
            from brain.agent.toolsets.code import register_code_tools

            register_code_tools(self)
        if "browser" in self._enabled_tool_sets:
            from brain.agent.toolsets.browser import register_browser_tools

            register_browser_tools(self)
        if "http" in self._enabled_tool_sets:
            from brain.agent.toolsets.http import register_http_tools

            register_http_tools(self)
        if "mcp" in self._enabled_tool_sets:
            from brain.agent.toolsets.mcp import register_mcp_tools

            register_mcp_tools(self)
        if "sandbox" in self._enabled_tool_sets:
            from brain.agent.toolsets.sandbox import register_sandbox_tools

            register_sandbox_tools(self)
        if "connectors" in self._enabled_tool_sets:
            from brain.agent.toolsets.connectors_ext import register_connector_tools

            register_connector_tools(self)
        if "analytics" in self._enabled_tool_sets:
            from brain.agent.toolsets.analytics import register_analytics_tools

            register_analytics_tools(self)
        if "eval" in self._enabled_tool_sets:
            from brain.agent.toolsets.eval_ext import register_eval_tools

            register_eval_tools(self)
        if "extract" in self._enabled_tool_sets:
            from brain.agent.toolsets.extract_ext import register_extraction_tools

            register_extraction_tools(self)
        if "git" in self._enabled_tool_sets:
            from brain.agent.toolsets.git import register_git_tools

            register_git_tools(self)
        if "projects" in self._enabled_tool_sets:
            from brain.agent.toolsets.projects import register_project_tools

            register_project_tools(self)
        if "people" in self._enabled_tool_sets:
            from brain.agent.toolsets.people import register_people_tools

            register_people_tools(self)
        if "perception" in self._enabled_tool_sets:
            from brain.agent.toolsets.perception import register_perception_tools

            register_perception_tools(self)
        if "research" in self._enabled_tool_sets:
            from brain.agent.toolsets.research import register_research_tools

            register_research_tools(self)
        if "testing" in self._enabled_tool_sets:
            from brain.agent.toolsets.testing import register_testing_tools

            register_testing_tools(self)
        if "workflow" in self._enabled_tool_sets:
            from brain.agent.toolsets.workflow import register_workflow_tools

            register_workflow_tools(self)
        if "workspace" in self._enabled_tool_sets:
            from brain.agent.toolsets.workspace import register_workspace_tools

            register_workspace_tools(self)
        if "workers" in self._enabled_tool_sets:
            from brain.agent.toolsets.workers import register_worker_tools

            register_worker_tools(self)
        if "travel" in self._enabled_tool_sets:
            from brain.agent.toolsets.travel import register_travel_tools

            register_travel_tools(self)
        if "notion" in self._enabled_tool_sets:
            from brain.agent.toolsets.notion_ext import register_notion_tools

            register_notion_tools(self)

        # Compression digest retrieval — surfaced only when tool-output
        # compression is opted in (SB_COMPRESS_TOOL_OUTPUT), so the default
        # prompt surface is unchanged. Closes the reversibility loop: lets the
        # model expand a `<<restore:HASH>>` digest marker back to the original.
        from brain.agent.tool_payloads import tool_output_compression_enabled

        if tool_output_compression_enabled():
            from brain.agent.toolsets.compression import register_compression_tools

            register_compression_tools(self)

        # Sub-agent tools (only registered if registry is available)
        if self._subagent_registry is not None:
            profile_names = sorted(self._agent_profiles.keys())
            profile_description = ", ".join(profile_names) if profile_names else "default"
            self.tools["spawn_subagent"] = ToolSpec(
                name="spawn_subagent",
                description="Spawn a sub-agent to handle a specific task in parallel.",
                parameters={
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": "Name for the sub-agent",
                        },
                        "task": {
                            "type": "string",
                            "description": "Task description for the sub-agent",
                        },
                        "agent_type": {
                            "type": "string",
                            "enum": profile_names or ["default"],
                            "description": f"Type of agent to spawn. Available: {profile_description}",  # noqa: E501
                        },
                        "ownership_scope": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Files, modules, or task scopes owned by this child.",
                        },
                        "delegation_pattern": {
                            "type": "string",
                            "enum": ["orchestrator_worker", "evaluator_optimizer"],
                            "description": "Allowed multi-agent pattern for this child.",
                        },
                        "deliverable": {
                            "type": "string",
                            "description": "Exact output the parent needs from this child.",
                        },
                        "parent_plan": {
                            "type": "string",
                            "description": "Brief parent plan or how this task fits the current work.",  # noqa: E501
                        },
                        "shared_context": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Facts, constraints, or prior findings to share with the child.",  # noqa: E501
                        },
                        "coordination_notes": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Coordination rules, sibling work, or integration notes.",  # noqa: E501
                        },
                        "verification": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Checks or evidence expected before the child reports completion.",  # noqa: E501
                        },
                        "exclusions": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Out-of-scope work the child should not take over.",
                        },
                    },
                    "required": ["name", "task"],
                },
                fn=self._spawn_subagent,
            )
            self.tools["check_subagent"] = ToolSpec(
                name="check_subagent",
                description="Check the status or result of a spawned sub-agent.",
                parameters={
                    "type": "object",
                    "properties": {
                        "agent_id": {
                            "type": "string",
                            "description": "ID of the sub-agent to check",
                        },
                        "wait": {
                            "type": "boolean",
                            "description": "Whether to wait for completion",
                        },
                    },
                    "required": ["agent_id"],
                },
                fn=self._check_subagent,
            )
            self.tools["list_subagents"] = ToolSpec(
                name="list_subagents",
                description="List tracked sub-agents and their current lifecycle state.",
                parameters={
                    "type": "object",
                    "properties": {
                        "active_only": {
                            "type": "boolean",
                            "description": "Only include non-terminal sub-agents",
                        },
                        "status": {
                            "type": "string",
                            "enum": ["pending", "running", "completed", "failed", "cancelled"],
                            "description": "Optional lifecycle status filter",
                        },
                    },
                },
                fn=self._list_subagents,
            )
            self.tools["cancel_subagent"] = ToolSpec(
                name="cancel_subagent",
                description="Attempt to cancel a spawned sub-agent before it finishes.",
                parameters={
                    "type": "object",
                    "properties": {
                        "agent_id": {
                            "type": "string",
                            "description": "ID of the sub-agent to cancel",
                        }
                    },
                    "required": ["agent_id"],
                },
                fn=self._cancel_subagent,
            )
            self.tools["run_agent_team"] = ToolSpec(
                name="run_agent_team",
                description=(
                    "Run a coordinated planner+research+critic sub-agent team and return a merged result."  # noqa: E501
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "task": {
                            "type": "string",
                            "description": "Objective for the team to solve",
                        },
                        "wait_timeout_s": {
                            "type": "integer",
                            "minimum": 30,
                            "maximum": 900,
                            "description": "Max total wait time in seconds for team completion",
                        },
                    },
                    "required": ["task"],
                },
                fn=self._run_agent_team,
            )

        self._register_skill_tools()
        self._annotate_capability_metadata()
        self._partition_deferred_tools()

    # Core tools always kept in active schema (not deferred)
    _CORE_TOOL_NAMES: frozenset[str] = frozenset(
        {
            "local_search",
            "get_context_pack",
            "web_search",
            "memory_recall",
            "memory_store",
            "memory_update",
            "tool_search",
        }
    )

    def _partition_deferred_tools(self) -> None:
        """Move non-core tools to deferred registry and add tool_search meta-tool."""
        mcp_aliases = getattr(self, "_mcp_alias_metadata", {})
        loaded_skill_tools = set(getattr(self, "_loaded_skill_tools", ()))
        # Register tool_search first
        self.tools["tool_search"] = ToolSpec(
            name="tool_search",
            description=(
                "Search for available tools by keyword or description. "
                "Returns matching tool names and descriptions. "
                "Use 'select:name1,name2' to activate specific tools for immediate use."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": (
                            "Keyword to search tool names/descriptions, "
                            "or 'select:tool1,tool2' to activate specific tools"
                        ),
                    },
                    "web_mode": {
                        "type": "string",
                        "description": "Optional web mode override for availability filtering.",
                    },
                },
                "required": ["query"],
            },
            fn=self._tool_search,
        )
        # Move non-core tools to deferred
        to_defer = [
            name
            for name in list(self.tools.keys())
            if (
                name not in self._CORE_TOOL_NAMES
                and name not in mcp_aliases
                and name not in loaded_skill_tools
            )
        ]
        for name in to_defer:
            self._deferred_tools[name] = self.tools.pop(name)

    @staticmethod
    def _tokenize_tool_search_query(query: str) -> list[str]:
        tokens = [token.strip().lower() for token in re.split(r"[\s,]+", query) if token.strip()]
        return list(dict.fromkeys(tokens))

    @staticmethod
    def _normalize_tool_lookup_name(value: str) -> str:
        normalized = re.sub(r"[^a-z0-9]+", "_", str(value).strip().lower()).strip("_")
        return re.sub(r"_+", "_", normalized)

    def _tool_lookup_terms(self, canonical_name: str, spec: ToolSpec) -> set[str]:
        metadata = spec.metadata or {}
        values: set[str] = {
            canonical_name,
            metadata.get("display_name", ""),
            metadata.get("kernel_tool_id", ""),
        }
        aliases = metadata.get("search_aliases", [])
        if isinstance(aliases, (list, tuple, set)):
            values.update(str(item) for item in aliases)
        alias_for = metadata.get("alias_for", "")
        if alias_for:
            values.add(str(alias_for))
        normalized = {
            self._normalize_tool_lookup_name(item)
            for item in values
            if isinstance(item, str) and item.strip()
        }
        normalized.add(self._normalize_tool_lookup_name(canonical_name))
        return {item for item in normalized if item}

    def _resolve_tool_lookup_name(self, requested_name: str) -> str | None:
        normalized = self._normalize_tool_lookup_name(requested_name)
        if not normalized:
            return None
        direct = self.tools.get(requested_name) or self._deferred_tools.get(requested_name)
        if direct is not None:
            return requested_name
        matches: list[str] = []
        for tool_name, spec in {**self.tools, **self._deferred_tools}.items():
            if normalized in self._tool_lookup_terms(tool_name, spec):
                matches.append(tool_name)
        if len(matches) == 1:
            return matches[0]
        return None

    def _tool_search(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Search or activate deferred tools."""
        query = str(arguments.get("query", "")).strip()
        web_mode = str(arguments.get("web_mode") or "auto").strip().lower() or "auto"
        if not query:
            return {"error": "query is required"}

        if query.startswith("select:"):
            names = [n.strip() for n in query[7:].split(",") if n.strip()]
            activated = []
            blocked = []
            not_found = []
            for name in names:
                resolved_name = self._resolve_tool_lookup_name(name) or name
                if resolved_name in self._deferred_tools:
                    reason = self._tool_disabled_reason(resolved_name, web_mode)
                    if reason is not None:
                        blocked.append({"name": resolved_name, "reason": reason})
                        continue
                    self.tools[resolved_name] = self._deferred_tools.pop(resolved_name)
                    activated.append(resolved_name)
                elif resolved_name in self.tools:
                    reason = self._tool_disabled_reason(resolved_name, web_mode)
                    if reason is not None:
                        blocked.append({"name": resolved_name, "reason": reason})
                        continue
                    activated.append(resolved_name)  # already active
                else:
                    not_found.append(name)
            return {
                "activated": activated,
                "blocked": blocked,
                "not_found": not_found,
                "available_now": bool(activated),
                "available_next_turn": False,
            }

        # Keyword search
        tokens = self._tokenize_tool_search_query(query)
        matches: list[tuple[int, str, str]] = []
        deferred_count = 0
        for name, spec in self._deferred_tools.items():
            if not self._is_tool_effectively_available(name, web_mode):
                continue
            deferred_count += 1
            score = 0
            lookup_terms = self._tool_lookup_terms(name, spec)
            desc = spec.description or ""
            desc_lower = desc.lower()
            for token in tokens:
                normalized_token = self._normalize_tool_lookup_name(token)
                if any(normalized_token in term for term in lookup_terms):
                    score += 2
                if token in desc_lower:
                    score += 1
            if score > 0:
                matches.append((score, name, desc[:120]))
        matches.sort(key=lambda m: (-m[0], m[1]))
        return {
            "results": [{"name": n, "description": d} for _, n, d in matches[:8]],
            "hint": "Use tool_search with 'select:name1,name2' to activate tools for immediate use",
            "deferred_count": deferred_count,
        }

    def _register_platform_tools(self) -> None:
        for definition in PLATFORM_TOOL_DEFINITIONS:
            self.tools[definition.name] = definition.to_function_spec(self._platform_tools)

    def _annotate_capability_metadata(self) -> None:
        for name, spec in self.tools.items():
            metadata = dict(spec.metadata or {})
            if "capability" in metadata:
                continue
            alias_for = str(metadata.get("alias_for") or "").strip()
            if alias_for and metadata.get("tool_family") == "skill_alias":
                target_descriptor = self._describe_capability(alias_for).to_dict()
                target_descriptor["tool_name"] = name
                target_descriptor["capability_id"] = f"tool.{name}"
                target_descriptor["transport"] = "skill_alias"
                target_descriptor["source"] = "skill_alias"
                metadata["capability"] = target_descriptor
            else:
                descriptor = self._describe_capability(name)
                metadata["capability"] = descriptor.to_dict()
            spec.metadata = metadata

    @staticmethod
    def _surface_kind_to_read_only(kind: str) -> bool | None:
        if kind == "read":
            return True
        if kind == "write":
            return False
        return None

    def _tool_spec(self, name: str) -> ToolSpec | None:
        return self.tools.get(name) or self._deferred_tools.get(name)

    def _snapshot_tool_contracts(self) -> None:
        self._registered_contract_fingerprints = {
            name: spec.contract_fingerprint() for name, spec in self.all_tools.items()
        }

    def tool_contract_status(self, name: str) -> dict[str, Any]:
        spec = self._tool_spec(name)
        if spec is None:
            return {
                "tool_name": name,
                "status": "missing",
                "current_fingerprint": "",
                "registered_fingerprint": "",
                "mismatch": False,
            }
        current = spec.contract_fingerprint()
        registered = self._registered_contract_fingerprints.get(name, current)
        mismatch = bool(registered and current != registered)
        status = {
            "tool_name": name,
            "status": "mismatch" if mismatch else "matched",
            "current_fingerprint": current,
            "registered_fingerprint": registered or current,
            "mismatch": mismatch,
            "startup_status": "mismatch" if mismatch else "matched",
            "startup_mismatch": mismatch,
            "baseline_status": "unchecked",
            "baseline_mismatch": False,
            "baseline_unapproved": False,
            "approved_fingerprint": "",
            "approved_by": "",
            "approved_at": "",
            "approved_reason": "",
        }
        self._attach_contract_baseline_status(name, spec, status)
        return status

    def _attach_contract_baseline_status(
        self,
        name: str,
        spec: ToolSpec,
        status: dict[str, Any],
    ) -> None:
        if self._contract_baseline_store is None:
            return
        metadata = spec.metadata if isinstance(spec.metadata, dict) else {}
        snapshot = ToolContractSnapshot(
            surface=self._contract_baseline_surface,
            tool_name=name,
            contract_fingerprint=str(
                status.get("current_fingerprint") or spec.contract_fingerprint()
            ),
            contract_payload=spec.contract_payload(),
            safety_class=spec.safety_class.value,
            side_effect_level=str(
                metadata.get("side_effect_level") or self._tool_surface_kind(name)
            ),
            source=str(metadata.get("adapter_kind") or metadata.get("transport") or "runtime"),
            metadata={
                "startup_contract_status": status.get("startup_status", "unknown"),
                "startup_contract_mismatch": bool(status.get("startup_mismatch", False)),
            },
        )
        try:
            comparison = self._contract_baseline_store.compare_one(snapshot)
        except Exception as exc:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
            status.update(
                {
                    "status": ("mismatch" if status.get("startup_mismatch") else "baseline_error"),
                    "baseline_status": "baseline_error",
                    "baseline_error": str(exc),
                    "baseline_unapproved": True,
                }
            )
            return

        status.update(
            {
                "baseline_status": comparison.status,
                "baseline_mismatch": comparison.status == "mismatch",
                "baseline_unapproved": comparison.status in {"new", "mismatch"},
                "approved_fingerprint": comparison.approved_contract_fingerprint,
                "approved_by": comparison.approved_by,
                "approved_at": comparison.approved_at,
                "approved_reason": comparison.approved_reason,
            }
        )
        if status.get("startup_mismatch"):
            return
        if comparison.status == "mismatch":
            status["status"] = "mismatch"
            status["mismatch"] = True
            return
        if comparison.status == "new":
            status["status"] = "new"
            status["mismatch"] = False

    def _tool_contract_telemetry(self, name: str) -> dict[str, Any]:
        status = self.tool_contract_status(name)
        return {
            "tool_contract_fingerprint": status["current_fingerprint"],
            "tool_contract_registered_fingerprint": status["registered_fingerprint"],
            "tool_contract_status": status["status"],
            "tool_contract_enforcement": self._contract_enforcement,
            "tool_contract_mismatch": status["mismatch"],
            "tool_contract_startup_status": status.get("startup_status", "unknown"),
            "tool_contract_startup_mismatch": bool(status.get("startup_mismatch", False)),
            "tool_contract_baseline_status": status.get("baseline_status", "unchecked"),
            "tool_contract_baseline_mismatch": bool(status.get("baseline_mismatch", False)),
            "tool_contract_baseline_unapproved": bool(status.get("baseline_unapproved", False)),
            "tool_contract_approved_fingerprint": status.get("approved_fingerprint", ""),
            "tool_contract_approved_by": status.get("approved_by", ""),
            "tool_contract_approved_at": status.get("approved_at", ""),
        }

    def _should_deny_contract_mismatch(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        is_write: bool,
    ) -> bool:
        if self._contract_enforcement != "enforce":
            return False
        if is_write:
            high_risk = True
        else:
            spec = self._tool_spec(name)
            if spec is None:
                return False
            metadata = spec.metadata if isinstance(spec.metadata, dict) else {}
            side_effect_level = str(metadata.get("side_effect_level", "")).lower()
            high_risk = side_effect_level in {
                "local_write",
                "network",
                "external_write",
                "destructive",
            }
            if not high_risk:
                safety = self._get_tool_safety_class(name, arguments)
                high_risk = safety in {"LOCAL_WRITE", "NETWORK", "DESTRUCTIVE"}
        if not high_risk:
            return False
        status = self.tool_contract_status(name)
        baseline_status = str(status.get("baseline_status") or "")
        if baseline_status in {"new", "mismatch", "baseline_error"}:
            return True
        return bool(status.get("mismatch"))

    @staticmethod
    def _contract_denial_error(name: str, status: dict[str, Any]) -> str:
        baseline_status = str(status.get("baseline_status") or "")
        if baseline_status == "new":
            return f"Tool contract has no approved baseline: {name}"
        if baseline_status == "mismatch":
            return f"Tool contract does not match approved baseline: {name}"
        if baseline_status == "baseline_error":
            detail = str(status.get("baseline_error") or "unknown error")
            return f"Tool contract baseline check failed for {name}: {detail}"
        return f"Tool contract fingerprint changed after registration: {name}"

    def _tool_surface_contract(self, name: str) -> dict[str, Any] | None:
        spec = self._tool_spec(name)
        if spec is None:
            return None
        if isinstance(getattr(spec, "surface_contract", None), dict):
            return dict(spec.surface_contract)
        if isinstance(spec.metadata, dict):
            contract = spec.metadata.get("surface_contract")
            if isinstance(contract, dict):
                return contract
        return None

    @staticmethod
    def _normalized_surface_value(value: Any) -> str:
        return str(value).strip().lower()

    def _surface_rule_matches(
        self,
        rule: dict[str, Any],
        arguments: dict[str, Any] | None,
    ) -> bool:
        args = arguments or {}
        if arguments is None and any(
            key in rule for key in ("arg_equals", "arg_not_equals", "arg_present", "arg_absent")
        ):
            return False

        permission_modes = rule.get("permission_modes")
        if isinstance(permission_modes, str):
            permission_modes = [permission_modes]
        if isinstance(permission_modes, list):
            allowed = {
                self._normalized_surface_value(item)
                for item in permission_modes
                if str(item).strip()
            }
            if allowed and self._permission_mode.value.lower() not in allowed:
                return False

        arg_equals = rule.get("arg_equals")
        if isinstance(arg_equals, dict):
            for key, expected in arg_equals.items():
                actual = self._normalized_surface_value(args.get(key, ""))
                if isinstance(expected, list):
                    expected_values = {
                        self._normalized_surface_value(item)
                        for item in expected
                        if str(item).strip()
                    }
                    if actual not in expected_values:
                        return False
                elif actual != self._normalized_surface_value(expected):
                    return False

        arg_not_equals = rule.get("arg_not_equals")
        if isinstance(arg_not_equals, dict):
            for key, expected in arg_not_equals.items():
                actual = self._normalized_surface_value(args.get(key, ""))
                if isinstance(expected, list):
                    expected_values = {
                        self._normalized_surface_value(item)
                        for item in expected
                        if str(item).strip()
                    }
                    if actual in expected_values:
                        return False
                elif actual == self._normalized_surface_value(expected):
                    return False

        arg_present = rule.get("arg_present")
        if isinstance(arg_present, str):
            arg_present = [arg_present]
        if isinstance(arg_present, list):
            for key in arg_present:
                value = args.get(str(key))
                if value is None:
                    return False
                if isinstance(value, str) and not value.strip():
                    return False

        arg_absent = rule.get("arg_absent")
        if isinstance(arg_absent, str):
            arg_absent = [arg_absent]
        if isinstance(arg_absent, list):
            for key in arg_absent:
                value = args.get(str(key))
                if value is None:
                    continue
                if isinstance(value, str) and not value.strip():
                    continue
                return False

        return True

    def _tool_surface_kind(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
    ) -> str:
        contract = self._tool_surface_contract(name)
        if isinstance(contract, dict):
            resolver = contract.get("resolver")
            if callable(resolver):
                try:
                    resolved = resolver(self, arguments)
                except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
                    resolved = None
                kind = ""
                if isinstance(resolved, dict):
                    kind = self._normalized_surface_value(resolved.get("kind", ""))
                else:
                    kind = self._normalized_surface_value(resolved)
                if kind in {"read", "write", "mixed"}:
                    return kind
            rules = contract.get("rules")
            if isinstance(rules, list):
                for item in rules:
                    if not isinstance(item, dict):
                        continue
                    when = item.get("when")
                    if not isinstance(when, dict):
                        when = item
                    if self._surface_rule_matches(when, arguments):
                        kind = self._normalized_surface_value(item.get("kind", ""))
                        if kind in {"read", "write", "mixed"}:
                            return kind
            default_kind = self._normalized_surface_value(contract.get("default_kind", ""))
            if default_kind in {"read", "write", "mixed"}:
                return default_kind
        return "write" if name in self._write_tools else "read"

    def _tool_surface_status_note(self, name: str) -> tuple[str, str] | None:
        contract = self._tool_surface_contract(name)
        if not isinstance(contract, dict):
            return None
        status = self._normalized_surface_value(contract.get("list_status", ""))
        notes = contract.get("list_notes")
        if not status or not isinstance(notes, dict):
            return None
        note = str(
            notes.get(self._permission_mode.value.lower()) or notes.get("default") or ""
        ).strip()
        if not note:
            return None
        return status, note

    def _tool_disabled_reason(self, name: str, web_mode: str) -> str | None:
        if name == "web_search" and web_mode == "off":
            return "disabled by web mode"

        disabled_by_config = {
            "shell_exec": not self.settings.shell_exec.enabled,
            "web_fetch": not self.settings.web_fetch.enabled,
            "notion_sync": not self.settings.integrations.notion_enabled,
            "notion_search": not self.settings.integrations.notion_enabled,
            "notion_get_page": not self.settings.integrations.notion_enabled,
            "notion_query_database": not self.settings.integrations.notion_enabled,
            "notion_push_page": not self.settings.integrations.notion_enabled,
            "notion_add_comment": not self.settings.integrations.notion_enabled,
        }
        if disabled_by_config.get(name):
            return "disabled by configuration"

        spec = self.tools.get(name) or self._deferred_tools.get(name)
        alias_for = str((spec.metadata or {}).get("alias_for") or "").strip() if spec else ""
        if alias_for and disabled_by_config.get(alias_for):
            return "disabled by configuration"

        return None

    def _is_tool_effectively_available(self, name: str, web_mode: str) -> bool:
        return self._tool_disabled_reason(name, web_mode) is None

    def available_tool_schemas(self, web_mode: str) -> list[dict[str, Any]]:
        schemas = []
        for name, spec in self.tools.items():
            if not self._is_tool_effectively_available(name, web_mode):
                continue
            schema = self._schema_for_permission_mode(name, spec)
            if schema is not None:
                schemas.append(schema)
        return schemas

    def _schema_for_permission_mode(self, name: str, spec: ToolSpec) -> dict[str, Any] | None:
        """Return a provider schema adapted for the active permission mode."""

        surface_kind = self._tool_surface_kind(name)
        if self._permission_mode == PermissionMode.PLAN and surface_kind == "write":
            return None
        schema = spec.schema()
        if self._permission_mode != PermissionMode.PLAN or surface_kind != "mixed":
            return schema

        schema = deepcopy(schema)
        params = schema.get("parameters")
        properties = params.get("properties") if isinstance(params, dict) else None
        if not isinstance(properties, dict):
            return schema

        approval = properties.get("approval_mode")
        if isinstance(approval, dict) and "suggest" in set(approval.get("enum") or []):
            approval["enum"] = ["suggest"]
            approval["default"] = "suggest"
            approval["description"] = (
                str(approval.get("description") or "").rstrip(".")
                + ". Plan mode only exposes read-only Codex suggest."
            )

        method = properties.get("method")
        if isinstance(method, dict) and isinstance(method.get("enum"), list):
            read_methods = [
                value
                for value in method["enum"]
                if str(value).upper() in {"GET", "HEAD", "OPTIONS"}
            ]
            if read_methods:
                method["enum"] = read_methods
                method["default"] = read_methods[0]
                method["description"] = (
                    str(method.get("description") or "").rstrip(".")
                    + ". Plan mode only exposes read-only HTTP methods."
                )

        if name == "superpower_generate":
            properties.pop("output_path", None)
        return schema

    def describe_tools(
        self,
        web_mode: str,
        *,
        include_deferred: bool = False,
        include_disabled: bool = False,
    ) -> list[dict[str, Any]]:
        """Describe tools with effective availability under current mode."""
        rows: list[dict[str, Any]] = []
        tool_map = self.all_tools if include_deferred else self.tools
        for name in sorted(tool_map.keys()):
            disabled_reason = self._tool_disabled_reason(name, web_mode)
            if disabled_reason is not None and not include_disabled:
                continue
            surface_kind = self._tool_surface_kind(name)
            is_write = surface_kind == "write"
            capability = self._describe_capability(name).to_dict()
            status = "enabled"
            note = "enabled"

            if disabled_reason is not None:
                status = "disabled"
                note = disabled_reason
            else:
                surface_status = self._tool_surface_status_note(name)
                if surface_status is not None:
                    status, note = surface_status
                elif is_write and self._permission_mode == PermissionMode.PLAN:
                    status = "blocked"
                    note = "blocked in plan mode"
                elif is_write and self._permission_mode == PermissionMode.ASK:
                    status = "confirm"
                    note = "confirmation required"
            contract_status = self.tool_contract_status(name)

            rows.append(
                {
                    "name": name,
                    "kind": surface_kind,
                    "status": status,
                    "note": note,
                    "capability": capability,
                    "contract_fingerprint": contract_status["current_fingerprint"],
                    "registered_contract_fingerprint": contract_status["registered_fingerprint"],
                    "contract_status": contract_status["status"],
                    "contract_mismatch": contract_status["mismatch"],
                    "contract_baseline_status": contract_status.get("baseline_status", "unchecked"),
                    "contract_baseline_mismatch": contract_status.get("baseline_mismatch", False),
                    "contract_baseline_unapproved": contract_status.get(
                        "baseline_unapproved", False
                    ),
                    "approved_contract_fingerprint": contract_status.get(
                        "approved_fingerprint", ""
                    ),
                }
            )
        return rows

    def describe_tool_capabilities(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for name in sorted(self.tools.keys()):
            rows.append(self._describe_capability(name).to_dict())
        return rows

    def set_permission_mode(self, mode: PermissionMode) -> None:
        self._permission_mode = mode

    @property
    def permission_mode(self) -> PermissionMode:
        return self._permission_mode

    @property
    def all_tools(self) -> dict[str, ToolSpec]:
        """All registered tools (active + deferred). Use for introspection/audit."""
        return {**self.tools, **self._deferred_tools}

    @property
    def enabled_tool_sets(self) -> tuple[str, ...]:
        return self._enabled_tool_sets

    @property
    def loaded_skills(self) -> tuple[str, ...]:
        return self._loaded_skills

    @property
    def loaded_skill_tools(self) -> tuple[str, ...]:
        return self._loaded_skill_tools

    def run(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        confirm_write: bool = False,
    ) -> dict[str, Any]:
        tool_result = self.run_with_context(
            name,
            arguments,
            run_context=self._default_run_context(),
            confirm_write=confirm_write,
        )
        return tool_result.to_legacy_dict()

    def run_with_context(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        run_context: RunContext,
        confirm_write: bool = False,
    ) -> ToolResult:
        start = time.perf_counter()
        tool_budget = run_context.metadata.get("tool_budget")
        if isinstance(tool_budget, ToolCallBudget) and not tool_budget.claim():
            return ToolResult(
                tool_name=name,
                status="error",
                output={},
                error="Tool call budget exhausted for this delegated run.",
                telemetry={
                    "latency_ms": int((time.perf_counter() - start) * 1000),
                    "trace_id": run_context.trace_id,
                    "error_code": "budget_exceeded",
                    "tool_calls_used": tool_budget.tool_calls_used,
                    "max_tool_calls": tool_budget.max_tool_calls,
                },
            )
        # Auto-activate deferred tools when called by name
        if name not in self.tools and name in self._deferred_tools:
            self.tools[name] = self._deferred_tools.pop(name)
        if name not in self.tools:
            return ToolResult(
                tool_name=name,
                status="error",
                output={},
                error=f"Unknown tool: {name}",
                telemetry={"latency_ms": int((time.perf_counter() - start) * 1000)},
            )
        is_write = self._is_write_call(name, arguments)
        if self._should_deny_contract_mismatch(name, arguments, is_write=is_write):
            contract_status = self.tool_contract_status(name)
            risk_tags = ["contract"]
            if is_write:
                risk_tags.append("write")
            return ToolResult(
                tool_name=name,
                status="error",
                output={},
                error=self._contract_denial_error(name, contract_status),
                risk_tags=risk_tags,
                telemetry={
                    "latency_ms": int((time.perf_counter() - start) * 1000),
                    "trace_id": run_context.trace_id,
                    **self._tool_contract_telemetry(name),
                },
            )
        if is_write:
            if self._permission_mode == PermissionMode.PLAN:
                return ToolResult(
                    tool_name=name,
                    status="error",
                    output={},
                    error=f"Plan mode blocks write tool: {name}",
                    risk_tags=["write"],
                    telemetry={
                        "latency_ms": int((time.perf_counter() - start) * 1000),
                        **self._tool_contract_telemetry(name),
                    },
                )
            if self._permission_mode == PermissionMode.AUTO:
                # Auto-classify: allow READ_ONLY/LOCAL_WRITE, prompt for NETWORK/DESTRUCTIVE
                safety = self._get_tool_safety_class(name, arguments)
                if safety in ("NETWORK", "DESTRUCTIVE") and not confirm_write:
                    return ToolResult(
                        tool_name=name,
                        status="error",
                        output={},
                        error=f"Write confirmation required for tool: {name}",
                        risk_tags=["write"],
                        telemetry={
                            "latency_ms": int((time.perf_counter() - start) * 1000),
                            **self._tool_contract_telemetry(name),
                        },
                    )
                # READ_ONLY / LOCAL_WRITE / unknown → auto-allow in AUTO mode
            elif self._permission_mode == PermissionMode.ASK and not confirm_write:
                return ToolResult(
                    tool_name=name,
                    status="error",
                    output={},
                    error=f"Write confirmation required for tool: {name}",
                    risk_tags=["write"],
                    telemetry={
                        "latency_ms": int((time.perf_counter() - start) * 1000),
                        **self._tool_contract_telemetry(name),
                    },
                )

        checkpoint_id: str | None = None
        if is_write and not bool(arguments.get("dry_run", False)):
            checkpoint_result = self._create_pre_mutation_checkpoint(
                name,
                arguments,
                run_context=run_context,
                latency_ms=int((time.perf_counter() - start) * 1000),
            )
            if isinstance(checkpoint_result, ToolResult):
                return checkpoint_result
            checkpoint_id = checkpoint_result

        previous_run_context = getattr(self._active_run_context, "value", None)
        self._active_run_context.value = run_context
        # Attribute any outbound egress this tool makes to the tool name in the
        # network audit log (harness-audit #20/#30).
        try:
            from brain.kernel.network_policy import reset_active_tool, set_active_tool

            _egress_token = set_active_tool(name)
        except Exception:
            reset_active_tool = None  # type: ignore[assignment]
            _egress_token = None
        try:
            raw = self.tools[name].fn(arguments)
        except Exception as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return ToolResult(
                tool_name=name,
                status="error",
                output={},
                error=str(exc),
                risk_tags=["write"] if is_write else [],
                telemetry={
                    "latency_ms": int((time.perf_counter() - start) * 1000),
                    "trace_id": run_context.trace_id,
                    **self._tool_contract_telemetry(name),
                },
            )
        finally:
            self._active_run_context.value = previous_run_context
            if reset_active_tool is not None and _egress_token is not None:
                reset_active_tool(_egress_token)

        result = self._contract_from_raw_result(
            tool_name=name,
            raw=raw,
            arguments=arguments,
            run_context=run_context,
            latency_ms=int((time.perf_counter() - start) * 1000),
        )
        if checkpoint_id:
            result.telemetry["checkpoint_id"] = checkpoint_id
            if checkpoint_id not in result.mutations:
                result.mutations.append(checkpoint_id)
        return result

    def _default_run_context(self) -> RunContext:
        return RunContext(
            actor="agent",
            permission_mode=self._permission_mode.value,
            web_mode="auto",
            metadata={"source": "AgentToolRegistry.run"},
        )

    def _current_run_context(self) -> RunContext | None:
        current = getattr(self._active_run_context, "value", None)
        return current if isinstance(current, RunContext) else None

    def _contract_from_raw_result(
        self,
        *,
        tool_name: str,
        raw: Any,
        arguments: dict[str, Any],
        run_context: RunContext,
        latency_ms: int,
    ) -> ToolResult:
        if isinstance(raw, dict):
            output = dict(raw.get("output")) if isinstance(raw.get("output"), dict) else dict(raw)
            status = str(raw.get("status") or ("error" if raw.get("error") else "ok"))
            error = str(raw.get("error")) if raw.get("error") is not None else None
            artifacts = self._extract_artifacts(output)
            citations = self._extract_citations(output)
            mutations = list(raw.get("mutations")) if isinstance(raw.get("mutations"), list) else []
            followup = (
                list(raw.get("followup_questions"))
                if isinstance(raw.get("followup_questions"), list)
                else []
            )
            risk_tags = list(raw.get("risk_tags")) if isinstance(raw.get("risk_tags"), list) else []
            spec = self.tools.get(tool_name)
            if spec is not None:
                extra_risk_tags = spec.metadata.get("risk_tags")
                if isinstance(extra_risk_tags, list):
                    for tag in extra_risk_tags:
                        if isinstance(tag, str) and tag not in risk_tags:
                            risk_tags.append(tag)
            if self._is_write_call(tool_name, arguments) and "write" not in risk_tags:
                risk_tags.append("write")
            telemetry = dict(raw.get("telemetry")) if isinstance(raw.get("telemetry"), dict) else {}
            telemetry.setdefault("latency_ms", latency_ms)
            if run_context.trace_id:
                telemetry.setdefault("trace_id", run_context.trace_id)
            telemetry.update(self._tool_contract_telemetry(tool_name))
            return ToolResult(
                tool_name=tool_name,
                status=status,
                output=output,
                error=error,
                artifacts=artifacts,
                citations=citations,
                mutations=mutations,
                risk_tags=risk_tags,
                followup_questions=followup,
                telemetry=telemetry,
            )

        payload = {"value": raw}
        risk_tags: list[str] = []
        spec = self.tools.get(tool_name)
        if spec is not None:
            extra_risk_tags = spec.metadata.get("risk_tags")
            if isinstance(extra_risk_tags, list):
                risk_tags.extend(tag for tag in extra_risk_tags if isinstance(tag, str))
        if self._is_write_call(tool_name, arguments) and "write" not in risk_tags:
            risk_tags.append("write")
        return ToolResult(
            tool_name=tool_name,
            status="ok",
            output=payload,
            error=None,
            artifacts=[],
            citations=[],
            mutations=[],
            risk_tags=risk_tags,
            followup_questions=[],
            telemetry={
                "latency_ms": latency_ms,
                "trace_id": run_context.trace_id,
                **self._tool_contract_telemetry(tool_name),
            },
        )

    @staticmethod
    def _extract_artifacts(output: dict[str, Any]) -> list[str]:
        artifacts: list[str] = []
        rendered = output.get("rendered_content_path")
        if isinstance(rendered, str) and rendered.strip():
            artifacts.append(rendered.strip())
        raw = output.get("artifacts")
        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, str) and item.strip():
                    artifacts.append(item.strip())
        path = output.get("path")
        if isinstance(path, str) and path.strip():
            artifacts.append(path.strip())
        return sorted(set(artifacts))

    @staticmethod
    def _extract_citations(output: dict[str, Any]) -> list[dict[str, Any]]:
        citations: list[dict[str, Any]] = []
        sources = output.get("sources")
        if isinstance(sources, list):
            for src in sources:
                if not isinstance(src, dict):
                    continue
                citations.append(
                    {
                        "type": "web",
                        "url": src.get("url"),
                        "title": src.get("title"),
                    }
                )
        chunks = output.get("chunks")
        if isinstance(chunks, list):
            for chunk in chunks:
                if not isinstance(chunk, dict):
                    continue
                citations.append(
                    {
                        "type": "local",
                        "anchor": chunk.get("anchor"),
                        "path": chunk.get("path"),
                    }
                )
        context_pack = output.get("context_pack")
        if isinstance(context_pack, dict):
            facts = context_pack.get("relevant_facts")
            if isinstance(facts, list):
                for fact in facts:
                    if not isinstance(fact, dict):
                        continue
                    citations.append(
                        {
                            "type": "local",
                            "anchor": fact.get("source_anchor"),
                            "path": fact.get("path"),
                        }
                    )
        return citations

    def _get_tool_safety_class(self, name: str, arguments: dict[str, Any] | None = None) -> str:
        """Return the SafetyClass label for a tool.

        Priority: capability metadata > write_tools membership > spec.safety_class default.
        Returns one of: ``READ_ONLY``, ``LOCAL_WRITE``, ``NETWORK``,
        ``DESTRUCTIVE``, or ``UNKNOWN``.
        """
        spec = self.tools.get(name) or self._deferred_tools.get(name)
        if spec is None:
            return "UNKNOWN"
        metadata = spec.metadata if isinstance(spec.metadata, dict) else {}
        # 1. Check capability metadata (most specific — set by _annotate_capability_metadata)
        capability = metadata.get("capability")
        if isinstance(capability, dict):
            risk = str(capability.get("risk_level", "")).upper()
            if risk in ("READ_ONLY", "LOCAL_WRITE", "NETWORK", "DESTRUCTIVE"):
                return risk
        # 2. Contract-driven surface resolution for dynamic tools
        surface_contract = self._tool_surface_contract(name)
        if isinstance(surface_contract, dict):
            surface_kind = self._tool_surface_kind(name, arguments)
            if surface_kind == "read":
                return "READ_ONLY"
            if surface_kind == "write":
                return "LOCAL_WRITE"
            return "UNKNOWN"
        # 3. Fallback: write tools are LOCAL_WRITE, others READ_ONLY
        if name in self._write_tools:
            return "LOCAL_WRITE"
        # 4. Use spec.safety_class if explicitly set to something non-default
        if hasattr(spec, "safety_class") and spec.safety_class:
            raw = spec.safety_class
            label = getattr(raw, "name", str(raw)).upper()
            if "." in label:
                label = label.rsplit(".", 1)[-1]
            if label != "READ_ONLY":
                return label
        return "READ_ONLY"

    def extract_write_paths(self, name: str, arguments: dict[str, Any]) -> list[Path]:
        """Extract file paths that will be modified by a write tool call."""
        if name in {"workspace_write", "workspace_edit"}:
            try:
                from brain.agent.toolsets.workspace import resolve_workspace_write_path

                resolved = resolve_workspace_write_path(self, arguments.get("path"))
            except Exception:  # silent-ok: fail-soft, surface via metric/log elsewhere
                resolved = None
            if resolved is not None:
                return [resolved]

        paths: list[Path] = []
        # Common path argument names across write tools
        for key in ("path", "file_path", "filepath", "target", "destination", "output_path"):
            val = arguments.get(key)
            if isinstance(val, str) and val.strip():
                paths.append(Path(val.strip()))
        # write_file / edit_file from code toolset
        if name in {"write_file", "edit_file"} and not paths:
            for key in ("path",):
                val = arguments.get(key)
                if isinstance(val, str) and val.strip():
                    paths.append(Path(val.strip()))
        return paths

    def _create_pre_mutation_checkpoint(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        run_context: RunContext,
        latency_ms: int,
    ) -> str | ToolResult | None:
        paths = self.extract_write_paths(name, arguments)
        if not paths:
            return None
        try:
            manifest = create_mutation_checkpoint(
                paths,
                state_dir=self.settings.paths.state_dir,
                label=f"tool:{name}",
                metadata={
                    "tool_name": name,
                    "session_id": run_context.session_id,
                    "trace_id": run_context.trace_id,
                    "source": "AgentToolRegistry.run_with_context",
                },
                default_root=Path.cwd(),
            )
        except Exception as exc:  # noqa: BLE001  # silent-ok: fail-soft, surface via metric/log elsewhere
            return ToolResult(
                tool_name=name,
                status="error",
                output={},
                error=f"Pre-mutation checkpoint failed: {exc}",
                risk_tags=["write", "checkpoint"],
                telemetry={
                    "latency_ms": latency_ms,
                    "trace_id": run_context.trace_id,
                    "checkpoint_status": "failed",
                },
            )
        return getattr(manifest, "checkpoint_id", None)

    def _is_write_call(self, name: str, arguments: dict[str, Any]) -> bool:
        """Decide whether a specific tool invocation should be treated as write-capable."""
        if name in self._mcp_alias_metadata:
            return not bool(self._mcp_alias_metadata[name].get("read_only"))
        return self._tool_surface_kind(name, arguments) == "write"

    # -- public accessors for the governance gate --------------------------

    def safety_class_label(self, name: str, arguments: dict[str, Any] | None = None) -> str:
        """Public alias for the resolved safety-class label of a tool call.

        Used by the harness governance gate so it classifies risk with the same
        source of truth the write-confirmation gate uses (no duplicate logic).
        """
        return self._get_tool_safety_class(name, arguments)

    def is_write_call(self, name: str, arguments: dict[str, Any]) -> bool:
        """Public alias for :meth:`_is_write_call`."""
        return self._is_write_call(name, arguments)

    def _describe_capability(self, name: str) -> Any:
        spec = self.tools.get(name) or self._deferred_tools.get(name)
        if spec is None:
            raise KeyError(name)
        if name in self._mcp_alias_metadata:
            meta = self._mcp_alias_metadata[name]
            qualified = str(meta.get("qualified_name") or "")
            parts = qualified.split(":", 1)
            if len(parts) == 2:
                from brain.mcp.models import CanonicalCapability, CapabilityKind, SafetyMeta

                capability = CanonicalCapability(
                    provider=parts[0],
                    server_id=parts[0],
                    name=parts[1],
                    kind=CapabilityKind.TOOL,
                    title=str(meta.get("tool") or parts[1]),
                    description=str(meta.get("description") or spec.description),
                    safety=SafetyMeta(
                        read_only=bool(meta.get("read_only")),
                        requires_confirmation=not bool(meta.get("read_only")),
                    ),
                )
                return self._capability_registry.describe_mcp_capability(
                    capability, alias_name=name
                )
        surface_kind = self._tool_surface_kind(name)
        descriptor = self._capability_registry.describe_tool(
            name,
            spec,
            is_write_surface=surface_kind in {"write", "mixed"},
            read_only=self._surface_kind_to_read_only(surface_kind),
        )
        if self._tool_surface_contract(name) is not None:
            return replace(
                descriptor,
                read_only=self._surface_kind_to_read_only(surface_kind),
            )
        return descriptor

    def _resolve_enabled_tool_sets(self, requested: list[str] | None) -> tuple[str, ...]:
        if not requested:
            return tuple(sorted(self._available_tool_sets))
        normalized = [str(name).strip().lower() for name in requested if str(name).strip()]
        unknown = sorted(set(normalized) - self._available_tool_sets)
        if unknown:
            available = ", ".join(sorted(self._available_tool_sets))
            raise ValueError(f"Unknown tool set(s): {', '.join(unknown)}. Available: {available}")
        # Keep the first occurrence order from CLI/profile, deduplicated.
        deduped = tuple(dict.fromkeys(normalized))
        return deduped

    @staticmethod
    def _normalize_skill_segment(value: str) -> str:
        slug = re.sub(r"[^a-zA-Z0-9_]+", "_", value.strip().lower())
        slug = slug.strip("_")
        if not slug:
            slug = "unnamed"
        if slug[0].isdigit():
            slug = f"n_{slug}"
        return slug

    def _build_skill_tool_name(self, skill_name: str, tool_name: str) -> str:
        skill_slug = self._normalize_skill_segment(skill_name)
        tool_slug = self._normalize_skill_segment(tool_name)
        base = f"skill_{skill_slug}_{tool_slug}"
        if len(base) <= 64 and base not in self.tools:
            return base

        idx = 2
        candidate = base[:58]
        while True:
            name = f"{candidate}_{idx}"
            if name not in self.tools:
                return name
            idx += 1

    @staticmethod
    def _build_skill_parameters(
        target_parameters: dict[str, Any],
        defaults: dict[str, Any],
    ) -> dict[str, Any]:
        params = deepcopy(target_parameters)
        required = params.get("required")
        if isinstance(required, list):
            params["required"] = [item for item in required if item not in defaults]
        return params

    def _make_skill_tool_fn(
        self,
        target_name: str,
        defaults: dict[str, Any],
    ) -> ToolFn:
        def _run(arguments: dict[str, Any]) -> dict[str, Any]:
            target = self.tools.get(target_name) or self._deferred_tools.get(target_name)
            if target is None:
                return {"error": f"Skill target tool unavailable: {target_name}"}
            merged_args = dict(defaults)
            merged_args.update(arguments or {})
            return target.fn(merged_args)

        return _run

    def _register_skill_tools(self) -> None:
        if not self._skill_roots:
            self._loaded_skills = ()
            self._loaded_skill_tools = ()
            return

        records = discover_skills(list(self._skill_roots))
        loaded_skills: list[str] = []
        loaded_tools: list[str] = []

        for record in records:
            if not record.valid:
                continue
            if not record.tool_bindings:
                continue

            loaded_skill_any = False
            for binding in record.tool_bindings:
                target_name = binding.use
                target = self.tools.get(target_name)
                if target is None:
                    continue

                dynamic_name = self._build_skill_tool_name(record.name, binding.name)
                if dynamic_name in self.tools:
                    continue

                parameters = self._build_skill_parameters(target.parameters, binding.defaults)
                description = (
                    binding.description.strip()
                    if binding.description
                    else f"Skill tool alias for '{target_name}' from '{record.name}'."
                )
                metadata: dict[str, Any] = {"alias_for": target_name, "tool_family": "skill_alias"}
                target_capability = target.metadata.get("capability")
                if isinstance(target_capability, dict):
                    alias_capability = dict(target_capability)
                    alias_capability["tool_name"] = dynamic_name
                    alias_capability["capability_id"] = f"tool.{dynamic_name}"
                    alias_capability["transport"] = "skill_alias"
                    alias_capability["source"] = "skill_alias"
                    metadata["capability"] = alias_capability
                self.tools[dynamic_name] = ToolSpec(
                    name=dynamic_name,
                    description=description,
                    parameters=parameters,
                    fn=self._make_skill_tool_fn(target_name, binding.defaults),
                    metadata=metadata,
                )
                if target_name in self._write_tools:
                    self._write_tools.add(dynamic_name)
                loaded_tools.append(dynamic_name)
                loaded_skill_any = True

            if loaded_skill_any:
                loaded_skills.append(record.name)

        self._loaded_skills = tuple(sorted(set(loaded_skills)))
        self._loaded_skill_tools = tuple(sorted(set(loaded_tools)))

    def _local_search(self, arguments: dict[str, Any]) -> dict[str, Any]:
        query = str(arguments.get("query", "")).strip()
        top_k = int(arguments.get("top_k") or self.settings.retrieval.top_k)
        results = self.retriever.search(query, top_k=top_k)
        return {
            "chunks": [
                {
                    "path": r.source_path,
                    "anchor": r.anchor,
                    "text": r.content,
                    "score": r.score,
                }
                for r in results
            ]
        }

    def _open_loops(self, arguments: dict[str, Any]) -> dict[str, Any]:
        _ = arguments
        rows = scan_open_loops(self.settings.paths.vault, limit=20)
        # Keep stable tool response shape expected by the harness/REPL.
        return {"items": [{"path": r["path"], "line": r["line"], "text": r["text"]} for r in rows]}

    def _list_agent_profiles(self, arguments: dict[str, Any]) -> dict[str, Any]:
        _ = arguments
        profiles: dict[str, dict[str, Any]] = {}
        for name, profile in sorted(self._agent_profiles.items()):
            profiles[name] = {
                "description": profile.description,
                "think_level": profile.think_level,
                "web_mode": profile.web_mode,
                "top_k": profile.top_k,
                "max_steps": profile.max_steps,
                "timeout_s": profile.timeout_s,
                "lane": profile.lane,
                "tool_sets": list(profile.tool_sets),
            }
        return {
            "default_profile": self.settings.agents.default_profile,
            "profiles": profiles,
        }

    def _get_context_pack(self, arguments: dict[str, Any]) -> dict[str, Any]:
        query = str(arguments.get("query_or_intent", "")).strip()
        top_k = int(arguments.get("top_k") or self.settings.retrieval.top_k)
        memory_preferences = arguments.get("memory_preferences")
        if memory_preferences is not None and not isinstance(memory_preferences, list):
            memory_preferences = None
        pack = self.context_pack_service.build(
            intent=query,
            top_k=top_k,
            persist=False,
            include_plan=False,
        )
        if memory_preferences:
            pack.preferences = list(
                dict.fromkeys(
                    pack.preferences + [str(v) for v in memory_preferences if str(v).strip()]
                )
            )
        return {"context_pack": self._compat_context_pack_dict(pack)}

    @staticmethod
    def _compat_context_pack_dict(pack) -> dict[str, Any]:
        relevant_facts: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in pack.durable_facts:
            if item.category == "workflow_asset":
                anchor = f"workflow://{item.memory_id}"
            elif item.category == "fact":
                anchor = f"fact://{item.memory_id}"
            else:
                anchor = f"memory://{item.memory_id}"
            key = f"{anchor}::{item.text}"
            if key in seen:
                continue
            seen.add(key)
            relevant_facts.append(
                {
                    "content": item.text,
                    "source_anchor": anchor,
                    "relevance_score": item.score,
                }
            )
        for fact in pack.evidence:
            anchor = fact.anchor or fact.path
            key = f"{anchor}::{fact.text}"
            if key in seen:
                continue
            seen.add(key)
            relevant_facts.append(
                {
                    "content": fact.text,
                    "source_anchor": anchor,
                    "relevance_score": fact.score,
                }
            )
        return {
            "schema_version": "context_pack.v1_compat",
            "intent": pack.intent,
            "constraints": list(pack.constraints),
            "preferences": list(pack.preferences),
            "relevant_facts": relevant_facts,
            "prior_decisions": [
                f"{item.title} — {item.rationale}" if item.rationale else item.title
                for item in pack.prior_decisions
            ],
            "open_loops": list(pack.open_loops),
            "allowed_actions": list(pack.allowed_actions),
            "success_criteria": list(pack.success_criteria),
            "pack_strategy": pack.pack_strategy,
            "durable_facts": [item.model_dump(mode="json") for item in pack.durable_facts],
            "evidence": [item.model_dump(mode="json") for item in pack.evidence],
            "conflicts": [item.model_dump(mode="json") for item in pack.conflicts],
        }

    def _inspect_data(self, arguments: dict[str, Any]) -> dict[str, Any]:
        source = str(arguments.get("source", "")).strip()
        if not source:
            return {"error": "source is required"}
        db_path = str(arguments.get("db_path") or "").strip()
        sample_limit = int(arguments.get("sample_limit") or 5)
        return self._execution_guard.inspect_data(
            source=source,
            db_path=Path(db_path) if db_path else None,
            sample_limit=sample_limit,
        )

    def _preview_file(self, arguments: dict[str, Any]) -> dict[str, Any]:
        path = str(arguments.get("path", "")).strip()
        if not path:
            return {"error": "path is required"}
        lines = int(arguments.get("lines") or 40)
        return self._execution_guard.preview_file(
            path=path,
            lines=lines,
            allowed_roots=list(self.settings.allowed_file_roots),
        )

    def _validate_join_keys(self, arguments: dict[str, Any]) -> dict[str, Any]:
        a = str(arguments.get("a", "")).strip()
        b = str(arguments.get("b", "")).strip()
        if not a or not b:
            return {"error": "a and b are required"}
        db_path = str(arguments.get("db_path") or "").strip()
        return self._execution_guard.validate_join_keys(
            a=a,
            b=b,
            db_path=Path(db_path) if db_path else None,
        )

    def _ask_data_agent(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Run the full Data Agent pipeline and return a structured result."""
        question = str(arguments.get("question", "")).strip()
        if not question:
            return {"error": "question is required"}
        top_k = int(arguments.get("top_k") or 12)
        agentic = bool(arguments.get("agentic", True))
        llm_intent = bool(arguments.get("llm_intent", True))
        max_iterations = int(arguments.get("max_iterations") or 2)

        try:
            from brain.data_agent import DataAgent

            agent = DataAgent(
                settings=self.settings,
                event_log=self.event_log,
                top_k=top_k,
                agentic_mode="on" if agentic else "off",
                max_iterations=max(1, min(4, max_iterations)),
                llm_intent=llm_intent,
            )
            result = agent.answer(question)
            return {
                "answer": result.answer,
                "intent": result.intent,
                "intent_strategy": result.intent_strategy,
                "sources": result.sources[:8],
                "context_items_used": result.context_items_used,
                "sql_executed": result.sql_executed,
                "data_rows": result.data_rows,
                "agentic": result.agentic,
                "iterations": result.iterations,
                "assumptions": result.assumptions,
                "corrections": result.corrections,
                "step_artifacts": result.step_artifacts[:8],
                "plan": result.plan,
                "run_id": result.run_id,
            }
        except Exception as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return {"error": str(exc), "question": question}

    def _memory_recall(self, arguments: dict[str, Any]) -> dict[str, Any]:
        if self._memory_retriever is None:
            return {"results": [], "error": "Memory subsystem disabled"}
        query = str(arguments.get("query", "")).strip()
        top_k = int(arguments.get("top_k") or 12)
        category = arguments.get("category")
        status = arguments.get("status")
        rows = self._memory_retriever.search(
            query,
            top_k=top_k,
            category=str(category) if category else None,
            status=str(status) if status else None,
        )
        return {
            "results": [row.to_dict() for row in rows],
            "count": len(rows),
        }

    def _memory_store_tool(self, arguments: dict[str, Any]) -> dict[str, Any]:
        if self._memory_store is None:
            return {"error": "Memory subsystem disabled"}
        content = str(arguments.get("content", "")).strip()
        category = str(arguments.get("category", "")).strip()
        if not content or not category:
            return {"error": "content and category are required"}
        importance = float(arguments.get("importance") or 0.5)
        source_type = str(arguments.get("source_type") or "assistant_inferred")
        confidence = float(arguments.get("confidence") or 0.7)
        policy = MemoryPolicy(self.settings.memory)
        status = policy.new_memory_status(category, source_type=source_type, confidence=confidence)
        row = self._memory_store.ltm_add(
            LongTermMemory(
                memory_id="",
                status=status,
                category=category,
                content=content,
                content_hash=content_hash(content),
                importance=max(0.0, min(1.0, importance)),
                source_type=source_type,
                metadata={"confidence": confidence, "created_by": "tool"},
            ),
            dedup=True,
        )
        return {"memory": row.to_dict(), "status": row.status}

    def _memory_update_tool(self, arguments: dict[str, Any]) -> dict[str, Any]:
        if self._memory_store is None:
            return {"error": "Memory subsystem disabled"}
        memory_id = str(arguments.get("memory_id", "")).strip()
        action = str(arguments.get("action", "")).strip().lower()
        if not memory_id or not action:
            return {"error": "memory_id and action are required"}

        if action == "pin":
            row = self._memory_store.ltm_pin(memory_id, True)
        elif action == "unpin":
            row = self._memory_store.ltm_pin(memory_id, False)
        elif action == "reinforce":
            amount = float(arguments.get("amount") or 0.05)
            row = self._memory_store.ltm_reinforce(memory_id, amount=amount)
        elif action == "deprecate":
            reason = str(arguments.get("reason") or "Deprecated via tool")
            row = self._memory_store.ltm_deprecate(memory_id, reason=reason)
        elif action == "approve":
            row = self._memory_store.ltm_approve(memory_id)
        elif action == "delete":
            self._memory_store.ltm_delete(memory_id)
            return {"deleted": memory_id}
        elif action == "merge":
            other_memory_id = str(arguments.get("other_memory_id", "")).strip()
            if not other_memory_id:
                return {"error": "merge action requires other_memory_id"}
            consolidator = MemoryConsolidator(
                self._memory_store,
                policy=MemoryPolicy(self.settings.memory),
                dedup_sim_threshold=self.settings.memory.dedup.sim_threshold,
                ltm_budget=self.settings.memory.ltm_budget,
                embedding_backend=getattr(
                    self._memory_store.semantic_index, "embedding_backend", None
                ),
            )
            row = consolidator.ltm_merge(memory_id, other_memory_id)
            return {
                "memory": row.to_dict(),
                "action": action,
                "merged_from": other_memory_id if row.memory_id == memory_id else memory_id,
            }
        elif action == "edit":
            patch: dict[str, Any] = {}
            for field in ("content", "category", "status", "importance"):
                if field in arguments and arguments.get(field) is not None:
                    patch[field] = arguments.get(field)
            if not patch:
                return {"error": "edit action requires one of content/category/status/importance"}
            row = self._memory_store.ltm_edit(memory_id, **patch)
        else:
            return {"error": f"Unknown memory action: {action}"}
        return {"memory": row.to_dict(), "action": action}

    def _web_search(self, arguments: dict[str, Any]) -> dict[str, Any]:
        query = str(arguments.get("query", "")).strip()
        result = self.web_search_client.search(query)
        return result.to_dict()

    def _ingest_path(self, arguments: dict[str, Any]) -> dict[str, Any]:
        path = Path(str(arguments.get("path", "")).strip())
        if not path.exists():
            return {
                "ingested_count": 0,
                "skipped_count": 0,
                "error": f"Path does not exist: {path}",
            }
        service = IngestService(
            vector_store=self.vector_store,
            file_hash_store=self.file_hash_store,
            event_log=self.event_log,
        )
        options = IngestOptions(
            supported_extensions=tuple(self.settings.ingest.supported_extensions),
            recursive=True,
            skip_hidden=self.settings.ingest.skip_hidden,
            incremental=self.settings.ingest.incremental,
            force=False,
            max_chunk_size=self.settings.chunking.max_chunk_size,
            overlap=self.settings.chunking.overlap,
            continue_on_error=False,
        )
        summary = service.ingest_path(path, options)
        return {"ingested_count": summary.indexed_count, "skipped_count": summary.skipped_count}

    def _build_subagent_config(
        self,
        name: str,
        task: str,
        agent_type: str,
        ownership_scope: tuple[str, ...] = (),
        delegation_pattern: str = "orchestrator_worker",
        work_definition: dict[str, Any] | None = None,
    ) -> tuple[Any, Any]:
        from brain.agent.subagent import SubAgentConfig

        profile = self._agent_profiles.get(agent_type)
        if profile is None:
            available = ", ".join(sorted(self._agent_profiles.keys()))
            raise ValueError(f"Unknown agent_type '{agent_type}'. Available: {available}")

        config = SubAgentConfig(
            name=name,
            task=task,
            agent_type=agent_type,
            lane=profile.lane,
            timeout_s=profile.timeout_s,
            max_steps=profile.max_steps,
            top_k=profile.top_k,
            web_mode=profile.web_mode,
            think_level=profile.think_level,
            ownership_scope=ownership_scope,
            delegation_pattern=delegation_pattern,
            work_definition=dict(work_definition or {}),
        )
        parent_run_context = self._current_run_context()
        if parent_run_context is not None:
            config.context["parent_agent_id"] = str(parent_run_context.agent_name or "").strip()
            config.parent_session_id = str(parent_run_context.session_id or "").strip() or None
            config.parent_run_id = str(parent_run_context.run_id or "").strip() or None
            budget_scope = parent_run_context.metadata.get("budget_scope")
            if isinstance(budget_scope, dict):
                config.recursion_depth = max(
                    0,
                    int(budget_scope.get("recursion_depth", config.recursion_depth) or 0),
                )
                config.max_recursion_depth = max(
                    config.recursion_depth,
                    int(
                        budget_scope.get(
                            "max_recursion_depth",
                            config.max_recursion_depth,
                        )
                        or config.max_recursion_depth
                    ),
                )
                config.max_tool_calls = max(
                    0,
                    min(
                        config.max_tool_calls,
                        int(budget_scope.get("max_tool_calls", config.max_tool_calls) or 0),
                    ),
                )
                config.max_wall_time_sec = max(
                    1,
                    min(
                        config.timeout_s,
                        int(
                            budget_scope.get(
                                "max_wall_time_sec",
                                config.max_wall_time_sec,
                            )
                            or config.max_wall_time_sec
                        ),
                    ),
                )
                config.memory_write_scope = str(
                    budget_scope.get("memory_write_scope", config.memory_write_scope)
                    or config.memory_write_scope
                )
                config.allow_external_side_effects = bool(
                    budget_scope.get("allow_external_side_effects", False)
                )
            deadline_monotonic = parent_run_context.metadata.get("run_deadline_monotonic")
            if isinstance(deadline_monotonic, (int, float)):
                remaining_wall_time_sec = max(
                    0,
                    int(math.ceil(float(deadline_monotonic) - time.monotonic())),
                )
                config.max_wall_time_sec = min(
                    config.max_wall_time_sec,
                    remaining_wall_time_sec,
                )
            delegation_budget = parent_run_context.metadata.get("delegation_budget")
            if isinstance(delegation_budget, DelegationBudget):
                config.max_tool_calls = min(
                    config.max_tool_calls,
                    delegation_budget.remaining(),
                )
        return config, profile

    @staticmethod
    def _subagent_work_definition_from_args(arguments: dict[str, Any]) -> dict[str, Any]:
        fields = (
            "deliverable",
            "parent_plan",
            "shared_context",
            "coordination_notes",
            "verification",
            "exclusions",
        )
        work_definition: dict[str, Any] = {}
        for field_name in fields:
            value = arguments.get(field_name)
            if value not in (None, "", [], ()):
                work_definition[field_name] = value
        return work_definition

    def _spawn_subagent(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Spawn a sub-agent to handle a task."""
        if self._subagent_registry is None:
            return {"error": "Sub-agent spawning is not enabled"}

        if self._harness_factory is None:
            return {"error": "Harness factory not configured"}

        name = str(arguments.get("name", "unnamed"))
        task = str(arguments.get("task", ""))
        agent_type = str(arguments.get("agent_type", self.settings.agents.default_profile))
        ownership_scope = tuple(
            str(item).strip()
            for item in (arguments.get("ownership_scope") or ())
            if str(item).strip()
        )
        delegation_pattern = str(
            arguments.get("delegation_pattern", "orchestrator_worker") or "orchestrator_worker"
        )
        work_definition = self._subagent_work_definition_from_args(arguments)

        if not task:
            return {"error": "Task description is required"}

        try:
            config, profile = self._build_subagent_config(
                name=name,
                task=task,
                agent_type=agent_type,
                ownership_scope=ownership_scope,
                delegation_pattern=delegation_pattern,
                work_definition=work_definition,
            )
        except ValueError as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return {"error": str(exc)}

        parent_run_context = self._current_run_context()
        if parent_run_context is not None:
            next_child_depth = config.recursion_depth + 1
            if next_child_depth >= config.max_recursion_depth:
                return {"error": "Recursive delegation depth exhausted for child runs"}
            if config.max_wall_time_sec <= 0:
                return {"error": "Wall-clock budget exhausted for recursive child runs"}
            delegation_budget = parent_run_context.metadata.get("delegation_budget")
            if config.max_tool_calls <= 0:
                return {"error": "Delegation budget exhausted for recursive child runs"}
            if isinstance(delegation_budget, DelegationBudget) and not delegation_budget.claim(
                config.max_tool_calls
            ):
                return {"error": "Delegation budget exhausted for recursive child runs"}

        try:
            handle = self._subagent_registry.spawn(config, self._harness_factory)
            return {
                "agent_id": handle.agent_id,
                "status": handle.status.value,
                "agent_type": agent_type,
                "profile": {
                    "think_level": profile.think_level,
                    "web_mode": profile.web_mode,
                    "top_k": profile.top_k,
                    "max_steps": profile.max_steps,
                    "timeout_s": profile.timeout_s,
                    "lane": profile.lane,
                },
                "message": f"Sub-agent '{name}' spawned successfully",
            }
        except Exception as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return {"error": str(exc)}

    def _check_subagent(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Check status of a sub-agent."""
        if self._subagent_registry is None:
            return {"error": "Sub-agent spawning is not enabled"}

        agent_id = str(arguments.get("agent_id", ""))
        wait = bool(arguments.get("wait", False))

        if not agent_id:
            return {"error": "agent_id is required"}

        try:
            payload = self._subagent_registry.describe(agent_id, wait=wait, timeout=60.0)
        except Exception as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return {"error": str(exc)}
        if payload is None:
            return {"error": f"Sub-agent not found: {agent_id}"}
        return payload

    def _list_subagents(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """List tracked sub-agents."""
        if self._subagent_registry is None:
            return {"error": "Sub-agent spawning is not enabled"}

        active_only = bool(arguments.get("active_only", False))
        status = str(arguments.get("status", "")).strip().lower() or None
        subagents = self._subagent_registry.list(active_only=active_only, status=status)
        return {
            "subagents": subagents,
            "count": len(subagents),
            "active_only": active_only,
            "status": status,
        }

    def _cancel_subagent(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Attempt to cancel a sub-agent."""
        if self._subagent_registry is None:
            return {"error": "Sub-agent spawning is not enabled"}

        agent_id = str(arguments.get("agent_id", "")).strip()
        if not agent_id:
            return {"error": "agent_id is required"}

        snapshot = self._subagent_registry.describe(agent_id, wait=False)
        if snapshot is None:
            return {"error": f"Sub-agent not found: {agent_id}"}

        cancelled = self._subagent_registry.cancel(agent_id)
        refreshed = self._subagent_registry.describe(agent_id, wait=False) or snapshot
        message = (
            f"Cancellation requested for sub-agent {agent_id}."
            if cancelled
            else f"Unable to cancel sub-agent {agent_id}; it may already be running or completed."
        )
        return {
            "agent_id": agent_id,
            "cancelled": cancelled,
            "message": message,
            "subagent": refreshed,
        }

    def _run_agent_team(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Run planner + research + critic sub-agents and merge outputs."""
        if self._subagent_registry is None:
            return {"error": "Sub-agent spawning is not enabled"}

        if self._harness_factory is None:
            return {"error": "Harness factory not configured"}

        objective = str(arguments.get("task", "")).strip()
        if not objective:
            return {"error": "Task description is required"}

        wait_timeout_s = int(arguments.get("wait_timeout_s", 180))
        wait_timeout_s = max(30, min(wait_timeout_s, 900))

        from brain.agent.subagent_orchestrator import OrchestratedSubAgent, SubAgentOrchestrator

        deadline = time.monotonic() + wait_timeout_s
        director = SubAgentOrchestrator(
            registry=self._subagent_registry,
            harness_factory=self._harness_factory,
        )

        def role_task(role: str) -> str:
            if role == "planner":
                return (
                    "You are the planner agent.\n"
                    f"Objective: {objective}\n\n"
                    "Produce a concrete plan with:\n"
                    "1) goals\n2) ordered steps\n3) dependencies\n4) success criteria\n"
                    "Keep it concise and execution-ready."
                )
            if role == "research":
                return (
                    "You are the research agent.\n"
                    f"Objective: {objective}\n\n"
                    "Collect key facts, options, and tradeoffs from local context and web if needed.\n"  # noqa: E501
                    "Call out assumptions and uncertainty explicitly."
                )
            raise ValueError(f"Unknown team role: {role}")

        def role_work_definition(role: str) -> dict[str, Any]:
            if role == "planner":
                return {
                    "deliverable": "Execution-ready plan with dependencies and success criteria.",
                    "shared_context": [f"Team objective: {objective}"],
                    "coordination_notes": [
                        "Research will handle facts and options; do not duplicate broad research.",
                        "Critic will review risks after planner and research complete.",
                    ],
                    "verification": ["Plan names concrete steps and clear success criteria."],
                }
            if role == "research":
                return {
                    "deliverable": "Key facts, options, tradeoffs, assumptions, and uncertainty.",
                    "shared_context": [f"Team objective: {objective}"],
                    "coordination_notes": [
                        "Planner owns execution ordering; focus on evidence and tradeoffs.",
                        "Critic will review weak assumptions after planner and research complete.",
                    ],
                    "verification": [
                        "Findings cite local paths or source references when available."
                    ],
                }
            if role == "critic":
                return {
                    "deliverable": "Risks, weak assumptions, validation steps, and final recommendation.",  # noqa: E501
                    "shared_context": [f"Team objective: {objective}"],
                    "coordination_notes": [
                        "Review planner and research outputs; do not redo their full work.",
                    ],
                    "verification": ["Recommendation explicitly addresses gaps and confidence."],
                }
            raise ValueError(f"Unknown team role: {role}")

        def resolve_agent_type(preferred: str) -> str:
            if preferred in self._agent_profiles:
                return preferred
            default_name = self.settings.agents.default_profile
            if default_name in self._agent_profiles:
                return default_name
            if self._agent_profiles:
                return sorted(self._agent_profiles.keys())[0]
            raise ValueError("No agent profiles are configured")

        try:
            team_spec = [
                ("planner", resolve_agent_type("planner")),
                ("research", resolve_agent_type("research")),
            ]
            critic_agent_type = resolve_agent_type("critic")
        except ValueError as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
            return {"error": str(exc)}

        initial_children: list[OrchestratedSubAgent] = []
        for role, agent_type in team_spec:
            config, _profile = self._build_subagent_config(
                name=f"team-{role}",
                task=role_task(role),
                agent_type=agent_type,
                ownership_scope=(f"team:{role}",),
                work_definition=role_work_definition(role),
            )
            initial_children.append(OrchestratedSubAgent(role=role, config=config))

        initial_result = director.run_parallel(
            objective=objective,
            children=initial_children,
            wait_timeout_s=wait_timeout_s,
            deadline_monotonic=deadline,
        )
        team = dict(initial_result.team)
        outputs = dict(initial_result.outputs)

        critic_input = (
            "You are the critic agent.\n"
            f"Objective: {objective}\n\n"
            "Review the planner output and research findings. Provide:\n"
            "1) top risks\n2) weak assumptions\n3) what to validate next\n4) a final recommendation.\n\n"  # noqa: E501
            f"Planner output:\n{outputs.get('planner', '(none)')}\n\n"
            f"Research findings:\n{outputs.get('research', '(none)')}"
        )

        try:
            critic_config, _profile = self._build_subagent_config(
                name="team-critic",
                task=critic_input,
                agent_type=critic_agent_type,
                ownership_scope=("team:critic",),
                delegation_pattern="evaluator_optimizer",
                work_definition=role_work_definition("critic"),
            )
            critic_result = director.run_parallel(
                objective=objective,
                children=[OrchestratedSubAgent(role="critic", config=critic_config)],
                wait_timeout_s=wait_timeout_s,
                deadline_monotonic=deadline,
            )
            team.update(critic_result.team)
            outputs.update(critic_result.outputs)
        except Exception as exc:  # silent-ok: fail-soft, surface via metric/log elsewhere
            team["critic"] = {"status": "failed", "agent_type": "critic", "error": str(exc)}

        statuses = [str(details.get("status", "failed")) for details in team.values()]
        overall_status = (
            "completed"
            if statuses and all(status == "completed" for status in statuses)
            else "partial"
            if any(status == "completed" for status in statuses)
            else "failed"
        )
        merged_summary = "\n\n".join(
            f"{role.title()}:\n{outputs[role]}"
            for role in ("planner", "research", "critic")
            if outputs.get(role)
        )
        return {
            "objective": objective,
            "status": overall_status,
            "team": team,
            "merged_summary": merged_summary,
        }

    @staticmethod
    def as_json(data: dict[str, Any]) -> str:
        return json.dumps(data, ensure_ascii=True, sort_keys=True)
