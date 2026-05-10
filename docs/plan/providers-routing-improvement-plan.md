# Providers Routing Improvement Plan

Status: proposed
Date: 2026-04-25
Component scope: `brain/providers/`, `brain/routing/`, `brain/profile/`, provider CLI commands

## Current Baseline

SecondBrain supports local and cloud-backed providers through a shared provider
interface, provider registry, model router, setup hints, health checks, and
benchmark commands. Runtime surfaces can use explicit provider/model choices,
profile defaults, or provider failover chains.

## Goals

- make provider selection and fallback behavior explainable
- keep setup diagnostics actionable
- ensure local/offline modes remain first-class
- avoid provider-specific assumptions leaking into runtime loops

## Phase 1 - Provider Capability Matrix

- Document provider capabilities: streaming, tool calls, model discovery,
  embeddings, local/offline mode, API key requirements, default model, and setup
  hint.
- Expose the same matrix through CLI JSON for UI/settings use.

Verification:

- `pytest -q tests/providers`
- `sb providers --help`

## Phase 2 - Fallback Diagnostics

- Standardize provider fallback records across CLI chat, serve chat, agentic
  runtime, and gateway runtime.
- Include requested provider/model, actual provider/model, failure count, and
  setup hints.

Verification:

- `pytest -q tests/chat tests/infra/test_*serve*.py tests/providers -k "fallback or provider"`

## Phase 3 - Local-First Smoke Cases

- Add smoke cases for `local`, Ollama-unavailable guidance, missing cloud API
  keys, and explicit model override.
- Ensure tests do not require live external providers by default.

Verification:

- `pytest -q tests/providers tests/chat -k "local or provider"`

## Phase 4 - Benchmark And Cost Visibility

- Connect provider benchmark results and cost tracking to quality/observability
  summaries.
- Keep cost estimates best-effort and clearly labeled.

Verification:

- `pytest -q tests -k "bench or cost or provider"`
- `sb bench --help`

## Non-Goals

- Choosing one default provider for every user
- Requiring cloud credentials for default tests
- Hiding provider failures behind silent fallback

## Done Means

- provider capabilities are inspectable
- fallback behavior is visible
- local/offline tests are reliable
- runtime loops stay provider-agnostic
