---
title: Sample Project Notes
status: active
tags: [test, fixture]
---

# Sample Project Notes

This is a sample project document for testing SecondBrain.

## Overview

The SecondBrain project is a local-first knowledge management system that helps you organize your thoughts, decisions, and open tasks.

## Goals

1. Provide fast semantic search over local documents
2. Track decisions made over time
3. Surface open loops and TODOs

## Key Features

- **Incremental Ingest**: Only re-process files that have changed
- **Hybrid Search**: Combine vector and keyword search
- **Context Packs**: Generate structured context for LLMs

## Decisions Made

**DECISION [2024-01-15]**: Use SQLite for event logging because it's lightweight and requires no external dependencies.

**DECISION [2024-01-20]**: Use Chroma for vector storage as it provides good performance for local-first applications.

## Open Items

TODO: Add support for more file formats
OPENLOOP: Waiting for feedback on the CLI interface design
