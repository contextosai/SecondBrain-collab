# contracts/

Committed contract assets for SecondBrain. This directory is the source of
truth for schemas and registry defaults that need to be stable across CLI,
runtime, SDK, server, and frontend surfaces.

The contract surface has four layers:

- Generated runtime schemas under `runtime/`, exported from live Pydantic
  models in `brain.contracts`.
- Hand-authored context/refinery and institutional schemas under `runtime/`.
- Registry defaults under `registry/`, loaded before local vault and DB
  overrides.
- Domain and SDK schemas under `marketing/`, `workflows/`, and `snapshot/`.

Use `brain.contracts.paths` instead of hard-coding repo-relative paths in
modules. Existing environment overrides are preserved:

- `SB_CONTRACTS_ROOT` overrides the whole `contracts/` root.
- `SB_CONTRACTS_DIR` overrides `contracts/runtime/`.
- `SB_REGISTRY_DIR` overrides `contracts/registry/`.

## Directory Layout

```text
contracts/
├── runtime/
│   ├── context-pack.v1.schema.json          # Generated ContextEnvelope schema
│   ├── tool-manager.v1.schema.json          # Generated tool request/result/error schema
│   ├── orchestrator.v1.schema.json          # Generated orchestrator request/result/error schema
│   ├── observability.v1.schema.json         # Generated observability request/result/error schema
│   ├── turn-plan.v1.schema.json             # Generated TurnPlan schema
│   ├── runtime-context-pack.v1.schema.json  # Generated runtime ContextPack schema
│   ├── case-state.v1.schema.json            # Generated CaseState schema
│   ├── domain-result.v1.schema.json         # Generated DomainResult schema
│   ├── response-plan.v1.schema.json         # Generated ResponsePlan schema
│   ├── preference_pack.v1.schema.json       # Generated PreferencePack schema
│   ├── decision_spec.v1.schema.json         # Generated DecisionSpec schema
│   ├── functional_state.v1.schema.json      # Functional-state policy contract
│   ├── raw_artifact.schema.json             # Context-refinery raw artifact
│   ├── normalized_segment.schema.json       # Context-refinery normalized segment
│   ├── segment_score.schema.json            # Context-refinery score record
│   ├── promotion_record.schema.json         # Context-refinery promotion event
│   ├── fact_record.schema.json              # Promoted fact record
│   ├── decision_record.schema.json          # Promoted decision record
│   ├── workflow_asset.schema.json           # Promoted workflow asset
│   ├── open_loop_record.schema.json         # Promoted open loop record
│   ├── evidence_bundle.schema.json          # Raw evidence bundle
│   ├── role_protocol.schema.json            # Institutional role/delegation protocol
│   ├── run_graph.schema.json                # Role handoff and execution graph
│   ├── challenge_report.schema.json         # Critic challenge record
│   ├── verification_result.schema.json      # Verifier outcome record
│   ├── memory_write_proposal.schema.json    # Governed durable-memory write proposal
│   ├── institutional_memory_record.schema.json
│   └── compiler.v1.spec.json                # Compiler IO/stage spec, not a JSON Schema
├── registry/
│   ├── agent_profiles.yaml
│   ├── context_subsystems.yaml
│   ├── indriya_capabilities.yaml
│   ├── role_protocols.yaml
│   └── task_templates.yaml
├── marketing/
│   └── campaign_spec.schema.json
├── workflows/
│   └── workflow_spec.schema.json
├── snapshot/
│   └── v1/snapshot.schema.json
├── parity_catalog.yaml
├── semantic_id_spec.md
└── migrate.py
```

## Regenerating Schemas

Generated runtime schemas:

```bash
uv run python -m brain.contracts.schema_exports --write
uv run python -m brain.contracts.schema_exports --check
```

Other generated schemas keep their local exporters:

```python
from brain.context_packs.contracts import ensure_schemas_exported
from brain.marketing.contracts import ensure_schema_exported
from brain.workflows.spec import export_workflow_schema
```

If a model-backed schema changes, update the model and regenerate the committed
schema in the same diff. `tests/infra/test_contract_schema_parity.py` checks the
generated runtime schemas against the live model exports.

## Schema Migration Tool

`migrate.py` is a stdlib-only CLI that diffs JSON schemas in
`contracts/runtime/` between git refs and reports added fields, removed fields,
and type changes.

```bash
# Diff HEAD vs HEAD~1 (default)
python contracts/migrate.py

# Diff against a specific ref
python contracts/migrate.py --base HEAD~3

# Write report to a file
python contracts/migrate.py --output report.txt
```

Run it before merging a PR that changes public contract files, and during
release checks for breaking schema changes.
