# Ingestion Promotion Model

SecondBrain now treats ingestion as a promotion pipeline, not a flat retrieval index.

## Stages

1. Raw capture
2. Normalization and structure-aware segmentation
3. Deterministic scoring
4. Promotion into typed knowledge stores
5. Runtime compilation from promoted knowledge first

## Routing Outcomes

- `discard`
- `archive_only`
- `index_for_search`
- `promote_to_fact`
- `promote_to_decision`
- `promote_to_open_loop`
- `promote_to_workflow_asset`
- `promote_to_profile_memory`

These labels are produced by the segment scorer and stored in `segment_scores`.

## Promotion Gate

No raw ingested content should become primary runtime context or durable memory without passing through:

- `normalized_segments`
- `segment_scores`
- `promotion_records`

Promotion writes into typed destinations:

- `facts`
- `workflow_assets`
- `decision_catalog`
- `open_loop_items`
- long-term memory categories such as `fact`, `knowledge_asset`, and `preference`

## Operational Commands

```bash
sb ingest-add <path>
sb ingest-normalize --artifact-id <id>
sb ingest-score --artifact-id <id>
sb ingest-promote --artifact-id <id>
sb ingest-pipeline <path>
sb ingest-reprocess <path>
```

Use `sb ingest-reprocess` when the scorer or promoter changes and you need to backfill the historical corpus without losing provenance.

