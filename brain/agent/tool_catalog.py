"""Canonical Data Agent tool interface — 7 orthogonal primitives.

Design principle (OpenAI Data Agent lesson #7):
  "Less is more — exposing a full overlapping toolset confused the agent;
   restrict and consolidate tool calls into a small set of orthogonal primitives."

The 7 canonical primitives cover every access pattern without overlap:
  - search_context   → retrieval (vault, pyramid, memory)
  - inspect_data     → schema + sampling (know before querying)
  - run_query        → SQL execution with self-correction
  - read_file        → safe file access
  - write_artifact   → output persistence
  - save_memory      → correction / learning persistence
  - ask_data_agent   → full pipeline (context + SQL + synthesis)

Every tool in AgentToolRegistry should map to exactly one primitive.
Tools that do not map to any primitive are candidates for removal.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class CanonicalPrimitive:
    """One of the 7 canonical Data Agent tool primitives."""

    name: str
    description: str
    # registry names that implement this primitive
    implements: list[str] = field(default_factory=list)
    # registry names that overlap / duplicate this primitive (audit targets)
    overlaps: list[str] = field(default_factory=list)


CANONICAL_PRIMITIVES: list[CanonicalPrimitive] = [
    CanonicalPrimitive(
        name="search_context",
        description=(
            "Retrieve top-k items from the 6-layer Context Pyramid "
            "(vault, usage patterns, annotations, code, institutional docs, memory). "
            "Use before answering any question."
        ),
        implements=[
            "local_search",
            "get_context_pack",
            "memory_recall",
            "memory_search_semantic",
            "apple_calendar_events",
            "apple_calendar_get",
            "apple_mail_search",
            "apple_mail_get",
            "apple_calendar_next",
            "apple_day_summary",
            "apple_event_attendees",
            "apple_next_meeting_unread_mail",
            "apple_recent_attendee_mail",
            "calendar_read",
            "people_search",
            "people_get",
            "people_neighbors",
            "people_resolve_owner",
            "slack_message_search",
            "email_digest",
            "context_pack_build",
        ],
        overlaps=[],
    ),
    CanonicalPrimitive(
        name="inspect_data",
        description=(
            "Inspect a data source: schema, rowcount, sample rows. "
            "Use before run_query when schema assumptions are uncertain."
        ),
        implements=["inspect_data", "validate_join_keys", "apple_health", "apple_mailboxes"],
        overlaps=[],
    ),
    CanonicalPrimitive(
        name="run_query",
        description=(
            "Execute read-only SQL over local sources with a shared DuckDB runtime. "
            "Covers: count, aggregate, join, filter, trend queries. "
            "Compatibility aliases should point here instead of carrying separate implementations."
        ),
        implements=["run_sql", "run_query", "execute_sql", "execute_query", "duckdb_query"],
        overlaps=["ask_data_agent"],  # ask_data_agent embeds SQL execution
    ),
    CanonicalPrimitive(
        name="read_file",
        description=(
            "Safely preview file content under allowlisted roots. "
            "Use for inspecting vault notes, configs, schemas."
        ),
        implements=[
            "read_file",
            "list_directory",
            "preview_file",
            "web_fetch",
            "git_blame_context",
            "github_pr_review",
            "obsidian_canvas_read",
            "workspace_glob",
            "workspace_list",
            "workspace_read",
            "workspace_search",
        ],
        overlaps=["local_search"],  # local_search also reads file content
    ),
    CanonicalPrimitive(
        name="write_artifact",
        description=(
            "Persist output to out/workflows/{run_id}/ as a named artifact. "
            "Use for reports, analysis outputs, exports."
        ),
        implements=[
            "write_artifact",
            "write_file",
            "workspace_edit",
            "workspace_write",
            "vault_write",
            "task_create",
            "task_update",
            "decision_emit",
            "people_upsert",
        ],
        overlaps=[],
    ),
    CanonicalPrimitive(
        name="save_memory",
        description=(
            "Save a correction, definition, or learning to the memory system. "
            "Supports global (shared) and personal (session) scopes."
        ),
        implements=["memory_store", "memory_update"],
        overlaps=["memory_recall"],  # update can also retrieve
    ),
    CanonicalPrimitive(
        name="ask_data_agent",
        description=(
            "Full Data Agent pipeline: intent classification → 6-layer context retrieval → "
            "optional SQL execution → LLM synthesis. "
            "Use when the question is complex or spans multiple primitives."
        ),
        implements=["ask_data_agent"],
        overlaps=["local_search", "run_query", "memory_recall"],
    ),
]

# Flat lookup by primitive name
CANONICAL_MAP: dict[str, CanonicalPrimitive] = {p.name: p for p in CANONICAL_PRIMITIVES}

# All registry names that belong to a canonical primitive
_ALL_CANONICAL_REGISTRY_NAMES: set[str] = {
    name for p in CANONICAL_PRIMITIVES for name in p.implements
}

_OUT_OF_SCOPE_PREFIXES: tuple[str, ...] = (
    "travel_",
    "flights_mcp_",
    "hotels_mcp_",
    "mcp_",
)

_OUT_OF_SCOPE_NAMES: set[str] = {
    "analyze_code",
    "browser_run_flow",
    "calendar_list_events",
    "checklist_read",
    "checklist_update",
    "chat_send_message",
    "compare_sources",
    "codebase_context",
    "codebase_index",
    "codebase_lsp_servers",
    "codebase_lsp_symbols",
    "codebase_promote",
    "codebase_search",
    "codebase_status",
    "codebase_working_set",
    "create_project",
    "edit_file",
    "email_search_messages",
    "eval_regression_suite",
    "eval_run",
    "extract_document",
    "extract_table_data",
    "generate_report",
    "git_commit",
    "git_diff",
    "git_log",
    "git_status",
    "github_list_issues",
    "github_list_pull_requests",
    "http_profile_request",
    "http_request",
    "ingest_path",
    "jira_search_issues",
    "list_agent_profiles",
    "notion_sync",
    "open_loops",
    "openapi_invoke",
    "project_context_audit",
    "project_status",
    "run_shell",
    "run_tests",
    "sandbox_run_code",
    "schedule_task",
    "sentry_list_issues",
    "shell_exec",
    "summarize_document",
    "tasks_create_item",
    "tasks_list_items",
    "update_project",
    "web_search",
    "worker_cancel",
    "worker_check",
    "worker_list",
    "worker_start",
    "worker_update",
    "work_graph_snapshot",
    "work_graph_sync",
}


def _is_out_of_scope_tool(name: str) -> bool:
    return name in _OUT_OF_SCOPE_NAMES or any(
        name.startswith(prefix) for prefix in _OUT_OF_SCOPE_PREFIXES
    )


def audit_tool_registry(registry_names: list[str]) -> dict[str, object]:
    """Compare current tool registry against canonical primitives.

    Returns a report with:
      - canonical_coverage: which primitives have implementations
      - uncategorized: tools not mapped to any primitive (audit targets)
      - overlap_warnings: tools flagged as overlapping with a primitive
    """
    registered = set(registry_names)
    covered: dict[str, list[str]] = {}
    for prim in CANONICAL_PRIMITIVES:
        found = [n for n in prim.implements if n in registered]
        if found:
            covered[prim.name] = found

    out_of_scope = sorted(name for name in registered if _is_out_of_scope_tool(name))
    uncategorized = sorted(
        name
        for name in registered
        if name not in _ALL_CANONICAL_REGISTRY_NAMES and name not in out_of_scope
    )

    overlap_warnings: list[dict[str, str]] = []
    for prim in CANONICAL_PRIMITIVES:
        for name in prim.overlaps:
            if name in registered:
                overlap_warnings.append(
                    {
                        "tool": name,
                        "primitive": prim.name,
                        "note": f"'{name}' overlaps with '{prim.name}' — consider consolidating",
                    }
                )

    return {
        "primitives": len(CANONICAL_PRIMITIVES),
        "canonical_coverage": covered,
        "primitives_covered": len(covered),
        "primitives_missing": [p.name for p in CANONICAL_PRIMITIVES if p.name not in covered],
        "out_of_scope": out_of_scope,
        "uncategorized": uncategorized,
        "overlap_warnings": overlap_warnings,
        "total_registered": len(registered),
    }


__all__ = [
    "CANONICAL_PRIMITIVES",
    "CANONICAL_MAP",
    "CanonicalPrimitive",
    "audit_tool_registry",
]
