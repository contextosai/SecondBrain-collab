---
name: ask
description: Answer a question by searching the local vault and optionally the web.
---

## Overview

Performs hybrid retrieval (vector + keyword) over the indexed vault, synthesizes an answer,
and cites source file anchors. Falls back to web search when `--web` is enabled and vault
results are insufficient.

## Inputs

- Question string (required)
- `--profile` to select agent profile (optional, default: "default")
- `--web` to enable web search fallback (optional)

## Execution Contract

1. Run: `sb ask "<question>"`
2. Agent searches vault via local_search/vector search
3. Answer is synthesized with cited file:chunk anchors
4. If no relevant vault content found, agent states so explicitly

## Guardrails

- Vault search runs before any web search
- Sources are always cited (file path + chunk anchor)
- Agent does not infer from training data when vault result is empty
