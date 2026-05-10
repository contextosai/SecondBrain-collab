# Ontology, Glossary, and Schema Registry

Governed vocabulary for all SecondBrain / ContextOS constructs.

## Architecture

Three registries backed by SQLite (migration `007_governance_semantic_registry.sql`):

| Registry | Table(s) | Purpose |
|---|---|---|
| **OntologyRegistry** | `ontology_entities`, `ontology_relations` | Entity types and their allowed relations |
| **GlossaryRegistry** | `glossary_terms` | Canonical terms with aliases and definitions |
| **SchemaRegistry** | `schema_registry` | Versioned JSON schemas for events and contracts |

## Entity Types (seeded)

| Entity Type | Description |
|---|---|
| `note` | Atomic unit of captured knowledge (markdown file in vault) |
| `context_pack` | Versioned runtime context artifact assembled for an intent |
| `decision` | Recorded decision with rationale, evidence, and status |
| `open_loop` | Unresolved item requiring follow-up |
| `task_graph` | Dependency-aware execution graph of task steps |
| `task_step` | Single step within a task graph |
| `action` | Side-effect operation executed via the action gateway |
| `workflow` | Multi-step automated sequence |
| `project` | High-level container grouping milestones and tasks |
| `milestone` | Time-boxed checkpoint within a project |
| `skill` | Reusable agent capability |
| `agent_session` | Single conversational session with the agent |
| `document` | Ingested source document |
| `chunk` | Embedding-indexed text fragment from a document |
| `event` | Immutable event log entry |
| `schema` | Versioned JSON schema governing contract shapes |
| `policy` | Guardrail rule controlling allowed actions |
| `person` | Canonical person identity used for ownership, participation, and relationship graphs |
| `consent_grant` | Explicit user consent for a scope |
| `graph_node` | Node in the context graph |
| `graph_edge` | Typed directed edge between graph nodes |

## Relation Types (seeded)

| Relation | From → To | Description |
|---|---|---|
| `derived_from` | context_pack → decision | Context pack incorporates a decision |
| `produces` | task_graph → decision | Execution produces a decision |
| `extracts` | document → decision | Decisions extracted from documents |
| `chunked_from` | chunk → document | Chunk split from a source document |
| `raises` | note → open_loop | Note surfaces an open loop |
| `resolves` | decision → open_loop | Decision closes an open loop |
| `contains_milestone` | project → milestone | Project contains milestones |
| `scoped_to` | task_graph → project | Task graph scoped to a project |
| `has_step` | task_graph → task_step | Task graph decomposes into steps |
| `triggers` | workflow → action | Workflow triggers actions |
| `logs_event` | action → event | Action logs an event |
| `assigned_to` | task_step → person | A task or follow-up is assigned to a canonical person |
| `owns` | person → project | A person explicitly owns a project or artifact |
| `attended` | person → event | A canonical person attended a calendar event or meeting artifact |
| `mentioned_with` | person → person | Two people were mentioned together in a shared artifact |
| `reports_to` | person → person | A person reports to another canonical person |
| `related_to_project` | person → project | A person is related to a project through assigned tasks or meeting context |
| `communicated_with` | person → person | A person communicated with another person through local mail surfaces |
| `uses_skill` | agent_session → skill | Agent invokes a skill |
| `generates` | agent_session → context_pack | Agent generates a context pack |
| `governed_by` | event → schema | Events conform to a schema |
| `enforced_by` | action → policy | Actions gated by policies |
| `authorized_by` | action → consent_grant | Actions require consent |
| `references` | note → note | Wiki-link between notes |
| `tagged_with` | note → graph_node | Note tagged with a concept |

## CLI Commands

### Ontology

```bash
sb ontology seed                     # Seed all entities, relations, and glossary terms
sb ontology list                     # List all entity types and relations (JSON)
sb ontology show <entity_type>       # Show one entity type with its relations
```

### Glossary

```bash
sb ontology glossary-add <id> <term> --definition "..." --aliases "a,b,c"
sb ontology glossary-list            # List all glossary terms
sb ontology glossary-search <term>   # Search by term or alias
```

### Schema Registry

```bash
sb schema register <namespace> --version 1 --schema-json '{"type":"object"}'
sb schema list [--namespace <ns>]    # List all or filter by namespace
sb schema show <schema_id>           # Show schema definition
sb schema deprecate <id> [--replacement <new_id>]
```

## Smoke Test

```bash
sb ontology seed && sb ontology list
sb ontology show decision
sb ontology glossary-search "context"
sb schema register events.test --version 1 --schema-json '{"type":"object"}'
sb schema list
```

## Python API

```python
from brain.ontology import OntologyRegistry, GlossaryRegistry, SchemaRegistry

reg = OntologyRegistry(db_path)
reg.upsert_entity("my_type", "description", {"fields": ["a"]})
entity = reg.get_entity("my_type")
relations = reg.relations_for("my_type")

glossary = GlossaryRegistry(db_path)
glossary.upsert_term("my_term", "My Term", ["alias1"], "definition")
terms = glossary.list_terms()
results = glossary.search("term")

schemas = SchemaRegistry(db_path)
schema_id = schemas.register("ns", 1, {"type": "object"})
all_schemas = schemas.list_schemas()
schemas.deprecate(schema_id, replacement_schema_id="ns:v2")
```

## Seed Data Source

All canonical seed data lives in `brain/ontology/seeds.py` with three lists:
- `ENTITY_SEEDS` – entity type definitions
- `RELATION_SEEDS` – relation type definitions
- `GLOSSARY_SEEDS` – term definitions with aliases
