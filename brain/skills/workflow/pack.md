---
name: pack
description: Build a context pack for a given intent by retrieving and compiling relevant vault chunks.
---

## Overview

Retrieves the top-k most relevant vault chunks for an intent string, compiles them into a
structured context pack, and writes it to stdout or a file. Used to pre-load relevant
knowledge before a complex agent task.

## Inputs

- Intent string describing the topic or task (required)
- `--top-k` number of chunks to include (optional, default: 5)
- `--out` path to write the context pack JSON (optional)

## Execution Contract

1. Run: `sb pack "<intent>"`
2. Hybrid retrieval (vector + keyword) ranks vault chunks by relevance
3. Pack is compiled and printed (or written to `--out`)
4. Chunk citations include file path and anchor

## Guardrails

- Read-only — no vault files are modified
- Top-k capped at configured retrieval limit
- Empty result explicitly reported rather than silently returning no content
