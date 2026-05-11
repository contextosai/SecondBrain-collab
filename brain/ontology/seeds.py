"""Canonical seed data for ontology entities, relations, and glossary terms.

This module defines the governed vocabulary for all SecondBrain / ContextOS
constructs.  Run ``sb ontology seed`` to persist these into SQLite.
"""

from __future__ import annotations

from typing import Any

# ---------------------------------------------------------------------------
# Entity types – every first-class construct in the system
# ---------------------------------------------------------------------------

ENTITY_SEEDS: list[dict[str, Any]] = [
    # ── Core knowledge artifacts ──────────────────────────────────────────
    {
        "entity_type": "note",
        "description": "Atomic unit of captured knowledge (markdown file in vault).",
        "attributes": {"fields": ["title", "body", "tags", "source"]},
    },
    {
        "entity_type": "context_pack",
        "description": "Versioned runtime context artifact assembled for an intent.",
        "attributes": {"fields": ["intent", "facts", "plan", "decisions", "open_loops"]},
    },
    {
        "entity_type": "decision",
        "description": "Recorded decision with rationale, evidence, and status.",
        "attributes": {"fields": ["title", "rationale", "status", "alternatives", "evidence"]},
    },
    {
        "entity_type": "open_loop",
        "description": "Unresolved item requiring follow-up (question, commitment, dependency).",
        "attributes": {"fields": ["summary", "source", "status", "due_date"]},
    },
    # ── Execution constructs ──────────────────────────────────────────────
    {
        "entity_type": "task_graph",
        "description": "Dependency-aware execution graph of task steps.",
        "attributes": {"fields": ["steps", "dependencies", "status"]},
    },
    {
        "entity_type": "task_step",
        "description": "Single step within a task graph.",
        "attributes": {"fields": ["description", "status", "depends_on", "output"]},
    },
    {
        "entity_type": "action",
        "description": "Side-effect-bearing operation executed via the action gateway.",
        "attributes": {"fields": ["action_type", "params", "risk_level", "result"]},
    },
    {
        "entity_type": "workflow",
        "description": "Multi-step automated sequence coordinated by the scheduler.",
        "attributes": {"fields": ["name", "steps", "trigger", "schedule"]},
    },
    # ── Project management ────────────────────────────────────────────────
    {
        "entity_type": "project",
        "description": "High-level container grouping milestones, tasks, and decisions.",
        "attributes": {"fields": ["name", "description", "status", "milestones"]},
    },
    {
        "entity_type": "milestone",
        "description": "Time-boxed checkpoint within a project.",
        "attributes": {"fields": ["title", "due_date", "status", "deliverables"]},
    },
    # ── Agent & skill constructs ──────────────────────────────────────────
    {
        "entity_type": "skill",
        "description": "Reusable capability discoverable by the agent.",
        "attributes": {"fields": ["name", "description", "tool_bindings"]},
    },
    {
        "entity_type": "agent_session",
        "description": "Single conversational session with the agent.",
        "attributes": {"fields": ["session_id", "model", "profile", "started_at"]},
    },
    # ── Data / retrieval constructs ───────────────────────────────────────
    {
        "entity_type": "document",
        "description": "Ingested source document (PDF, URL, plaintext, etc.).",
        "attributes": {"fields": ["path", "content_hash", "mime_type", "chunks"]},
    },
    {
        "entity_type": "chunk",
        "description": "Embedding-indexed text fragment derived from a document.",
        "attributes": {"fields": ["text", "embedding", "source_doc", "position"]},
    },
    {
        "entity_type": "event",
        "description": "Immutable event log entry recording a system occurrence.",
        "attributes": {"fields": ["event_type", "payload", "timestamp"]},
    },
    # ── Governance & identity ─────────────────────────────────────────────
    {
        "entity_type": "schema",
        "description": "Versioned JSON schema governing an event or contract shape.",
        "attributes": {"fields": ["namespace", "version", "schema_json", "status"]},
    },
    {
        "entity_type": "policy",
        "description": "Guardrail rule controlling allowed actions or risk thresholds.",
        "attributes": {"fields": ["name", "rules", "risk_level", "scope"]},
    },
    {
        "entity_type": "person",
        "description": "Canonical person identity used for ownership, participation, and relationship graphs.",  # noqa: E501
        "attributes": {
            "fields": ["display_name", "aliases", "emails", "phones", "source_confidence"]
        },
    },
    {
        "entity_type": "consent_grant",
        "description": "Explicit user consent for a given scope (ingest, action, etc.).",
        "attributes": {"fields": ["subject_id", "scope", "granted", "expires_at"]},
    },
    # ── Graph / context constructs ────────────────────────────────────────
    {
        "entity_type": "graph_node",
        "description": "Node in the context graph representing any entity.",
        "attributes": {"fields": ["node_id", "label", "kind", "metadata"]},
    },
    {
        "entity_type": "graph_edge",
        "description": "Typed directed edge connecting two graph nodes.",
        "attributes": {"fields": ["source", "target", "relation", "weight"]},
    },
]

# ---------------------------------------------------------------------------
# Relation types – how entities connect
# ---------------------------------------------------------------------------

RELATION_SEEDS: list[dict[str, Any]] = [
    # Knowledge lineage
    {
        "relation_type": "derived_from",
        "from_entity_type": "context_pack",
        "to_entity_type": "decision",
        "description": "Context pack references or incorporates a decision.",
    },
    {
        "relation_type": "produces",
        "from_entity_type": "task_graph",
        "to_entity_type": "decision",
        "description": "Execution of a task graph produces a decision.",
    },
    {
        "relation_type": "extracts",
        "from_entity_type": "document",
        "to_entity_type": "decision",
        "description": "Decisions are extracted from ingested documents.",
    },
    {
        "relation_type": "chunked_from",
        "from_entity_type": "chunk",
        "to_entity_type": "document",
        "description": "A chunk is a fragment split from a source document.",
    },
    # Open loops
    {
        "relation_type": "raises",
        "from_entity_type": "note",
        "to_entity_type": "open_loop",
        "description": "A note surfaces an unresolved open loop.",
    },
    {
        "relation_type": "resolves",
        "from_entity_type": "decision",
        "to_entity_type": "open_loop",
        "description": "A decision closes an open loop.",
    },
    # Project structure
    {
        "relation_type": "contains_milestone",
        "from_entity_type": "project",
        "to_entity_type": "milestone",
        "description": "A project contains milestones.",
    },
    {
        "relation_type": "scoped_to",
        "from_entity_type": "task_graph",
        "to_entity_type": "project",
        "description": "A task graph is scoped to a project.",
    },
    {
        "relation_type": "has_step",
        "from_entity_type": "task_graph",
        "to_entity_type": "task_step",
        "description": "A task graph decomposes into steps.",
    },
    # Execution
    {
        "relation_type": "triggers",
        "from_entity_type": "workflow",
        "to_entity_type": "action",
        "description": "A workflow triggers one or more actions.",
    },
    {
        "relation_type": "logs_event",
        "from_entity_type": "action",
        "to_entity_type": "event",
        "description": "An action logs an immutable event.",
    },
    {
        "relation_type": "assigned_to",
        "from_entity_type": "task_step",
        "to_entity_type": "person",
        "description": "A task or follow-up is assigned to a canonical person.",
    },
    {
        "relation_type": "owns",
        "from_entity_type": "person",
        "to_entity_type": "project",
        "description": "A person explicitly owns a project or artifact.",
    },
    {
        "relation_type": "attended",
        "from_entity_type": "person",
        "to_entity_type": "event",
        "description": "A canonical person attended a calendar event or meeting artifact.",
    },
    {
        "relation_type": "mentioned_with",
        "from_entity_type": "person",
        "to_entity_type": "person",
        "description": "Two people were mentioned together in a shared artifact.",
    },
    {
        "relation_type": "reports_to",
        "from_entity_type": "person",
        "to_entity_type": "person",
        "description": "A person reports to another canonical person.",
    },
    {
        "relation_type": "related_to_project",
        "from_entity_type": "person",
        "to_entity_type": "project",
        "description": "A person is related to a project through assigned tasks or meeting context.",  # noqa: E501
    },
    {
        "relation_type": "communicated_with",
        "from_entity_type": "person",
        "to_entity_type": "person",
        "description": "A person communicated with another person through local mail surfaces.",
    },
    # Agent / skills
    {
        "relation_type": "uses_skill",
        "from_entity_type": "agent_session",
        "to_entity_type": "skill",
        "description": "An agent session invokes a skill.",
    },
    {
        "relation_type": "generates",
        "from_entity_type": "agent_session",
        "to_entity_type": "context_pack",
        "description": "An agent session generates a context pack.",
    },
    # Governance
    {
        "relation_type": "governed_by",
        "from_entity_type": "event",
        "to_entity_type": "schema",
        "description": "Events conform to a registered schema.",
    },
    {
        "relation_type": "enforced_by",
        "from_entity_type": "action",
        "to_entity_type": "policy",
        "description": "Actions are gated by policies.",
    },
    {
        "relation_type": "authorized_by",
        "from_entity_type": "action",
        "to_entity_type": "consent_grant",
        "description": "Actions require user consent.",
    },
    # Context graph
    {
        "relation_type": "references",
        "from_entity_type": "note",
        "to_entity_type": "note",
        "description": "A note references another note (wiki-link).",
    },
    {
        "relation_type": "tagged_with",
        "from_entity_type": "note",
        "to_entity_type": "graph_node",
        "description": "A note is tagged with a concept node.",
    },
]

# ---------------------------------------------------------------------------
# Glossary terms – canonical SecondBrain / ContextOS vocabulary
# ---------------------------------------------------------------------------

GLOSSARY_SEEDS: list[dict[str, Any]] = [
    # ── Core concepts ─────────────────────────────────────────────────────
    {
        "canonical_id": "secondbrain",
        "term": "SecondBrain",
        "aliases": ["SB", "second brain", "second-brain"],
        "definition": "Local-first personal knowledge management system that ingests, retrieves, and acts on information through an AI-powered CLI.",  # noqa: E501
    },
    {
        "canonical_id": "contextos",
        "term": "ContextOS",
        "aliases": ["context-os", "COS"],
        "definition": "The governance and runtime layer of SecondBrain providing semantic identity, schema validation, lineage tracking, and policy enforcement.",  # noqa: E501
    },
    {
        "canonical_id": "vault",
        "term": "Vault",
        "aliases": ["knowledge vault", "markdown vault"],
        "definition": "Directory of human-readable markdown files serving as the primary knowledge store.",  # noqa: E501
    },
    # ── Knowledge artifacts ───────────────────────────────────────────────
    {
        "canonical_id": "context_pack",
        "term": "Context Pack",
        "aliases": ["CP", "context-pack", "context pack"],
        "definition": "Versioned bundle of intent, relevant facts, plan, and decisions assembled at runtime for a specific query or task.",  # noqa: E501
    },
    {
        "canonical_id": "decision",
        "term": "Decision",
        "aliases": ["decision record", "DR"],
        "definition": "A recorded choice with rationale, alternatives considered, and supporting evidence. Extracted from documents or made during sessions.",  # noqa: E501
    },
    {
        "canonical_id": "open_loop",
        "term": "Open Loop",
        "aliases": ["open-loop", "unresolved item", "OL"],
        "definition": "An unresolved question, commitment, or dependency that requires follow-up action. Tracked until explicitly resolved.",  # noqa: E501
    },
    {
        "canonical_id": "note",
        "term": "Note",
        "aliases": ["vault note", "markdown note"],
        "definition": "Atomic unit of captured knowledge stored as a markdown file in the vault.",
    },
    # ── Execution ─────────────────────────────────────────────────────────
    {
        "canonical_id": "task_graph",
        "term": "Task Graph",
        "aliases": ["task-graph", "execution graph", "TG"],
        "definition": "Dependency-aware directed acyclic graph of task steps generated by the task planner.",  # noqa: E501
    },
    {
        "canonical_id": "action",
        "term": "Action",
        "aliases": ["side-effect", "gateway action"],
        "definition": "A side-effect-bearing operation (file write, API call, calendar entry) routed through the action gateway with policy checks.",  # noqa: E501
    },
    {
        "canonical_id": "action_gateway",
        "term": "Action Gateway",
        "aliases": ["gateway", "orchestrator"],
        "definition": "Single entry point that validates, authorizes, and dispatches all side-effect-bearing actions.",  # noqa: E501
    },
    {
        "canonical_id": "workflow",
        "term": "Workflow",
        "aliases": ["automation", "scheduled workflow"],
        "definition": "Multi-step automated sequence that can be triggered manually or on a schedule.",  # noqa: E501
    },
    # ── Retrieval & ingestion ─────────────────────────────────────────────
    {
        "canonical_id": "ingest",
        "term": "Ingest",
        "aliases": ["ingestion", "sb ingest"],
        "definition": "Process of parsing a document (markdown, PDF, URL), splitting into chunks, generating embeddings, and storing in the vector store.",  # noqa: E501
    },
    {
        "canonical_id": "chunk",
        "term": "Chunk",
        "aliases": ["text chunk", "fragment"],
        "definition": "Fixed-size text fragment created during ingestion, stored with its embedding vector for similarity search.",  # noqa: E501
    },
    {
        "canonical_id": "hybrid_retrieval",
        "term": "Hybrid Retrieval",
        "aliases": ["retrieval", "search", "sb ask"],
        "definition": "Combined vector similarity search and keyword (BM25) ranking used to find relevant chunks for a query.",  # noqa: E501
    },
    {
        "canonical_id": "embedding",
        "term": "Embedding",
        "aliases": ["vector", "vector embedding"],
        "definition": "Dense numerical representation of text used for semantic similarity search in the vector store.",  # noqa: E501
    },
    # ── Identity & governance ─────────────────────────────────────────────
    {
        "canonical_id": "semantic_id",
        "term": "Semantic ID",
        "aliases": ["SID", "sid", "semantic identifier"],
        "definition": "Human-readable, versioned identifier in the format sid:namespace:entity_type:vN:slug:suffix used to track entities across the system.",  # noqa: E501
    },
    {
        "canonical_id": "lineage",
        "term": "Lineage",
        "aliases": ["provenance", "data lineage"],
        "definition": "Directed graph of relationships between entity instances tracking how artifacts derive from, produce, or reference each other.",  # noqa: E501
    },
    {
        "canonical_id": "ontology",
        "term": "Ontology",
        "aliases": ["entity ontology", "type system"],
        "definition": "Registry of entity types and their allowed relations defining the governed vocabulary of the system.",  # noqa: E501
    },
    {
        "canonical_id": "glossary",
        "term": "Glossary",
        "aliases": ["vocabulary", "term registry"],
        "definition": "Canonical dictionary of terms, aliases, and definitions ensuring consistent naming across the system.",  # noqa: E501
    },
    {
        "canonical_id": "schema_registry",
        "term": "Schema Registry",
        "aliases": ["schema store", "contract registry"],
        "definition": "Versioned store of JSON schemas governing the shape of events, context packs, and other contracts.",  # noqa: E501
    },
    {
        "canonical_id": "policy",
        "term": "Policy",
        "aliases": ["guardrail", "risk policy"],
        "definition": "Rule that controls which actions are allowed, at what risk level, and under what conditions.",  # noqa: E501
    },
    {
        "canonical_id": "consent",
        "term": "Consent",
        "aliases": ["consent grant", "user consent"],
        "definition": "Explicit user permission for a specific scope (e.g., ingest, send_email). Required before side-effect actions execute.",  # noqa: E501
    },
    {
        "canonical_id": "event_log",
        "term": "Event Log",
        "aliases": ["audit log", "event store"],
        "definition": "Append-only immutable log of all system events used for auditing, replay, and debugging.",  # noqa: E501
    },
    # ── Agent & skills ────────────────────────────────────────────────────
    {
        "canonical_id": "agent",
        "term": "Agent",
        "aliases": ["AI agent", "assistant"],
        "definition": "LLM-powered conversational interface that orchestrates retrieval, planning, and action execution.",  # noqa: E501
    },
    {
        "canonical_id": "skill",
        "term": "Skill",
        "aliases": ["agent skill", "capability"],
        "definition": "Reusable capability (e.g., web search, code analysis) that the agent can discover and invoke via tool bindings.",  # noqa: E501
    },
    {
        "canonical_id": "provider_chain",
        "term": "Provider Chain",
        "aliases": ["LLM chain", "model chain", "fallback chain"],
        "definition": "Ordered list of LLM providers tried in sequence with automatic fallback on failure or rate limiting.",  # noqa: E501
    },
    {
        "canonical_id": "context_graph",
        "term": "Context Graph",
        "aliases": ["knowledge graph", "CG"],
        "definition": "In-memory or persisted graph of nodes and edges representing relationships between notes, concepts, and entities.",  # noqa: E501
    },
    # ── CLI commands ──────────────────────────────────────────────────────
    {
        "canonical_id": "sb_cli",
        "term": "sb",
        "aliases": ["sb CLI", "SecondBrain CLI"],
        "definition": "Command-line interface entry point. Primary commands: ingest, ask, pack, open-loops, decision-extract.",  # noqa: E501
    },
    {
        "canonical_id": "sb_pack",
        "term": "sb pack",
        "aliases": ["pack command", "context pack builder"],
        "definition": "CLI command that assembles a context pack from vault contents based on an intent string.",  # noqa: E501
    },
    {
        "canonical_id": "sb_ask",
        "term": "sb ask",
        "aliases": ["ask command", "query command"],
        "definition": "CLI command that performs hybrid retrieval and LLM-powered question answering over ingested documents.",  # noqa: E501
    },
    # ── Architecture terms ────────────────────────────────────────────────
    {
        "canonical_id": "local_first",
        "term": "Local-First",
        "aliases": ["offline-first", "local first"],
        "definition": "Architecture principle: all data and processing stays on the user's machine. No cloud dependency required.",  # noqa: E501
    },
    {
        "canonical_id": "migration",
        "term": "Migration",
        "aliases": ["schema migration", "DB migration"],
        "definition": "Numbered SQL script (e.g., 007_governance_semantic_registry.sql) applied in order to evolve the SQLite schema.",  # noqa: E501
    },
    {
        "canonical_id": "risk_level",
        "term": "Risk Level",
        "aliases": ["risk tier", "action risk"],
        "definition": "Classification (low / medium / high / critical) assigned to actions determining required consent and approval flow.",  # noqa: E501
    },
]
