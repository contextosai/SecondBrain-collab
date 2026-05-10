# Microcopy and Empty States

## 1) Voice and Tone
- Direct, operational, explicit.
- Explain impact before asking for trust actions.
- Avoid generic warnings; name exact side effect.

## 2) Empty States by Section
## Home
- Title: “No recent activity yet”
- Body: “Run a command, start a chat, or ingest content to populate your dashboard.”
- CTA: “Open Command Runner”

## Chat
- Title: “No chat sessions”
- Body: “Start your first conversation to create a session and traceable tool history.”
- CTA: “New Chat”

## Search
- Title: “Nothing matched your query”
- Body: “Try broader keywords, remove filters, or ingest additional sources.”
- CTA: “Clear Filters”

## Context Packs
- Title: “No context packs yet”
- Body: “Pin content from Chat or Search, then assemble it into a reusable pack.”
- CTA: “Create Pack”

## Runs & Traces
- Title: “No runs recorded”
- Body: “Execute a command to capture run timelines, trace events, and artifacts.”
- CTA: “Run a Command”

## Approvals
- Title: “No pending approvals”
- Body: “Side-effecting requests will appear here when policy requires review.”
- CTA: “View Approval Policy”

## Automations
- Title: “No automations configured”
- Body: “Save a command preset and schedule it to run automatically.”
- CTA: “Create Automation”

## Command Runner
- Title: “Select a command to begin”
- Body: “Use Command Palette (⌘K) or browse the command library.”
- CTA: “Open Command Palette”

## 3) Error Copy
## Daemon Down
- Banner: “Local daemon is unavailable.”
- Detail: “Start `sb serve` or verify daemon URL in Settings.”
- Action: “Retry Connection” / “Open Settings”

## Command Failed
- Banner: “Command exited with a non-zero status.”
- Detail: “Review stderr output below. You can rerun with adjusted flags.”
- Action: “Copy Logs” / “Open Help”

## Permission Denied
- Banner: “Permission denied for this action.”
- Detail: “This command is blocked by current approval policy.”
- Action: “Request Approval” / “Open Policy Settings”

## Schema Mismatch
- Banner: “CLI schema is out of sync.”
- Detail: “Regenerate schema with `sb ui-schema --write-default` and reload.”
- Action: “Reload Schema”

## Network/Tool Timeout
- Banner: “Operation timed out.”
- Detail: “The task took longer than expected. Retry or reduce scope.”
- Action: “Retry” / “Open Run Trace”

## 4) Approval Copy Templates
## Standard template
- “This action will: **{explicit side effect}**.”
- “Why you’re seeing this: **{policy trigger}**.”
- “If you approve: **{immediate outcome and where to review logs}**.”

## Approve buttons
- Primary: “Approve once”
- Secondary: “Always allow for this command”
- Destructive alt: “Deny”

## 5) Destructive Confirmation Dialogs
## Delete/Forget memory entry
- Title: “Delete memory entry?”
- Body: “This removes memory `{id}` from local store and cannot be automatically restored.”
- Confirm: “Delete Entry”
- Cancel: “Keep Entry”

## Deny approval request
- Title: “Deny this action?”
- Body: “The command will not run. You can re-request approval later.”
- Confirm: “Deny Request”
- Cancel: “Cancel”

## 6) Toasts
- Success: “Command completed in {duration}.”
- Approval: “Approval request sent to inbox.”
- Saved preset: “Preset ‘{name}’ saved.”
- Export complete: “Export saved to {path}.”
