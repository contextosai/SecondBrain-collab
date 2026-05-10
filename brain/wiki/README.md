# brain/wiki — LLM Wiki subsystem

A persistent, LLM-maintained personal knowledge base. When you ingest a source,
the LLM reads it, extracts entities and concepts, and writes/updates structured
markdown pages. Knowledge compounds across sessions instead of being re-derived
from scratch on every query.

## Module layout

```
brain/wiki/
├── __init__.py     — public exports
├── models.py       — WikiPage, WikiPageType, WikiIngestResult, WikiQueryResult, WikiLintResult
├── service.py      — WikiService: CRUD for markdown pages with YAML frontmatter
├── index.py        — WikiIndex: manages index.md (catalog) and log.md (append-only log)
├── prompts.py      — all LLM prompts (analyze, generate, update, lint, query, answer)
├── ingest.py       — WikiIngestor: source → LLM analysis → write/update 5-15 pages
├── query.py        — WikiQuerier: keyword search → LLM synthesis → optional filing
└── lint.py         — WikiLinter: orphan detection, missing pages, LLM contradiction check
```

## Storage layout

Wiki pages live in `wiki/` at the project root (a git-tracked sibling of `vault/`).
Override the path with the `SB_WIKI_DIR` env var.

```
wiki/
├── index.md        — auto-generated page catalog (do not edit)
├── log.md          — append-only operation log (do not edit)
├── entities/       — named things: people, tools, projects, companies, technologies
├── concepts/       — ideas, patterns, techniques, methodologies, algorithms
├── sources/        — ingested source summaries
├── synthesis/      — cross-source analysis pages
└── answers/        — filed query answers
```

Each page is a markdown file with YAML frontmatter:

```markdown
---
slug: transformer-architecture
title: Transformer Architecture
type: concept
tags: [nlp, ml, attention]
sources: [vault/raw/attention-paper.md]
created_at: 2026-04-05T10:00:00+00:00
updated_at: 2026-04-05T10:00:00+00:00
---

# Transformer Architecture
...
```

## CLI commands

```sh
# Ingest a source — reads it, writes/updates 5-15 wiki pages
sb wiki ingest path/to/article.md
sb wiki ingest https://example.com/post --title "My Post"
sb wiki ingest vault/raw/paper.pdf --provider anthropic

# Query the wiki
sb wiki query "What is the transformer architecture?"
sb wiki query "Compare BERT and GPT" --file      # --file saves the answer

# Health check
sb wiki lint
sb wiki lint --no-llm                            # structural checks only
sb wiki lint --fix                               # apply safe repairs (LLM-planned when available)

# Browse
sb wiki list
sb wiki list --type concept
sb wiki show transformer-architecture
sb wiki show transformer-architecture --raw
sb wiki stats

# Manual page creation
sb wiki new "My Concept" --type concept --tags "ml,research"
```

## Smoke test

```sh
# Create a test source
echo "# Test\n\nContent about BERT and transformers." > /tmp/test.md

# Ingest it (requires a configured LLM provider)
sb wiki ingest /tmp/test.md

# Check the result
sb wiki stats
sb wiki list
```

## Configuration

| Env var | Default | Purpose |
|---------|---------|---------|
| `SB_WIKI_DIR` | `<repo-root>/wiki` | Wiki storage directory |

## Tests

```sh
.venv/bin/python -m pytest tests/wiki/ -q
```

66 tests covering: service CRUD, index management, linter, ingestor (mocked LLM),
querier (mocked LLM), and all CLI help endpoints.
