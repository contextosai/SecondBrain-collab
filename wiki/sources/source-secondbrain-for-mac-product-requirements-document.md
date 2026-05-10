---
created_at: '2026-04-05T05:50:14.541934+00:00'
slug: source-secondbrain-for-mac-product-requirements-document
sources:
- docs/ui/00-SecondBrainMac-PRD.md
tags:
- source
title: 'Source: SecondBrain for Mac — Product Requirements Document'
type: source
updated_at: '2026-04-05T05:50:14.541934+00:00'
---

# SecondBrain for Mac — Product Requirements Document

> Source: `docs/ui/00-SecondBrainMac-PRD.md` — ingested 2026-04-05

## Summary
The SecondBrain for Mac is envisioned as a local-first macOS application serving as a command center for the [[sb CLI]]. It focuses on key workflows such as chat, search, and run supervision. A primary goal is achieving 100% [[CLI Parity]], ensuring that the application mirrors the functionality of the CLI. The design emphasizes [[Local-first]] operation, requiring no cloud dependency for shell UX, and aims for trustable execution with [[Observability-first]] principles.

The application's architecture treats the CLI as the source of truth, operating as a thin client over local daemon APIs with CLI fallback. It utilizes macOS native patterns like SwiftUI, split view, and command menus to provide a seamless user experience. The [[Command Palette]] is schema-driven, leveraging recursively generated CLI help and a schema (`brain/ui_schema/cli_schema.json`). Target users include power users, operators, and analysts/researchers, with features like automatic restoration of last viewed entities and active run contexts after relaunch to enhance productivity.

## Key Takeaways
- SecondBrain for Mac is a macOS application acting as a command center for the `sb` CLI.
- It prioritizes workflows like Chat, Search, Context Packs, Runs/Traces, Approvals, Operations, and Memory.
- The application aims for 100% CLI parity and operates locally without cloud dependencies.
- It uses a schema-driven command palette for command execution.
- Side-effecting commands may trigger approval requests based on policy.

## Entities
Links to entity pages: [[SecondBrain for Mac]], [[sb CLI]]

## Concepts
Links to concept pages: [[CLI Parity]], [[Local-first]], [[Observability-first]], [[Command Palette]]

## Raw Notes
- "SecondBrain for Mac is a local-first macOS application that provides a command center for the `sb` CLI, focusing on workflows like chat, search, and run supervision."
- "The CLI is the source of truth, and the app is a thin client over local daemon APIs with CLI fallback."
- "A key goal is 100% CLI parity with minimal drift."
- "The application is local-first by default, requiring no cloud dependency for shell UX."
- "The source of truth for the CLI is recursive CLI help and a generated schema (`brain/ui_schema/cli_schema.json`)."