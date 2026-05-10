---
created_at: '2026-04-05T05:50:00.896819+00:00'
slug: cli-parity
sources:
- docs/ui/00-SecondBrainMac-PRD.md
tags:
- secondbrain
- macos
- cli
- local-first
- observability
- command-palette
- product-requirements
title: CLI Parity
type: concept
updated_at: '2026-04-05T05:50:00.896819+00:00'
---

# CLI Parity

CLI Parity refers to the goal of achieving complete feature and functionality equivalence between a graphical application (typically a desktop app) and its command-line interface (CLI) counterpart.  In the context of the [[SecondBrain for Mac]] application, it means ensuring that the `sb` CLI offers the same capabilities as the GUI, promoting flexibility and user choice.

## How It Works

Achieving CLI parity involves systematically mapping each feature of the GUI application to a corresponding command or set of commands in the CLI. This includes:

*   Implementing equivalent functionality for all user interactions.
*   Maintaining consistent data structures and storage formats.
*   Providing comprehensive documentation for all CLI commands.
*   Establishing testing procedures to guarantee parity.

## Key Properties

*   **Feature Equivalence:** Every feature available in the GUI should have a corresponding CLI command.
*   **Functionality Equivalence:**  The CLI command should perform the same action as the GUI feature, with the same inputs and outputs.
*   **Minimal Drift:**  Continuous effort to prevent divergence in functionality between the GUI and CLI.
*   **User Choice:**  Empowering users to choose between GUI and CLI based on their preferences and workflows.

## Applications / Use Cases

*   **Automation:** Scripting common tasks for increased efficiency.
*   **Remote Access:** Interacting with the application on servers or headless systems.
*   **Advanced Workflows:** Combining CLI commands with other tools for complex operations.
*   **Observability:** Monitoring and controlling the application via command line.
*   **Command Palette:** Power users prefer the CLI for certain operations, such as bulk edits.

## Related

*   [[SecondBrain for Mac]]
*   [[CLI]]
*   [[Local-First Software]]

## Sources

*   SecondBrain for Mac — Product Requirements Document