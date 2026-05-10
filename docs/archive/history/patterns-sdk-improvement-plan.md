# Patterns SDK Improvement Plan

Status: implemented
Date: 2026-04-25
Component scope: `brain/patterns/`, `brain/sdk/`, `brain/agent_sdk/`, `brain/agent_builder/`

Archived after implementation on 2026-04-25. Durable references now live in
`docs/reference/builder-apis.md` and `docs/reference/sdk-stability.md`.

## Current Baseline

SecondBrain exposes builder-facing agent patterns, SDK utilities, agent-builder
runtime pieces, and agent registry data. These surfaces help external or local
builders compose capabilities without depending directly on every internal
runtime module.

## Goals

- keep public builder APIs stable and documented
- separate examples from production runtime internals
- improve compatibility tests for pattern and SDK behavior
- make agent-builder output easy to validate before registration

## Phase 1 - Public API Inventory

- List supported imports and commands for `brain.patterns`, `brain.sdk`,
  `brain.agent_sdk`, and `brain.agent_builder`.
- Mark internal-only modules clearly.
- Add a small compatibility fixture that imports the public API surface.

Verification:

- `pytest -q tests -k "patterns or sdk or agent_builder"`
- `sb sdk --help`
- `sb agents --help`

Implementation note: public builder imports and commands are inventoried in
`docs/reference/builder-apis.md`, and
`tests/infra/test_agent_builder_public_api.py` now freezes the facade-level
`__all__` exports for `brain.patterns`, `brain.sdk`, `brain.agent_sdk`, and
`brain.agent_builder`.

## Phase 2 - Example And Template Hygiene

- Review pattern examples, templates, and docs for stale provider names,
  unsupported arguments, and network assumptions.
- Prefer `LocalEchoProvider` or explicit mock providers for examples.

Verification:

- `pytest -q tests/evals tests -k "patterns"`
- `mkdocs build`

Implementation note: pattern examples and reference snippets now default to
`LocalEchoProvider`, in-memory fixtures, and local-note examples rather than
auto-detecting cloud provider keys or making network calls. The hygiene guard in
`tests/patterns/test_example_hygiene.py` scans the public examples and pattern
docs for implicit live-provider and network snippets.

## Phase 3 - Agent Builder Validation

- Add validation for generated agent manifests, tools, prompt packs, and
  subagent wiring before registry writes.
- Return structured errors suitable for CLI and UI display.

Verification:

- `pytest -q tests -k "agent_builder or agent_registry"`

Implementation note: `brain.agent_builder.validation` now provides structured
registration validation, and the scaffold, registry, `sb agents build`, and
`sb agents registry-update` paths reject invalid manifests, prompt packs,
unsafe prompt paths, and broken subagent references before registry writes.

## Phase 4 - SDK Stability Notes

- Document which SDK APIs are stable, experimental, or internal.
- Add deprecation notes before changing public function signatures.

Verification:

- `mkdocs build`
- `pytest -q tests -k "sdk"`

Implementation note: SDK stability classes, facade-level API guarantees, and
the public deprecation workflow are now documented in
`docs/reference/sdk-stability.md`; `tests/infra/test_sdk_stability_docs.py`
keeps the reference linked from the builder inventory and MkDocs navigation.

## Non-Goals

- Freezing every internal runtime API
- Replacing CLI workflows with SDK-only paths
- Adding live provider requirements to pattern tests

## Done Means

- public builder imports are clear
- examples are offline-safe by default
- generated agents are validated before use
- SDK stability expectations are documented
