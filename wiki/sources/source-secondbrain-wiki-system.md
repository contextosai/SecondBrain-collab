---
created_at: '2026-04-05T05:49:00.146715+00:00'
slug: source-secondbrain-wiki-system
sources:
- brain/wiki/README.md
tags:
- source
title: 'Source: SecondBrain Wiki System'
type: source
updated_at: '2026-04-05T05:49:00.146715+00:00'
---

# SecondBrain Wiki System

> Source: `brain/wiki/README.md` — ingested 2026-04-05

## Summary
The SecondBrain Wiki subsystem is a persistent personal knowledge base maintained by an LLM. It ingests sources, extracts entities and concepts, and writes/updates structured markdown pages. The wiki stores pages as markdown files with YAML frontmatter in the `wiki/` directory. Knowledge compounds across sessions instead of being re-derived from scratch on every query.

The `SB_WIKI_DIR` environment variable can override the default wiki storage directory. The system includes tools for ingesting, querying, and linting wiki pages. The `index.md` file is an auto-generated page catalog, and `log.md` is an append-only operation log.

## Key Takeaways
- The system uses LLMs to maintain a personal knowledge base.
- Wiki pages are stored as markdown files with YAML frontmatter.
- The system provides CLI commands for ingestion, querying, listing, showing, and creating wiki pages.
- The WikiIngestor creates or updates 5-15 pages per source.
- The system has 66 tests covering service CRUD, index management, linter, ingestor and querier.

## Entities
Links to entity pages: [[WikiService]], [[WikiIndex]], [[WikiIngestor]], [[WikiQuerier]], [[WikiLinter]].

## Concepts
Links to concept pages: [[YAML frontmatter]], [[LLM]], [[CRUD]].

## Raw Notes
- Wiki pages are stored as markdown files with YAML frontmatter in the `wiki/` directory.
- The `SB_WIKI_DIR` environment variable can override the default wiki storage directory.
- The system includes tools for ingesting, querying, and linting wiki pages.
- The `index.md` file is an auto-generated page catalog.
- The `log.md` file is an append-only operation log.
- The system has 66 tests covering service CRUD, index management, linter, ingestor and querier.