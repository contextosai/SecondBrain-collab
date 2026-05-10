# Decision Catalog Layer

Runtime decision records capture structured audit trails for every significant
decision made by the system — intent classification, audience eligibility,
tool dispatch, etc.

## Schema

Each `RuntimeDecisionRecord` contains:

| Field              | Type            | Description                                       |
|--------------------|-----------------|---------------------------------------------------|
| `record_id`        | str             | Auto-generated UUID (`dr_…`)                      |
| `decision_key`     | str             | Namespaced dotted key (e.g. `mkt.audience.eligibility`) |
| `decision_version` | str             | Semantic version of the decision logic             |
| `timestamp`        | str (ISO 8601)  | When the decision was made                         |
| `status`           | enum            | DECIDED / DEFERRED / REJECTED / ESCALATED          |
| `subject_ids`      | list[str]       | Semantic IDs the decision applies to               |
| `inputs_refs`      | dict[str, str]  | Named references to input artifacts                |
| `output`           | dict            | `selected` key + optional extras                   |
| `confidence`       | float           | 0.0–1.0 confidence score                           |
| `rationale`        | dict            | `reason_codes` list + `top_factors` list           |
| `evidence_refs`    | list[str]       | Document/hash references                           |
| `policy_result`    | dict            | `passed` bool + optional details                   |
| `budget_usage`     | dict            | `latency_ms`, `cost_tokens`, etc.                  |
| `lineage`          | dict            | `run_id`, `workflow_id`, `node_id`, `step_id`, `attempt` |
| `metadata`         | dict            | Open-ended metadata                                |

## Namespace Registry

Decision keys follow a dotted namespace convention (`domain.area.action`).
Canonical namespaces are defined in `brain/decisions/namespace.py`:

- **myra.*** — agent intent, planning, tool dispatch, reflection
- **mkt.*** — audience, campaign, content, budget, suppression
- **platform.*** — auth, rate-limiting, feature flags, model selection

Unknown keys are allowed but logged as warnings.

## CLI Commands

```bash
# Emit a decision record
sb decisions emit --key mkt.audience.eligibility --version 1.7.0 \
  --subject-ids '["semantic:user.U1"]' \
  --output '{"selected": {"eligible": true}}' \
  --confidence 1.0 \
  --reason-codes CONSENT_OK,NOT_SUPPRESSED

# List records
sb decisions list --key mkt.audience.eligibility --limit 20

# Show a single record
sb decisions show <record_id>

# List all decision keys that have been recorded
sb decisions keys

# Stats for a key
sb decisions stats mkt.audience.eligibility

# Show namespace registry
sb decisions namespaces
```

## Meeting-To-Decisions Flow

Use `sb decisions meeting` to parse a meeting transcript/notes file into:

- decision catalog entries
- scheduled follow-up tasks
- owner ping drafts
- open-question summaries

The workflow now runs as a role-based multi-agent pipeline:

- `extractor` agent parses transcript structure
- `verifier` agent de-duplicates and checks owner/due coverage
- `planner` agent prepares follow-up execution payloads
- `notifier` agent prepares owner-scoped notifications

Example:

```bash
sb decisions meeting ./notes/sprint-sync.md \
  --meeting-title "Sprint Sync" \
  --meeting-date 2026-02-10 \
  --project product-core
```

ADK-native orchestration mode:

```bash
sb decisions meeting ./notes/sprint-sync.md \
  --engine adk \
  --adk-model gemini-2.5-flash
```

Engine modes:

- `--engine auto` (default): use ADK when available, otherwise fall back to local role agents
- `--engine local`: force local deterministic role agents
- `--engine adk`: require ADK runtime and Gemini credentials

Prompt management:

- Meeting ADK prompts are resolved through the native prompt store.
- Default override path is `vault/_prompts` (or `SB_PROMPTS_DIR`).
- Add `prompts.yaml` to override any prompt id/version.

Example `vault/_prompts/prompts.yaml`:

```yaml
prompts:
  meeting.adk.extractor.instruction:
    version: "1.1.0"
    text: "Extract decisions/actions/questions; keep strict schema compliance."
  meeting.adk.verifier.instruction:
    version: "1.1.0"
    text: "Use {extractor_output}; dedupe, normalize, and report missing ownership."
```

Artifacts are written under your vault:

- `03_decisions/meeting_<slug>_<timestamp>.md`
- `00_inbox/meeting_followups_<slug>_<timestamp>.md`
- `00_inbox/meeting_pings_<slug>_<timestamp>.md` (unless `--no-ping-owners`)

Optional:

- `--project-id <id>` to attach created tasks to an existing project
- `--a2a-pings` to publish owner pings onto the local A2A queue

Chat equivalent:

```text
/meeting-flow ./notes/sprint-sync.md --meeting-title "Sprint Sync" --meeting-date 2026-02-10 --yes
/meeting-flow review ./notes/sprint-sync.md --meeting-title "Sprint Sync" --meeting-date 2026-02-10 --yes
```

## Smoke Test

```bash
# Emit + query roundtrip
sb decisions emit --key platform.feature.flag --version 1.0.0 \
  --output '{"selected": {"enabled": true}}' --confidence 0.95
sb decisions records --key platform.feature.flag
sb decisions keys
sb decisions stats platform.feature.flag

# Run unit tests
pytest tests/test_runtime_decision_records.py -v
```
