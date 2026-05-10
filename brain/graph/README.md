# `brain/graph`

Local-first graph infrastructure for SecondBrain.

This package has two layers:

- generic graph primitives and storage for cross-domain nodes and edges
- a specialized people graph service that uses those primitives for canonical
  identity, ownership resolution, and relationship projection

The package is intentionally small today. It already supports useful local
graph workflows, but the people graph is still an operational identity graph
more than a fully typed social or organizational graph.

## What Lives Here

- [models.py](/opt/SecondBrain/brain/graph/models.py): lightweight
  `GraphNode` and `GraphEdge` dataclasses
- [store.py](/opt/SecondBrain/brain/graph/store.py): SQLite-backed
  `ContextGraphStore` for `graph_nodes` and `graph_edges`
- [builder.py](/opt/SecondBrain/brain/graph/builder.py): deterministic
  markdown/frontmatter graph builder used by `sb graph build`
- [people.py](/opt/SecondBrain/brain/graph/people.py): `PeopleGraphService`
  for canonical people, owner resolution, and artifact linkage

The generic graph tables live in the knowledge database and are created by the
knowledge-domain migrations. Today the people graph projects its canonical
state into those shared tables, and the first typed identity foundation now
coexists with that projection so the package can evolve without breaking the
current public graph surface.

## Current Graph Package

### Generic Context Graph

The generic graph layer is a simple query and traversal surface:

- `graph_nodes`: node id, type, name, source path, metadata, timestamps
- `graph_edges`: directional edge id, from/to ids, edge type, evidence path,
  evidence line, metadata, timestamp

`ContextGraphStore` is responsible for persisting and reading those rows. It
does not impose a domain model beyond optional ontology validation.

`ContextGraphBuilder` builds graph structure from local markdown by scanning:

- frontmatter such as `title` and `project`
- wiki-links
- tags
- `@person` mentions
- lines that look like decisions or open loops

That builder powers the generic graph CLI:

```bash
sb graph build
sb graph query "type:Person"
sb graph show <node-id>
```

### Current People Graph

`PeopleGraphService` is the current canonical local people graph.

It supports:

- canonical `Person` node upsert with stable `person_id`
- typed `persons`, `person_identifiers`, `person_observations`, and
  `person_merge_candidates` tables as the first identity foundation slice
- typed `person_relationships` as the first relationship-foundation slice,
  written in parallel with shared graph edges
- exact-email-first owner resolution with conservative same-name handling
- alias and phone storage on the person record
- profile fields such as team, timezone, account handles, and preferences on canonical people
- provenance accumulation for person updates and relationship edges
- linkage from agent tasks and scheduled tasks
- linkage from meeting notes and meeting workflow action owners
- linkage from Apple Mail senders/recipients and Apple Calendar attendees
- linkage from music preference snapshots via a `MusicProfile` sidecar node

Current relationship projection uses shared graph edges such as:

- `assigned_to`
- `attended`
- `communicated_with`
- `mentioned_with`
- `related_to_project`
- `listens_to`

Current operational surfaces:

- CLI in [brain/cli/identity.py](/opt/SecondBrain/brain/cli/identity.py)
- agent tools in
  [brain/agent/toolsets/people.py](/opt/SecondBrain/brain/agent/toolsets/people.py)

Current CLI commands:

```bash
sb identity people-search "alice@example.com"
sb identity person-show <person-id>
sb identity person-relationships <person-id> --type communicated_with --source-kind apple_mail_sender --json
sb identity person-observations <person-id> --type task_assignment --source-kind task --json
sb identity people-candidates --status open --kind unresolved_owner --source-kind apple_mail_sender --json
sb identity people-candidate-decide <candidate-id> --decision rejected --json
sb identity people-reconcile --json
sb identity unresolved-owners
sb identity people-sync --source all
```

Current agent-facing tools:

- `people_search`
- `people_get`
- `people_neighbors`
- `people_resolve_owner`
- `people_relationships`
- `people_observations`
- `people_candidates`
- `people_decide_candidate`
- `people_upsert`

Typed relationship, observation, and candidate reads are now exposed through
both the identity CLI and the people toolset, with filters for relationship
type, target entity type, source kind, observation type, and candidate kind.
Typed relationship rows now retain aggregated `source_kinds`, `source_refs`,
provenance, and `roles` metadata so repeated evidence can strengthen one
semantic relationship without losing earlier source nuance.
Current sync paths write typed observations for task ownership, meeting
participation and action ownership, Apple Mail and Calendar participants, and
music profile sync.

Approved candidate reviews now participate in reconciliation. Retrying task
owner sync through `people-sync --source tasks` or `people-reconcile` can
backfill `owner_person_id` into unresolved task rows when a reviewed mapping
exists.

Owner resolution is now hybrid as well: deterministic identifier and name
matching still runs first, but ambiguous or unresolved owner strings can use
an LLM-backed candidate judge when a configured provider is available. The LLM
path is conservative and only auto-links when it returns a high-confidence
match to one of the locally enumerated candidates; otherwise its suggestion is
stored as review metadata on the merge candidate instead of being applied
blindly. Sync paths now pass artifact context such as task title/description or
meeting action text into that LLM prompt so disambiguation can use more than
just the raw owner string.

That LLM response can now also emit structured identity hints such as a better
canonical name, alias variants, organization hints, and role hints. Accepted
matches are recorded as typed `llm_identity_hint` observations on the person,
while lower-confidence suggestions remain attached to merge candidates for
human review. When a reviewer approves a candidate mapping, reviewed alias
hints can now be applied back into the canonical person record so future owner
resolution benefits from that judgment immediately. Reviewed organization and
role hints now also become explicit graph evidence: `member_of` relationships
to `Organization` or `Team` nodes plus typed role-hint observations.

## Current Limitations

The current people graph is useful, but it is not yet robust in the sense of
typed identity management or lifecycle-aware relationship modeling.

Known limitations:

- the service is in a transition state; graph metadata and typed tables still
  coexist and must stay in sync
- aliases and most relationship semantics still live outside a full typed
  identity ledger
- temporal modeling is weak; the service mostly keeps the latest merged view
- merge candidates are recorded, but there is not yet a full review workflow
- relationship storage is now typed, but review, editing, and broader org
  semantics are still future work
- sync paths are now observation-first at write time, but canonical summaries
  are still updated inline rather than fully rebuilt from observation replay
- rejected merge candidates are now suppressed for repeated identical evidence
  and reopen only when materially stronger identity evidence appears
- merge candidates now carry queue-priority metadata and stronger-evidence
  rationale so review surfaces can sort and explain why an item is urgent
- relationship taxonomy is narrow and tuned for current operational flows
- organization and team modeling are minimal
- contradiction handling is limited to provenance accumulation rather than an
  explicit competing-evidence lifecycle

## Invariants

Any expansion of the people graph should preserve these invariants:

- `person_id` is local-first and stable once minted
- strong identifiers outrank names and aliases
- provenance is required for identity and relationship assertions
- canonical person records are mutable summaries
- raw observations should be append-like and auditable
- ambiguous matches should remain unresolved or become review candidates
- public read APIs should remain backward compatible during rollout

## Target Model

The target people graph is hybrid from the start:

- practical enough to power owner resolution, meeting linkage, and local
  workflow automation
- rich enough to model person-to-person, person-to-artifact, and
  person-to-organization semantics without collapsing everything into freeform
  metadata

The target model should separate canonical typed state from graph projection.

### Canonical Typed Records

Planned logical records:

- `persons`: canonical person rows with display name, normalized name, status,
  confidence summary, and timestamps
- `person_identifiers`: one row per email, phone, account handle, or external
  identifier with normalization, source status, confidence, validity window,
  and provenance
- `person_observations`: append-like raw evidence from tasks, meetings, Apple
  surfaces, manual edits, imports, and future connectors
- `person_relationships`: typed relationship assertions with confidence,
  provenance, and optional validity windows
- `person_merge_candidates`: candidate matches that are not strong enough for
  automatic merge

### Graph Projection

`graph_nodes` and `graph_edges` should remain the generic cross-domain
traversal surface for:

- person lookup through graph queries
- neighborhood inspection
- GraphRAG-style traversal across tasks, meetings, projects, and other domains

The typed people tables should become the source of truth for correctness,
while graph projection remains the shared query layer consumed by generic graph
and agent tooling.

## Phased Roadmap

This is the intended implementation roadmap. It is a design target, not a
promise that all phases exist today.

### Phase 1: Identity Foundation

Add typed knowledge-domain tables so canonical person state no longer lives
only in `graph_nodes.metadata_json`.

Planned records:

- `persons`
- `person_identifiers`
- `person_observations`
- `person_merge_candidates`

Expected behavior:

- keep `people_search`, `people_get`, `people_neighbors`,
  `people_resolve_owner`, and `people_upsert` compatible
- reimplement those reads on top of typed identity state plus graph projection
- continue projecting canonical people and selected artifacts into
  `graph_nodes` and `graph_edges`
- auto-merge only on strong identifiers such as verified email or equivalent
  local account identity
- same-name collisions remain separate canonical people unless strong evidence
  says otherwise

### Phase 2: Rich Relationship Semantics

Move from owner linkage to a broader relationship graph.

Planned typed relationship record:

- `person_relationships(from_person_id, to_entity_id, to_entity_type,
  relationship_type, confidence, provenance, valid_from, valid_to)`

Initial relationship set:

- `assigned_to`
- `attended`
- `communicated_with`
- `mentioned_with`
- `member_of`
- `works_with`
- `reports_to`
- `related_to_project`

Rules:

- directional where the semantics require it
- repeated evidence should strengthen confidence instead of creating semantically
  duplicate records
- time-bounded relationships should preserve history
- `mentioned_with` remains a weak co-occurrence signal, not a social fact

This phase should also allow `Organization` and `Team` nodes in graph
projection even if deeper org tooling comes later.

### Phase 3: Source Adapters and Reconciliation

Upgrade existing sync paths in
[people.py](/opt/SecondBrain/brain/graph/people.py) so they emit typed
observations first and derive canonical state from deterministic
reconciliation.

Scope:

- task ownership sync
- scheduled task sync
- meeting action and participant sync
- Apple mail and calendar sync
- music profile linkage

Reconciliation policy:

- source-specific confidence defaults remain
- canonical state is derived from observations, not written ad hoc
- conflicts remain visible as competing evidence
- unresolved owners still surface through the CLI, now backed by candidate or
  review state

### Phase 4: Reviewability and Query Surfaces

Add explicit review and inspection APIs on top of the typed model.

Planned additions:

- `people_candidates()` or equivalent merge-review query
- `people_relationships(person_id, ...)`
- `people_observations(person_id, ...)`
- optional CLI and agent-tool surfaces for review and inspection

Compatibility rules:

- do not remove current read APIs
- only add fields to existing JSON responses unless a deliberate versioned
  change is introduced
- gate write or review actions with the same style of confirmation used by
  `people_upsert`

## Public API Direction

The current external contract should remain stable while the internals evolve.

Keep:

- `people_search`
- `people_get`
- `people_neighbors`
- `people_resolve_owner`
- `people_upsert`

Add over time:

- typed repository or service layers for persons, identifiers, observations,
  relationships, and merge candidates
- richer read APIs with confidence summaries, stronger provenance, ambiguity
  state, and temporal validity

## Operational Surfaces

Today the people graph is reachable through:

- generic graph CLI in [brain/cli/graph.py](/opt/SecondBrain/brain/cli/graph.py)
- identity CLI in [brain/cli/identity.py](/opt/SecondBrain/brain/cli/identity.py)
- people agent tools in
  [brain/agent/toolsets/people.py](/opt/SecondBrain/brain/agent/toolsets/people.py)

Future additions are expected in this area, but this README should be read as a
design and maintenance guide, not as a commitment that review workflows,
organization modeling, or typed people tables already exist.

## Testing Direction

When the typed people graph rollout starts, test coverage should expand around:

- exact-email dedupe continuing to work
- same-name different-person separation
- fuzzy alias matches staying unmerged under conservative policy
- unresolved owners becoming explicit candidates or remaining unresolved
- repeated observations strengthening canonical state without duplicate
  canonical people
- conflicting identifiers remaining visible with provenance
- time-bounded role and organization relationships preserving history
- graph projection remaining queryable through search and neighbors
- task, meeting, Apple, and music sync remaining backward compatible
- migration and backfill from current `graph_nodes` person metadata

Existing tests already cover the current operational baseline under:

- [tests/infra/test_people_graph.py](/opt/SecondBrain/tests/infra/test_people_graph.py)
- [tests/music/test_music_people_graph.py](/opt/SecondBrain/tests/music/test_music_people_graph.py)

## Privacy and Governance

The people graph should stay aligned with existing SecondBrain constraints:

- local-first storage
- auditable provenance
- conservative writes
- explicit future integration with consent and privacy controls

Privacy and consent should be integrated as first-class governance concerns
when the typed people model expands. They should not be handled as ad hoc graph
metadata conventions.
